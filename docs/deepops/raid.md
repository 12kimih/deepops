# Hardware RAID controller: health and policy

`roles/raid_metrics` reads a Broadcom MegaRAID controller (the SAS3908 family and its
kin) with Broadcom's `storcli64` every 5 minutes and writes what it says as
node_exporter metrics. Linux sees each virtual drive as one disk, so neither the md
rules nor the disk metrics can tell a degraded array, a failing drive, or a cache that
fell back to write-through. A controller without a working CacheVault writes every
block straight to the drives: a parity array on HDDs then writes slowly, and an NFS
server on it stalls its clients.

Two components, each switched on in the `host_vars` of each host with such a
controller (a deploy warns of a host that has one and does not watch it):

| Component | Switch | Playbook | Does |
|---|---|---|---|
| `raid_metrics` | `slurm_enable_raid_metrics` | `playbooks/generic/raid-metrics.yml` | the controller's health as metrics and alerts |
| `raid_policy` | `slurm_enable_raid_policy` | `playbooks/generic/raid-policy.yml` | each virtual drive at its declared cache policy, the background checks as declared |

Both refuse a host without `raid_storcli` (`roles/raid_defaults`, default
`/opt/MegaRAID/storcli/storcli64`): no repository carries storcli, so the site pins
Broadcom's package in `software_vendor_packages` (`playbooks/generic/software.yml`). A
Dell PERC is read with Dell's build of it, PERCCLI, the same commands and answers: its
Linux tarball holds the rpm (and a deb), which installs
`/opt/MegaRAID/perccli/perccli64`, the host's `raid_storcli` then.
storcli writes `storcli.log` where it runs; the tools run it in a throwaway directory.

## What it reports

`cluster_tools.raid_metrics` lists each series. Per controller: its status, ROC
temperature, cache size, whether a CacheVault or BBU is present (and what the site
declares of it), and of the patrol read and the consistency check each: whether one
runs, its mode, the controller's count of completed runs and its next start. Per virtual
drive: its state, its current cache policy (read, write, I/O) with
the configured write policy and the OS device. Per drive: its state and storcli path
(`/c0/e252/s3`, `/c0/s3` without an enclosure), media and other error counts,
predictive failures and the drive's own SMART alert. A field storcli does not report is
left out, never guessed.

## Alerts (roles/prometheus rules raid-metrics.yml)

| Alert | Severity | When |
|---|---|---|
| `RaidControllerNotOptimal` | critical | the controller's status is not Optimal |
| `RaidVirtualDriveDegraded` | critical | a virtual drive is not Optl (degraded, rebuilding, offline) |
| `RaidDriveFailed` | critical | a drive is Offln, UBad, UBUnsp or Failed |
| `RaidDriveErrors` | warning | new media errors in a day, a predicted failure, or a SMART alert |
| `RaidCacheUnprotected` | warning | no CacheVault and no BBU, on a controller not declared to have none: WB drives write through |
| `RaidWriteBackUnprotected` | warning | a virtual drive writes back (AWB) with no CacheVault and no BBU, whatever is declared |
| `RaidCacheProtectionUndeclared` | warning | a CacheVault or BBU on a controller declared to have none |
| `RaidPatrolReadOverdue`, `RaidConsistencyCheckOverdue` | warning | none completed within the declared days |
| `RaidBackgroundChecksTogether` | warning | a patrol read and a consistency check have run together for 6 hours |
| `RaidPatrolReadLeftPaused` | warning | the patrol read paused for an hour with no consistency check running |
| `RaidVirtualDriveWriteThrough` | warning | a protected cache, yet a virtual drive writes through |
| `RaidControllerHot` | warning | the ROC above 95 C for 15 minutes |
| `RaidMetricsStale`, `RaidMetricsNeverReported` | warning | storcli has not answered for 30 minutes |

Each alert's text names the storcli command that shows more and the fix.

### What the site declares (roles/raid_defaults)

`raid_cache_protection` says whether the host's controller has a CacheVault or BBU:
true unless said. A controller that has none and will get none declares `false` in its
host's variables. Its drives write through (WB falls back by itself, AWB stays
refused), that absence alerts no one, and a module that appears is told
(`RaidCacheProtectionUndeclared`) so the declaration follows the hardware. The alert is
on the difference between the declared and the measured state, never a silence with a
date: an accepted state is said once, in the config.

`raid_patrol_read_days` and `raid_consistency_check_days` (30 each, 0 for never asked)
are the days within which each must complete. The patrol read finds a drive's
unreadable sectors while the array can still rewrite them; the consistency check finds
a stripe whose parity went wrong, as a power cut during a write leaves it where the
cache has no protection. In a parity array with no spare drive, what neither found is
met during a rebuild, when a second error loses the array. The controller keeps no date
of its last run, so the collector notes when its count of completed runs last rose
(kept under `deepops_state_dir`), and before the first one, or while the controller says
no count, counts from when it began to watch. These alerts say a schedule is not being kept; `roles/raid_policy` sets one when
declared (below).

The collector also exports each check's period (`raid_patrol_read_delay_hours`,
`raid_consistency_check_delay_hours`), whether it is paused, the drives a running patrol
read has done (`raid_patrol_read_drives_done`: the StorCLI guide reads "Active 1" as one
drive completed), the background rates (`raid_patrol_read_rate_percent`,
`raid_consistency_check_rate_percent`, `raid_background_init_rate_percent`,
`raid_rebuild_rate_percent`) and each virtual drive's running consistency check or
background initialization with its progress (`raid_vd_operation_active`,
`raid_vd_operation_progress_ratio`). A part answered without what the parsers read is
`raid_metrics_part_unread{part}` 1 and `RaidMetricsPartUnread`, never a made-up value.

### Patrol read and consistency check (roles/raid_policy)

Undeclared (`{}`, the default), the controller keeps its own schedule and rates. A host
declares them in its variables:

```yaml
raid_patrol_read: {mode: auto, delay_hours: 336, start: "2026/12/13 03"}
raid_consistency_check: {mode: seq, delay_hours: 336, start: "2026/12/20 03"}
# rate: a percent on either, at most raid_policy_rate_max (30)
```

`mode` is the StorCLI guide's: a patrol read `auto` (scheduled), `manual` or `off`; a
consistency check `seq` (one virtual drive at a time), `conc` (all at once: the guide,
"The concurrent mode slows I/O processing") or `off`. `delay_hours` is the time between
scheduled runs, `start` the first (the controller's clock). With both on they share one
period and their starts are at least `raid_policy_check_gap_hours` (72) apart both ways
round, so neither's scheduled start falls beside the other's; a run that outlasts the gap
still overlaps (the next section keeps the runs themselves apart). A start is set when the mode
or the period changes and never compared after (the controller moves its next start).
The commands: `set patrolread=on mode=auto`, `set patrolread delay=<h>`, `set patrolread
starttime=<yyyy/mm/dd hh>`, `set cc=seq delay=<h> starttime=<yyyy/mm/dd hh>`, and for
the rates `set prrate=<n>` and `set ccrate=<n>`. A row of `show patrolread`, `show
cc` or a rate that is not read as expected stops `raid-policy` (no setting is guessed).

### One check at a time

A start kept apart says nothing about a run that takes longer than the gap: a check gives
way to the host's own I/O, so on a large array in use it can take days or weeks. With

```yaml
raid_policy_one_check_at_a_time: true   # default false
```

`raid-one-check.timer` looks at what runs every 5 minutes (`raid-policy one-check`): while
a consistency check runs, scheduled or started by hand, a running patrol read is paused;
once none runs, a paused one is resumed. It keeps no state of its own, so it acts on
whatever runs when it is turned on and after a reboot. The patrol read is the one that
yields: the MegaRAID guide says it "starts only when the controller is idle for a defined
period of time and no other background tasks are active", so the overlap is a check
starting beside a patrol read, and a check reads every stripe of the redundant virtual
drives itself. It is paused, never stopped: a resumed one goes on "from the point where it
was suspended last" (MegaRAID Storage Manager help), and a stopped one cannot be resumed.

- A pause or resume that storcli refuses, or that does not show in `show patrolread`
  within a minute, or a state not read as expected, fails `raid-one-check.service`
  (`HostSystemdUnitFailed`); an unread state changes nothing. A stopped timer is
  `HostServiceStopped`.
- Turning the setting off, or `raid_policy_state: absent`, stops the timer and resumes a
  paused patrol read before the units go. `RaidPatrolReadLeftPaused` says when one stays
  paused anyway.
- A patrol read paused by hand is resumed too.
- Checks that fill the whole period leave the patrol read no time: `RaidPatrolReadOverdue`
  says so. Lengthen `delay_hours` of both, or turn the patrol read off.

Broadcom's guides do not say what a scheduled start does to a paused patrol read, whether
a pause or its position survives a reboot, or what a scheduled start does while the last
run still goes on. Whatever the controller does, the next look acts on the state it finds.

## The cache policy (roles/raid_policy)

A virtual drive keeps the policy it was created with until someone sets another. The
policy is declared instead, and a deploy sets what differs and nothing else
(`raid-policy check|apply /etc/cluster-tools/raid-policy.json`):

```yaml
raid_policy_vd:            # every virtual drive; a setting left out is left as it is
  write: WB                # WB or WT; AWB is refused
  # read: RA               # RA or NoRA
  # io: direct             # direct or cached
  disk_cache: "off"        # on, off or default; here it is said of hard disks only
raid_policy_vds:           # one drive's own, by number or OS device
  /dev/sdb: {disk_cache: default}
```

`write` is the policy the drive is set to; the controller follows it only while the
cache is protected. `Cache When BBU Bad` is off by default: without a healthy CacheVault
(or BBU) a WB drive writes through, and writes back once the CacheVault is charged, with
nothing to run. So WB is safe before the CacheVault is in, and is the default. Always
write-back (`AWB`) writes back without protection: a power loss drops what the cache
held, and with it the filesystem's consistency. The tool refuses it.

`disk_cache` is the drives' own volatile write cache, which neither the CacheVault nor the
controller protects. Broadcom leaves it to the drive (`default`, on for a hard disk); a
drive with no power-loss protection loses what it holds at a power cut, with the controller
already told the write was done. A write-through virtual drive is not safe from it: the
controller reports it as uncached (`cat /sys/block/sdX/queue/write_cache` says `write
through`), so the kernel asks for no flush, and the filesystem's journal rests on writes
that may never have reached the platters. One such cut left an ext4 filesystem of 204 TiB
with a block bitmap older than its journal said; it went read-only 17 seconds after it was
mounted, and its check took 87 minutes. So off is the default on every virtual drive of hard
disks. Measured on three parity arrays without a CacheVault (2026-12): direct writes of
1 MiB go at about half the speed (54 to 27 MB/s), ordinary ones, which the page cache
gathers, as fast as before (260 to 350 MB/s either way), a small write with its fsync
between a third faster and, on a busy array, nearly twice as slow. A CacheVault gives the direct
writes back. `RaidDriveCacheUnprotected` tells where the caches are on.

The `disk_cache` of `raid_policy_vd` is not said of an SSD's virtual drive: nothing tells
whether the SSD has power-loss protection (its data sheet does), and a controller may refuse
the setting (SMC3108: `SSD Physical drive is present`), so the policy could never be held
there. `raid_policy_vds` names such a drive where its controller takes it. An SSD without
power-loss protection behind a RAID controller stays at risk: give the system disk one that
has it, or attach it directly, where the kernel asks it for its flushes.

The fix for `RaidCacheUnprotected` is the controller's CacheVault module (supercapacitor
and flash), installed while the host is off; the WB drives then write back on their own.
Where no module will be installed, declare it (`raid_cache_protection: false`).
