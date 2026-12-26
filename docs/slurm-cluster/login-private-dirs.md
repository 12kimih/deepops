# Each login's own /tmp

`roles/login_private_dirs` (switch `slurm_enable_login_private_dirs`, off by default)
gives every person's login on the login nodes (`slurm-login`) its own `/tmp` and
`/var/tmp` (`login_private_dirs_paths`), as Slurm gives each job its own
(`slurm_job_private_dirs`). What one person, or the agents they run, write there is
neither seen by nor in the way of anyone else.

## How

[pam_namespace(8)](https://man7.org/linux/man-pages/man8/pam_namespace.8.html) mounts
the person's instance over each directory when a login opens. On the Debian family this
role puts the module in the interactive session stack; on the RHEL family the
distribution's sshd, login, remote and systemd-user stacks call it already
(`session required pam_namespace.so`), and the role writes no PAM line there. The
component's own files:

| File | What it says |
|---|---|
| `/usr/share/pam-configs/deepops-login-private-dirs` | Debian family only. The pam-auth-update profile: `optional pam_namespace.so` in the interactive session stack (`common-session`) alone. `roles/pam_profile` turns it on, the one writer of `/etc/pam.d/common-*`. |
| `/etc/security/namespace.d/deepops-login-private-dirs.conf` | Each directory, its instances under `<dir>-inst/<login>`, and the accounts that keep the shared one (`login_private_dirs_excluded`: root, the service accounts of `system_accounts` and the administrators, `login_private_dirs_admins`). |
| `/etc/tmpfiles.d/deepops-login-private-dirs.conf` | The instance parents `/tmp-inst` and `/var/tmp-inst`, root's with mode 0000 as pam_namespace requires, cleaned as the host's own rule cleans the directory they stand in for (Ubuntu: `/tmp` emptied at boot and its files gone after 30 days unused, `/var/tmp` never; Rocky Linux: 10 and 30 days). Sockets (a tmux server's, an SSH agent's, a desktop's) are left whatever their age. A person's instance is made at their first login after it is gone, with the directory's owner and mode (pam_namespace copies them: root, 1777), and only their logins reach it. |

## What sees which

| Who | `/tmp` they see |
|---|---|
| An SSH or console login | The person's own; all their logins share it, so `tmux attach` and `screen -r` work across logins |
| `sudo`, `sudo -i` in a login | The caller's (sudo's stack has no `pam_namespace`; root is excluded) |
| The person's own systemd manager (`systemd-run --user`) | The shared `/tmp` on the Debian family; on the RHEL family, whose `systemd-user` stack calls the module, the person's own |
| cron, systemd services, the Docker daemon | The shared `/tmp` |
| root, the service accounts' and the administrators' logins | The shared `/tmp` |

A login with its own directories has mounts of its own: what `sudo mount`, `umount` or a
remount changes there never reaches the host, and the services' `/tmp` is out of sight.
So everyone who administers the host or deploys to it keeps the shared ones: the roster's
administrators by default (`login_private_dirs_admins`).
A deploy whose login has mounts of its own is refused (`roles/component_record`,
`host_view` of its module). Who is added to the list gets back what is in their instance,
under the same paths, and their open logins see the shared directories from then on
(`/usr/local/libexec/login-private-dirs`); log in again before a mount by hand. The first
time, from a login that still has its own:

```bash
ansible-playbook -K -e component_record_host_view=true playbooks/slurm-cluster/cluster-tools.yml playbooks/generic/login-private-dirs.yml
```

So `docker run -v /tmp/x:/x` from a login mounts the daemon's `/tmp/x`, not the
person's: give Docker a path under the home. Files are counted to their owner's quota on
the root filesystem as before. Where the host has a disk of its own for them
(`slurm_enable_local_tmp`, [local disks](../deepops/local-disks.md)), the directories and
the instance parents are on it, not on the root filesystem (on a Warewulf node, memory).

## Safety

On the Debian family the module is `optional`: a login whose instance cannot be set up (a
missing instance parent, a failed mount) proceeds with the shared `/tmp` and logs why
(`journalctl -t sshd | grep pam_namespace`); it never refuses the login. On the RHEL
family the distribution's stacks make it `required`, so such a login is refused; the
excluded accounts (root, the administrators) keep logging in to repair it. The role
creates the instance parents and the namespace settings before it turns the profile on,
checks every run that the parents are root's with mode 0000, and checks sudo's and
cron's stacks have no `pam_namespace`. Where SELinux runs it turns the boolean
`polyinstantiation_enabled` on.

`/dev/shm` is not among the directories: logind removes a person's shared memory at
their last logout (`RemoveIPC=yes`), which `roles/slurm` writes on login nodes since
Rocky Linux's default keeps it (computing nodes keep it for running jobs).

`scripts/validation/validate_slurm.py` reports `private_tmp_in_login`: on a host whose
settings give the login its own `/tmp`, run from a new login, it fails when that login's
`/tmp` is the shared one.

## Deploying

```bash
ansible-playbook -K playbooks/generic/login-private-dirs.yml
```

A login already open keeps the shared `/tmp` until it ends, and a new login does not
find the tmux or screen sessions an older one started (their sockets are in the shared
`/tmp`). Deploy while nobody is logged in. Files left in the shared `/tmp` stay there,
out of the logins' view, until the host's cleanup or the next boot.

With `login_private_dirs_activation: window` the role deploys everything but the
settings that name the directories, so nothing changes for anyone, and a
[maintenance window](../deepops/maintenance-window.md)'s `private_dirs` work writes them
at a moment the login sessions were ended, moving each person's own entries of the
shared `/tmp` and `/var/tmp` into their instance: the paths they use stay, and nobody
finds an empty `/tmp`. The role keeps the settings once they are there.

Where `/tmp` is in memory (Ubuntu 26.04 mounts it as a tmpfs), the instances stand on
the disk beside it: what a person leaves in their own `/tmp` then takes disk, not memory,
and stays over a reboot until the age rule removes it (10 days unused). The work copies
each entry there as its owner's own account and removes it from the shared directory; a
socket cannot be copied: it stays and is listed, and so does a directory with one in
it (an ssh agent's, a tmux server's), whose process listens there.

`absent` turns the profile off and removes its files; logins open then keep their
instances until they end. The instance directories stay, with people's files in them;
an administrator moves what anyone still needs.
