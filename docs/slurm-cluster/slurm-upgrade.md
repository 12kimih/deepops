# Slurm packages, upgrades and renaming

How DeepOps installs Slurm, the one-time settings it needs, how to change the Slurm
version of a running cluster (including the move from the older source build), and
how to rename a cluster.

- [Slurm packages, upgrades and renaming](#slurm-packages-upgrades-and-renaming)
  - [How Slurm is installed](#how-slurm-is-installed)
  - [One-time settings](#one-time-settings)
    - [The MUNGE key](#the-munge-key)
    - [The repository signing key](#the-repository-signing-key)
    - [Your own slurm.conf template](#your-own-slurmconf-template)
  - [Upgrading Slurm](#upgrading-slurm)
    - [What the playbook does](#what-the-playbook-does)
    - [Crossing more releases than Slurm's window](#crossing-more-releases-than-slurms-window)
    - [Going back](#going-back)
    - [Proving nothing was lost](#proving-nothing-was-lost)
    - [Drafting deepops config from an export](#drafting-deepops-config-from-an-export)
  - [Moving from the source build](#moving-from-the-source-build)
  - [Renaming the cluster](#renaming-the-cluster)

## How Slurm is installed

`roles/slurm` installs SchedMD's Debian packages (`slurm-smd*`). They are built once
per version on each cluster's primary controller (`slurm-primary`) from the release tarball, checked against
`slurm_checksums`, with the `debian/` directory the release ships
([Slurm's procedure](https://slurm.schedmd.com/quickstart_admin.html#debuild)), in a
throwaway Docker container of the host's own platform (`slurm_build_images`), never on
the host: nothing the host has installed (an older Slurm under `/usr/local`, other
libraries) can reach the packages. Root in the container installs the build
dependencies with `mk-build-deps`; the unprivileged account `slurmbuild` runs
`dpkg-buildpackage` on the tree, which stays on the host. The build uses the distribution's PMIx, hwloc,
Lua 5.4, curl, InfiniBand (ibmad, ibumad), MUNGE, MariaDB and PAM libraries and
NVIDIA's `cuda-nvml-dev-<slurm_nvml_cuda_version>` (the NVML header and link stub;
never `/usr/local/cuda`), and stops if a plugin in `slurm_required_plugins` is
missing or `job_submit_lua.so` does not link Lua 5.4. dpkg never starts or restarts a
Slurm daemon (the build passes `--no-start`): the role restarts them in Slurm's order.
SchedMD's `debian/` directory packages none of the contribs its RPMs ship
(`slurm-contribs`: `seff`, `smail`, `sjobexitmod`, `sjstat`, and `sgather`); the build
adds them as `slurm-smd-contribs`, installed on every host.

On Rocky Linux the same host builds SchedMD's RPMs instead, as the guide's "Building
RPMs" says: `rpmbuild -ta` of the tarball as `slurmbuild`, with the options listed at
the top of the shipped `slurm.spec` (`slurm_rpm_build_with`: cgroup v2, hwloc, Lua, NUMA,
PMIx, YAML; NVML from `cuda-nvml-devel-<version>`), the build dependencies installed by root
with `dnf builddep` of the source package (CodeReady Builder enabled in the container),
and the HTTP parser library the spec asks for with slurmrestd alone (`slurm_http_parser_builds`:
http-parser on Rocky Linux 9, llhttp on 10), without whose plugin slurmctld's metrics
endpoints refuse every request; the build checks its packages hold that plugin.
They are the RPMs of the guide's "Installing Packages" table (`slurm`, `slurm-perlapi`,
`slurm-slurmctld`, `slurm-slurmd`, ...), released `1.deepops<slurm_rpm_packaging>.el<N>`;
`slurm-contribs` (with `seff`) is installed on every host. rpm restarts a daemon that
runs when its package is upgraded (slurm.spec's own scriptlets): the upgrade playbook
stops slurmdbd and slurmctld first and upgrades the nodes after the controller. EPEL
carries Slurm under the same names, so the role adds `exclude=slurm*` to EPEL's
`[epel]` section, as the Upgrade Guide's "EPEL Repository" asks, and removes an EPEL
Slurm a host has. The nodes run the build host's platform: the packages link its
libraries. A build host held to one Rocky Linux minor (`os_updates_rocky_minor`,
roles/os_updates) builds in that minor's image instead, a `rocky-<minor>` key the site
adds to `slurm_build_images` (`rockylinux/rockylinux:<minor>` by its digest), whose
repositories are held to the same vault tree: the packages run on that minor and on
every later minor of the major, so nodes may be held to a newer one than the build host.

The packages are versioned `<slurm_version>-1+deepops<slurm_deb_packaging>`. The
repository holds one build per version, so a change to what the build puts in the
packages raises `slurm_deb_packaging` (`slurm_rpm_packaging`): the next run builds the new version and moves
every host to it, a change within the release that needs no upgrade playbook.

pyxis (`slurm_pyxis_version`) is built in the same container from NVIDIA's own
`debian/` directory, against the `slurm-smd-dev` of this version, as
`nvslurm-plugin-pyxis` version `<pyxis>-1+slurm<slurm_deb_version>`: it depends on
exactly that `slurm-smd` (instead of enroot, which `roles/enroot` installs from
NVIDIA's releases); on Rocky Linux from the release's `pyxis.spec` (`make rpm`), released
`1.slurm<slurm_version>.<Slurm's release>` and requiring exactly that `slurm`. It is
installed in the same apt or dnf transaction as Slurm wherever
`slurm_install_enroot` and `slurm_install_pyxis` are on. A SPANK plugin loads only in
the Slurm it was built for, so the two always change together; nothing is compiled
on the nodes. The same run rewrites `plugstack.conf.d/pyxis.conf` to the plugin's
path (`slurm_pyxis_*` options), or removes the entry and the package where pyxis is
switched off: a `required` SPANK plugin that cannot load stops `slurmd`.

The packages go into a flat apt repository (on Rocky Linux a dnf repository:
`createrepo_c`, every RPM signed and the `repomd.xml` signed, checked by dnf with
`gpgcheck` and `repo_gpgcheck`, `includepkgs` in place of the pin) in `slurm_repo_dir` (default
`/sw/.slurm-repo`, on the shared software filesystem), signed with
the key in `slurm_repo_signing_key_file`. Every node trusts that key for that repository only
(`signed-by`), installs exactly `slurm_deb_version`, and an apt pin keeps any upgrade
(unattended, or `playbooks/utilities/apt-upgrade.yml`) from moving it. A signed
repository rather than a trusted unsigned one: apt runs as root on every node, so
whoever could write the share (or alter NFS traffic, which AUTH_SYS does not protect)
would otherwise be root everywhere; with the signature, the share only stores files.
The primary controller writes the repository as root, so it must be the NFS server of that
share or hold it on a local disk it exports.

The nodes keep no copy of the configuration (configless): see the
[deployment guide](README.md#how-slurm-is-installed).

## One-time settings

In the site configuration.

### The MUNGE key

The key every Slurm host shares is a vault-encrypted file in the site configuration,
`slurm_munge_key_file`, copied verbatim; nothing derives it from a password. When it
is missing, the first play adopts the key the hosts already share, or creates one on a
new cluster ([munge-key.md](munge-key.md)). Older
DeepOps derived the key from a password and `slurm_cluster_name`, so a rename changed
the key on every host at once: deploy the key file before anything else below, and
before any rename.

### The repository signing key

Two files in the site configuration: `slurm_repo_signing_key_file` (default
`config/files/slurm/repo-signing.key`, the ASCII-armored secret key, vault-encrypted)
and `slurm_repo_signing_pubkey_file` (`repo-signing.asc` beside it, the public key,
plain). The first play (`playbooks/slurm-cluster/site-secrets.yml`, `roles/site_secrets`)
creates the pair when both are missing: an ed25519 signing key without a passphrase and
without expiry, made in a throwaway GnuPG home on the controller. It never replaces
either file, and stops if only one of them exists. Commit both.

The build checks its signature against `slurm_repo_signing_pubkey_file` before
publishing, so a mismatched pair fails there and not on every node. Replacing the key
is a deliberate step: move both files away (or put your own pair there), run
`playbooks/slurm-cluster/slurm.yml` (the repository is signed again and every node gets
the new public key).

### Your own slurm.conf template

The controller refuses a `slurm_conf_template` that lacks `enable_configless` in
`SlurmctldParameters`, names the cluster other than `{{ slurm_cluster_name }}`, or sets
a `PluginDir` other than the packages' (leave it out; the same goes for a
`slurm_dbd_conf_template`). Add
`MetricsType=metrics/openmetrics` for the Prometheus scrape. With
`AutoDetect=nvml`, GPU types in `Gres=` must be substrings of the names NVML reports:
see [nvml.md](nvml.md#gpu-type-names).

## Holding Slurm back

A site that will not upgrade for now says so, with the reason:

```yaml
deepops_deploy_holds:
  slurm: no upgrade before the summer
```

Nothing then changes Slurm's version, its configuration or its daemons: `deploy.py` and the
whole deploy leave `slurm.yml` out, a node image keeps the Slurm it has,
`slurm-upgrade.yml` does not start, and `slurm.yml` run by hand, where `slurm_version` is not
the installed one, stops at the version check under any `--tags`. Accounts, QoS and limits go
on (`playbooks/roster.yml`, or its Slurm share alone:
`playbooks/slurm-cluster/slurm-people.yml`).

What else needs neither a new version nor a new `slurm.conf` still comes, by
`playbooks/slurm-cluster/slurm-jobs.yml` (`roles/slurm/tasks/jobs.yml`), which `deploy.py`,
the whole deploy and the image build run in `slurm.yml`'s place:

- the prolog, the epilog and the task prolog, with their parts and libraries;
- node access: `/etc/localusers` and `pam_slurm_adopt`'s lines;
- the submit policy (`job_submit.lua`), on the controllers after the nodes.

The settings of `slurm.conf`, `cgroup.conf` and `slurmdbd.conf` come by
`playbooks/slurm-cluster/slurm-settings.yml` (`roles/slurm/tasks/settings.yml`), run by
hand, before `slurm-people.yml` and `slurm-jobs.yml` where these count on one (a license,
a partition's `AllowQos`, slurmdbd's `DefaultQOS`). It edits the files that run, and only
where a setting is safe on the release that runs:

- that release reads the key (`later` in `plugins/filter/slurm_parameters.json`);
- a reconfigure takes it, slurmdbd's its restart, and it costs no job or state (the keys
  `slurm.yml` refuses too);
- it names no program, plugin, file, host, port or account, which Slurm's own deploy
  brings, and deletes no records (slurmdbd's purges).

The preview (`--check --diff`) lists each setting it changes and each it leaves, with why.
`-e '{"slurm_settings_only": [Licenses, AllowQos]}'` takes those alone. The run compares
the nodes, partitions and jobs slurmctld holds before and after, and puts the files back
where they differ or a daemon does not run on them. The files before it stay beside the
new ones as `*.before-settings`.

None of `slurm-jobs.yml` restarts anything: `slurmd` starts the scripts anew for each job, and `slurmctld`
reads a newer `job_submit.lua` at the next submission. It refuses a Slurm older than
the scripts and the policy are written for (`_slurm_jobs_oldest`, `roles/slurm/vars/main.yml`), and
it reads the `slurm.conf` that runs on the primary controller, which may be older than the
settings, before it changes a host:

| What | What it needs of the `slurm.conf` that runs |
|---|---|
| job scripts | `Prolog`, `Epilog` and `TaskProlog` naming them, the role's `PrologFlags`, and the private directories of `slurm_job_private_dirs` |
| submit policy | the same, `lua` in `JobSubmitPlugins`, every partition and license the policy names, and `DefCpuPerGPU` where the settings give a policy's GPU partition one |

Where one is missing the host is refused, with what is missing, and nothing is changed on it.
The policy's own sizes (CPUs of a core, a GPU's CPUs and memory, the CPUs a job without GPUs
may ask for) come from that `slurm.conf` as well, not from the settings.

The rest of `slurm.yml` waits for the hold to be lifted: the packages, `slurm.conf` and the
files beside it, the units and their drop-ins, the MUNGE key, the accounting database's
settings, `RemoveIPC` for logind and the rotation of Slurm's logs.

A node image and its nodes are two deploys: a diskless node that reboots goes back to its
image's job scripts, so build the image (`deploy.py --images`) before the controllers get a
policy that counts on a new part of them.

## Upgrading Slurm

Set `slurm_version` (and its `slurm_checksums` entry, the SHA256 of the release
tarball), and regenerate Slurm's names for states and pending reasons, which the
cluster tools classify (`tests/cluster-tools/slurm-names.json`; the tests refuse a
file from another release, a vocabulary word the new release no longer sends and a
reason it adds that nothing classifies):

```bash
python3 scripts/deepops/slurm_names.py
python3 -m unittest discover -s tests/cluster-tools-lib
```

Then:

```bash
ansible-playbook -K playbooks/slurm-cluster/slurm-upgrade.yml
#   -e maintenance_serial=2            compute nodes per batch (default 1)
#   -e slurm_upgrade_drain=true        drain each node first and wait for its jobs
#   -e maintenance_drain_timeout=N     seconds to wait for them (default 86400)
```

A plain deploy (`slurm.yml`, `slurm-cluster.yml`) refuses to change an installed
version.

### What the playbook does

Following [Slurm's upgrade guide](https://slurm.schedmd.com/upgrades.html):

1. Every host: refuses a downgrade, and a jump of more than `slurm_upgrade_max_majors`
   major releases (Slurm's own window: three from 24.11 on, two before). The installed
   Slurm is whatever built it: this role's packages, the distribution's, EPEL's or
   OpenHPC's (`slurm_distro_packages`), or the retired source build. Another build's
   packages are replaced only here, never by a plain deploy, even at the same version.
   Then, with everything still running, it works out the new configuration and refuses what
   it would refuse later: a change that costs jobs or state
   ([slurm-conf.md](slurm-conf.md), `slurm_conf_accepted_changes`), files that do not agree,
   and a setting of the site's that the older Slurm does not know.
   Where an inventory holds several clusters on one accounting database, `-l` may leave
   clusters out (servers that are off): the run must hold every controller of the
   clusters it upgrades and the host that converts the database, and a cluster left out
   keeps its release, which the newer `slurmdbd` serves, until it is upgraded.
2. Each cluster's primary controller (`slurm-primary`): builds and publishes the packages.
3. Controllers: while one of them is behind `slurm_version`, stops every `slurmctld`
   (with HA, both at once: a backup controller left running would take over and keep
   writing the shared StateSaveLocation), then `slurmdbd`, then a backup on each cluster's
   primary controller (`slurm-backup@backup.service`: the accounting database where it
   holds a copy, StateSaveLocation and the MUNGE key; `slurm_backup_destinations` must be
   set), taken with all of them stopped
   as upgrades.html prefers (a failed backup starts them again and stops the run). A
   rerun on controllers that already have the version (after a run that stopped past
   their install, or on a converged cluster) stops and backs up nothing: the role starts
   what is stopped, as any deploy does. Then, one controller at a time, it installs,
   starts `slurmdbd` on the DbdHost (the first start of a new major release converts the
   database first; the role waits up to `slurm_dbd_wait_timeout`) and then `slurmctld`
   on a slurm.conf with `SlurmdTimeout` and `SlurmctldTimeout` raised to
   `slurm_upgrade_timeout`, as upgrades.html asks, so that no node unheard while the
   controllers were away is marked DOWN with its jobs
   (a backup `slurmdbd`, `DbdBackupHost`, starts only after every controller, on the
   converted database);
   checks `scontrol version` and `ping`, `sinfo`, `sacct`, the accounting cluster and,
   with the Lua plugin, a test-only submission through `job_submit.lua`. Running jobs
   keep running. A test-only submission only weighs nodes in service, so while every
   node is drained (a maintenance window) Slurm refuses it with "Requested node
   configuration is not available"; with the default partition closed (INACTIVE, DOWN or
   DRAIN) it refuses with "Required partition not available". Both come after
   `job_submit.lua` has run, so the check accepts each while its cause holds, and
   reports the node and partition states.
4. Compute nodes, `maintenance_serial` at a time (roles/maintenance), under their
   running jobs, as upgrades.html allows while `slurmd` is back within `SlurmdTimeout`:
   stop `slurmd`, install (pyxis with it), start it at once, and check `slurmd`, the
   GPUs and NHC. A running job keeps the `slurmstepd` it began with. A node whose Slurm
   is another build's (the source build, a distribution's packages) is drained first and
   resumed after, with the DCGM diagnostics between, since that build's removal takes
   its plugins from under the jobs; `-e slurm_upgrade_drain=true` does so on every node.
   A failing node stops the run, and stays drained if it was.
5. Login and other hosts: install (pyxis with it), restart `sackd`.
6. Every `slurmd` of the run must report the new version. A node left out with `-l` (one
   that is off) is named: it keeps its release, which the newer `slurmctld` serves, until
   this playbook runs on it, with the controllers in the `-l` too.
7. The controllers get their usual `SlurmdTimeout` and `SlurmctldTimeout` back. A run
   that stopped before this step leaves the raised ones, under which a node that dies is
   marked DOWN that much later, until this playbook or a plain deploy of Slurm runs again.
8. A job must start and finish, as upgrades.html asks ("a job's ability to
   successfully start and finish"): on the first controller, as root,
   `scripts/validation/validate_slurm.py --json --allow-unavailable-nodes --allow-busy-gpus`
   runs one single-GPU job with `srun` and must report `"ok": true` with `gpu_job_ok: true`.
   When every GPU is in use for two minutes, that job is cancelled and one without a GPU
   must run instead (`cpu_job_ok: true`). Where slurm.conf gives no node a GPU, the job
   without one is the check (`--allow-no-gpus`); GPUs it names and Slurm does not show fail.

### Crossing more releases than Slurm's window

A cluster further behind than Slurm's window (from 23.11, say, to 26.11) goes through
an intermediate release, as upgrades.html asks: run the playbook twice, first with
`-e slurm_version=<intermediate>` (its tarball's SHA256 in `slurm_checksums`), then
with the role's own release. Every file this role renders is written for its own
release (the parameter tables, `plugins/filter/slurm_parameters.json`), so an older
one only converts the state Slurm keeps (`roles/slurm/tasks/convert.yml`): steps 1 to
3 run on the controllers, with the backup, and each controller installs the
intermediate packages, starts `slurmdbd` (which converts the accounting database) and
`slurmctld` (which converts StateSaveLocation) on the configuration it already has,
and passes the controller checks. No node, login host or job is touched (steps 4 to
8): their `slurmd` is still inside the intermediate release's window, and the second
run upgrades them with the role's configuration. A plain deploy refuses a release
older than the role's.

```bash
ansible-playbook -K playbooks/slurm-cluster/slurm-upgrade.yml -e slurm_version=<intermediate>
ansible-playbook -K playbooks/slurm-cluster/slurm-upgrade.yml
```

### Going back

Slurm cannot go back once a new daemon has started: restore the backup taken in step 3
(the database dump, StateSaveLocation), with the old packages, still in the
repository, reinstalled by hand, and deploy the commit the upgrade started from for
/etc/slurm (rendered from the repository and the site config, so not in the backup).
Nothing is lost between the backup and the stop: the daemons were already stopped.

### Proving nothing was lost

The playbook checks that Slurm runs; whether the accounting database still holds
everything it held is a comparison of two exports, one before the upgrade and one
after (`scripts/deepops/slurm_snapshot.py`). An export reads only what any user may
read (with `PrivateData` unset), as whoever runs it, so it needs no privilege and
changes nothing:

```bash
nice -n 19 uv run scripts/deepops/slurm_snapshot.py export <before>    # a new directory
# ... the upgrade ...
nice -n 19 uv run scripts/deepops/slurm_snapshot.py export <after>
uv run scripts/deepops/slurm_snapshot.py compare <before> <after>      # --json for the report
```

An export holds the versions and `scontrol show config`, the partitions, nodes and
reservations, every `sacctmgr` entity (each with its header, so the files say what
their columns are), `sshare`, the Slurm config files the host can read, and every job
and step with every field `sacct -e` lists, asked one month at a time. Its directory
is mode 0700, its files 0600, with `SHA256SUMS`; `PRIVILEGED` lists what was refused
for want of privilege (`sacctmgr dump`, problems, wckeys). It fails, and `STATUS` says
why, when an entity every cluster has (cluster, account, user, association, QoS,
TRES) has no rows, or a job `sacct -X` knows is in no month's file (`COVERAGE`).

`compare` exits 0 when every association, user, account, QoS (with its limits), TRES
and job record of the first export is in the second with the same values, 1 on a loss
(it lists each), 2 when an export is incomplete or does not match its checksums. What
legitimately changes is not a loss: the cluster's registered controller, protocol
version and resources; a job field only one release's `sacct` lists; a job that was
still pending or running at the first export (only its user and cluster must stay);
a user or group name resolved differently for the same UID and GID; `sshare` usage,
which decays (reported, never a failure). A job field a release changes on every
record shows as one field on many jobs; check the release notes, then accept it with
`--ignore-field <field>`, which the report names.

### Drafting deepops config from an export

A cluster deepops did not build keeps its accounting, its people and its Slurm
settings across the move when the config states them. `config` drafts them from an
export and the cluster's passwd file, into a new directory (mode 0700):

```bash
uv run scripts/deepops/slurm_snapshot.py config <export> --passwd /etc/passwd --out <draft>
```

- `files/slurm/accounting.yml`: the QoS and the account tree, with every limit, in the
  schema of `slurm_accounting_file` ([accounting.md](accounting.md)), read with the
  accounting module's own parsing.
- `people.yml`: one entry per login of UID 1000 or more that has an association or an
  existing home, its UID from passwd, its accounts with a member's own limits and its
  QoS or default QoS where they differ from the account's, and `default_account` where
  it has several.
  It passes `people.py check`; add the site's roles and attributes. A Slurm user without
  a passwd entry has no UID to keep, so it is not added (the module reports its
  associations as unmanaged).
- `group_vars/slurm-cluster.yml` and `host_vars/<node>.yml`: what the old `slurm.conf`,
  `cgroup.conf` and `gres.conf` set that deepops' defaults would not
  ([slurm-conf.md](slurm-conf.md)): `slurm_conf`, the nodes' policy and own lines, the
  partitions, each node's gres.conf lines, and the settings the role works out
  (`slurm_cluster_name`, the ports, `StateSaveLocation`).

Each draft ends with what deepops has no setting for (an association on a partition
or its comment, a key the role works out from the inventory, a key Slurm retired), and
`NOT-EXPRESSED.txt` lists all of it, with the settings deepops adds that the old file
left to Slurm, and the `sacctmgr` commands the accounting module would still run
against the exported database (none, for a draft that reproduces it, besides declaring
a QoS a member already inherits). Nothing is dropped in silence; what is listed there
is carried by hand or becomes a deepops setting.

## Moving from the source build

Older DeepOps built Slurm with `make install` under `/usr/local`, with its own PMIx and
hwloc under `/opt/deepops`. The upgrade playbook replaces it, in the same order: on
each host it stops the daemons, runs `make uninstall` where the build tree is still
there, removes what the packages now provide from `/usr/local` (commands, libraries,
manual pages, `lib/slurm`, `include/slurm`), the PMIx and hwloc builds, their build
trees, `/etc/ld.so.conf.d/slurm.conf` and the unit copies in `/etc/systemd/system`,
then installs the packages. Compute nodes are drained first: their running jobs
would lose the old plugin directory.

Before it, in this order:

1. The MUNGE key file holding the current key ([munge-key.md](munge-key.md)) and
   deployed on its own, which the version check does not block:
   `ansible-playbook playbooks/slurm-cluster/slurm.yml --tags munge --check` must report
   no change to `/etc/munge/munge.key` on any host; then the same without `--check`.
2. The repository signing key pair set.
3. The settings the source build used, which the role now refuses, removed (the error
   names each): `slurm_autodetect_nvml`, `slurm_conf_symlink`, `pmix_install_prefix`,
   `hwloc_install_prefix` (an `openmpi_configure` naming them takes
   `--with-pmix=external --with-hwloc=external`), and the other retired ones.
4. A site `slurm.conf` template adapted (above).

## Renaming the cluster

Slurm has no rename. `slurmctld` refuses to start on state saved under another name
(`StateSaveLocation/clustername`), and accounting keeps each cluster's associations and
history under its name; the role refuses a changed `slurm_cluster_name` for that
reason. With the new name set:

```bash
ansible-playbook -K playbooks/slurm-cluster/slurm-cluster-rename.yml
```

It refuses unless every host already holds `slurm_munge_key_file`'s key. It drains every
partition, so nothing new is submitted while the name changes, then refuses unless no job
is left unfinished (let the jobs end, or cancel them, and run it again). Then it takes a
backup, adds the new cluster to accounting, stops `slurmctld` on every controller (a
backup controller left running would take over on the old name's state), and sets the
old `clustername` file aside (kept as `clustername.<old name>.<time>`); a failure up to
there starts every `slurmctld` again and puts each partition back as it was. It then deploys the controller under the new name (the
accounting associations from `slurm_accounting_file` are created for it), and restarts
`slurmd` and `sackd`, which fetch the new configuration, and checks that each node runs
on it (its copy names the new cluster, and `slurmctld` holds each `slurmd`'s
registration). The restarted `slurmctld` takes
each partition's state from `slurm.conf` again (it starts without `-R`), so the drain
ends with the rename. The old cluster's history stays in the database:
`sacct -M <old name>`, `sreport -M <old name>` (`usage gpu JOB` looks in every cluster).

Everything else that shows the name follows `slurm_cluster_name`.
