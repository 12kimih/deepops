# A host's own disks

A host's spare local disks serve one use, chosen by the component on the host that uses
them: the job directories on a compute node (`roles/job_scratch`,
[job-scoped cleanup](../slurm-cluster/epilog-job-scoped-cleanup.md)), the temporary
directories on a login node (`roles/local_tmp`). The disks, the filesystem made on them
and its mounts are one mechanism, `roles/local_disk`, which both roles and
`roles/warewulf` read.

## The disks

Name them per host, in its `host_vars`, by a stable name: the kernel's names (`sda`,
`nvme0n1`) follow the order it found the disks in, which can change at a boot.

```yaml
# config/host_vars/<host>.yml
local_disk_devices: [/dev/disk/by-id/<disk>]   # ls -l /dev/disk/by-id /dev/disk/by-path
local_disk_wipe: []                            # those of them that may be cleared first
```

One disk is formatted as it is; several are striped into one md RAID 0 first (what the
uses keep there is temporary). The filesystem is XFS with the use's label (`job-scratch`,
`local-tmp`), found by it at every run and every boot; once there, it is taken as it is.

The role formats only whole disks that hold nothing: no partition table, filesystem or
array metadata. A disk that holds anything stops the run, saying what it holds, and
nothing is changed, unless `local_disk_wipe` names it: then its partitions' and its own
signatures are erased (`wipefs --all`) and the filesystem made. A disk in use (mounted,
swap, a member of an active array or volume group) is never cleared. Read a disk before
naming it:

```bash
lsblk -o NAME,SIZE,TYPE,MODEL,FSTYPE,LABEL,MOUNTPOINT /dev/disk/by-id/<disk>
wipefs --no-act /dev/disk/by-id/<disk>
```

A host's disks serve one use: a host where two components that use them are on is refused.

## The uses

| Use | Component, switch | Filesystem at | Bound from it |
|---|---|---|---|
| `job_scratch` | `slurm_enable_job_scratch` (slurm-node) | `slurm_job_private_base`, `noatime,nodev,nosuid,prjquota` | nothing: the filesystem is the job directories' base |
| `local_tmp` | `slurm_enable_local_tmp` (slurm-login), `server_enable_local_tmp` | `/var/lib/local-tmp`, `nodev,nosuid,usrquota`, root's 0700 | `/tmp`, `/var/tmp` (1777); where `login_private_dirs` is on, its instance parents `/tmp-inst`, `/var/tmp-inst` (root's, 0000) |

On a node without disks of its own job_scratch is an image file on the root filesystem,
attached as a loop device that reads and writes the file directly (`losetup
--direct-io=on`, at each boot before slurmd). A loop device is buffered by default: every
block then passes two page caches, and one kernel thread copies between them. On an NVMe
disk of 1.8 GB/s a job's `/tmp` read a file for the first time at 0.94 GB/s buffered and at
1.79 directly, wrote at 0.95 and 1.36 GB/s, and read 4100 and 16200 scattered blocks of
4 KiB a second.

Every entry is `nofail` with a one-minute device timeout: a boot that does not find the
disk goes on without it (a Warewulf node would otherwise wait in emergency mode, out of
reach). For job_scratch slurmd then stays stopped and the node shows down. For local_tmp
each bind is only ordered after the filesystem's mount (`x-systemd.after`), and a drop-in
of its mount unit (`/etc/systemd/system/<unit>.d/50-deepops-local-tmp.conf`, written on
every host and node image of the component) mounts it only while the filesystem is
mounted and holds its directory (`ConditionPathIsMountPoint`, `ConditionPathIsDirectory`):
without the disk the bind is skipped and the directories stay on the root filesystem as
before. A bind that required the filesystem would fail with it, and with it every service
with `PrivateTmp=`, which requires the mounts of `/tmp` and `/var/tmp` (systemd.exec(5)):
D-Bus, NetworkManager and the rest of the boot; a skipped unit fails nothing
(systemd.unit(5), Conditions). local_tmp's entries are ordered before
`local-fs.target` (`x-systemd.before`), which `nofail` alone drops (systemd.mount(5)), so
systemd-tmpfiles and every service find the directories in place.

local_tmp makes the filesystem and mounts it at `/var/lib/local-tmp` at once, and writes
the binds for the next boot: a bind over the live `/tmp` would hide what runs now keeps
there (sockets, tmux sessions, each service's private directories). A service with
`PrivateTmp=` pulls these mounts in as it starts, so a mark in `/run`
(`/run/deepops-local-tmp-waits`, `ConditionPathExists=!`) has them skipped until a boot
empties it. The run asks for the
reboot (`/var/run/reboot-required`, `roles/maintenance`). Where SELinux is on, the disk's
directories get the labels of those they stand for (`semanage fcontext -e`): with the disk's
own, systemd could make no service's private directory there. What is on the disk survives a
reboot; the host's own systemd-tmpfiles rule cleans it daily by age (Rocky Linux and Ubuntu
26.04: 10 days in `/tmp`, 30 in `/var/tmp`; Ubuntu 24.04: `/tmp` emptied at boot too,
`/var/tmp` never), and roles/login_private_dirs keeps each person's instances by the same
rule. On Ubuntu 26.04 `/tmp` is otherwise in memory, a tmpfs systemd's own `tmp.mount`
puts there: the bind's entry in `/etc/fstab` takes its place on a host that names a disk,
and a host that names none keeps it.

A host deployed before 2026-12-28 and not rebooted since may have one of the two bound
already (`findmnt /tmp /var/tmp`; the role's run names it): the files that were there are on
the root filesystem still, under the mount, and a program that has one open keeps it. Copy
out what is wanted (`mount --bind / /mnt`, then `/mnt/var/tmp`) and reboot.

### A limit for each person

A login node's temporary directories are everyone's, and one person's runaway job or agent
fills them for all. `local_tmp_person_gib` and `local_tmp_person_files` (0: no limit) bound
what each account but root may hold on the filesystem, `/tmp`, `/var/tmp` and their own
instances together. It is XFS's default user quota, so it needs no list of people:
`local-tmp-limits.service` sets it at every boot, and a write past it fails with "Disk quota
exceeded". XFS counts only from a mount with `usrquota`, so on a host whose filesystem was
mounted before the setting the limit starts at the next boot. See who holds what with
`sudo xfs_quota -x -c 'report -u -h' /var/lib/local-tmp`.

`/dev/shm` needs no limit of its own: its pages are memory, charged to the login's slice
(`node_user_policy`, `MemoryMax`).

## Warewulf nodes

Warewulf writes a node's `/etc/fstab` at every boot, so a node's mounts come from its own
entry in `nodes.conf` (`roles/warewulf`: `warewulf_fstab`, then its use's mounts), and
the node image carries the tools (xfsprogs, mdadm). The filesystem is made by a run of
the component's playbook on the booted node, once: Warewulf's own disk provisioning
(Ignition) is a tech preview, and "The necessary file system may alternatively be
prepared out-of-band" (Warewulf 4.7, Provisioning disks). The order for a node:

1. the component's playbook on the booted node (makes the filesystem, the directories on it);
2. `playbooks/provisioning/warewulf.yml` (the node's entry in `nodes.conf`);
3. `playbooks/provisioning/warewulf-image.yml` (the tools in the image);
4. a reboot of the node.

A node rebooted before step 1 boots without the mounts (`nofail`) and keeps its
directories in memory until the next boot after it.

## Checking

`validate_user_paths.py` (step `login_tmp_disk`) proves, as a user on a login node, that
`/tmp` is on the disk where `/etc/fstab` puts it there; `findmnt /tmp` shows the bind
(`/dev/<disk>[/tmp]`).
