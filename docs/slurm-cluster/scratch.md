# Scratch space

`/scratch` is the cluster's fast NVMe space for experiments whose data needs high
bandwidth: training sets read every epoch, intermediate results, checkpoints in use. It
is not a backup and not an archive: data to keep belongs in `/home`.

## Every person's own directory

Each active person in the roster has `/scratch/<login>`, as they have `/home/<login>`:
`roles/scratch_space` (switch `slurm_enable_scratch_space`) makes them on the host whose
local filesystem holds the space (`[scratch-server]`), owned by the person, with the
home's mode as a ceiling (`scratch_space_mode`). The top directory is root's
(`scratch_space_root_mode`, 0755): only the personal directories live there. Nothing is
asked for and nothing ends: a new person's directory comes with the next deploy of the
roster, a former member's goes with their home (`people_purge_paths`,
`playbooks/utilities/people-purge.yml`).

## Each person's space: their user quota

What a person may hold on `/scratch` is their user quota on that filesystem, whatever
directory the files are in ([disk-quota.md](../deepops/disk-quota.md)): on the scratch
server, `disk_quota_filesystems` with `/scratch` and its `block_hard`, the file count
following it (`disk_quota_inodes_per_tib`), and each warning at
`cluster_user_warn_fraction` of a limit. For example, 5T per person and 3000000 files per
TiB:

```yaml
# host_vars/<scratch server>
disk_quota_filesystems:
  /scratch: {block_hard: 5T}       # 15m files, warnings at 90%
disk_quota_inodes_per_tib: 3000000
host_baseline_mount_options:
  /scratch: defaults,relatime,usrquota
```

The sum of everyone's limits may exceed the disk: the space stays usable because unused
files do not stay. `/scratch` is XFS, whose quota option takes effect only when it
mounts: [disk-quota.md](../deepops/disk-quota.md#xfs-scratch) gives the one-time
unmount.

## Unused files are cleaned up

A daily timer on the scratch server (`scratch-space-purge.timer`, `roles/scratch_space`,
`scratch_space_purge`) looks at everything in each person's directory and in the
collaboration folders (`/scratch/projects`, each file counted to its owner). A file
counts as a person's when its UID is theirs in the roster, or, in their own directory,
when it is any other person's account (`UID_MIN` of `/etc/login.defs` or above, none of
deepops' service accounts). A file of root or a system account is nobody's: it never goes, and the folder holding it is
never one unit.

### What goes: a unit, never part of one

A repository, a Python environment or a dataset is used a part at a time: a job imports
a few packages of an environment, reads a few shards of a dataset, touches `.git/index`
but not the objects. Judged file by file, such a tree would lose the parts nobody read
and be left half there, which is worse than gone. So the cleanup judges units:

- A folder whose every entry is unused (its files by the clock below, its folders by
  their modification time: an entry made, removed or renamed in it) and one person's
  is one unit, the highest such folder below the person's own directory or a
  collaboration folder. It is listed as one line (its path ends in `/`) and goes whole.
- A folder with anything in use is never removed. What else in it is unused goes unit by
  unit (`scratch_space_purge_mixed: split`, the default): each unused file on its own and
  each wholly unused folder whole. With `keep`, nothing under a folder with anything in
  use goes; only what is unused whole directly below a person's own directory does.
- A folder that holds a marker is a whole thing: while any of it is in use, nothing in it
  goes, whatever `mixed` says. The markers (`scratch_space_purge_whole_markers`, null
  for the tool's list `MARKERS` in `cluster_tools.scratch_space`): version control
  (`.git`, which is a file in a worktree or submodule, `.hg`, `.svn`), Python
  environments (`pyvenv.cfg`, `conda-meta`), project and build files (`package.json`,
  `node_modules`, `pyproject.toml`, `setup.py`, `Cargo.toml`, `CMakeLists.txt`,
  `CMakeCache.txt`) and datasets with an index (`dataset_info.json`,
  `dataset_dict.json`, a Hugging Face hub cache's `snapshots`, Zarr's `.zgroup`,
  `.zarray`, `zarr.json`, LMDB's `data.mdb`, Parquet's `_metadata`,
  `_common_metadata`). A marker only ever keeps more.
- `scratch_space_purge_keep_marker` (empty, off, by default): a name people may put in
  a folder to keep it whole and never listed. Their quota still bounds what they keep.

For example, with these in `/scratch/alice`:

| Path | Last used | Listed |
|---|---|---|
| `projects/aegis/` (`.git`, `.git/description` read 2 days ago, the rest 70 to 200 days) | 2 days | nothing of it: a repository in use |
| `projects/oldrepo/` (`.git`, all of it 100 days) | 100 days | `projects/oldrepo/`, whole |
| `env/` (`pyvenv.cfg`, `torch` imported yesterday, other packages 90 days) | 1 day | nothing of it: an environment in use |
| `results/run-old-1.log`, `run-old-2.log` (80, 75 days) beside `run-new.log` (1 day) | | each old log on its own (`split`); nothing with `keep` |
| `results/archive/` (all of it 120 days) | 120 days | `results/archive/`, whole (`split`) |
| `datasets/imagenet-old/` (150 days; nothing else in `datasets/`) | 150 days | `datasets/`, whole |

(`tests/cluster-tools-lib/test_scratch_space.py`, `Units`, builds this tree and checks
what is listed and what goes.)

### When it goes

1. A unit nobody used for `cluster_user_stale_days` is listed for its owner. It gets a
   removal date, `cluster_user_grace_days` ahead, and its owner a DM: at once, or, where the
   site sets a fill level (`scratch_space_purge_above_fill`, a fraction; off by default),
   only while the scratch filesystem is fuller than that level. Then the units unused
   longest get one, as many as bring the filesystem down to
   `scratch_space_purge_down_to_fill`; the others stay listed without a date, and nothing
   of them goes. The date stays the same on the next runs while the unit stays as it is
   (its files and bytes); a unit that grows or changes is a new one.
2. Using anything of a listed unit in the meantime takes it off the list on the next
   run (see "Last used" below for what counts as using). Nothing else keeps it: there
   is no button to press.
3. On its date, a unit still unused is removed: it is read whole again first, and goes
   only if it is still the one listed (device, inode and owner, reached without
   following a link) and nothing in it was used since or is another person's; then it
   is removed from its deepest entries up, each judged again. A file used in the
   seconds between the two reads stops it there and keeps the rest. A person's own
   directory and a collaboration folder itself always stay.
   After the run, each person whose files it removed gets one DM (owner 2026-12-14):
   how many files and how much (`scratch_space_purge_user_removed_*`), then the top-level
   units it removed (the first name below their own directory or a collaboration folder,
   a folder's ending in `/`), the 10 largest and how many more, sent by the 5-minute run
   of the usage report (`cluster_tools.usage_report --alerts`), once per run of the
   cleanup. No metric names a file: the units come from a record of root's alone that
   each run writes beside its state (`/var/lib/scratch-space/removed.json`, 0600: each
   person's units with their size and file count, and the run's time as its metrics give
   it). The usage report reads it there when it runs on the scratch server; from another
   host it asks the scratch server's one service for it, `scratch-cleanup removed`, over a
   key of its own authorized there for that service alone (`roles/cluster_bot_access`,
   docs/slurm-cluster/cluster-bot.md). A record that cannot be read or is of another run
   leaves the DM as it is without the units, never later, and the run's journal says why
   (`journalctl -u slurm-usage-report-alerts`).
4. Unless its owner has a job holding its allocation then (running, still starting,
   suspended or completing), or, in a collaboration folder, any member of its group
   does: the unit is deferred once, by `cluster_user_stale_days` more, and says so in
   the list and the notice (a folder whose group cannot be read counts as busy). On that
   date it goes even if jobs still run. When Slurm cannot be read, nothing is removed
   that day.
5. And only after a notice (`cluster_removal_requires_notice`, on by default on every
   cluster; a cluster that tells nobody, `cluster_person_notices` false, refuses it with
   the cleanup on `enforce`, and sets it false only where the site tells its people
   another way: a unit then goes `cluster_user_grace_days` after its listing): the
   notice is the usage report's DM (`roles/slurm_usage_report`), which
   records when each first reached its person and exports it
   (`slurm_usage_report_purge_told_timestamp_seconds{scratch_host, user}`); the cleanup
   reads that record from Prometheus. A unit goes when a notice first reached its owner
   since it got its date and `cluster_user_grace_days` or more ago (owner 2026-12-14: a
   removal waits for a delivered notice): one that reached no one (no Slack member, a DM
   that failed) is tried again at each run and exported
   (`slurm_usage_report_purge_undelivered{scratch_host, user}`), and their files stay.
   Units with no notice delivered yet stay listed past their date, counted in
   `scratch_space_purge_untold_files{user}`;
   entries listed after a person's last notice are told again a week later at the
   earliest and wait the grace period from then. The record keeps each person's latest
   notice only, so the cleanup keeps, per unit in its state file, the first notice the
   record showed since the unit got its date: that one starts its grace period, and a
   later notice of what was listed since never restarts it. While
   the record cannot be read (`scratch_space_purge_notice_known` 0: no Prometheus, the
   usage report not deployed) nothing is removed (`ScratchSpaceCleanupNoticeRecordUnknown`);
   units kept a day for want of a delivered notice raise `ScratchSpaceCleanupKeptUntold`.
   The usage report's disk run tries each notice whether or not any disk usage is counted.
6. With a fill level, a run that finds the filesystem at the level or under (`statvfs`,
   in use as `df` counts it) takes every date back: people made the room themselves, and a
   unit dated again later gets a new date and a new DM. Over it, the units whose date has
   come go unused longest first, each one's size counted off the fill, until it is down to
   `scratch_space_purge_down_to_fill`. Steps 3 to 5 still hold for each. A run that cannot
   read the fill gives no date and removes nothing. The list file's header and `usage
   storage` say the level.

So a date in a list or a DM is the earliest a unit goes, never a promise that it does.

### Enforce or report

`scratch_space_purge` is the cleanup's mode (`cluster_tools.enforcement`, the I/O
rule's switch too): `enforce` removes; `report` does everything above but remove and
tell: it lists and measures, sends nobody a notice (owner 2026-12-14: a DM only of what
is done), counts what it would have removed
(`scratch_space_purge_would_remove_files`, `_bytes`, and a "would remove" line per unit
in the run's log), and the function that removes refuses on anything but `enforce`;
`off` removes the timer. `true` and `false` mean `enforce` and `off`, as before the
modes. The first run on `enforce` starts every date again, so each removal follows a
notice of its own.

### Last used

The clock is `scratch_space_purge_clock`:

- `access` (the default): the latest of a file's access, modification and status
  change times. It needs a filesystem that records reads: `relatime` (mount(8); the kernel's
  `relatime_need_update`) records a read when the access time is not later than the
  modification or change time, or is a day old or more, so a file read every day keeps
  a fresh access time; `strictatime` records every read; `noatime` none. Each run reads
  the scratch filesystem's mount options from `/proc/self/mountinfo` first and, where
  the clock is not recorded (`noatime`, or the space reached over a network filesystem),
  lists and removes nothing, says so in its log and exports
  `scratch_space_purge_clock_known{clock}` 0.
- `modification`: the later of modification and status change times (writes, creation,
  renames, a copy in). Reads never count: data only read goes after the stale period
  however often it is read. It needs no access times.

Both clocks count the status change time, and a directory's last use is its
modification or change time by either: a move from another filesystem (`mv ~/dataset
/scratch/...`, `rsync -a`, `cp -a`) keeps the access and modification times the data
had there, so only the change time says it arrived today.

Over NFS the access clock misses reads: nfs(5), "File timestamp maintenance": "NFS
clients maintain good performance by caching data, but that means that application
reads, which normally update atime, are not reflected to the server where a file's atime
is actually maintained." A client that opens a file it has cached checks its attributes
(close-to-open, nfs(5) "Data and metadata coherence") and, the file unchanged, reads its
own copy; the server sees no read. The first read on a node that does not have the file
in its page cache does reach the server, and `relatime` then records it if the recorded
access time is a day old or more. So a file in regular use looks unused for the whole
stale period only when every read in that period was served from a node's cache: the
same nodes kept it cached for `cluster_user_stale_days` without a read from any other
node or from the server itself. Cached pages stay until memory pressure evicts them or
the file changes; nothing expires them by age. The running-job deferral (4), the notice
(5) and the grace period are what covers that case.

The cleanup follows no symbolic link and enters no other filesystem.

### Seeing what will go

- `usage storage` (on the login node and in jobs) lists your units due to go, each with
  its date, and shows the ones you used since the list was written as spared, looking at
  each file again as you run it (a folder by its own modification time; a file used deep
  inside a folder shows at the next run). A folder is one line, its path ending in `/`:
  it goes whole, and using any file in it keeps it whole. On `report` each says
  "would go" and the text says nothing is removed.

  ```text
  Files of yours on /scratch unused for 60 days: each with a date goes then unless you use it (read or write) before. 41,212 due (1.4T), 0 without a date (0), 1 spared since the list was written. A folder (ending in /) goes whole, and using any file in it keeps it whole.

  STATUS                         SIZE     FILES  PATH
  goes 2026-12-21                1.2T    41,211  /scratch/alice/run3/
  goes 2026-12-21                 96G         1  /scratch/alice/old-dataset.tar
  spared (used 2026-12-09)        12G         1  /scratch/alice/eval/results.parquet
  ```

- The same list is a file in your directory, `/scratch/<login>/.purge-list` (date, size,
  file count and path per unit; its header names the stale period, the mode and the
  clock), rewritten every day and gone when nothing of yours is due. On a day the walk
  was cut short (`max_entries`), what it did not reach stays as last listed and cannot
  go until a walk sees it again.
- The daily disk report sends you one DM for each new removal date: how many files, how
  much, the date, and that `usage storage` lists them.
- After a cleanup removed some of yours, one DM says how many files and how much, and
  which of your top-level folders and files they were in, the 10 largest first.

### The rule

`/scratch` is for data in use: what nobody read or wrote for the stale period is
listed, a unit at a time, and removed after the grace period unless used before then. What each person
keeps there is bounded by their quota (`disk_quota_filesystems` on the scratch server).

Its metrics (`scratch_space_purge_*`, `scratch_space_last_success_timestamp_seconds`) feed
the notices and the alerts `ScratchSpaceCleanupStale`, `ScratchSpaceCleanupNeverReported`
`ScratchSpaceCleanupTruncated` and `ScratchSpaceCleanupClockUnknown`
(`roles/prometheus/files/rules/scratch-space.yml`).
