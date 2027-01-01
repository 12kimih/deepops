# Shared storage load and I/O sharing

The disk behind an NFS export is shared by every job and every login. This page covers
how its load is measured and attributed (disk time, by person: the I/O rule, `usage
io`, the dashboards), the disk's measured model that measure rests on, and iocost
(`roles/io_fairness`), an optional kernel controller that is off by default.

The measure needs the model (`io_fairness_models`, "Measure the disk" below) and
roles/io_usage with the monitoring stack; it never needs iocost.

## Who does the I/O

Two sources, on every node, with the monitoring stack:

- node_exporter's `mountstats` collector counts what each node reads from and writes to
  each NFS export over the wire, and how many READ, WRITE and COMMIT requests it sends;
  Prometheus records them per node and mount point (`host_mount:nfs_read_bytes:rate5m`,
  `host_mount:nfs_write_bytes:rate5m`, `host_mount:nfs_{read,write,commit}_ios:rate5m`).
- `roles/io_usage` counts, every minute, each Slurm job's reads and writes through
  system calls, bytes and calls (`io_usage_job_{read,written}_bytes_total`,
  `io_usage_job_{read,written}_syscalls_total`, `{job_id, cgroup, user}`), what those
  processes fetched from storage and dirtied for it
  (`io_usage_job_storage_{read,written}_bytes_total`), the job cgroup's own block I/O
  on each local disk where Slurm enables the io controller for jobs
  (`io_usage_job_local_{read,written}_bytes_total{device}`), each
  login's disk I/O, in bytes and in I/Os (`io_usage_login_{read,written}_{bytes,ios}_total`,
  `{user, device}`), the local disk under each measured mount
  (`io_usage_device_mount{device, mountpoint}`), the disk time
  iocost charged each login while it is on (`io_usage_login_cost_seconds_total`, from
  `cost.usage` in `io.stat`), and how long each slice waited for I/O
  (`io_usage_slice_pressure_seconds_total`).

On a client of IBM Storage Scale (GPFS) neither the kernel nor mountstats counts its
I/O, so `roles/io_usage` asks the client's own monitor (`mmpmon`) what the node moved on
each filesystem, in bytes, requests, opens and directory reads
(`io_usage_scale_{read,written}_bytes_total{filesystem}`,
`io_usage_scale_{reads,writes,opens,closes,readdirs,inode_updates}_total{filesystem}`),
and counts what each login's processes read and wrote through system calls
(`io_usage_login_syscall_{read,written}_bytes_total{user}`), as it does each job's. A
job's or a login's part of a node's traffic is then its part of those calls. The disk
time below is worked out for NFS exports alone; what each job and login asks of Storage
Scale, Lustre or NFS, metadata included, is "Shared filesystems by job and person"
below.

## Disk time, the one measure

A hard disk saturates on seeks: a scan of many small files (`du`, `rm -rf`, an
unpacked dataset) moves few bytes and keeps it busy. So the load is measured as disk
time, by the same model iocost uses (`io_fairness_models`, below): the Prometheus host
publishes, per measured mount, what a byte, a sequential I/O and a random I/O cost
(`deepops_io_cost_seconds{mountpoint, direction, per}`, as blk-iocost's `calc_lcoefs`
derives them) and the mean I/O size from which a source's I/Os count as sequential
(`io_sequential_bytes`, 128 KiB). The rules (roles/prometheus `io-usage.yml`) give:

- `host_mount:nfs_disk_seconds:rate5m`: each node's NFS I/O on each measured mount,
  bytes and requests costed, a COMMIT as one random write;
- `job_mount:disk_seconds:rate5m`: each job's part of its node's disk time on each
  measured mount, by direction, split by the jobs' system-call I/O costed by the same
  model, calls as well as bytes (`io_usage_job_*_syscalls_total`;
  `job_direction:io_weight:ratio5m`), so a job reading many small files weighs what it
  costs the disk. One rule per measured mount, rendered from `io_fairness_models`
  (roles/prometheus `templates/rules/io-mounts.yml`): a node's jobs times its mounts is
  a many-to-many join, which PromQL makes one mount at a time. An estimate: those
  counters include page cache, pipes and local files, a call is not a disk I/O (a file
  read in 64 KiB chunks is sequential on the disk, counted random here), traffic
  outside jobs is put on the jobs, and a job's counters do not say which mount they
  went to (the model is the dearest measured disk's). `job:nfs_disk_seconds:rate5m` is
  a job's on every measured mount together;
- `host_user_mount:login_disk_seconds:rate5m`: each login on the NFS server, what iocost
  charged it while it is on, else the model's estimate from its bytes and I/Os;
- `mount:disk_seconds:rate5m`, everyone's together, and `mount:disk_busy:ratio5m`, how
  busy the disk measured.

- `user_mount:disk_share:ratio5m`: each person's share of each measured disk, their
  jobs on every node and their logins together (`user_source_mount:disk_seconds:rate5m`
  by source), over the disk's time, one second a second, or over everyone's together
  where the model makes that more: the shares then sum to 1.

One second a second is all of a disk's time. The NFS server's cache answers some reads
without the disk, so the estimate overstates rather than misses. Prometheus works the
shares out once; the I/O rule, `usage io`, the dashboards and the alerts' evidence read
that record.

## The I/O rule: cancel

A person holds a measured disk (`user_mount:disk_share:heavy`) while their share over
the last 15 minutes is `slurm_usage_report_io_share` (0.4; the Prometheus host
publishes it as `deepops_io_heavy_share`) or more and `slurm_usage_report_io_slow_nodes` clients of that export (1 by default)
were slow at once in those minutes (`host_mount_operation:nfs_response_seconds:slow`,
the judgement `NfsClientSlow` fires on). The symptom, not the disk's own figures, decides: a disk
that keeps up (its write cache on) holds nobody however much one person writes. That
state has one name in every text, "I/O 과다 점유" (`vocab.IO_OVER`, the glossary's), and every text says it in figures, from one place
(`io_report.over_words`, `measures`): the share and the response time past which a node
is slow (the alert's own threshold, `prometheus_nfs_client_slow_ms`, read from
Prometheus as `deepops_nfs_client_slow_seconds`: "응답 시간 0.1초 초과", never "slow"
alone). The user docs state the rest from the site facts (`rules.figures`): the minutes
the state is judged over, the minutes a response is averaged over, and the share under
which a job is never cancelled. The rule's steps count how long that held within the last
`slurm_usage_report_io_cancel_window_hours` (3), added up, by
`slurm-usage-report-io.timer` (every 5 minutes), for the people who hold the disk now:

- No DM comes before the cancel (no notice ahead of a measure). Held
  `slurm_usage_report_io_minutes` (15) or more, a person is named with their share in
  the day message's hourly line, and `usage io` warns them, with their sources
  (`io_report.parts`); a disk busy `slurm_usage_report_io_busy` (0.9) or more with
  nobody holding it is said there without a name. Nothing goes to the administrators'
  channel.
- `slurm_usage_report_io_cancel_after_hours` (0, never) of it: their jobs on that mount
  are cancelled, the largest first until what is left of their share is under the
  level, and only jobs that are a material part of it (`io_report.targets`,
  `MATERIAL`: a fifth of the level each), in the run that finds it, while they hold the
  disk: no notice comes before it and none is waited for (`cluster_tools.ladder`). They
  are told once the jobs went (`io_report.cancelled_text`: the time held, the two
  measures of the state, what went and the share they are left with), the rule's only
  DM; it lists no condition: the cancel's guards below only ever spare a job, and a list
  of them read as too many conditions, so the user docs' rule page
  states them. Each job is marked first like the idle cancel
  (`vocab.RULE_CANCEL_MARK`, so no end mail of its own) and checked to be still the
  person's (an id Slurm reused names another job), and the hour's record names it with
  the other cancellations. The run cancels before it sends any DM, and each cancel is a
  line in its journal.

  Where the cluster tells nobody (`cluster_person_notices` false: `cluster_notify_medium`
  none, or no bot token) no DM goes, before or after: the jobs go as on every cluster.
  The published policy page is the notice; what a DM would have said is in the
  administrators' daily record (`slack_dm_log_channel`, docs/slurm-cluster/slurm-monitor.md).

  A job is cancelled on its proven part only (`io_report.targets`, by
  `job_mount:disk_seconds_proven:rate5m`). A node's NFS time is measured, its split
  among the node's jobs by their system calls is an estimate, and a job reading a
  dataset from its local `/tmp` through the page cache weighs much by its calls while
  sending nothing to the server: on a node it shares with another person it is charged
  their NFS traffic. So a job's part is proven (`job:io_split:proven`) where its node
  ran no other person's job, or where what the job itself fetched from storage and
  dirtied for it (`read_bytes`, `write_bytes` less `cancelled_write_bytes`, less what
  its cgroup moved on local disks) is at least half the NFS bytes the split charges it.
  Otherwise the cancel neither names nor takes that job (`usage io` still shows the
  person their share and sources), and `IoCancelUnproven` tells the administrators with
  the figures. Where job cgroups have no `io.stat` (Slurm enables the io controller for jobs
  only with `EnableExtraControllers=io` in `cgroup.conf`) a cold read of a local disk
  counts as a fetch too: the guard then catches what the page cache served, not what a
  local disk read for the first time (`io_usage_job_local_unmeasured`).
- Logins are sources like jobs (a rule that only told the people who load the storage from a
  login taught them to), on every host people log in to (`io_login_hosts`). Which of their
  processes do it is known on that host alone, so the report chooses how much of a login's
  load is to go, with the person's jobs, and the host measures and ends
  (`cluster_tools.io_logins`, installed by `roles/host_evidence`): over the restricted way in
  (`roles/cluster_bot_access`, the service `io-logins`, the report's key, that one request),
  or by the same command where the report runs on that host. What it answers it ended is what
  the person is told.

  Nothing is counted by process before. At the request the host measures for 30 seconds: on
  a mount of its own disk, what the person's processes moved against what their user slice
  did there (`login_procs`); on a network or parallel filesystem, what each process asks of
  it, by the probe of `roles/fs_usage` run a second time for that person alone
  (`fs_usage.by_process`), by the measure the rule judged them by. What a process that began
  meanwhile does counts for the one that started it and was there before (the probe looks for
  it; `/proc/<pid>/io` has a child's I/O once it was waited for): a script that starts a `cp`
  for each file is what copies them, and each `cp` is gone before anybody could look at it.
  The largest go first, until the share asked for is gone, and none that does less than a fifth of it. Nothing is
  ended where the logins do less than half of what the rule had judged (the copy is over),
  where the person's processes there were ended within the last 15 minutes, or where
  a figure was not read. A loop typed at a prompt is the login shell's own, which is never
  ended. The hour the rule asks
  for is the reason; the 30 seconds only name the process.

  A process is ended by SIGTERM and, ten seconds later, SIGKILL, through a pidfd after
  checking it is still that process, that person's, in their user slice and in no job; one
  still there after that (a process waiting on the disk takes no signal until the wait
  ends) is not counted as ended, and the run fails saying so, as it does when a host does
  not answer. The leader of a session on a terminal (a login shell, a tmux pane's shell)
  and what a session stands on (sshd, a tmux server or client, a screen server,
  `systemd --user`, the VS Code CLI `code-*`, by the process's name; the server of an editor
  on somebody's own machine, by the path of its executable below their home, as
  `cluster_tools.editors` lists each editor's: VS Code, VSCodium, Cursor, Windsurf,
  JetBrains' IDEs, Zed) are never ended: ending one ends the person's session. What the editor
  starts (a terminal's shell, its search) runs its own program and is judged as any other.
  What nobody can name stays a source that is shown, and the login node's per-user limits
  bound it (`cluster_tools_user_slice_limits`).

  On a disk a process's part stays an estimate: the kernel counts a login's I/O per disk
  only for the whole user slice (`io.stat`), and a process's own count (`/proc/<pid>/io`) is
  of every disk together. So only a process that works in a directory of the mount's
  filesystem or has a file of it open can be named, and it weighs its bytes, at most what
  the slice moved there. A reaped child's bytes move into its parent's, so a loop of short
  commands shows as the script running it. On a network filesystem the probe counts each
  operation by its process, whatever became of it.

- Each kind of source has its own mode: `slurm_usage_report_io_cancel_jobs` and
  `slurm_usage_report_io_end_processes`, `enforce` (the default) or `report`
  (`cluster_tools.enforcement`, the switch the scratch and shared data cleanups use
  too; the function that cancels refuses on anything but `enforce`). On
  `report` the rule works everything out and acts on nothing of that kind: nothing is
  cancelled or ended, so the person gets no DM, the hour's public record holds nothing
  of it, and the administrators' channel gets the day's list at the first run of the
  next day (what it would have cancelled, whose, when and its share). `usage io` and
  the docs' data say which kind is on report. A way to watch a new cancel on the site's own load
  before it acts: set a kind to `report`, read a week of lists, then enforce.

Both cancels keep the same rule (`cluster_tools.ladder`): the idle cancel counts from
when its condition began, this one the time its condition held, added up. `usage io`
shows a person's share and time held on each disk against these levels; preview what
the cancels due now would tell, cancelling nothing, with
`sudo /usr/local/libexec/slurm-usage-report --io --to <your Slack member ID>`.

Why by person and added up: judged one job at a time, a person at 57 % of
the disk over several jobs (the largest 37 %) passed a 40 % level, and a clock that
began again whenever the clients were fast for 15 minutes never reached two hours in an
afternoon of stalls that came and went. Judged per node, a rule misses one person's jobs
reading 1.1 GB/s from five nodes (each node under the share) and a login scanning small
files at 5 MB/s with most of the disk's I/Os.

To choose the levels, replay them over what Prometheus kept: count, per person, the
5-minute samples where the 15-minute mean of `user_mount:disk_share:ratio5m` is at the
level while `mount:io_slow_hosts:count` was at `slurm_usage_report_io_slow_nodes` or more,
within each 3 hours (`scripts/deepops/nfs_stalls.py` replays exactly this). A level is
right when it names the people an operator would have called, and nobody on a day
without one.

## The measured basis: the NFS server counts per person

The estimate above splits a node's NFS traffic among its jobs; who loads the server is
counted exactly only where the load lands. `roles/nfsd_usage` (off by default,
`slurm_enable_nfsd_usage`, on the NFS servers of `slurm-nfs`) runs a bpftrace program on
nfsd (`roles/nfsd_usage/files/nfsd-usage.bt`, `cluster_tools.nfsd_usage`) that counts,
per client address, uid and the filesystem of the file served: every NFS request and
its time in an nfsd thread (metadata requests included), the bytes and calls of READ
and WRITE, and the COMMITs. A uid is the one the client sent with the request
(AUTH_SYS), the credential of the process that opened the file, before root_squash.
Prometheus costs a person's reads, writes and commits from each node by the same disk
model (`host_user_mount:nfsd_disk_seconds:rate5m`) and splits it only among that
person's own jobs on the node (`job_mount:disk_seconds_measured:rate5m`): no estimate
ever moves load from one person to another. Their time from a node where they run no
job (a process outside Slurm) is their own source, `Slurm 잡 밖 프로세스`, counted and
never cancelled.

`slurm_usage_report_io_basis` (`estimate`, the default, or `measured`) says which the
rule judges by. Both are recorded side by side whichever is in force
(`user_mount:disk_share_{estimated,proven,measured}:ratio5m` and `:heavy`), so a week of
both can be read before the switch:

```bash
scripts/deepops/nfs_stalls.py --bases --since "YYYY-MM-DD HH:MM"
```

lists each person's minutes holding the disk on the estimate, its proven part and the
measure, and every sample where the estimate and the measure name different people.
On `measured`, a mount whose server wrote no counts for two minutes
(`mount:nfsd_usage:fresh`) is judged by the estimate again, its cancel by the proven
part only, and `IoBasisMeasuredMissing` fires; `NfsdUsageStale`,
`NfsdUsageNeverReported` and `NfsdUsageClientsUnknown` watch the collector. The
collector removes its counts when bpftrace stops printing or exits, and systemd starts
it again a minute later: no frozen counts that would read as nobody.

The first run is the probe alone, which installs nothing and records what bpftrace
printed in the run history:

```bash
uv run ansible-playbook -l <nfs server> playbooks/slurm-cluster/nfsd-usage-probe.yml
```

## Shared filesystems by job and person

The disk-time measure above is NFS's: it needs the server's disk and its model. A
parallel filesystem (IBM Storage Scale, Lustre) has no one disk to model, and the
kernel's cgroup `io.stat` never sees it (its client does its own I/O, outside the block
layer of the node). `roles/fs_usage` (off by default, `slurm_enable_fs_usage`, on every
host of `slurm-cluster`: nodes and logins) measures what each source asks of every
network and parallel filesystem the same way, by the kernel's VFS, which every one of
them is reached through:

- A bpftrace program (`roles/fs_usage/files/fs-usage.bt`) attaches to the VFS functions
  by their BTF (fentry and fexit: no kprobe, no kernel headers) and, for a file on a
  filesystem of the kinds `fs_usage_filesystems` names (`nfs`, `nfs4`, `gpfs`,
  `lustre` by default; a filesystem's kind is its superblock's magic number), counts per
  cgroup and device: reads and writes (calls and bytes), opens, closes, getattrs
  (stat), readdirs, lookups the dentry cache did not answer, creates (files,
  directories, links), removes, renames, setattrs and fsyncs, with the time each took.
  A file on any other filesystem costs one comparison.
- `cluster_tools.fs_usage` turns a cgroup into its source every 30 seconds: a Slurm job
  (its job cgroup; the job id from `scontrol listpids`, the user, account and partition
  from `squeue`), a person's logins (their user slice: one source a person and host),
  a system service, or the rest; and a device into its mount point. It writes
  `fs_usage_{read,written}_bytes_total`, `fs_usage_operations_total{op}` with
  `{scope, cgroup, job_id, user, account, partition, mountpoint, fstype}`, and each
  node's `fs_usage_operation_seconds_total{mountpoint, fstype, op}`.

What it does not see: I/O through `mmap` (page faults on a mapped file), `io_uring`
and kernel AIO. Storage Scale's own count of the node (`io_usage_scale_*`, mmpmon,
above) sits beside it on the dashboard, so the part no source is named for shows as
the gap. Reads served from the client's cache count as reads: the measure is what a
process asked, the load it puts on the client and, for metadata, mostly on the
filesystem's servers.

Storage Scale says itself when it keeps its clients waiting: `roles/io_usage` also
writes how many of the node's daemon threads wait and the longest wait
(`io_usage_scale_waiters`, `io_usage_scale_longest_waiter_seconds`, from
`mmdiag --waiters`, which reads the daemon's state and changes nothing).

### Why this measure

| Way | What it gives | Why not |
|-----|---------------|---------|
| VFS by bpftrace (this) | every filesystem's bytes and each metadata operation by cgroup, with their time | needs BTF (every platform's kernel has it) and bpftrace |
| `/proc/<pid>/io` sums | bytes and read/write calls per process, any filesystem together | no metadata operations (stat, readdir, open), no filesystem; a process that exits between two reads is lost |
| cgroup `io.stat` | block I/O per cgroup | sees no network or parallel filesystem |
| mmpmon `fs_io_s` | the node's own count per filesystem | per node only: no job, no person |
| Storage Scale per-job accounting | not in the client 5.2.3 | |

The metadata a job asks for is what loads a parallel filesystem's metadata servers
(a `find` or millions of small files), so a measure without it misses the usual cause.
One measure for every kind of filesystem: NFS is one magic number of the program.
The NFS disk-time rule above stays until the program has run on its hosts; its job
split by system calls (`io_usage_job_*_syscalls_total`) and the logins' system-call
bytes on Storage Scale (`io_usage_login_syscall_*`) are what this measure replaces
once it has.

### Its cost

A VFS call on a file of another filesystem costs the program's entry and exit and one
comparison, about 0.1 to 0.2 microseconds with the trampolines; on a measured one a
hash update in per-CPU maps as well. A node at 200,000 read and write calls a second
(the busiest of one cluster's nodes over two days, `io_usage_job_*_syscalls_total`;
most nodes do a few thousand) spends about 0.02 to 0.05 of one CPU on them, the other
operations at most as much again. The maps hold 8192 keys each (cgroup, device, operation), about 7 MiB each on a
112-CPU node; the collector starts bpftrace again before they fill. bpftrace compiles
the program when it starts, a few seconds of one CPU and a few hundred MiB, then idles.
The unit has no limit of its own: it runs in deepops' services' slice, within the CPUs
and memory the node keeps for its system ([service budget](../deepops/service-budget.md)). The package
(`bpftrace`, with its LLVM) is about 192 MiB on disk, in memory on a node that boots a
stateless image.

Probe one host first: the probe playbook installs bpftrace where it is missing, runs
the program for 60 seconds and keeps in the run history what it counted and the CPU
time bpftrace took (its compile and its reads of the maps; the probes' own cost is in
the tasks they count, the estimate above). It starts no unit and leaves no file:

```bash
uv run ansible-playbook -l <one host> playbooks/slurm-cluster/fs-usage-probe.yml
```

### Labels and retention

A job's series carry its id; the recording rules (`roles/prometheus/files/rules/fs-usage.yml`)
keep the same rates without it, by person and source, by account and partition, by
node and by filesystem, so a review over weeks reads small series. A job's own rates
stay for the retention (`prometheus_retention_time`, and `prometheus_retention_size`
whichever comes first: check that the size holds the review's weeks).

### Setting the levels

Grafana's **Shared filesystems** dashboard shows, by filesystem: each node's bytes and
the operations by kind, each node's mean operation time and the Storage Scale waiters,
the p50, p95, p99 and largest of the jobs', people's and nodes' rates at each moment,
each job's peak over the time range, each account and partition's mean, and who was
the largest while nodes were slow.

The I/O rule above judges the parallel filesystems a site names in `io_shared_filesystems`
as it judges a measured export, by one difference: their disks are their servers' own, so
what a person holds is a share of the filesystem's load, not of a disk's time. The share is
of its bytes or of its metadata operations, whichever is larger for that person
(`user_mount_measure:fs_share:judged`), their jobs on every node and their logins on every
host together, each measure counted only while the cluster's load is at
`prometheus_fs_min_bytes_per_second` or `prometheus_fs_min_meta_per_second`. It is counted for
each job and login by the kernel, so all of it is proven. A node is slow there
(`host_mount:fs_slow`) while its metadata operations but stats, which the client's cache mostly
answers at once, take `prometheus_fs_slow_ms` or more on average, or a Storage Scale thread
has waited `prometheus_fs_waiter_seconds`. All else is the one rule: `slurm_usage_report_io_share`,
`_io_slow_nodes`, the hours added up within the window, the largest jobs first until the
person is under the share, what they are told. A login's processes are ended on the host
under the export's disk alone, so on a parallel filesystem only jobs are cancelled.

After a week or two of the site's own load, before the rule's cancel is on:

1. On the dashboard, over the whole range, read the nodes' mean metadata time and the
   waiters at the moments people complained, and on a quiet day: set
   `prometheus_fs_slow_ms` and `prometheus_fs_waiter_seconds` between the two.
2. Read the largest people and jobs while nodes were slow. On a parallel filesystem somebody
   is past 30 % of its load most of the time (90 % of two weeks on one cluster of 28 nodes),
   so the share tells whom to look at and the slow nodes whether anybody waits: set
   `slurm_usage_report_io_slow_nodes` so that one node's trouble holds nobody.
3. Name the filesystems, deploy the monitoring and read `user_mount:disk_share:heavy` for a
   few days, then set `slurm_usage_report_io_cancel_after_hours`.

## NFS latency

`host_mount_operation:nfs_response_seconds:mean5m` is each node's mean wait for each
operation. NfsClientSlow warns when one node's READ or WRITE passes
`prometheus_nfs_client_slow_ms` (100 ms) for 15 minutes while the others' do not,
NfsServerSlow when two or more nodes' do for an hour; NfsClientStalled is critical
when `prometheus_nfs_client_stall_hosts` (2) nodes or more pass
`prometheus_nfs_client_stall_ms` (1 s) at once for 2 minutes (2-minute means of ten
requests or more): the server or its disk,
in a stall too short for the first. It keeps firing for 6 hours after the last stall
(the others for 15 minutes), so the stalls of one cause, hours apart, are one message.

Both alerts carry their evidence (the `evidence` annotation, worked out as the alert
fires): the three largest shares of the mount's disk time with each person's bytes a
second, largest jobs and login, whether any is at the rule's level (else the load is
several people's together), how busy the disk is, and how much unwritten page cache its
server holds (`mount:server_dirty_bytes:max`).

A server with much memory and a slow disk stalls its clients by itself: the kernel lets
a tenth of the memory fill with unwritten pages before it writes them out, and a fifth
before writers wait (`vm.dirty_background_ratio`, `vm.dirty_ratio`), so tens of GiB go
to the disk at once and nothing else is served meanwhile. `nfs_server_dirty_background_bytes`
and `nfs_server_dirty_bytes` (roles/nfs, unset by default) bound it in bytes instead,
sized by the disk: a few seconds of what it writes, and about four times that. Applied
at once by `playbooks/generic/nfs-server.yml`, which restarts nothing.

Grafana's **NFS and disks** dashboard shows them together: each node's NFS
traffic, latency and disk time, the share by person and who holds a slow disk, the
server's dirty page cache, the disk time by job and by login, logins'
I/Os, and for the disks under iocost whether it is on, how busy they are, their latency
and how long each slice waited for I/O. Set the time range across the moment iocost
turned on to compare before and after. **Storage by person** shows one person's.

The job counters are `rchar` and `wchar` of `/proc/<pid>/io` summed over the processes
under the job's cgroup (found by the cgroup structure, since Slurm 26.05 names the
directory by the job's SLUID; the `cgroup` label), with the job id Slurm gives them
(`scontrol listpids`, the `job_id` label; empty while Slurm does not say, counted by
`io_usage_job_unmapped`): page cache, pipes and sockets are in them,
so they rank the jobs on a busy node, they are not NFS bytes. A task that already exited
still counts: the kernel adds a reaped child's counts to its parent, and counts a
process takes with it when it leaves the job are kept.

## Caps on a cgroup's I/O: reads only

A cap on what a cgroup reads (`IOReadIOPSMax`, `IOReadBandwidthMax`, the block layer's
`io.max`) holds back one reader, as the per-user caps on a login node do
(`cluster_tools_user_slice_limits`) and the weekly scan's (`disk_quota_scan_read_iops`).
It can hold others too, where the capped process changes the filesystem: a call that has
opened a journal entry reads the metadata it lacks while it holds the entry (ext4's
`ext4_dirty_inode` starts one, then `ext4_get_inode_loc` waits for the inode's block;
Linux 6.8), and the block layer's throttle exempts no metadata read
(`blk_should_throtl`). A create, a removal or a moved access time is enough, and under
`lazytime` a directory's access time goes through the journal when its inode is dropped.
So the tools that walk large trees move no access time (`cluster_tools.cleanup`,
`open_dir`).
A cap on what it writes is refused (`roles/cluster_tools`, the filter
`systemd_write_throttles`). Buffered writes reach the disk later, as writeback charged
to the cgroup that dirtied the pages, and a journaling filesystem's commit waits for
that writeback (ext4's ordered mode; XFS and Btrfs hold their log the same way). With
the writeback held in the block layer, the journal waits, and every other write on the
filesystem waits behind the journal, on an NFS server each node's too; reads go on.
The kernel's cgroup-v2 guide names it under Writeback: a writeback that holds a shared
resource such as a journal entry "may lead to priority inversion". On a home server it
read as stalls of all writes for 5 s to 468 s with the disk half idle, 77 times in 3.5
days, 66 of them while one login wrote 50 or more a second into its cap of 150; under
the read caps alone, 1 in 250.

Writers are slowed where nothing is held, in their own `write` call, by the dirty
limits (above), and ended by the I/O rule. An I/O priority holds nothing
back either: mq-deadline reads only its class (the lowest best-effort level is
everyone's, and the idle class waits for a disk nobody else wants), `none` reads
nothing; so background units state none (`tests/background-priority`).

While a filesystem's journal waits, the evidence collector records on what
(`host_evidence_journal_wait_ratio{mountpoint, waits_on}`, and the NFS server threads
blocked with it, `host_evidence_nfsd_blocked{waits_on}`, and whose open transaction it
waited for, `host_evidence_journal_holder_ratio{user, process}`; roles/host_evidence), and the
NFS alerts say it in their evidence: a journal waiting on data writeback with the disk
not busy is a writeback something holds. `scripts/deepops/nfs_stalls.py` counts the
stalls under each condition and replays the I/O rule over any period, from Prometheus
alone (`--split` at the time of a change compares before and after).

## Measure the disk

The disk-time measure (and iocost, where it is on) charges each I/O what a cost model
says the device pays for it: the linear model of blk-iocost. `ctrl=auto`
gives a rotational disk the kernel's generic single-HDD model, which caps a RAID at a
fraction of what it does, and the kernel's own tools (`iocost_coef_gen.py`,
`resctl-bench`) write to the raw device, which destroys the filesystem on it. So the
model is measured through the filesystem, on a scratch file, as root on the server
(`filename=` in the job names the file; change it for a mount other than `/home`):

```bash
sudo apt-get install fio
sudo fio --output-format=json --output=/root/io-model-result.json scripts/deepops/io-model.fio
sudo rm /home/.io-model-test
```

It runs six patterns for a minute each (sequential and random, reads and writes) on a
64 GiB file with O_DIRECT. A quiet hour gives the tightest latency targets; a run on a
live cluster gives looser ones, which still work. Then:

```bash
scripts/deepops/io_model.py /root/io-model-result.json /home --command "<the fio command>"
```

prints the `io_fairness_models` entry, with when it was measured and how, to paste into
`config/group_vars/`. `model` is the linear cost model, which the measure reads; `qos`
asks iocost (where it is on) to keep 95 % of reads and writes within twice the
random-I/O p95 the run measured, scaling the model between 50 % and 150 % to do it.
The models are keyed by mount, for the whole cluster: the Prometheus host publishes
them for the rules, and roles/io_usage names the local disk under each on its NFS
server (`io_usage_device_mount`), which is how a login's I/O there is charged.

## iocost (optional, off by default)

`roles/io_fairness` (`slurm_enable_io_fairness`, default false) turns on the kernel's
iocost controller for the disks behind the NFS server's mounts, so that disk time is
shared by cgroup weight: system services first (`system.slice`, IOWeight 100), people's
logins on the server after them (`user.slice`, 50), each person equal inside it.

What it cannot do decides whether it is worth turning on:

- iocost never throttles I/O issued from the root cgroup. The NFS server's threads
  (`nfsd`) run there, so what NFS clients send is never held back: it cannot share an
  export between the jobs of different people, which is most of the load on a busy
  export. It shares only the server's own logins against its services.
- It acts only when the disk misses its latency targets (`qos`: twice the random-I/O
  p95 measured). A disk whose reads and writes stay far below them, as a hard-disk RAID
  under ordinary load does at a few tens of milliseconds, is never throttled at all.

So on a cluster where the NFS server's disks keep well within their targets it does
almost nothing, and the disk-time measure and the rule above are what attribute and
bound the load. Turn it on where logins on the NFS server itself saturate its disk
past the targets. Turned off (or never on), the component is absent: each disk gets the
kernel's own model back and the slice weights go; `io_fairness_models` stays, as the
measure's model.

### Turn it on

1. Set `slurm_enable_io_fairness: true` and the models, with `io_fairness_enable: false`,
   and run `playbooks/slurm-cluster/io-fairness.yml`. The model and targets are
   written with iocost off; `sudo /usr/local/sbin/io-fairness show /etc/io-fairness.json`
   shows what the kernel holds.
2. Set `io_fairness_enable: true` and run it again. `io_fairness_enabled{mount}` on the
   host says it is on; `/sys/fs/cgroup/<slice>/io.stat` shows each slice's I/O and
   `io.pressure` how long its tasks waited for the disk.

`slurm_enable_io_fairness: false` turns iocost off, gives each disk back the kernel's
model and removes the slice weights. The model is written again at every boot
(`io-fairness.service`), resolving each mount to its whole disk then.

With iocost on, each NFS server (`slurm-nfs`) sets the models of the mounts it exports itself
(`nfs_exports`), since the same path on another server is an NFS mount of the first.
A server with no measured export has nothing to share and goes without the component;
the deploy names its unmeasured exports.
