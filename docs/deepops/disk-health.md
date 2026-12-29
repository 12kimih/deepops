# Disk health: wear and failing disks

`roles/disk_metrics` asks every disk of a host how it is, with `smartctl` (SMART) every 15
minutes, and writes the answers as node_exporter metrics. A disk judges itself, counts what it
could not read and, if it is an SSD, estimates how much of its life it has used. It tells
nobody unless it is asked: an SSD that had written seven times what it is made for said so for
months before anyone looked.

It is on wherever `software_disk_tools` installs `smartmontools`, which is every host but a
virtual machine (`slurm_enable_disk_metrics`, `server_enable_disk_metrics`,
`playbooks/generic/disk-metrics.yml`). `smartmontools`' own daemon stays off: it mails root,
and the alerts are Prometheus's.

`cluster_tools.disk_metrics` lists each series. What a disk does not report is left out, never
guessed. The drives behind a hardware RAID controller are asked through the controller where
that is watched ([Hardware RAID controller](raid.md)), and with `smartctl` where it is not: an
alert then names one as `bus/0 -d megaraid,3`, which is how `smartctl` takes it.

## Alerts (roles/prometheus rules disk-metrics.yml)

| Alert | Severity | When |
|---|---|---|
| `DiskFailing` | critical | the disk says it fails, has used up its reserve or takes no more writes |
| `DiskWornOut` | warning | an SSD has used 90 % of its rated life |
| `DiskErrors` | warning | new data a disk could not read in a day, or sectors it cannot read now |
| `DiskNotAnswering` | warning | a disk has not answered `smartctl` for an hour |
| `DiskMetricsStale`, `DiskMetricsNeverReported` | warning | the disks are not checked |

An SSD past its rated life calls itself failing (NVMe's critical warning "reliability
degraded") although it still holds what it is given. That one is `DiskWornOut`: order a new
disk and replace it at the next maintenance. Rated life is the writing its maker answers for,
not the day it dies, so do not wait for that day either.

## What wears an SSD

An SSD takes a set amount of writing, its TBW. A data-centre SSD takes several times more than
a consumer one of the same size. To see what a disk is given a day:

```promql
increase(disk_health_written_bytes[1d])
```

A cache on a local SSD writes everything it takes in, so compare that figure with the TBW
before turning one on.
