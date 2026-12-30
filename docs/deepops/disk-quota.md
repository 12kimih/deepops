# Disk quotas

`roles/disk_quota` (switches `slurm_enable_disk_quota` and, for IBM Storage Scale,
`slurm_enable_storage_scale_quota`, both off by default) sets per-user
quotas on local ext4 and XFS filesystems, the login nodes' disks (`slurm-login`), the
home server's `/home` (`slurm-nfs`) and the scratch server's `/scratch`
(`scratch-server`), on IBM Storage Scale (GPFS) file systems from the node that
administers them (`storage-scale-admin`, [below](#ibm-storage-scale)), and
per-directory (project) quotas, a whole tree's total. One policy covers them all: the
same limits, levels, exceptions, metrics, holds and `usage storage`; only the commands
that read and set a limit differ by the filesystem's type. Each host
lists its filesystems in `disk_quota_filesystems`, each with its own limits (default
`{"/": {}}`); a host that plays several parts lists them all, e.g.
`{"/": {...}, "/home": {...}}`.

## Two levels: warn and hard

| Level | Settings | What happens past it |
|---|---|---|
| hard | `block_hard`, `inode_hard` | The kernel refuses the write that would pass it (EDQUOT, "Disk quota exceeded"). The only limit enforced. Over NFS, see below. |
| warn | `cluster_user_warn_fraction` (0.9) of each hard limit | Nothing is refused and nobody gets a DM. The level is exported with the usage; the daily disk card, `usage storage` and an alert (dashboards only) name who is past it. |

On the filesystem itself the write that passes the limit fails. An NFS client (every
compute node, and every user of an export from the login node) caches writes and sends
them later, so the server's refusal reaches the program when the client writes them
back: at a later `write`, at `fsync` or at `close`. nfs(5), "Close-to-open cache
consistency": "When the application closes the file, the NFS client writes back any
pending changes to the file so that the next opener can view the changes. This also
gives the NFS client an opportunity to report write errors to the application via the
return code from close(2)." A program that does not check `close` and `fsync` (a shell
redirection that is not checked, much C and C++) can believe it wrote what was lost.

A limit is set by its hard limits alone; every warn level is the one fraction of its hard
limit, the same fraction every personal warning on the cluster uses, so the two never
drift. The
warn level is never set in the kernel: its soft limit stays 0, so there is no grace
period that turns into a refusal days later.

The file count follows the space: where a limit names no `inode_hard`, it is
`block_hard`'s TiB times `disk_quota_inodes_per_tib` (0 by default: none), to two
significant figures, so people are told a figure they can read (48G at 3000000 per TiB:
140000, not 140625). An `inode_hard` given beside a `block_hard` goes with that space: a
role or a person setting a larger `block_hard` over it sets its own `inode_hard` too,
or the roster is refused. Millions of
small files slow the file server's metadata for everyone, and every scan and backup of
it, whatever space they take; at 3000000 per TiB a full quota's files average a third
of a MiB, which datasets in archive formats (tar, WebDataset, HDF5, Arrow) pass easily.

## Who is limited

Everyone in the roster (`people.yml`), administrators too: their own accounts are users
like any other, and what they do with `sudo` is root's, which a quota never limits.
Root and the system accounts (the database, Slurm, the web server) are never limited.
On each filesystem each person gets its limits, or their own `disk_quota` for that
filesystem from the roster over them:

```yaml
# group_vars: the site's limits per filesystem (setquota sizes: K, M, G, T; inodes: k, m, g, t)
disk_quota_filesystems:
  /: {block_hard: 16G, inode_hard: 500k}
  /home: {block_hard: 8T}           # 24m files with disk_quota_inodes_per_tib: 3000000
# people.yml: one person's own, on one filesystem
people:
  alice:
    disk_quota:
      /home: {block_hard: 16T}
```

Someone who leaves the roster loses their limits; their files stay.

The role sets and lifts the limits of people only. An account that is not a person (a
service's, a vendor's) keeps whatever limit the filesystem holds for it: it is never set
nor lifted, and on Storage Scale never given `mmsetquota` or `mmedquota -d`. That is so
for every account the roster does not name, for each roster login the site lists in
`disk_quota_left_alone`, and for each roster login holding a role of
`disk_quota_left_alone_roles` (`[break_glass]` by default: the last-resort accounts).
An exception for such an account is refused. Each run names the ones holding a limit of
their own, once per filesystem: a line in the log of the deploy and of the metrics run
(`/home: not a person, left as it is: <logins and uids>`) and
`disk_quota_left_as_is{filesystem,user} 1`, which no alert reads.

```yaml
# group_vars: a monitoring account the roster lists, left as the filesystem holds it
disk_quota_left_alone: [monitor]
```

## A larger limit for a while (exceptions)

An administrator may approve a person a larger limit on one filesystem for a while: a
factor of the limit they have there without it, from one day to another, in the roster:

```yaml
people:
  alice:
    disk_quota_exceptions:
      /data: {factor: 1.5, from: 2026-12-15, until: 2027-02-13, reason: paper deadline}
```

Every key is required: `factor` (above 1) multiplies their hard limits there (space and
files), `from` is the day it starts (its midnight), `until` the day it ends (its
midnight: from then the limit is what it was), `reason` why it was approved. The metrics
run (every `disk_quota_metrics_interval`) raises the limit on `from` and takes it back
on `until` by itself, with no deploy. One for a filesystem that does not limit the
person is refused; one for another host's filesystem is that host's.

`disk_quota_exception_bounds` (role default, a site may change it in group_vars) caps
them: `factor` the largest factor (1.5), `days` the most days from `from` to `until`
(60), `people` the most people holding one on any day on the cluster (5), `per_team`
the most of one team on any day (1). A person's team is their own Slurm accounts in the
roster (`accounts`) beyond the roster's `member_accounts`, which every member holds, and
`project_accounts`, which are a project's; a person with none is held by the cluster-wide
cap alone. The caps count days, never today, so a roster that passed stays valid. `scripts/deepops/people.py check` holds the
roster to the config's bounds, and a deploy of the role refuses a roster past them.
The one validation is `quota_exception_problems` in `plugins/filter/people.py`; the
edits of the roster go through it.

An exception past its `until` changes nothing (the limit is back already) and is
reported, never refused: `scripts/deepops/people.py check` names it ("ended on ...:
remove it") and `DiskQuotaExceptionExpired` (the administrators', info) fires until its
entry is gone from the roster and the role has run. The person sees it in `usage
storage`: the factor and the day it ends while it holds, its start before, that it
ended after (`disk_quota_exception_factor`, `disk_quota_exception_from_timestamp_seconds`,
`disk_quota_exception_until_timestamp_seconds`).

## Temporary increases people ask for

`cluster_quota_increase` (`roles/deploy_defaults`) lets people ask for a larger limit
themselves, on one filesystem, with `/<cluster> quota` in Slack. No administrator
approves: a rule gives it (`cluster_tools.quota_increase`), so everyone is treated alike.

```yaml
# group_vars: the host whose quotas limit the filesystem, and the rule
cluster_quota_increase:
  host: <home server>
  filesystem: /home
  factor: 1.5           # times the person's own limit, space and files alike
  places: 5             # how many hold one at once
  guaranteed_days: 30   # nobody is asked to give theirs back before
  max_days: 90
  notice_days: 3        # it ends so many days after its person is told
  fill: 0.8             # the share of the filesystem increases may take it to
```

- One starts while a place is free and the filesystem stays at `fill` or under with all
  that the running ones may still write and all that this one may; what a person uses
  already is counted once. Otherwise the request waits, and starts by itself.
- The waiting go in order: the fewest days of increase in the last year first, then who
  asked first. Nobody passes the first in line, so a small request never holds back a
  large one.
- Every place taken: the lowest in priority past `guaranteed_days` is told their end, and
  the first in line starts when it has come.
- The filesystem at `fill` or more: once a day, those past `guaranteed_days` who use more
  than their own limit are told their end, the lowest in priority first, only as many as
  bring it under.
- One a person, running or waiting. It can be given back at any time.
- Someone with no limit of their own there has none to raise and is told so. A limit that
  changes meanwhile is the one that holds after the end.

The quota tool's metrics run does the round (`disk_quota_metrics_interval`) and sets the
limits; its document, `quota-increases.json` in the state directory, keeps the year the
priority counts. After an end the person's own limit holds again: files stay, and writes
fail until they are under it.

## A role's limits, and a guard on a host's own disk

A filesystem's entry may give the holders of a roster role their own limits (`roles`),
between the site's and a person's own `disk_quota`; a person holding two roles that set
one key differently is refused (give them their own). `report: false` keeps the
filesystem out of the daily disk report's card and thread: a login node's own disk is a
guard (its `/tmp` and `/var/tmp` share it with the controller's state and databases),
not a place people keep data. It is limited, counted, alerted on and in each person's
`usage storage` and DMs like any other (`disk_quota_filesystem_reported` 0 tells the report).

```yaml
disk_quota_filesystems:
  /: {block_hard: 16G, from: 2026-12-09, report: false, roles: {admin: {block_hard: 128G}}}
```

`HostDiskAlmostFull`, `HostDiskFull` and `HostDiskFillingUp` on a filesystem whose users
are counted name its five largest users (`disk_quota_used_bytes`), so the administrators
know whom to ask without a `du` of a full disk; on a shared one (GPFS, Lustre) the
`SharedFilesystem*` alerts do, each user by their largest count on any host.

## Announced first, enforced from a day

A limit may name when it is enforced from, `from` (a day, YYYY-MM-DD: its midnight; or a
day and an hour, YYYY-MM-DDTHH:MM), beside its hard limits, in `disk_quota_filesystems`
or in a person's own `disk_quota`. A site that starts its limits when a
[maintenance window](maintenance-window.md) ends states that in its schedule
(`limits_from: {after: <the window>}`: the window's scheduled end) and reads it with
`schedule_at`, so the two move together:

```yaml
disk_quota_filesystems:
  /home: {block_hard: 8T, from: 2026-12-09}
```

Until that day the limit is announced: its levels are exported with the day
(`disk_quota_limit_from_timestamp_seconds`), so the daily disk report, `usage storage`,
the bot's Home tab and the alerts show people at once where they stand, each saying when
the limit starts; nothing is refused, no job is held and no DM goes (a
DM only at an enforced hard limit). A person past the announced hard limit sees it in
figures (their `usage storage` row): the usage and the limit, how far past it, the moment the limit starts (the day,
and its time where the series holds one that is not the day's first minute:
`disk_report.starts_at` is the one reading of it) and what the hard limit does from
then, writes refused and, with the submit hold on disk, new jobs held
(`disk_report.consequences`). On the
day the metrics run (every `disk_quota_metrics_interval`) sets the limit in the kernel
itself, with no deploy, on a filesystem whose quotas are on (it never turns quotas on or
counts afresh: a filesystem not ready, its mount options missing, is left to
`playbooks/generic/disk-quota.yml`). Then the day's series goes, and the limit is
enforced like any other, the submit holds included. The day is the notice a site gave
everyone already past the new limit, and the hold, the report and the kernel all go by it.

## Project quotas

`disk_quota_projects` gives a directory tree one limit, whoever writes in it:

```yaml
disk_quota_projects:
  /home/labs/vision: {id: 101, block_hard: 16T, owners: [alice]}
```

`owners` (optional) are the people who answer for the tree: active logins of the roster
(a deploy refuses anyone else, so a leaver's project is handed over), told by DM when it
reaches its limit, as a person at their own is, and shown the project in their
`usage storage`. A roster project's folder takes its owners
from the roster (`owners: "{{ shared_projects.vision.owners }}"`). Without owners nobody
is told and `DiskQuotaProjectOverWarnLevel` goes to the administrators.
A tree whose parts have owners of their own exports them
(`disk_quota_project_part_bytes{part, user, held}`: the shared data's entries, each its
requester's, docs/slurm-cluster/shared-space.md); an owner's DM then lists their parts
and `usage storage` shows everyone the parts they hold.

Several trees may share one id, for one limit over them together (each names the same
`block_hard`; the metrics show the id once, its trees joined). The tree is marked with it (new files inherit it);
a file moved in from elsewhere on the filesystem is copied, so it is counted too. When a
project goes, only its limit is lifted: the tree and its data stay. Project quotas
work on ext4 and XFS.

## Count first, then limit

Journaled quota files (ext4 without its quota feature) are kept current only while
quotas are on: every time the role turns them on it counts afresh first (quotacheck, at
low priority, up to a day on a large filesystem). Writes during that count are still
missed, so before limits go on, recount when the filesystem is quiet:
`sudo quotaoff -u <mount>`, then `playbooks/generic/disk-quota.yml` for the host (it
counts and turns quotas on again). quotacheck(8): "It is also unwise to run quotacheck on
a live filesystem as actual usage may change during the scan. To prevent this,
quotacheck tries to remount the filesystem read-only before starting the scan" (the role
passes `-m`, which skips that, so a file changed while its directory is counted and
before quotas go on is counted wrong until the next count). ext4's quota feature
(below) keeps the counts in hidden inodes that the filesystem updates with every change
(ext4(5): the quota files "to be hidden inodes", quotas "enabled automatically when the
file system is mounted") and never needs this; move to it at the next window that can
unmount the filesystem.

### Accounting drift

The weekly walk (`disk_quota_scan`, below) counts what each limited person holds on a
filesystem whose quotas the role counts (allocated blocks, `st_blocks`, and inodes, a
hard link once, a collaboration folder inside a home once) and compares it with the
kernel's count, read just before and just after the walk: the drift is the walk's count
minus the nearer of the two (0 between them, which a person writing during the walk
lands in). Exported as `disk_quota_scan_used_bytes`, `disk_quota_scan_used_inodes`,
`disk_quota_accounting_drift_bytes` and `disk_quota_accounting_drift_inodes`
(`filesystem`, `user`), with `disk_quota_scan_complete{filesystem}` 0 when the walk
stopped at `disk_quota_scan_max_entries` (then nothing is compared).
`DiskQuotaAccountingDrift` (warning, the administrators') fires past a GiB and 1% of
the person's limit (of their usage, without one), or ten thousand files and 1%: a count
that hard limits and submit holds act on is wrong. With journaled quota files the fix is a recount with quotas off
(above), in a quiet hour; with the quota feature the filesystem keeps its own count.
What else can make a small drift: files of the person's outside the scanned bases, and a
file written and removed again during the walk.

A filesystem with `{}` (the default) only counts. A timer exports the usage
every `disk_quota_metrics_interval`:

| Metric | Labels |
|---|---|
| `disk_quota_used_bytes`, `disk_quota_used_inodes` | `filesystem`, `user` |
| `disk_quota_limit_bytes`, `disk_quota_limit_inodes` | `filesystem`, `user`, `kind` (warn, hard); announced or enforced |
| `disk_quota_limit_from_timestamp_seconds` | `filesystem`, `user`: while a limit is announced and not in the kernel yet, its day |
| `disk_quota_exception_factor`, `disk_quota_exception_from_timestamp_seconds`, `disk_quota_exception_until_timestamp_seconds` | `filesystem`, `user`: a person's exception while the roster names it, ended or not |
| `disk_quota_increase_bytes`, `disk_quota_increase_until_timestamp_seconds` | `filesystem`, `user`: a temporary increase, what it adds and, once told, its end |
| `disk_quota_left_as_is` | `filesystem`, `user`: an account that is not a person with a limit of its own, left as it is |
| `disk_quota_project_used_bytes` | `filesystem`, `project`, `project_id` |
| `disk_quota_project_limit_bytes` | `filesystem`, `project`, `project_id`, `kind` |
| `disk_quota_last_success_timestamp_seconds` | |

The usage report's daily disk report (`slurm_usage_report_disk_schedule`,
[slurm-monitor.md](../slurm-cluster/slurm-monitor.md#slack-usage-report)) posts the same
figures every night, as the day that ended left them: every filesystem with a level (one only counted is left out), its
largest people and their day's growth,
the projects, and everyone past a warn level. The people at an enforced hard limit get a
DM within minutes of reaching it (the report's 5-minute run, `--alerts`), and again only
after it cleared; nobody gets one at a warn level or at a limit only announced. The card never mentions anyone, and nobody is told how full a filesystem is (its gauge
shows it). The thread lists each
filesystem's folders worth cleaning: a folder (one level below a home or a collaboration
folder) unused past `cluster_user_stale_days`, the largest and longest unused first,
`cluster_cleanup_top` of them (`cluster_tools.cleanup`).
`disk_quota_scan` names the base directories of each filesystem to weigh
(`{"/home": ["/home/*"]}`); the walk takes hours on a large filesystem, so a weekly timer
runs it (`disk_quota_scan_on_calendar`) with its reads capped
(`disk_quota_scan_read_iops`, `{"/home": 400}`: about what one person may take of the
disk's random reads; an I/O priority would hold nothing back,
`docs/slurm-cluster/io-fairness.md`), for up to `disk_quota_scan_timeout` (6 days: under
the cap a home server's walk takes more than a day). Its memory is bounded by
`disk_quota_scan_memory_high` (systemd `MemoryHigh=`, 4G): the walk itself holds the
directories still to enter and one entry at a time, but every inode and directory entry
it looks up stays in the kernel's caches, charged to its cgroup
(Documentation/admin-guide/cgroup-v2.rst, "Memory": "Kernel data structures such as
dentries and inodes"); a walk of a home server without the bound peaked at 107 GiB of
the server's memory, the page cache NFS serves from. The scratch space is weighed by
its own daily cleanup walk (`roles/scratch_space`), never a second one: list it in
`disk_quota_scan` never.

The same walk sizes every folder: each person's 50 largest with their file counts, the
rest of theirs as one figure (`disk_folder_bytes`, `disk_folder_files`,
`disk_folder_rest_*`). `usage storage` lists them, the largest first, so nobody runs `du`
on a home to find what to delete: on a server of hard disks one `du` of tens of
millions of files is an hour and a half of the disk's seeks.

Each person sees their own share of the same figures with `usage storage` (the
`usage` command of `cluster_tools_commands`, `cluster_tools.disk_usage`): their space and files on each
counted filesystem against the warn level and the limit, their folders by size, those worth cleaning, and
how much their jobs and logins read and wrote over the last `--hours` (roles/io_usage).
It reads Prometheus, as the report does. The Grafana dashboard Storage by person
(`storage-person`) draws the same queries over time, for the person its User variable picks.
Until someone is limited somewhere (a `block_hard` or `inode_hard` in a host's
`disk_quota_filesystems`, or a person's own `disk_quota` in the roster), quotas only count:
`usage` shows the disk rule off and the docs data says it is not active. Setting or
changing a limit changes the cluster_tools rules file too: `scripts/deepops/sync.py` lists
cluster-tools.yml with disk-quota.yml after such a change, and ComponentNotDeployed names
it until it runs.

Look at the distribution, then choose hard limits that leave the filesystem's other
users (the controller's database, the logs) a reserve: roughly, the space users may
share divided by how many could fill theirs at once. Alerts report when the usage stops
being reported, and who or which project has been past its warn level for an hour.

## No new Slurm jobs at a hard limit

With `slurm_enable_submit_holds` (off by default; `roles/submit_holds`, on the controllers)
and `submit_holds_disk`, someone at an enforced hard limit (an announced one holds no
one before its `from` day), of space or of files, on any counted
filesystem cannot submit
Slurm jobs until they are below it. `sbatch`, `srun` and `salloc` refuse the job
with the reason (where, how much, `usage storage` to look; `usage submit` says every
hold); their running jobs go on.

| Setting | What it does |
|---|---|
| `slurm_enable_submit_holds` | Turns the holds on: a person past their roster `ends` is held from the next day (docs/deepops/accounts.md) |
| `submit_holds_disk` | Holds a person at a hard limit too (and the disk report says what a hard limit means for Slurm). Off by default |
| `submit_holds_interval` | How often the holds are worked out again |
| `submit_holds_max_age` | How long, in seconds, `job_submit.lua` trusts the holds file after it was written; `SubmitHoldsStale` warns at half of it |

A timer on the controllers reads the disk quota metrics from Prometheus (the same
figures and the same "at a hard limit" as the daily disk report) and writes
`/etc/slurm/submit-holds`; the rendered `job_submit.lua` reads that file at most once a
minute. A file not refreshed for `submit_holds_max_age` seconds, a missing one or one that cannot be read
holds no one, so a monitoring outage never stops everyone's jobs nor keeps someone held
who has freed space; `SubmitHoldsStale` warns at half of it without a run. A site's
own `job_submit.lua` (not the role's template) does not read the holds.

Turning them on: set the switches, run
`playbooks/slurm-cluster/submit-holds.yml`, then `playbooks/slurm-cluster/slurm.yml`
(`slurm-jobs.yml` where the site holds Slurm back) so the controllers' `job_submit.lua` reads
the file (`--check --diff` first, both).
A limit people should know of before it holds them has a `from` day
([above](#announced-first-enforced-from-a-day)).

## Mount options

`/etc/fstab` has one writer, `host_baseline_mount_options` (roles/host_baseline, which
also remounts). Each limited filesystem needs its quota options there; without them the
role stops, naming them:

| The filesystem | Options | How quotas start |
|---|---|---|
| ext4 with the quota feature (`tune2fs -l <device>` lists `quota`) | `usrquota` | counted from the moment it is mounted |
| ext4 without it | `usrjquota=aquota.user,jqfmt=vfsv1` | `quotacheck` counts every file once (the role runs it), journaled quota files after |
| ext4 with the quota and project features, for projects | `prjquota` (with `usrquota`) | counted from the moment it is mounted |
| XFS, for projects | `prjquota` | at mount time only (host_baseline asks for a reboot) |

A root filesystem keeps journaled quota files: the features can only be added to an
unmounted filesystem. A data filesystem such as `/home` should get them, in a
maintenance window, since it then needs no quota file and no `quotacheck` after a crash.
The project feature needs inodes of at least 256 bytes (`tune2fs -l` shows Inode size).

## Adding the quota features to /home (maintenance window)

The filesystem must be unmounted, so nothing may use it: the compute nodes drained, no
user logged in on the server, and NFS stopped (an NFS server is never restarted under
load). `tune2fs` counts every inode, which takes a while on a large filesystem.

```bash
sudo systemctl stop nfs-server
sudo fuser -vm /home          # must list nothing
sudo umount /home
sudo tune2fs -O quota,project -Q usrquota,prjquota <device>   # asks for e2fsck -f first if needed
sudo tune2fs -l <device> | grep -i features                   # lists quota and project
sudo mount /home
sudo systemctl start nfs-server
```

Then add `usrquota,prjquota` to `/home`'s entry in `host_baseline_mount_options`, `/home`
with its limits to the server's `disk_quota_filesystems`, its projects to `disk_quota_projects`, and run
`playbooks/generic/host-baseline.yml` and `playbooks/generic/disk-quota.yml` for the
server (`-l <host> --check --diff` first).

## XFS (/scratch)

XFS keeps its quotas in the filesystem's metadata: no quota file, no quotacheck, and
they are on from the mount with `usrquota` (and `prjquota` for project quotas). XFS
reads its quota options only when it mounts, never on a remount, so adding one means
unmounting once, while nothing uses the filesystem (a maintenance window):

```bash
sudo fuser -vm /scratch       # must list nothing
sudo umount /scratch
sudo mount /scratch           # with usrquota in its fstab entry (host_baseline_mount_options)
sudo xfs_quota -x -c state /scratch   # User quota state: Accounting ON, Enforcement ON
```

Put `usrquota` in `/scratch`'s entry in `host_baseline_mount_options` first (it writes
`/etc/fstab`), then the commands above, then `/scratch` with its limits in the scratch
server's `disk_quota_filesystems` and `playbooks/generic/disk-quota.yml` for it.

## IBM Storage Scale

On an IBM Storage Scale (GPFS) file system a user's quota is the file system's own: the
file system enforces it for every node that mounts it, so a write past the hard limit
fails on the compute nodes and the login nodes alike, with no NFS client in between
(nothing is cached past it). The role sets it from one node, the host of
`[storage-scale-admin]`: a node of the storage cluster where the file system is
mounted and IBM's administration commands run (root, and a remote shell to every node of
the cluster without a password: IBM's mmsetquota). Each file system is listed by its
mount point in that host's `disk_quota_filesystems`, with the same limits as any other:

```yaml
# host_vars/<the admin node>.yml
disk_quota_filesystems:
  /home: {block_hard: 3T}
  /data: {block_hard: 40T}
```

| Step | Command |
|---|---|
| Is it ready (every run) | `mmlsfs <device> -Q --perfileset-quota -B -T -Y` |
| Usage and limits (every run) | `mmrepquota -u -n -Y <device>` |
| A limit (soft 0, the hard one rounded up to the block size) | `mmsetquota <device> --user a,b --block 0:<KiB>K --files 0:<n>` |
| A limit lifted | `mmedquota -d -u <user> <device>`: the file system's default quota again |

The role never turns quotas on. User quotas must be enforced on the file system already
(`mmlsfs <device> -Q`: "user" among those enforced); while they are not, the role stops
and the metrics run fails, saying so, and the storage cluster's administrators turn them
on (`mmchfs <device> -Q yes`, a change of the storage cluster). Per-fileset user quotas
(`--perfileset-quota yes`) are refused, and so is a path that is not the file system's
own mount point (`mmlsfs -T`): a user's quota there is the whole file system's, never a
bind-mounted tree's. Storage Scale rounds a hard limit up to the file system's block
size; the role does too, so a limit reads back as it was set. A limit lifted goes back
to the file system's default quota (`mmedquota -d`), never to 0, which on Storage Scale
means no limit at all, beyond the defaults. The file system's default quotas
(`mmdefedquota`) are its administrators' and stay as they are: they hold everyone the
roster does not name. So does an explicit limit an account that is not a person holds
(its own `mmsetquota`, of a size or of none): never changed here, and named once each
run (Who is limited).

Usage comes from `mmrepquota` without `-e`: IBM says the figures "might" mix current
and dated information for a while, corrected later; a usage below 0 is read as 0. The
weekly walk (`disk_quota_scan`) is not for such a file system: it would walk every
node's data over the network.

## Removing it

Turning the switch off (or a host leaving the groups) lifts the users' and the projects'
limits, turns user quotas off and removes the quota file. On Storage Scale it gives each
person the file system's default quota again and leaves its quotas on. Drop the options from
`host_baseline_mount_options` too, or the next boot turns quotas on again.
