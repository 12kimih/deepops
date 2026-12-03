# Hardware RAID controller health

`roles/raid_metrics` reads a Broadcom MegaRAID controller (the SAS3908 family and its
kin) with Broadcom's `storcli64` every 5 minutes and writes what it says as
node_exporter metrics. Linux sees each virtual drive as one disk, so neither the md
rules nor the disk metrics can tell a degraded array, a failing drive, or a cache that
fell back to write-through. A controller without a working CacheVault writes every
block straight to the drives: a parity array on HDDs then writes slowly, and an NFS
server on it stalls its clients.

Switch: `slurm_enable_raid_metrics` (component `raid_metrics`), set in the `host_vars`
of each host with such a controller. Playbook: `playbooks/generic/raid-metrics.yml`.
The deploy refuses a host without `raid_metrics_storcli` (default
`/opt/MegaRAID/storcli/storcli64`): no repository carries storcli, so the site pins
Broadcom's package in `software_vendor_debs` (`playbooks/generic/software.yml`).

## What it reports

`cluster_tools.raid_metrics` lists each series. Per controller: its status, ROC
temperature, cache size, whether a CacheVault or BBU is present, and a running patrol
read. Per virtual drive: its state, its current cache policy (read, write, I/O) with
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
| `RaidCacheUnprotected` | warning | no CacheVault and no BBU: every virtual drive writes through |
| `RaidVirtualDriveWriteThrough` | warning | a protected cache, yet a virtual drive writes through |
| `RaidControllerHot` | warning | the ROC above 95 C for 15 minutes |
| `RaidMetricsStale`, `RaidMetricsNeverReported` | warning | storcli has not answered for 30 minutes |

Each alert's text names the storcli command that shows more and the fix. A patrol
read is reported, not alerted: the controller runs it on its own schedule and pauses it
under load.

## The write cache

`Cache When BBU Bad` is off by default: without a healthy CacheVault the controller
writes through, whatever the virtual drive's configured policy. The fix is the
controller's CacheVault module (supercapacitor and flash), installed while the host is
off; then `storcli64 /c0/vall set wrcache=wb`. Forcing write-back without one
(`wrcache=awb`) loses what the cache held at a power loss, and with it the
filesystem's consistency: only behind a UPS that shuts the host down cleanly.
