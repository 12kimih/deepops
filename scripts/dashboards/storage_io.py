"""NFS and disks: who drives the NFS exports and the disks behind them.

From node_exporter's mountstats (each node's NFS traffic, recorded per node and mount
point by roles/prometheus rules io-usage.yml), roles/io_usage's counters (each job's and
login's I/O, each slice's waits, the disk under each measured mount) and node_exporter's
disk counters. Where iocost is on (roles/io_fairness, optional), its panel says so: set
the time range across the moment it turned on to compare the same panels before and after.
A cluster that neither serves nor mounts its storage over NFS has none of those but the
logins' and slices' series: its form (LOCAL_PATH, "Disks") shows those alone.
"""

from grafana import dashboard, host_links, job_links, query, row, timeseries

PATH = "src/dashboards/storage-io.json"
# Its form for a cluster without NFS, installed under PATH's name (grafana_dashboard_forms).
LOCAL_PATH = "src/dashboards/storage-io-local.json"

LOGIN_IO = "rate(io_usage_login_read_bytes_total[5m]) + rate(io_usage_login_written_bytes_total[5m])"
LOGIN_IOS = "rate(io_usage_login_read_ios_total[5m]) + rate(io_usage_login_written_ios_total[5m])"
# Each person's share of each measured disk's time, their jobs on every node and their
# logins together: the record the I/O rule judges by (rules io-usage.yml).
PERSON_SHARE = "user_mount:disk_share:ratio5m"
# The disks under the measured mounts (io_usage_device_mount, roles/io_usage), by host and
# kernel name, for joining node_exporter's.
SHARED = "max by (host, device) (io_usage_device_mount)"


def build(nfs=True):
    """The dashboard, of a cluster that serves or mounts its storage over NFS (NFS): the
    exports, the disks behind them and who costs their time; else the nodes' own disks
    alone, all a cluster without NFS has series of (grafana_dashboard_forms,
    roles/prometheus_paths)."""
    logins = [
        timeseries(
            "Top logins by disk I/O",
            [query(f"topk(10, sum by (host, user, device) ({LOGIN_IO}))", "{{host}} {{user}} {{device}}")],
            unit="Bps",
            legend="table",
            calcs=("lastNotNull", "max", "mean"),
            description="Each login's block I/O on the node's own disks, outside jobs (io.stat of its user slice).",
        ),
        timeseries(
            "Top logins by disk I/Os",
            [query(f"topk(10, sum by (host, user, device) ({LOGIN_IOS}))", "{{host}} {{user}} {{device}}")],
            unit="iops",
            legend="table",
            calcs=("lastNotNull", "max", "mean"),
            description="Each login's reads and writes issued to the node's own disks: what a scan of small files fills a hard disk with.",
        ),
    ]
    waits = timeseries(
        "I/O waits by slice",
        [query('rate(io_usage_slice_pressure_seconds_total{kind="some"}[5m])', "{{host}} {{slice}}")],
        unit="percentunit",
        legend="table",
        calcs=("lastNotNull", "max", "mean"),
        w=24,
        description=(
            "The share of time some task of the slice waited for I/O (io.pressure); a single task "
            "reading file after file waits almost all the time by itself, so a high share is a "
            "slice doing I/O, not proof of others starving it."
        ),
    )
    if not nfs:
        return dashboard(
            "storage-io",
            "Disks",
            [row("Logins"), *logins, waits],
            tags=["storage"],
            description="Who drives the nodes' own disks: each login's I/O outside jobs, and the slices waiting on I/O.",
        )
    panels = [
        row("NFS exports"),
        timeseries(
            "NFS reads by node",
            [query("host_mount:nfs_read_bytes:rate5m", "{{host}} {{mountpoint}}")],
            unit="Bps",
            legend="table",
            calcs=("lastNotNull", "max", "mean"),
            links=host_links("${__field.labels.host}"),
            description="Bytes each node read from each NFS export over the wire (node_exporter mountstats).",
        ),
        timeseries(
            "NFS writes by node",
            [query("host_mount:nfs_write_bytes:rate5m", "{{host}} {{mountpoint}}")],
            unit="Bps",
            legend="table",
            calcs=("lastNotNull", "max", "mean"),
            links=host_links("${__field.labels.host}"),
            description="Bytes each node wrote to each NFS export over the wire.",
        ),
        timeseries(
            "NFS read and write response by node",
            [
                query(
                    'host_mount_operation:nfs_response_seconds:mean5m{operation=~"READ|WRITE"}',
                    "{{host}} {{mountpoint}} {{operation}}",
                )
            ],  # fmt: skip
            unit="s",
            legend="table",
            calcs=("lastNotNull", "max", "mean"),
            links=host_links("${__field.labels.host}"),
            description=(
                "Each node's mean wait for the server to answer a READ or WRITE, per mount, over 5 "
                "minutes (node_exporter mountstats). All nodes slow at once: the server or its disks; "
                "one alone: its network or its own queue. NfsClientSlow fires past "
                "prometheus_nfs_client_slow_ms."
            ),
        ),
        timeseries(
            "NFS metadata response by node",
            [
                query(
                    'host_mount_operation:nfs_response_seconds:mean5m{operation!~"READ|WRITE"}',
                    "{{host}} {{mountpoint}} {{operation}}",
                )
            ],  # fmt: skip
            unit="s",
            legend="table",
            calcs=("lastNotNull", "max", "mean"),
            links=host_links("${__field.labels.host}"),
            description=(
                "The same for the lookups and attribute reads (GETATTR, LOOKUP, ACCESS, COMMIT: "
                "prometheus_nfs_client_operations): slow ones are what makes ls and imports hang."
            ),
        ),
        timeseries(
            "NFS queue share by node",
            [query("host_mount_operation:nfs_queue_share:ratio5m", "{{host}} {{mountpoint}} {{operation}}")],
            unit="percentunit",
            max=1,
            legend="table",
            calcs=("lastNotNull", "max", "mean"),
            links=host_links("${__field.labels.host}"),
            description=(
                "The share of each request's time spent waiting in the node's own queue before it was "
                "sent: high means the node is the bottleneck (its RPC slots), not the server."
            ),
        ),
        row("Disk time"),
        timeseries(
            "Disk time by node",
            [
                query("host_mount:nfs_disk_seconds:rate5m", "{{host}} {{mountpoint}}"),
                query("host_user_mount:login_disk_seconds:rate5m", "login {{user}} {{host}} {{mountpoint}}"),
            ],  # fmt: skip
            unit="percentunit",
            legend="table",
            calcs=("lastNotNull", "max", "mean"),
            links=host_links("${__field.labels.host}"),
            description=(
                "The time of each measured disk (io_fairness_models) each node's NFS I/O and each login on the "
                "server cost, by the disk's model, I/Os as well as bytes (roles/prometheus rules io-usage.yml): "
                "a scan of small files moves few bytes and still fills a hard disk. 100% is all of its time."
            ),
        ),
        timeseries(
            "Disk share by person",
            [query(f"topk(10, {PERSON_SHARE})", "{{user}} {{mountpoint}}")],
            unit="percentunit",
            legend="table",
            calcs=("lastNotNull", "max", "mean"),
            description=(
                "Each person's share of each measured disk's time, their jobs on every node and their logins "
                "together (user_mount:disk_share:ratio5m): what the I/O rule judges (usage io --user NAME "
                "shows one person's sources)."
            ),
        ),
        timeseries(
            "Holding a slow disk",
            [query("user_mount:disk_share:heavy", "{{user}} {{mountpoint}}")],
            unit="percentunit",
            legend="table",
            calcs=("lastNotNull", "max", "count"),
            description=(
                "A person's share while it is at or past the I/O rule's share and a client of that mount is "
                "slow (user_mount:disk_share:heavy): the minutes the rule's notice and cancel count."
            ),
        ),
        timeseries(
            "Measured disks: model total and busy",
            [
                query("mount:disk_seconds:rate5m", "model {{mountpoint}}"),
                query("mount:disk_busy:ratio5m", "busy {{mountpoint}}"),
            ],
            unit="percentunit",
            legend="table",
            calcs=("lastNotNull", "max", "mean"),
            description=(
                "Every source's disk time on each measured disk by the model, and how busy the disk measured: "
                "past 100% the model overstates and the shares are scaled to sum to 100%."
            ),
        ),
        timeseries(
            "Server dirty page cache",
            [query("mount:server_dirty_bytes:max", "{{mountpoint}}")],
            unit="bytes",
            legend="table",
            calcs=("lastNotNull", "max", "mean"),
            description=(
                "The unwritten page cache of each measured mount's server: what goes to its disk at once "
                "when the kernel flushes it. Bounded by nfs_server_dirty_bytes where a site sets it (roles/nfs)."
            ),
        ),
        row("Jobs and logins"),
        timeseries(
            "Top jobs by disk time (estimated)",
            [query("topk(10, job:nfs_disk_seconds:rate5m)", "{{host}} {{job_id}} {{user}}")],
            unit="percentunit",
            legend="table",
            calcs=("lastNotNull", "max", "mean"),
            description=(
                "Each job's disk time on the measured disks (job:nfs_disk_seconds:rate5m): its node's split by "
                "its jobs' system-call I/O, calls and bytes costed by the model (roles/io_usage), so an estimate."
            ),
            links=[*job_links("${__field.labels.job_id}"), *host_links("${__field.labels.host}")],
        ),
        *logins,
        row("Shared disks"),
        timeseries(
            "iocost",
            [query("max by (host, device) (io_fairness_enabled)", "{{host}} {{device}}")],
            max=1,
            decimals=0,
            w=8,
            description=(
                "1 while iocost shares the disk by cgroup weight, 0 while its model is written with it off; "
                "nothing where roles/io_fairness is not deployed (it is optional: docs/slurm-cluster/io-fairness.md)."
            ),
        ),
        timeseries(
            "Disk busy",
            [
                query(
                    f"rate(node_disk_io_time_seconds_total[5m]) and on (host, device) {SHARED}",
                    "{{host}} {{device}}",
                )
            ],  # fmt: skip
            unit="percentunit",
            max=1,
            w=8,
            description="The share of time the disks under the measured mounts had I/O in flight.",
        ),
        timeseries(
            "Disk latency",
            [
                query(
                    "rate(node_disk_read_time_seconds_total[5m]) / rate(node_disk_reads_completed_total[5m])"
                    f" and on (host, device) {SHARED}",
                    "read {{host}} {{device}}",
                ),
                query(
                    "rate(node_disk_write_time_seconds_total[5m]) / rate(node_disk_writes_completed_total[5m])"
                    f" and on (host, device) {SHARED}",
                    "write {{host}} {{device}}",
                ),
            ],
            unit="s",
            w=8,
            description="The mean time a read or a write took on the disks under the measured mounts.",
        ),
        waits,
    ]
    return dashboard(
        "storage-io",
        "NFS and disks",
        panels,
        tags=["storage"],
        description="Who drives the NFS exports and the disks behind them, by node, job, login and person.",
    )


def forms():
    """{file: dashboard} of both forms."""
    return {PATH: build(), LOCAL_PATH: build(nfs=False)}
