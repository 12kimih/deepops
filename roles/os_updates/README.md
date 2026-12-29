# os_updates

Keeps unattended OS upgrades on cluster hosts to security fixes, away from the
packages that change the kernel, GPU, scheduler, container or storage stack, and
stops them from restarting services or rebooting. Those packages are upgraded in
a maintenance window by the roles that own them.

Left to their defaults, an unattended libc6 upgrade makes needrestart restart
nearly every service, nfs-server and slurmctld included, under running jobs; a
hung nfsd then takes every NFS client with it. With this role, needrestart only
lists the services that need a restart.

| Distribution | Mechanism |
|---|---|
| Ubuntu, Debian | unattended-upgrades: `/etc/apt/apt.conf.d/20auto-upgrades` and `52deepops-unattended-upgrades` (security origins, held-back packages, no reboot); Ubuntu phased updates taken on every node at once, `51deepops-phased-updates`, so nodes stay on the same versions; no downloaded package kept, `53deepops-package-cache` (installs delete theirs, the daily apt job empties `/var/cache/apt/archives`); needrestart `/etc/needrestart/conf.d/50-deepops.conf` |
| RHEL family | dnf-automatic: `upgrade_type = security`, `excludepkgs`, `reboot = never`; then `deepops-vendor-upgrade`, a step of the same unit |

No package run starts while a network mount of the host hangs (`deepops-mounts-answer`; on
Ubuntu apt asks it before every dpkg run, on the RHEL family `deepops-upgrade` and the
maintenance upgrade do). glibc's and systemd's package scripts re-execute PID 1, which goes
over every mount again; where a file server is away it gives up after 90 seconds and
freezes, and the host needs a forced reboot. So bring a file server back before upgrading
its clients, and never upgrade both at once.

The held-back list is written once, as globs; the apt template derives the
regular expressions unattended-upgrades needs (tests/os-updates checks that both
hold back the same packages).

A role's own repository can give its packages to the same run (`unattended`,
roles/package_repos): nginx.org's nginx, whose releases carry no advisory and no security
origin. They are taken within the branch the role pins, and the pending-updates metrics
count them as the run's to install.

## Variables

<!-- BEGIN GENERATED: role-variables:os_updates -->
| Variable | Default | Description |
|---|---|---|
| `os_updates_held_back` | `{'*munge*': Slurm's authentication; every daemon needs the same key and version, '*nvidia*': 'the GPU driver, its kernel modules and libraries, one version on every node', 389-ds-base*: a stateful database (the directory roles/ldap_server runs on the RHEL family), MariaDB-*: 'a stateful database, by its own rpm packages'' names (RHEL family)', containerd*: the container runtime under Docker; its postinst restarts it, cuda*: 'the CUDA toolkit, bound to the driver version', datacenter-gpu-manager*: 'DCGM, bound to the driver version', dbus*: the system bus every service talks through (its upgrade reloads it), docker-ce*: the container engine; its postinst restarts it under the containers, enroot*: 'the container tool jobs run, with its capabilities', glibc*: glibc (RHEL family), kernel*: the kernel (RHEL family), libc-*: 'libc-bin, libc-dev-bin, libc-l10n, from glibc''s source like libc6', libc6*: glibc; its postinst re-executes PID 1 (daemon-reexec), libcudnn*: 'cuDNN, bound to the CUDA version',
  libnccl*: 'NCCL, bound to the CUDA version', libsystemd*: 'systemd''s library, upgraded with systemd', libudev*: 'udev''s library, upgraded with udev', linux-*: the kernel and its modules; a new one takes effect only at a reboot, mariadb-*: a stateful database (slurmdbd's accounting store), nfs-*: the NFS server and client under every home directory, rpcbind: NFS's port mapper, slapd*: a stateful database (the directory roles/ldap_server runs), slurm*: the scheduler; slurmctld and slurmd restart under running jobs, systemd*: PID 1; its upgrade re-executes it under running jobs, udev: 'systemd''s device manager, restarted on its upgrade'}` | Packages unattended upgrades never touch: shell-style globs on the package name, each with the reason it is held. Two kinds, and only these: - a stack whose upgrade changes what runs under jobs (the kernel, GPU, scheduler, container or storage stack), or re-executes PID 1 and restarts core daemons (systemd, libc, dbus): a daemon-reexec from an unattended upgrade can leave systemd hung; - a stateful database: its maintainer scripts stop it and start it again, and may convert, or dump and reload, its data on upgrade (mariadb-server's postinst stops and restarts it; slapd's preinst dumps its databases with slapcat), so an upgrade is an outage and a data migration that wants a window and a backup. A stateless daemon (ssh, chrony, unbound, sssd, apache2, rsyslog, cron, fail2ban, polkit) restarts on its own security update, the distribution's normal behavior. Held packages are upgraded in a maintenance window (roles/maintenance, deepops-upgrade) or a rolling update's reboot; os-updates-metrics counts them pending until then (OsUpdatesOverdue). A deploy-time install that would upgrade or remove one is refused unless its role owns that stack (plugins/action/repo_package.py). |
| `os_updates_restart_services` | `false` | Whether needrestart may restart services after an upgrade. When false it only lists them, so an upgrade never restarts nfs-server, slurmctld or similar under running jobs; the metrics name each until it restarts (OsServicesOutdated past the maintenance period). |
| `os_updates_allowed_holds` | `[]` | Packages an apt hold may pin (shell-style globs). Any other hold is released: a hold set by hand once keeps a package back forever, even from the maintenance upgrade (Docker was held on some nodes only, so their versions drifted). Pin a version through the owning role instead. Debian family. |
| `os_updates_network_filesystems` | `[nfs, nfs4, cifs, smb3, ceph, lustre, gpfs, glusterfs, 9p]` | The network filesystems a package run waits for (deepops-mounts-answer; names as findmnt --types takes them), and the seconds each mount has to answer in. Where one does not, no package is changed: a package that re-executes systemd would leave it frozen. |
| `os_updates_mount_answer_seconds` | `30` |  |
<!-- END GENERATED: role-variables:os_updates -->

## Checking a host

```bash
apt-config dump | grep -E 'Origins-Pattern|Package-Blacklist|Automatic-Reboot'
sudo unattended-upgrade --dry-run --debug 2>&1 | grep -E 'Allowed origins|blacklist|Packages that will be upgraded'
cat /etc/needrestart/conf.d/50-deepops.conf
```
