# Shared storage load and I/O sharing

The disk behind an NFS export is shared by every job and every login. This page covers
how its load is measured and attributed (disk time, by person: the I/O notice, `usage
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
time below is worked out for NFS exports alone: a site on Storage Scale collects these
first and sets its limits from what it measured.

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

## The I/O rule: notice and cancel

A person holds a measured disk (`user_mount:disk_share:heavy`) while their share over
the last 15 minutes is `slurm_usage_report_io_share` (0.4; the Prometheus host
publishes it as `deepops_io_heavy_share`) or more and `slurm_usage_report_io_slow_nodes` clients of that export (1 by default)
were slow at once in those minutes (`host_mount_operation:nfs_response_seconds:slow`,
the judgement `NfsClientSlow` fires on). The symptom, not the disk's own figures, decides: a disk
that keeps up (its write cache on) holds nobody however much one person writes. That
state has one name in every text, "I/O 과다 점유" (`vocab.IO_OVER`, the glossary's;
owner 2026-12-05), and every text says it in figures, from one place
(`io_report.over_words`, `measures`): the share and the response time past which a node
is slow (the alert's own threshold, `prometheus_nfs_client_slow_ms`, read from
Prometheus as `deepops_nfs_client_slow_seconds`: "응답 시간 0.1초 초과", never "slow"
alone). The user docs state the rest from the site facts (`rules.figures`): the minutes
the state is judged over, the minutes a response is averaged over, and the share under
which a job is never cancelled. The rule's steps count how long that held within the last
`slurm_usage_report_io_cancel_window_hours` (3), added up, by
`slurm-usage-report-io.timer` (every 5 minutes), for the people who hold the disk now:

- One DM (`io_report.dm_text`): the time held, the two measures of the state (their
  share against the level, the nodes slow), and their sources, each job and each node's
  logins with its share, the largest first (`io_report.parts`); at once and then by the
  resource tier of `slurm_usage_report_notice_repeat_hours` (1 hour) while it lasts. It
  goes at `slurm_usage_report_io_minutes` (15) of it while the cancel is off; with the
  cancel on it goes at the warning's step instead,
  `slurm_usage_report_io_cancel_warn_hours` ahead of the cancel
  (`io_report.notice_seconds`), and says the cancel too: the time held it comes at, the
  clock time that is if they keep holding the disk, and the jobs. The DM lists no
  condition: the cancel's guards below only ever spare a job, and a list of them read
  as too many conditions (owner 2026-12-05); the user docs' rule page states them. A
  notice, then a warning, then the cancel within one hour was a
  message too many (owner 2026-12-04). The day message's hourly line names the people
  told with their shares; a disk busy `slurm_usage_report_io_busy` (0.9) or more with
  nobody holding it is said there without a name. Nothing goes to the administrators'
  channel (decision 12).
- `slurm_usage_report_io_cancel_after_hours` (0, never) of it: their jobs on that mount
  are cancelled, the largest first until what is left of their share is under the
  level, and only jobs that are a material part of it (`io_report.targets`,
  `MATERIAL`: a fifth of the level each). The DM above is the warning: the cancel
  comes `slurm_usage_report_io_cancel_warn_hours` (1) after it at the earliest, only
  while they hold the disk. A DM that could not be delivered counts from its first
  attempt and is tried again at each run until the cancel. They
  are told once the jobs went (`io_report.cancelled_text`: what went and the share they
  are left with), in place of the notice's repeat; each job is marked first like the idle cancel
  (`vocab.RULE_CANCEL_MARK`, so no end mail of its own) and checked to be still the
  person's (an id Slurm reused names another job), and the hour's record names it with
  the other cancellations. The run cancels before it sends any DM, and each cancel is a
  line in its journal.

  Where the cluster tells nobody (`cluster_person_notices` false: `cluster_notify_medium`
  none, or no bot token) no DM goes, before or after: the jobs go once the person has
  held the disk `slurm_usage_report_io_cancel_after_hours`, added up within the window
  (at most `slurm_usage_report_io_cancel_window_hours`), and the warning hours are not
  read. The published policy page is the notice; what a DM would have said is in the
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
  Otherwise the person is still told their share and sources, the cancel neither warns
  of nor takes that job, and `IoCancelUnproven` tells the administrators with the
  figures. Where job cgroups have no `io.stat` (Slurm enables the io controller for jobs
  only with `EnableExtraControllers=io` in `cgroup.conf`) a cold read of a local disk
  counts as a fetch too: the guard then catches what the page cache served, not what a
  local disk read for the first time (`io_usage_job_local_unmeasured`).
- Login processes are sources like jobs (owner 2026-12-05: a rule that only told the
  people who load the disk from a login taught them to). On the node the report runs
  on, where those logins are counted (the NFS server that is also the login node), the
  report names the processes behind a holder's logins (`usage_report.name_logins`,
  `cluster_tools.login_procs`), lists them among the sources, and at the cancel's step
  ends the largest like a job: SIGTERM, SIGKILL ten seconds later, through a pidfd
  after checking it is still that process, that person's, in their user slice and in
  no job; one still there ten seconds after SIGKILL (a process waiting on the disk takes
  no signal until that wait ends) is not counted as ended and the run fails saying so. The leader of a session on a terminal (a login shell, a tmux pane's shell)
  and what a session stands on (sshd, a tmux server or client, a screen server,
  `systemd --user`, the VS Code CLI `code-*`, by the process's name; the editor's server,
  a `node` whose executable lies in `~/.vscode-server` or `~/.vscode-server-insiders`, by
  that path) are never ended: ending one ends the person's session, and the bytes of the
  commands it ran are in its count. What the editor starts (a terminal's shell, its
  search) runs its own program and is judged as any other. A person who means to can put either on a
  process; the rule then still tells them, and names none. What the report cannot name
  stays a source that is told and never cancelled, and the login node's per-user
  limits bound it (`cluster_tools_user_slice_limits`).

  What a process's part is, is an estimate, and the texts leave how to the docs. The
  kernel counts a login's I/O per disk only for the whole user slice (`io.stat`); a
  process's own count (`/proc/<pid>/io` `read_bytes`, `write_bytes`) is of every disk
  together. So the estimate is held to what is known of the mount's own disk
  (`login_procs.devices`): only a process that works in a directory of the mount's
  filesystem or has a file of it open at the sample can be named; the whole is what
  the user's slice moved on that disk between two runs, and where it moved nothing
  nobody is named; a process weighs its bytes, at most what the slice moved there.
  Where a figure behind the parts was not read (the slice's `io.stat`, or a process's
  `/proc/<pid>/io`), the processes are still listed, but none is warned of or ended,
  and the run fails saying so.
  Between two processes that both hold files on the mount, one that moved its bytes
  on another disk still weighs as much as the slice moved on this one, and a process
  that opened and closed its files between two runs is not seen. A reaped child's
  bytes move into its parent's, so a loop of short commands shows as the script
  running it, and as nothing where an interactive shell runs it. A login on another
  node than the report's is not named: run the report on the node whose logins are
  measured, or that login is told only.

- Each kind of source has its own mode: `slurm_usage_report_io_cancel_jobs` and
  `slurm_usage_report_io_end_processes`, `enforce` (the default) or `report`
  (`cluster_tools.enforcement`, the switch the scratch and shared data cleanups use
  too; the function that cancels refuses on anything but `enforce`). On
  `report` the rule works everything out and acts on nothing of that kind: the
  person's DM names what the cancel would take under a line that says it is not in
  force (`io_report.report_lines`, no time of a cancel that will not come), nothing is
  cancelled or ended, the hour's public record holds nothing of it, and the
  administrators' channel gets the day's list at the first run of the next day (what
  it would have cancelled, whose, when and its share). `usage io` and the docs' data
  say which kind is on report. A way to watch a new cancel on the site's own load
  before it acts: set a kind to `report`, read a week of lists, then enforce.

Both cancels take the same steps (`cluster_tools.ladder`): the idle cancel counts from
when its condition began, this one the time its condition held, added up. `usage io`
shows a person's share and time held on each disk against these levels; preview what
the notice would say with
`sudo /usr/local/libexec/slurm-usage-report --io --to <your Slack member ID>`.

Why by person and added up (2026-12-04): judged one job at a time, a person at 57 % of
the disk over several jobs (the largest 37 %) passed a 40 % level, and a clock that
began again whenever the clients were fast for 15 minutes never reached two hours in an
afternoon of stalls that came and went. Judged per node, as before 2026-12-01, the
notice missed one person's jobs reading 1.1 GB/s from five nodes (each node under the
share) and a login scanning small files at 5 MB/s with most of the disk's I/Os; and it
told the users of a hot node's top three jobs however little theirs was.

To choose the levels, replay them over what Prometheus kept: count, per person, the
5-minute samples where the 15-minute mean of `user_mount:disk_share:ratio5m` is at the
level while `mount:nfs_slow_hosts:count` was at `slurm_usage_report_io_slow_nodes` or more,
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
job (a process outside Slurm) is their own source, `Slurm 잡 밖 프로세스`, told and never
cancelled.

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

Grafana's **Storage / NFS and disks** dashboard shows them together: each node's NFS
traffic, latency and disk time, the share by person and who holds a slow disk, the
server's dirty page cache, the disk time by job and by login, logins'
I/Os, and for the disks under iocost whether it is on, how busy they are, their latency
and how long each slice waited for I/O. Set the time range across the moment iocost
turned on to compare before and after. **Storage / per person** shows one person's.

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
limits (above), and told and ended by the I/O rule. An I/O priority holds nothing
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
almost nothing, and the disk-time measure and the notice above are what attribute and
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
