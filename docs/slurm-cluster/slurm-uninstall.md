# Uninstalling Slurm

How to remove a DeepOps Slurm deployment from a node, including the single-node
(login-on-compute) layout.

- [Uninstalling Slurm](#uninstalling-slurm)
  - [Before you start](#before-you-start)
  - [What the Slurm playbook puts on a node](#what-the-slurm-playbook-puts-on-a-node)
  - [Uninstall procedure](#uninstall-procedure)
    - [1. Stop and disable the services](#1-stop-and-disable-the-services)
    - [2. Remove the Slurm packages](#2-remove-the-slurm-packages)
    - [3. Remove configuration, state, and logs](#3-remove-configuration-state-and-logs)
    - [4. Undo the login and PAM changes](#4-undo-the-login-and-pam-changes)
    - [5. Undo the system tweaks](#5-undo-the-system-tweaks)
    - [6. Controller only: database and accounting](#6-controller-only-database-and-accounting)
    - [7. Optional components](#7-optional-components)
    - [8. Reboot and verify](#8-reboot-and-verify)
  - [Reinstalling instead of uninstalling](#reinstalling-instead-of-uninstalling)

## Before you start

DeepOps installs Slurm from packages it builds (`slurm-smd*`) and makes a number of system-level changes
on each node. There is no "undo" playbook: unlike the Kubernetes deployment,
which has the Kubespray reset playbook (see
[Reset the Cluster](../k8s-cluster/README.md#reset-the-cluster)), removing
Slurm is a manual procedure. The cleanest result on a node that is going to
be repurposed is always a fresh OS install. Use the steps below when that is
not an option.

Everything here assumes the default variable values from
`roles/slurm/defaults/main.yml`. If your `config/group_vars/slurm-cluster.yml`
overrides any of the variables named in the tables, substitute your values.

This is a destructive checklist, not a script to paste wholesale. Obtain a
maintenance window, drain jobs, and back up configuration, accounting, and
state before proceeding. Keep console access available. Check each path for
mounts, symlinks, custom prefixes, and use by other clusters or applications.
Never delete shared storage as part of removing only one node.

Run commands as root (or with `sudo`) on the node being cleaned.
On a single-node deployment the controller and compute steps both apply to
the same machine. Retain backups until a fresh login and the remaining
applications have been verified.

## What the Slurm playbook puts on a node

Systemd units (controller units exist only on `slurm-master` hosts, `slurmd`
only on `slurm-node` hosts):

| Unit | Where it comes from |
|---|---|
| `slurmctld.service`, `slurmdbd.service` (and the drop-in `/etc/systemd/system/slurmdbd.service.d/`) | Packages `slurm-smd-slurmctld`, `slurm-smd-slurmdbd` (`/lib/systemd/system/`) |
| `slurmd.service` | Package `slurm-smd-slurmd` |
| `sackd.service` | Package `slurm-smd-sackd`, on hosts with neither `slurmd` nor `slurmctld` |
| `munge.service` | Distribution package `munge` |
| `mariadb.service` | MariaDB's own package, `mariadb-server` on Ubuntu, `MariaDB-server` on the RHEL family (controller only) |
| `docker.node-exporter.service`, `docker.dcgm-exporter.service`, `docker.ipmi-exporter.service`, `docker.prometheus.service`, `docker.grafana.service`, `docker.alertmanager.service` | Only when `slurm_enable_monitoring` is set |

Files and directories (variable name in parentheses):

| Path | Purpose |
|---|---|
| The `slurm-smd*` packages | Commands in `/usr/bin` and `/usr/sbin`, plugins in `slurm_plugin_dir` (`/usr/lib/<multiarch>/slurm`), headers in `/usr/include/slurm` |
| `/etc/apt/sources.list.d/deepops-slurm.sources`, `/etc/apt/keyrings/deepops-slurm.asc`, `/etc/apt/preferences.d/deepops-slurm.pref` | The Slurm repository, its key and the version hold |
| `/sw/.slurm-repo` (`slurm_repo_dir`) | The signed package repository every node installs from (shared) |
| `/var/cache/deepops/build/slurm-deb` (`system_accounts.slurmbuild.home`), user `slurmbuild` | The package build, on each cluster's primary controller only |
| `/etc/slurm` (`slurm_config_dir`) | Controller: `slurm.conf`, `cgroup.conf`, `gres.conf`, `mpi.conf`, `slurmdbd.conf`, `plugstack.conf`, `job_submit.lua`. Every node: `prolog.d/`, `epilog.d/`, `shared/bin/`, `localusers.backup`, Pyxis `plugstack.conf.d/` |
| `/run/slurm/conf` | The configuration `slurmd` or `sackd` fetched from `slurmctld` (configless) |
| `/opt/deepops/slurm/state` (`slurm_ha_state_save_location`) | State directory when `slurm_enable_ha` is set (set it to shared storage) |
| `/var/spool/slurmctld` (`slurm_state_save_location`), `/var/spool/slurmd` | Controller and compute state |
| `/var/log/slurm` | Daemon logs |
| `/etc/sysconfig/slurmd`, `/etc/sysconfig/sackd` (`slurm_sysconf_dir`) | `--conf-server` and the PMIx environment for `slurmd`; `--conf-server` for `sackd` |
| `/etc/munge/munge.key` | Cluster-wide munge key |
| `/etc/localusers` | Users allowed to SSH without a job |
| `/local/slurm` (`system_accounts.slurm.home`) | Home of the `slurm` user (uid `system_accounts.slurm.uid`, default 22078) |
| `/usr/lib/<multiarch>/security/pam_slurm_adopt.so` (`slurm_pam_lib_dir`) | Package `slurm-smd-libpam-slurm-adopt` |

System changes outside those paths:

- `/etc/pam.d/sshd` gets an `ANSIBLE MANAGED BLOCK (ansible-role-slurm)` that
  loads `pam_slurm_adopt`. With `slurm_restrict_node_access` (the default),
  SSH to a compute node is refused for users without a running job and not
  listed in `/etc/localusers`.
- `pam_systemd.so` is off in the stacks sshd includes: pam-auth-update's `systemd`
  profile turned off (Ubuntu), or on the RHEL family authselect's `custom/deepops`
  profile with `without-session-pam_systemd` and `without-account-pam_localuser` on
  (`roles/pam_profile`).
- On cgroup v1 compute nodes only, `cgroup_enable=memory swapaccount=1` go on the
  kernel command line through `/etc/default/grub.d/deepops-slurm-cgroup.cfg`
  (roles/host_baseline, kernel_args); cgroup v2 nodes get none.
- `/etc/systemd/logind.conf.d/zz-deepops-slurm.conf` holds `RemoveIPC`: `no` on compute
  nodes, `yes` on login nodes.
- With `slurm_login_on_compute` (single-node layout) the SSH service unit gets
  a persistent `DeviceAllow=/dev/nvidiactl` property, stored under
  `/etc/systemd/system.control/<ssh unit>.d/50-DeviceAllow.conf`, so regular
  SSH sessions do not see the GPUs.
- The `slurm` system user and the MariaDB database `slurm_acct_db` plus the DB
  user `slurm` (controller).

## Uninstall procedure

Drain and stop all jobs first if the cluster is still in use. On a multi-node
cluster, clean the compute nodes before the controller so `slurmctld` does
not try to keep them registered.

### 1. Stop and disable the services

```bash
systemctl disable --now slurmd slurmctld slurmdbd 2>/dev/null
systemctl disable --now docker.node-exporter docker.dcgm-exporter docker.ipmi-exporter \
  docker.prometheus docker.grafana docker.alertmanager 2>/dev/null
# Only if no other workload uses this authentication service:
# systemctl disable --now munge
```

### 2. Remove the Slurm packages

**Complete [step 4](#4-undo-the-login-and-pam-changes) first**, while the PAM
module and configuration backups still exist. Verify a fresh SSH login before
removing any PAM module or Slurm configuration.

```bash
apt-get purge -y 'slurm-smd*' nvslurm-plugin-pyxis
rm -f /etc/apt/sources.list.d/deepops-slurm.sources /etc/apt/keyrings/deepops-slurm.asc \
      /etc/apt/preferences.d/deepops-slurm.pref /var/cache/deepops/package-repos/deepops-slurm.key
apt-get update
```

On each cluster's primary controller (`slurm-primary`), also remove the package build (`/var/cache/deepops/build/slurm-deb`, the user
`slurmbuild`, the build image `slurm_build_image`).

A node that still has the older source build (`make install` under `/usr/local`, with
`/opt/deepops/{pmix,hwloc}`): the upgrade playbook removes it
([slurm-upgrade.md](slurm-upgrade.md)); by hand, `make uninstall` in
`/opt/deepops/build/slurm` and its `contribs/pam_slurm_adopt`, then
`/usr/local/lib/slurm`, `/usr/local/include/slurm`, `/opt/deepops/{pmix,hwloc}`, the
build trees under `/opt/deepops/build`, `/etc/ld.so.conf.d/slurm.conf` (then
`ldconfig`) and the unit copies in `/etc/systemd/system`.

### 3. Remove configuration, state, and logs

```bash
rm -rf /etc/systemd/system/slurmdbd.service.d /etc/systemd/system/slurmd.service.d
systemctl daemon-reload

# Local paths only; inspect mounts/symlinks and save backups first.
rm -rf /etc/slurm
rm -rf /var/spool/slurmctld /var/spool/slurmd /var/log/slurm
rm -f /etc/sysconfig/slurmd /etc/sysconfig/sackd
```

`/sw/.slurm-repo` (`slurm_repo_dir`) and the HA state directory
(`slurm_ha_state_save_location`) may be shared by the entire cluster. Preserve
them when removing one node. Remove them only once, after all controllers and
compute nodes are retired and a restorable backup has been made.

Stop and disable munge, then remove its package and key only if nothing else
needs it. On the RHEL family, `dnf remove` also takes every package that was
installed only as a dependency of what goes (`clean_requirements_on_remove`):
run it with `--assumeno` first, and add `--noautoremove` when that list holds
anything still in use. This applies to each `dnf remove` below.

```bash
apt-get purge -y munge libmunge-dev   # Ubuntu
# dnf remove -y munge munge-devel munge-libs   # RHEL family
rm -rf /etc/munge
```

### 4. Undo the login and PAM changes

Do this from a console session or a second SSH session you keep open, and
test a fresh SSH login before closing it.

```bash
# Remove the pam_slurm_adopt block
sed -i '/# BEGIN ANSIBLE MANAGED BLOCK (ansible-role-slurm)/,/# END ANSIBLE MANAGED BLOCK (ansible-role-slurm)/d' /etc/pam.d/sshd

# Turn pam_systemd back on (Ubuntu)
pam-auth-update --enable systemd
# Turn pam_systemd and pam_localuser back on (RHEL family)
# authselect disable-feature without-session-pam_systemd
# authselect disable-feature without-account-pam_localuser   # an sssd base only

# Inspect /etc/localusers for use by other PAM rules before removing it.
# /etc/slurm/localusers.backup is a DeepOps-generated list, not a pre-install backup.
# rm -f /etc/localusers
```

Single-node / `slurm_login_on_compute` layouts also hide the GPUs from SSH
sessions. Remove that property from the SSH unit (`ssh.service` on Ubuntu,
`sshd.service` on RHEL):

Inspect `systemctl cat ssh.service` (or `sshd.service`) and the file
`/etc/systemd/system.control/<ssh unit>.d/50-DeviceAllow.conf`. Back it up and
remove only the DeepOps `DeviceAllow=/dev/nvidiactl` setting; delete the file
only if it contains no other settings. Do **not** use `systemctl revert`,
which also removes unrelated local unit overrides. If the file has other
site-specific device rules, restore the site's intended policy instead.

Reload systemd and restart the SSH unit during the maintenance window, with
console access available. Check `systemctl show <ssh unit> -p DeviceAllow
-p DevicePolicy` and `nvidia-smi -L` from a new SSH session. If GPU access is
still restricted, inspect other device policy rather than clearing all
security restrictions.

### 5. Undo the system tweaks

Compute nodes only. Restore the pre-install values from backup; the commands
below illustrate the stock DeepOps additions, not a reason to replace a site's
existing IPC or kernel policy. On RHEL-family hosts, use the bootloader update
command appropriate for that OS and boot mode.

```bash
# Kernel command line, cgroup v1 nodes only (requires a reboot to take effect)
rm -f /etc/default/grub.d/deepops-slurm-cgroup.cfg
update-grub                                   # Ubuntu
# grub2-mkconfig -o /boot/grub2/grub.cfg      # RHEL family

# systemd-logind IPC cleanup
rm -f /etc/systemd/logind.conf.d/zz-deepops-slurm.conf
```

Remove the Slurm service account last, after the daemons are gone:

```bash
userdel -r slurm
```

### 6. Controller only: database and accounting

The controller keeps Slurm accounting in MariaDB. For a full cluster teardown
only, take and verify a database backup before dropping the configured database
and DB user. Do not do this when removing a compute node or one HA controller.
The following assumes the default names; retain MariaDB and its data directory
if any other application uses them:

```bash
mysql -e "DROP DATABASE IF EXISTS slurm_acct_db; DROP USER IF EXISTS 'slurm'@'localhost';"
# Optional: remove the server
# apt-get purge -y mariadb-server && rm -rf /var/lib/mysql   # Ubuntu
# dnf remove -y MariaDB-server && rm -rf /var/lib/mysql      # RHEL family
```

### 7. Optional components

The Slurm cluster playbook also installs these when their switches are on. Each is
a component ([component state](../deepops/component-state.md)): turn its switch off
in `config/` and rerun `playbooks/slurm-cluster.yml` (or the component's own
playbook), and its removal phase takes away what deepops installed for it on every
host, in reverse dependency order. Data is never removed. Each is independent of
Slurm and can stay in place if it is still useful. The NFS server and mounts go
only when also listed in `deepops_component_removals`.

| Component | Switch | What stays |
|---|---|---|
| Enroot and Pyxis | `slurm_install_enroot`, `slurm_install_pyxis` | users' enroot data; the running sysctl values until a reboot (see the AppArmor note below) |
| Node Health Check | `slurm_install_nhc` | |
| OpenMPI | `slurm_cluster_install_openmpi` | |
| Lmod | `slurm_install_lmod` | the module trees and the software in them |
| EasyBuild | `slurm_install_easybuild` | what it built (`easybuild_prefix`) and the `easybuild_user` account |
| CUDA toolkits as modules | `slurm_install_cuda_toolkit` | a tree it did not record (installed before the record existed) |
| System-wide CUDA toolkit | `slurm_install_cuda` | toolkits installed by hand under another package name |
| NVIDIA HPC SDK | `slurm_install_hpcsdk` | |
| Rootless Podman | `slurm_install_podman` | the users' stores under `podman_storage_root`, `/etc/subuid`, `/etc/subgid` |
| Container storage cleanup | `slurm_enable_container_storage_gc` | the users' stores |
| Monitoring | `slurm_enable_monitoring` | the metrics and dashboards' data volumes |
| Log search | `slurm_enable_log_search` | the index (`log_search_data_dir`), Grafana's organisation `Logs` |
| Centralized syslog | `slurm_enable_rsyslog_client`, `slurm_enable_rsyslog_server` | the collected logs |
| NFS | `slurm_enable_nfs_server`, `slurm_enable_nfs_client_nodes` (+ `deepops_component_removals`) | the exported data; a live mount until the next boot ([Slurm and NFS](./slurm-nfs.md)) |

When retiring Enroot, the enroot package's scoped profile `/etc/apparmor.d/enroot`
goes with the package. The restriction of unprivileged user namespaces
(`kernel.apparmor_restrict_unprivileged_userns`) is roles/apparmor_userns' own,
in `/etc/sysctl.d/zz-deepops-apparmor_userns.conf`, kept while any role that lets
a program create user namespaces (Enroot, Podman, Apptainer, bubblewrap) is
installed; once the last goes, the file goes and the next boot applies the
distribution's setting.

The NVIDIA driver, CUDA toolkit, container toolkit, Docker, chrony, and the
`/etc/hosts` and hostname changes made by the generic playbooks are not Slurm
specific and are left in place by this procedure.

### 8. Reboot and verify

Reboot the node so the kernel command line and `logind` changes apply, then
check:

```bash
systemctl list-units --all 'slurm*' 'munge*'   # no running Slurm units; munge may be retained
command -v srun sinfo slurmd || echo "slurm binaries gone"
grep -c slurm /etc/pam.d/sshd                   # expect 0
nvidia-smi -L                                    # GPUs visible from a normal SSH session
```

## Reinstalling instead of uninstalling

If the goal is to reinstall Slurm while keeping configuration, state and accounting,
you do not need the removal procedure above: `apt-get install --reinstall` the
`slurm-smd*` packages on the node, or rebuild them with `-e slurm_force_rebuild=true`
on `playbooks/slurm-cluster/slurm.yml` (same version, same package names).
