"""Shared filesystems: what each job, person, account and node asks of the network and
parallel filesystems (roles/fs_usage), how long the operations take, and who was the
largest while the filesystem kept its clients waiting: the figures a site sets the I/O
rule's levels for a parallel filesystem from (roles/prometheus rules fs-usage.yml).

Distributions are across the sources at each moment (p50, p95, p99 and the largest of
the jobs, people or nodes then), and over the time range in the tables (each job's
peak): pick a range of a week or two to read the levels from.
"""

from grafana import dashboard, host_links, job_links, label_variable, query, row, table, timeseries

PATH = "src/dashboards/shared-filesystems.json"
MOUNT = 'mountpoint=~"$mountpoint"'
META = f'{MOUNT}, op!~"read|write"'
# Each job's, person's and node's metadata operations and bytes a second.
JOB_META = f"sum by (job_id, user, account, partition, mountpoint) (job_mount_op:fs_ops:rate5m{{{META}}})"
JOB_BYTES = (
    f"sum by (job_id, user, account, partition, mountpoint) (job_mount_direction:fs_bytes:rate5m{{{MOUNT}}})"
)
USER_META = f"sum by (user, mountpoint) (user_source_mount_op:fs_ops:rate5m{{{META}}})"
USER_BYTES = f"sum by (user, mountpoint) (user_source_mount_direction:fs_bytes:rate5m{{{MOUNT}}})"
HOST_META = f"sum by (host, mountpoint) (host_mount_op:fs_ops:rate5m{{{META}}})"
HOST_BYTES = f"sum by (host, mountpoint) (host_mount_direction:fs_bytes:rate5m{{{MOUNT}}})"
STATS = (("0.5", "p50"), ("0.95", "p95"), ("0.99", "p99"))


def spread(title, expr, unit, description):
    """The p50, p95, p99 and largest of EXPR's sources at each moment, by filesystem."""
    queries = [
        query(f"quantile by (mountpoint) ({q}, {expr})", f"{name} {{{{mountpoint}}}}") for q, name in STATS
    ]
    queries.append(query(f"max by (mountpoint) ({expr})", "max {{mountpoint}}"))
    return timeseries(
        title, queries, unit=unit, legend="table", calcs=("max", "mean"), description=description
    )


def peaks(title, expr, unit, description):
    """Each job's peak of EXPR over the time range, the largest first."""
    return table(
        title,
        f"topk(50, max_over_time(({expr})[$__range:5m]))",
        ["job_id", "user", "account", "partition", "mountpoint", "Peak"],
        w=12,
        sort="Peak",
        value=("Peak", unit, None),
        description=description,
        links={"job_id": job_links("${__value.raw}")},
    )


def build():
    panels = [
        row("Load on each filesystem"),
        timeseries(
            "Bytes a second by node",
            [
                query(
                    f"sum by (host, direction) (host_mount_direction:fs_bytes:rate5m{{{MOUNT}}})",
                    "{{host}} {{direction}}",
                )
            ],
            unit="Bps",
            stack=True,
            legend="table",
            calcs=("max", "mean"),
            description="What each node's processes read and wrote on the filesystem (the VFS: client cache hits "
            "included; io_uring, AIO and mmap not seen).",
            links=host_links("${__field.labels.host}"),
        ),
        timeseries(
            "Operations a second by kind",
            [query(f"sum by (op) (mount_op:fs_ops:rate5m{{{MOUNT}}})", "{{op}}")],
            stack=True,
            legend="table",
            calcs=("max", "mean"),
            description="Every node's operations together: reads, writes, opens, closes, getattrs (stat), readdirs, "
            "lookups (dentry cache misses), creates, removes, renames, setattrs, fsyncs.",
        ),
        timeseries(
            "Mean operation time by node",
            [
                query(f"host_mount:fs_meta_seconds:mean5m{{{MOUNT}}}", "metadata {{host}}"),
                query(f'host_mount_op:fs_op_seconds:mean5m{{{MOUNT}, op=~"read|write"}}', "{{op}} {{host}}"),
            ],
            unit="s",
            legend="table",
            calcs=("max", "mean"),
            description="How long an operation took on each node, on average: the metadata operations but stats "
            "together (their time does not grow with a transfer's size; a stat is mostly answered from the client's "
            "cache), and reads and writes. A node is slow on the filesystem while the first takes the rule's level or "
            "more (deepops_fs_slow_seconds).",
            links=host_links("${__field.labels.host}"),
        ),
        timeseries(
            "Slow nodes and Storage Scale waiters",
            [
                query(f"mount:fs_slow_hosts:count{{{MOUNT}}}", "slow nodes {{mountpoint}}"),
                query("host:scale_longest_waiter_seconds:max5m", "longest waiter (s) {{host}}"),
            ],
            legend="table",
            calcs=("max", "mean"),
            description="Nodes slow on each filesystem now (rules fs-usage.yml host_mount:fs_slow), and on Storage Scale "
            "the longest wait of a thread of each node's daemon (mmdiag --waiters, roles/io_usage).",
        ),
        timeseries(
            "Storage Scale's own count and the measure's",
            [
                query(
                    "sum by (host) (rate(io_usage_scale_read_bytes_total[5m]) + rate(io_usage_scale_written_bytes_total[5m]))",
                    "mmpmon {{host}}",
                ),  # fmt: skip
                query(
                    'sum by (host) (host_mount_direction:fs_bytes:rate5m{fstype="gpfs"})', "measured {{host}}"
                ),
            ],
            unit="Bps",
            legend="table",
            calcs=("max", "mean"),
            w=24,
            description="Bytes each node moved on its Storage Scale filesystems as its daemon counts them (mmpmon "
            "fs_io_s), beside what the VFS measure gives its jobs, logins and services: the gap is what no source is "
            "named for (mmap and io_uring I/O).",
        ),
        row("Distributions across sources"),
        spread(
            "Jobs: metadata operations a second", JOB_META, "ops", "Across the jobs running at each moment."
        ),
        spread("Jobs: bytes a second", JOB_BYTES, "Bps", "Across the jobs running at each moment."),
        spread(
            "People: metadata operations a second",
            USER_META,
            "ops",
            "Each person's jobs and logins together.",
        ),
        spread("People: bytes a second", USER_BYTES, "Bps", "Each person's jobs and logins together."),
        spread(
            "Nodes: metadata operations a second", HOST_META, "ops", "Every source on each node together."
        ),
        spread("Nodes: bytes a second", HOST_BYTES, "Bps", "Every source on each node together."),
        row("Over the time range"),
        peaks(
            "Jobs by peak metadata operations a second",
            JOB_META,
            "ops",
            "Each job's highest 5-minute rate in the time range.",
        ),  # fmt: skip
        peaks(
            "Jobs by peak bytes a second",
            JOB_BYTES,
            "Bps",
            "Each job's highest 5-minute rate in the time range.",
        ),
        table(
            "Accounts and partitions by mean metadata operations a second",
            f"avg_over_time((sum by (account, partition, mountpoint) (account_partition_mount_op:fs_ops:rate5m{{{META}}}))[$__range:5m])",
            ["account", "partition", "mountpoint", "Mean"],
            w=12,
            sort="Mean",
            value=("Mean", "ops", None),
            description="The jobs of each account and partition together, averaged over the time range.",
        ),
        table(
            "Accounts and partitions by mean bytes a second",
            f"avg_over_time((sum by (account, partition, mountpoint) (account_partition_mount_direction:fs_bytes:rate5m{{{MOUNT}}}))[$__range:5m])",
            ["account", "partition", "mountpoint", "Mean"],
            w=12,
            sort="Mean",
            value=("Mean", "Bps", None),
            description="The jobs of each account and partition together, averaged over the time range.",
        ),
        row("While nodes were slow"),
        table(
            "Largest people while nodes were slow",
            f"topk(30, avg_over_time((max by (user, mountpoint) (user_mount_measure:fs_share:judged{{{MOUNT}}}) and on (mountpoint) (mount:fs_slow_hosts:count > 0))[$__range:1m]))",
            ["user", "mountpoint", "Share"],
            w=12,
            sort="Share",
            value=("Share", "percentunit", None),
            description="Each person's share of the filesystem's load, their jobs on every node and their logins together, "
            "its bytes or its metadata operations whichever is larger, averaged over the minutes in the range when a node "
            "was slow on it: who the I/O rule would look at.",
        ),
        table(
            "Largest jobs while nodes were slow",
            f"topk(30, avg_over_time((sum by (job_id, user, mountpoint) (job_mount:fs_share:ratio5m{{{MOUNT}}}) and on (mountpoint) (mount:fs_slow_hosts:count > 0))[$__range:1m]))",
            ["job_id", "user", "mountpoint", "Share"],
            w=12,
            sort="Share",
            value=("Share", "percentunit", None),
            description="The same share of each job, on every node of it: what the I/O rule would cancel, the largest first.",
            links={"job_id": job_links("${__value.raw}")},
        ),
        timeseries(
            "Held by a person",
            [query(f"user_mount:disk_share:heavy{{{MOUNT}}}", "{{user}} {{mountpoint}}")],
            unit="percentunit",
            legend="table",
            calcs=("max", "mean"),
            description="A person the I/O rule judges to hold the filesystem (rules io-usage.yml user_mount:disk_share:heavy: "
            "at the share or more over 15 minutes, while enough nodes are slow on it), with their share. Recorded for the "
            "filesystems the rule judges (io_shared_filesystems), whether its cancel is on or not.",
        ),
    ]
    return dashboard(
        "shared-filesystems",
        "Shared filesystems",
        panels,
        tags=["storage"],
        variables=[
            label_variable("mountpoint", "mount_op:fs_ops:rate5m", "mountpoint", label_text="Filesystem")
        ],
        description="What each job, person, account and node asks of the network and parallel filesystems, by "
        "operation, how long the operations take, and who was the largest while the filesystem kept its clients waiting.",
    )
