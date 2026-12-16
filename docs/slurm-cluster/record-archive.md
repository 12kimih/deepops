# Record archive

Prometheus deletes its oldest metrics once they pass `prometheus_retention_time` or
`prometheus_retention_size`, the log server deletes the hosts' logs after
`rsyslog_log_retention_days`, and slurmdbd takes job records out of its database after
`slurm_db_keep_months`. The record archive (`roles/record_archive`,
`cluster_tools.record_archive`) compresses each of them into one directory of a larger disk
first and keeps them for good.

## Turn it on

```yaml
slurm_enable_record_archive: true
record_archive_dir: /data/admin/records   # root's alone, mode 0700
```

Deploy `playbooks/slurm-cluster/record-archive.yml`. It runs on each host that keeps some of
the records (the `[slurm-metric]` hosts and the first controller), every night
(`record_archive_schedule`), at the lowest CPU and disk priority.

## What it keeps

| Folder | From | When |
|---|---|---|
| `metrics/` | Prometheus' finished blocks, one `<first day>_<last day>_<block>.tar.gz` each | `record_archive_metrics_age_days` (31) after their last sample |
| `logs/` | The log server's files, `<host>/<day>/syslog.log.gz` | `record_archive_logs_age_days` (2) after their last line |
| `accounting/` | The archive files slurmdbd writes as it purges (`slurm_db_archive_dir`) | `record_archive_accounting_age_days` (1) later |

Prometheus merges its blocks into larger ones while they are young, up to a tenth of its
retention and never more than 31 days, so a block is kept only once it cannot change. A
retention shorter than 31 days needs a smaller `record_archive_metrics_age_days`, past that
tenth.

Each copy is read back whole and compared before it takes its name, and nothing is deleted:
not at the source, whose own retention goes on, and not in the archive, whose size is yours
to watch. On a filesystem that is not mounted the run fails, and `HostSystemdUnitFailed`
says so. Metrics already compressed shrink to about half; a cluster of 30 hosts takes a few
hundred GB a year.

## Read it back

- **Metrics**: unpack the blocks of the days into an empty directory and start a Prometheus
  of the same version on it, then point a Grafana data source or `promtool query` at it:

  ```bash
  mkdir /scratch/old && for b in /data/admin/records/metrics/2027-01-*.tar.gz; do tar -xzf "$b" -C /scratch/old; done
  prometheus --config.file=/dev/null --storage.tsdb.path=/scratch/old \
    --storage.tsdb.retention.time=100y --web.listen-address=127.0.0.1:9099
  ```

- **Logs**: `zgrep` over the files.
- **Job records**: unpack the file and load it with `sacctmgr archive load file=<path>`; the
  next purge takes it out again.
