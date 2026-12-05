# Hardware RAID controller: health and policy

`roles/raid_metrics` reads a Broadcom MegaRAID controller (the SAS3908 family and its
kin) with Broadcom's `storcli64` every 5 minutes and writes what it says as
node_exporter metrics. Linux sees each virtual drive as one disk, so neither the md
rules nor the disk metrics can tell a degraded array, a failing drive, or a cache that
fell back to write-through. A controller without a working CacheVault writes every
block straight to the drives: a parity array on HDDs then writes slowly, and an NFS
server on it stalls its clients.

Two components, each switched on in the `host_vars` of each host with such a
controller:

| Component | Switch | Playbook | Does |
|---|---|---|---|
| `raid_metrics` | `slurm_enable_raid_metrics` | `playbooks/generic/raid-metrics.yml` | the controller's health as metrics and alerts |
| `raid_policy` | `slurm_enable_raid_policy` | `playbooks/generic/raid-policy.yml` | each virtual drive at its declared cache policy |

Both refuse a host without `raid_storcli` (`roles/raid_defaults`, default
`/opt/MegaRAID/storcli/storcli64`): no repository carries storcli, so the site pins
Broadcom's package in `software_vendor_debs` (`playbooks/generic/software.yml`).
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
| `RaidCacheUnprotected` | warning | no CacheVault and no BBU, on a controller not declared to have none: every virtual drive writes through |
| `RaidCacheProtectionUndeclared` | warning | a CacheVault or BBU on a controller declared to have none |
| `RaidPatrolReadOverdue`, `RaidConsistencyCheckOverdue` | warning | none completed within the declared days |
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
(kept under `deepops_state_dir`), and before the first one counts from when it began to
watch. The controller's own schedule stays the controller's: these alerts say it is not
keeping one, they do not set it.

## The cache policy (roles/raid_policy)

A virtual drive keeps the policy it was created with until someone sets another. The
policy is declared instead, and a deploy sets what differs and nothing else
(`raid-policy check|apply /etc/cluster-tools/raid-policy.json`):

```yaml
raid_policy_vd:            # every virtual drive; a setting left out is left as it is
  write: WB                # WB or WT; AWB is refused
  # read: RA               # RA or NoRA
  # io: direct             # direct or cached
  # disk_cache: off        # on, off or default
raid_policy_vds:           # one drive's own, by number or OS device
  /dev/sdb: {disk_cache: off}
```

`write` is the policy the drive is set to; the controller follows it only while the
cache is protected. `Cache When BBU Bad` is off by default: without a healthy CacheVault
(or BBU) a WB drive writes through, and writes back once the CacheVault is charged, with
nothing to run. So WB is safe before the CacheVault is in, and is the default. Always
write-back (`AWB`) writes back without protection: a power loss drops what the cache
held, and with it the filesystem's consistency. The tool refuses it.

`disk_cache` is the drives' own volatile write cache, which neither the CacheVault nor
the controller protects. Broadcom leaves it to the drive (`default`); a drive with no
power-loss protection loses what it holds at a power cut, with the controller already
told the write was done. Off is the safe choice where the controller writes back (the
controller cache then does what the drives' would); with a write-through drive and no
controller cache, off costs a parity array much of its write speed. A setting left out
is left as the drive has it.

The fix for `RaidCacheUnprotected` is the controller's CacheVault module (supercapacitor
and flash), installed while the host is off; the WB drives then write back on their own.
Where no module will be installed, declare it (`raid_cache_protection: false`).
