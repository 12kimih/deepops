# Building container images with rootless Podman

Jobs run containers with Enroot and Pyxis (`srun --container-image=...`). Enroot
imports images but cannot build one from a Dockerfile. For that, the compute nodes
have rootless [Podman](https://podman.io/): build the image inside a CPU job, then
import it into Enroot as a squashfs file and run that file with Pyxis.

- [Coming from Docker](#coming-from-docker)
- [Build and import](#build-and-import)
- [In a batch job](#in-a-batch-job)
- [Where images live](#where-images-live)
- [What does not work](#what-does-not-work)
- [Troubleshooting](#troubleshooting)
- [For administrators](#for-administrators)

## Coming from Docker

Containers run inside Slurm jobs, so the job's GPUs, CPUs, memory and cleanup apply to
them. The Docker daemon on a compute node serves the cluster's own services; using it
directly is an administrator's exception (the roster's `docker` role, which is root on
the node); anyone else's is stopped once it has run a minute.

| With Docker | On the cluster |
|---|---|
| `docker run --gpus 1 IMAGE CMD` | `srun --gpus=1 --container-image=IMAGE CMD` (Pyxis) |
| `docker run -v /data:/data IMAGE` | `srun --container-image=IMAGE --container-mounts=/data:/data CMD` |
| `docker build -t NAME .` | `podman build -t localhost/NAME .` in a CPU job (below) |
| `docker save` / a local image for Pyxis | `enroot import -o NAME.sqsh podman://localhost/NAME` |
| `docker push` | `podman push localhost/NAME REGISTRY/NAME` |

## Build and import

Building needs CPUs and memory, not a GPU. Ask for a CPU job (its memory
follows its CPUs); add your site's partition or QoS options as usual.

```bash
srun --cpus-per-task=8 --time=01:00:00 --pty bash

cd ~/myimage                        # the directory with your Dockerfile
podman build -t localhost/myimage:1 .
mkdir -p ~/images
enroot import -o ~/images/myimage.sqsh podman://localhost/myimage:1
podman container prune -f           # enroot import leaves a stopped container behind
exit
```

`podman build` reads a Dockerfile (or Containerfile) and takes the same options as
`docker build`. A short image name (`FROM pytorch/pytorch:<tag>`) is looked up on Docker
Hub, as Docker does; a fully qualified one (`FROM docker.io/pytorch/pytorch:<tag>`,
`FROM nvcr.io/nvidia/pytorch:<tag>`) names its registry and is what Podman recommends.
The `.sqsh` file in your home directory is usable on every node:

```bash
srun --gpus=1 --container-image=$HOME/images/myimage.sqsh nvidia-smi
```

Inside the build, `RUN` steps run as root of the image, but that root is your own
user outside: the build cannot read or change anything you could not.

## In a batch job

```bash
#!/bin/bash
#SBATCH --job-name=build-myimage
#SBATCH --cpus-per-task=8
#SBATCH --time=01:00:00
set -euo pipefail

cd ~/myimage
podman build -t localhost/myimage:1 .
rm -f ~/images/myimage.sqsh         # enroot import refuses to overwrite a file
enroot import -o ~/images/myimage.sqsh podman://localhost/myimage:1
podman container prune -f
```

## Where images live

Podman keeps images and build layers on the node's local disk, in a directory of
your own (`/var/lib/podman-storage/<your UID>` by default), not in your NFS home.
That makes builds fast and repeat builds reuse cached layers, with two consequences:

- The Podman image exists only on the node that built it. Use the `.sqsh` file (or
  `podman push` to a registry) to get it anywhere else.
- The space is shared with everyone on the node. Remove what you no longer need:

  ```bash
  podman images                     # what is stored on this node
  podman system prune -a -f         # remove all unused images and build cache
  ```

  An image another job of yours is running stays.

- Containers and volumes belong to the job that made them and go with it; only images and
  build layers stay for your next job. Two jobs of yours on one node cannot use the same
  container name (`--name`) at the same time.

- A daily cleanup removes your whole store on a node when you have not used it
  there for 14 days, when you leave the cluster, or, least recently used first,
  when the disk is nearly full. It never touches it while you run podman. The
  enroot layer cache (`/var/lib/enroot-cache/user-<UID>`) is cleaned the same way; on a node
  whose root filesystem is memory that cache is each job's own, in its `/tmp`.

## GPUs

Running GPU work from the imported image with Pyxis is the usual way. To test an
image with podman in a GPU job, request the GPUs by their CDI name:

```bash
srun --gpus=1 --pty podman run --rm --device nvidia.com/gpu=all localhost/myimage:1 nvidia-smi
```

The container stays in the job's cgroup, so it reaches only the job's GPUs, as
`nvidia-smi` in the job itself does: the specification lists every GPU of the node,
and the job's device filter refuses the ones it was not given.

Two warnings podman prints in a job are expected and harmless: `"/" is not a shared
mount` (the job's private mount namespace; only `:shared` volume propagation needs it)
and `Failed to add pause process to systemd sandbox cgroup` (there is no systemd user
instance on the nodes; the pause process stays in the job's cgroup, as it should).

## What does not work

- Long-running containers or services. Every process, the containers included,
  belongs to the job and ends with it. There is no `podman system service`,
  `podman generate systemd` or Quadlet: users have no systemd instance on the nodes.
- Building or running outside a job: compute nodes are reached through Slurm.

## Troubleshooting

`mkdir /var/lib/podman-storage/<UID>: permission denied` or
`no subuid ranges found for user`
: Your account has no subordinate ID range on the node. Ask an administrator to
  add you; ranges come from the user roster.

Errors about `XDG_RUNTIME_DIR`, `/run/user/<UID>` or `pause.pid`
: Run podman inside a job. Slurm sets `XDG_RUNTIME_DIR` to a directory of yours on
  the node for every job step; a shell that reached the node another way keeps the
  login node's, which does not exist there.

`overlay is not supported over nfs` or a very slow build
: You have your own `~/.config/containers/storage.conf`, which replaces the node's
  and probably puts storage in your NFS home. Remove it.

Anything else after a configuration change (`podman system migrate` is suggested)
: Run `podman system migrate`. If that does not help, run `podman system reset -f` with no
  other job of yours on that node: it deletes all your images there, and the containers
  other jobs of yours run from them.

## For administrators

`playbooks/slurm-cluster.yml` installs rootless Podman on `slurm-node` hosts with
`roles/podman` when `slurm_install_podman` is true (the default). It follows the
[rootless tutorial](https://github.com/containers/podman/blob/main/docs/tutorials/rootless_tutorial.md)
with the distribution packages, each named in `podman_packages` by platform because
Debian installs without recommends: on Ubuntu 24.04 (podman 4.9) and 26.04 (podman 5.7)
`podman`, `crun`, `uidmap`, `slirp4netns`, `netavark`, `aardvark-dns`, `catatonit`,
`apparmor`; on Rocky
Linux 9 (podman 5.6) and 10 (podman 6.1) `podman`, `crun`, `shadow-utils`, `passt`
(pasta, the rootless network since podman 5), `netavark`, `aardvark-dns`, and on 10
`catatonit`, which Rocky Linux 9's podman package carries itself.

- **Subordinate IDs.** `/etc/subuid` and `/etc/subgid` are owned by the role and list
  one range per active person in `podman_people` (normally the people roster:
  `podman_people: "{{ people }}"`). A range is computed from the UID alone, starting
  at `people_subid_base + (uid - 1000) * people_subid_count`, so every node writes
  the same files and nobody's range moves when the roster changes. The deploy fails
  if the base does not exceed every roster UID or a range would pass the 32-bit ID
  space. Entries added by hand or by `useradd` are removed on the next run.
- **Storage.** `/etc/containers/storage.conf` sets the overlay driver and
  `rootless_storage_path = "<podman_storage_root>/$UID"`. `/etc/tmpfiles.d/podman-storage.conf`
  keeps each person's directory, owned by them and mode 0700, so no user can claim
  another's name first. For podman before 6 it also names root's `runroot` and
  `graphroot` (podman's defaults), without which root's podman refuses the file; podman 6
  (Rocky Linux 10) would take them for every user, so there it does not. Kernel 6.8 supports native overlay in a user namespace, so
  fuse-overlayfs is not needed. The storage root must be on local disk. The role
  writes the settings before it installs the package: the package starts root's
  podman at once (its auto-update timer), and root's podman keeps the storage driver it
  first ran with in its database, refusing any other after ("database configuration
  mismatch"). A database made that way earlier, in a store that holds
  nothing, is made again by the deploy; one in a store that holds anything stops it.
- **Auto-update.** The package's daily `podman auto-update` as root
  (`podman-auto-update.timer`) pulls newer images for containers labelled for it, a
  change no deploy makes; the cluster runs no such container, so the role keeps it off
  (`podman_auto_update: false`) and clears a failed run it left.
- **No systemd user instance.** Users have none on the nodes, so
  `/etc/containers/containers.conf.d/50-deepops-rootless.conf` sets
  `cgroup_manager = "cgroupfs"`, `events_logger = "file"` and the `k8s-file` log
  driver. With cgroupfs, rootless containers stay in the job's cgroup, so Slurm
  limits, accounting and cleanup apply to them; no cgroup delegation is needed.
- **Runtime directory.** A job inherits `XDG_RUNTIME_DIR=/run/user/<UID>` from the
  login node, which does not exist on the compute node, and podman fails on it.
  Slurm's job environment sets it instead (roles/slurm, see
  [the job environment](../slurm-cluster/job-environment.md)): the prolog creates
  `<slurm_user_runtime_root>/job-<job ID>`, the task prolog exports it to every task of
  every step, and the epilog removes it with the job.
- **State of each job.** The task prolog also writes a `containers.conf` there and names it
  in `CONTAINERS_CONF_OVERRIDE`: the job's podman has its own container database, volumes
  and locks, while the images stay in the person's store. (An image store of its own,
  storage.conf's `imagestore`, would part the two for podman itself; podman 4.9 cannot use
  an image there that another job pulled.) Someone who sets `CONTAINERS_CONF_OVERRIDE`
  themselves keeps theirs.
- **GPUs.** `roles/nvidia_container_toolkit` keeps the toolkit's CDI specification
  (`/var/run/cdi/nvidia.yaml`, refreshed by `nvidia-cdi-refresh` on driver changes
  and at boot, and by `playbooks/nvidia-software/nvidia-mig.yml` after a MIG change),
  which `--device nvidia.com/gpu=...` reads
  ([CDI support](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/cdi-support.html)). It is generated with
  `no-additional-gids-for-device-nodes` (`nvidia_container_toolkit_cdi_feature_flags`, set in
  the refresh service's `/etc/nvidia-container-toolkit/nvidia-cdi-refresh.env`):
  otherwise the DRM device nodes give it additional GIDs, a CDI 0.7.0 feature, and
  podman 4.9 (CDI library 0.6.2, versions up to 0.6.0) drops the whole file, so
  `--device nvidia.com/gpu=all` fails with "unresolvable CDI devices". The podman role
  stops on a GPU host whose specification is missing, unreadable or of a newer version
  (`podman_cdi_spec_newest`).
- **Cleanup.** `roles/container_storage_gc` (`slurm_enable_container_storage_gc`) runs
  `container-storage-gc` daily on every Slurm host. It reads the per-user store paths
  from storage.conf and enroot.conf, and removes a user's whole store when
  `container_storage_gc_people` (the roster) records them as left (`status: left`; a
  UID it does not have, such as a local administrator's or a service's, never counts as
  left), after `container_storage_gc_unused_days` without a
  read or a write, or least recently used first while the filesystem is above
  `container_storage_gc_max_used_percent` (both roles/container_storage_gc_defaults, which
  the rules page and `usage` state), never while that user runs the tool. Reads
  count only where the filesystem records them: on a noatime mount no store goes as
  unused (`ContainerStorageCleanupClockUnknown`). What the store holds goes;
  the user's directory stays, since they cannot make it again under a root-only parent
  and Pyxis needs enroot's at every job end (only a user who left loses it, once
  nothing of theirs runs there). `container_storage_gc_mode: report` removes nothing and
  logs what it would remove (the switch every cleanup shares), the full disk's
  removals counted as enforce would make them. Its metrics feed the
  `ContainerStorageCleanupStale` alert; the disk itself is covered by the existing
  filesystem alerts. `container-storage-gc /etc/cluster-tools/container-storage-gc.json
  --dry-run` lists what it would remove for leaving, being unused or a full disk.
- **Runtime.** containers.conf names the OCI runtime (`podman_runtime: crun`). Unset,
  podman took the first it found, which without crun was runc from Docker's
  containerd.io (`/usr/bin/runc`): another role's package, with no AppArmor profile.
- **Rootless network.** podman's own default, but on Ubuntu 26.04, where it is pasta:
  that release's `passt` package confines pasta to namespaces under `/run/user/<UID>`,
  and a job's podman keeps them under the job's `XDG_RUNTIME_DIR`. There
  `podman_rootless_network_cmd` names `slirp4netns`, the network Ubuntu 24.04 has.
- **AppArmor.** Ubuntu restricts unprivileged user namespaces. The apparmor
  package's `podman`, `crun` and `slirp4netns` profiles grant them to those programs
  only (at `/usr/bin`; Ubuntu's `runc` profile is for `/usr/sbin/runc`); the role
  fails if they are missing and loads any that is not loaded.
- **Network backend.** netavark (podman's default since 4.4, which deprecates CNI). A
  store keeps the backend podman first chose in it (`defaultNetworkBackend`): stores
  made while only the CNI plugins were installed keep CNI, and so does
  `containernetworking-plugins`, until their user runs `podman system reset -f` on that
  node (it removes all their containers, images, networks and volumes there) or the
  daily cleanup empties the store. The deploy names those stores; it never resets one.
- **Short names.** `/etc/containers/registries.conf.d/50-deepops-short-names.conf`
  searches `podman_unqualified_search_registries` (`[docker.io]`) with
  `short-name-mode = "enforcing"`. Ubuntu's `registries.conf` searches none, so a short
  name outside its alias list (`shortnames.conf`) did not resolve. One registry leaves
  nothing to choose between, as with Docker; aliases still come first. `[]` removes
  the file.

- **Containers outside Slurm.** Every container deepops starts carries the label
  `deepops.unit` (`deepops_container_label`, set by `roles/container_service`). The
  host evidence counts the node's Docker containers without it every minute, running and
  stopped, and those made more than a minute ago (`host_evidence_docker_unmanaged`,
  `host_evidence_docker_unmanaged_stale`). On a node people reach only through
  jobs, where containers outside them are forbidden, a person's running one is stopped and removed once it has run a
  minute (`cluster_remove_containers`; as `docker rm` without `-v`: its volumes stay, and
  what its bind mounts wrote stays in place) and its owner (the one person whose home
  directory holds its bind mounts; Docker records no creator) gets a DM; one it could not
  remove, or whose owner nobody can tell, raises `ContainerOutsideSlurm` for the
  administrators. Where people log in (a login node, a standalone server that runs its
  own Slurm) containers are allowed, but not on a GPU in no job: there the rule on GPU use
  outside jobs (`cluster_end_gpu_processes`) stops and removes the container that holds
  the card, since dockerd runs its processes as root and would start them again. Podman,
  Apptainer and Enroot run as the person, so that rule ends their processes as any other.
  `docker-prune.timer` (`roles/docker`, `docker_prune_after`) removes other stopped
  containers, unused images and build cache by age, but never the images deepops'
  services run (`docker-prune-images` holds each for the prune). BuildKit's own garbage
  collection (daemon.json `builder.gc`, capped at `docker_build_cache_max`) runs
  between, but by size only, and it undercounts on overlay2.
- **The host's name files.** Docker copies `/etc/hosts` and `/etc/resolv.conf` into a
  host-network container when it starts, and the container keeps that copy: a node
  added to `/etc/hosts` or a resolver changed stays unknown inside (every
  running container lost DNS). `docker-name-files.path` (`roles/docker`) watches both
  files and restarts, through its unit, each running container deepops started whose
  copy says otherwise (comments, blank lines and order aside); the deploy runs it once
  too. Job containers (enroot, podman) copy them the same way and cannot be restarted,
  so the resolver's address never changes (`roles/dns_resolver`).

Changing `people_subid_base` or `people_subid_count` moves every range; users then
need `podman system migrate` (or `podman system reset -f`) on each node.

### Replacing docker-rootless

The docker-rootless role is retired: it piped an unpinned installer from the network
into a root shell. `rootlessdocker_install_dir` is a retired setting, and a deploy
that still sets it stops. The first play of `playbooks/container/podman.yml` runs on
every `slurm-cluster` host, whatever `slurm_install_podman` says, and removes what
the role installed: its `/etc/profile.d` scripts, `/etc/sysctl.d/51-rootless.conf`,
`/etc/modules-load.d/br_netfilter.conf`, and the install tree
(`<sm_software_path>/rootless-docker`). The tree sits on the shared software
filesystem, which NFS clients cannot remove as root, so only the host where it is
local (the NFS server) removes it. Users' old daemon state under
`/var/tmp/docker-container-storage-<UID>` and `/var/tmp/xdg_runtime_dir_<UID>` is
left to them.
