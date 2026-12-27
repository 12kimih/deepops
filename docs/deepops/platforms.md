# Platforms

deepops deploys to four operating systems: Ubuntu 24.04 and 26.04, Rocky Linux 9 and
10. One table names them, `deepops_platforms` in `roles/platforms/vars/main.yml`, with
the facts that identify each (Ubuntu by its release, Rocky Linux by its major version),
the container its molecule scenarios run in, and the roles not yet ported to it.

<!-- BEGIN GENERATED: os-matrix -->
| Platform | Ported | Roles not yet ported | Not offered there |
|---|---|---|---|
| Ubuntu 24.04 | in part | `fs_usage`, `miniforge`, `storage_scale_client`, `storage_scale_filesets` | `openhpc_software`: OpenHPC publishes no packages for Ubuntu; `package_mirror`: it mirrors dnf repositories, which no Ubuntu host reads; `warewulf`: Warewulf publishes its packages for Enterprise Linux and SUSE, none for Ubuntu |
| Ubuntu 26.04 | in part | `cluster_bot`, `disk_quota`, `easy-build`, `home_links`, `io_fairness`, `job_notice`, `job_scratch`, `k8s-internal-container-registry`, `local_tmp`, `maas-controller`, `maintenance_window`, `move-home-dirs`, `nat_gateway`, `netapp-trident`, `nfs-client-provisioner`, `nfsd_usage`, `nginx-docker-registry-cache`, `nginx-docker-registry-cache-client`, `nis_server`, `node_recovery`, `nvidia-dcgm-exporter`, `nvidia-dgx`, `nvidia-dgx-firmware`, `nvidia-gpu-operator`, `nvidia-k8s-gpu-device-plugin`, `nvidia-k8s-gpu-feature-discovery`, `nvidia-mig-manager`, `nvidia-network-operator`, `nvidia_cuda`, `nvidia_cuda_toolkit`, `nvidia_hpc_sdk`, `openmpi`, `prometheus-ipmi-exporter`, `raid_metrics`, `raid_policy`, `runai`, `scratch_space`, `storage_scale_client`, `storage_scale_filesets`, `thanos` | `openhpc_software`: OpenHPC publishes no packages for Ubuntu; `package_mirror`: it mirrors dnf repositories, which no Ubuntu host reads; `tigervnc`: TigerVNC publishes no package for Ubuntu 26.04, whose GNOME has no X11 session to serve; `warewulf`: Warewulf publishes its packages for Enterprise Linux and SUSE, none for Ubuntu |
| Rocky Linux 9 | in part | `easy-build`, `home_links`, `k8s-internal-container-registry`, `move-home-dirs`, `netapp-trident`, `nfs-client-provisioner`, `nfsd_usage`, `nginx-docker-registry-cache`, `nginx-docker-registry-cache-client`, `nvidia-dgx`, `nvidia-dgx-firmware`, `nvidia-gpu-operator`, `nvidia-k8s-gpu-device-plugin`, `nvidia-k8s-gpu-feature-discovery`, `nvidia-mig-manager`, `nvidia_cuda`, `nvidia_hpc_sdk`, `openmpi`, `rolling_updates`, `runai`, `shared_space`, `tigervnc` | `maas-controller`: MAAS asks for an Ubuntu LTS release, and its packages are Ubuntu's; `netplan`: NetworkManager keeps the network of Rocky Linux, in profiles of its own; netplan is Ubuntu's; `nis_client`: Red Hat ended NIS with RHEL 8, and no repository has its packages; accounts come from LDAP; `nis_server`: Red Hat ended NIS with RHEL 8, and no repository has its packages; accounts come from LDAP; `nvidia-network-operator`: NVIDIA supports it on Red Hat Enterprise Linux and names no Rocky Linux; `shared_data_watch`: the release's kernel (5.14) cannot watch a network filesystem with fanotify; set slurm_enable_shared_data_watch false for the whole cluster, and the shared data's cleanup goes by the files' access times |
| Rocky Linux 10 | in part | `bubblewrap`, `disk_quota`, `dns_resolver`, `easy-build`, `egress_policy`, `fs_usage`, `home_links`, `ingress_policy`, `k8s-internal-container-registry`, `miniforge`, `move-home-dirs`, `nat_gateway`, `netapp-trident`, `nfs-client-provisioner`, `nfsd_usage`, `nginx-docker-registry-cache`, `nginx-docker-registry-cache-client`, `node_recovery`, `nvidia-dgx`, `nvidia-dgx-firmware`, `nvidia-gpu-operator`, `nvidia-k8s-gpu-device-plugin`, `nvidia-k8s-gpu-feature-discovery`, `nvidia-mig-manager`, `nvidia_cuda`, `nvidia_hpc_sdk`, `openhpc_software`, `openmpi`, `package_mirror`, `raid_metrics`, `raid_policy`, `rolling_updates`, `runai`, `shared_data_watch`, `shared_space` | `maas-controller`: MAAS asks for an Ubuntu LTS release, and its packages are Ubuntu's; `netplan`: NetworkManager keeps the network of Rocky Linux, in profiles of its own; netplan is Ubuntu's; `nis_client`: Red Hat ended NIS with RHEL 8, and no repository has its packages; accounts come from LDAP; `nis_server`: Red Hat ended NIS with RHEL 8, and no repository has its packages; accounts come from LDAP; `nvidia-network-operator`: NVIDIA supports it on Red Hat Enterprise Linux and names no Rocky Linux; `tigervnc`: no repository of the release has a VNC server, nor an X11 desktop for one to serve (its GNOME runs on Wayland) |
<!-- END GENERATED: os-matrix -->

## What ported means

A managed role (a component of `deepops_component_registry` or one of
`deepops_managed_roles`, `roles/deploy_defaults/vars/main.yml`) is ported to a platform
when both hold:

- **It installs there as the upstream documents for that platform say.** Its
  conformance record (`conformance/`, [Upstream conformance records](conformance.md))
  lists the documents read for that platform, from the prerequisites on, and the code
  that meets each requirement. A package the distribution ships is pinned to this
  table: taking a role off a platform's `pending` list makes
  `scripts/deepops/conformance.py check` fail until its record names that platform,
  which means its documents were read for it.
- **Its scenarios pass there.** `scripts/deepops/molecule.py list` runs every scenario
  on every platform its role is not pending on, in that platform's image; CI runs each.
  A container has its host's kernel, so what builds for or needs the platform's own (the
  scenarios `molecule.py` excludes with that reason) is shown on a machine of the platform:
  its playbook run twice there, the second run changing nothing.

Only then does the role leave `pending`. `pending: all` means no role is ported yet.

A role that can never be ported to a platform, because what it installs is not made for
it, is in `not_offered` instead, with the reason. The check below stops a play for it as
for a pending one and says that reason; no scenario of it runs there.

A ported role may need more than a machine of the platform to do its work: a GPU, a RAID
controller, a vendor's storage. Where it was seen to install and run and that work was not,
`unproven` says what nobody saw, the second table above. It stops nothing.

## What a deploy does on a platform

Every managed role depends first on `roles/platforms`. Ansible runs a role once a play and
host where nothing tells two of its uses apart, so one check, before the play's first role,
judges every role of the play: it reads the host's distribution and stops the host when it
runs none of the platforms or one of the roles is still pending on its platform. Nothing has
changed the host by then. What was found is kept: a host is judged once in a run, and only a
role pending on its platform is judged again. The controller (localhost outside the
inventory) is no target.

A role the check cannot see from the play has a check of its own, by giving its name
(`platforms_role`) in the dependency: one that a task includes, whole or a part of it, or
that stands under a condition, while it is still pending on some platform. A task that
includes a role by a variable's name includes `platforms` with that name first. Which roles
these are is read from the tree: `tests/platforms` fails for one without its check, and for a
name that is not needed, as each is a task more for every host. So the name goes when the
role is ported everywhere, and comes when a task first includes a pending one.

A component whose role is pending on a host's platform never ran there, so it has
nothing there to remove: where the host should not have it, the component map
(`roles/deploy_defaults`) keeps it rather than removing it, and the check lets the
role's play pass, since the role has nothing to do. Where the host should have it, it
stays present, and the check stops the play. A deploy therefore runs on a platform
before every role is ported to it, and stops only at a component the host needs.

Nothing else names a supported release. Role metadata lists no platforms, and a table
keyed by release (the Slurm build images, the DGX OS releases) holds only releases of
this table; `tests/platforms` checks both.

## Porting a role

1. Read the upstream installation documents for the platform, the newest for the
   pinned version, from the prerequisites on; write them into the role's conformance
   record with the requirements they set and the code that meets each.
2. Write the platform's path in the role: the distribution's package manager, its
   names for packages, services, paths and groups, as those documents give them. A
   difference between platforms is a variable of the role (or a filter for a shared
   vocabulary, like `plugins/filter/arch.py`), never a copy of the tasks.
3. Take the role off the platform's `pending` list in your working tree: until then the
   check above stops its scenarios too, and `molecule.py` does not list them. Where it was
   the last platform, `tests/platforms` asks for the role's `platforms_role` to go too.
4. Run them on the platform (`scripts/deepops/molecule.py test ROLE@PLATFORM`), and commit
   the shorter list only when they pass.
