"""Cluster overview: the whole cluster on one screen, the first dashboard to open.

What is up, what is wrong, how much of the GPUs is allocated and used, how full the disks
are: each panel leads to the dashboard that says more. Every cluster ships it, so it
reads only what each has (node_exporter, DCGM, slurmctld's own metrics, the alerts), and
adds up the Slurm clusters one Prometheus watches (standalone servers each run their own).
"""

import sys
from pathlib import Path

from grafana import bars, dashboard, host_links, host_order, query, row, stat, table, timeseries

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "plugins/module_utils"))
import fstypes  # noqa: E402  (the one list of shared filesystem types)

PATH = "src/dashboards/cluster-overview.json"

FIRING = 'ALERTS{alertstate="firing", severity=~"critical|warning"}'
ALERT = "severity, alertname, host"


def open_alerts():
    """The alerts that fire: the critical first, within a severity by host in the site's order
    (those of no host last), then the longest open first. A table sorts by one field alone,
    so all three make the value sort() goes by: its digits from the left the severity, the
    host's place (three) and when it began (ten)."""
    critical, warning = (
        f'max by ({ALERT}) (ALERTS{{alertstate="firing", severity="{s}"}})' for s in ("critical", "warning")
    )
    ranked = f"({critical} * 0 or {warning} * 1e13)"
    place = f"max by (host) ({host_order('host')}) * 1e10"
    placed = f"({ranked} + on (host) group_left () {place} or {ranked} + 999e10)"
    began = f"min by ({ALERT}) (ALERTS_FOR_STATE)"
    return f"sort({placed} + on ({ALERT}) {began} or {placed})"


UTIL = "max by (host, gpu) (DCGM_FI_DEV_GPU_UTIL_RATIO)"
TEMP = "max by (host, gpu) (DCGM_FI_DEV_GPU_TEMP_CELSIUS)"
# Each filesystem where its disk is, once: no mount of another host's, none in memory.
OWN_FS = f'fstype!~"{fstypes.NOT_OWN_PROMQL}"'
FILL = (
    f"1 - max by (host, mountpoint) (node_filesystem_avail_bytes{{{OWN_FS}}})"
    f" / max by (host, mountpoint) (node_filesystem_size_bytes{{{OWN_FS}}})"
)
HOST_UP = 'up{module="node-exporter"}'


def slurm(name):
    """A figure of slurmctld's, added up over the Slurm clusters."""
    return f"sum(max by (host) (slurm_{name}))"


def nodes(name):
    return f"sum(max by (host, node) (slurm_node_{name}))"


def build():
    panels = [
        row("Now"),
        stat("Hosts up", f"sum({HOST_UP})", w=3, description="Hosts whose node_exporter answers."),
        stat(
            "Hosts down",
            f"count({HOST_UP}) - sum({HOST_UP})",
            w=3,
            thresholds=[(None, "green"), (1, "red")],
        ),
        stat(
            "Open alerts",
            f"count({FIRING}) or vector(0)",
            w=3,
            description="Critical and warning alerts firing now; the table below names them.",
            thresholds=[(None, "green"), (1, "orange")],
        ),
        stat("Jobs running", slurm("jobs_running"), w=3),
        stat("Jobs pending", slurm("jobs_pending"), w=3),
        stat("GPUs", nodes("gpus"), w=3, description="Every GPU Slurm knows."),
        stat(
            "GPUs allocated",
            f"{nodes('gpus_alloc')} / {nodes('gpus')}",
            unit="percentunit",
            decimals=0,
            w=3,
            description="The share of the GPUs held by jobs.",
        ),
        stat(
            "GPU utilization",
            f"avg({UTIL})",
            unit="percentunit",
            decimals=0,
            w=3,
            description="The mean over every GPU, idle ones included.",
        ),
        table(
            "Open alerts",
            open_alerts(),
            ["severity", "alertname", "host"],
            w=12,
            h=9,
            colors={"severity": {"critical": "red", "warning": "orange"}},
            links={"host": host_links("${__value.raw}")},
            description="Critical first, then by host, the longest open first.",
        ),
        bars(
            "Fullest filesystem by host",
            f"max by (host) ({FILL})",
            "host",
            h=9,
            description="The fullest of each host's own filesystems.",
        ),
        row("Over time"),
        timeseries(
            "GPUs",
            [
                query(nodes("gpus_alloc"), "Allocated"),
                query(f"count({UTIL} > 0.05)", "Busy"),
                query(nodes("gpus"), "All"),
            ],
            decimals=0,
            description="Held by jobs, computing (over 5% utilization), and all there are.",
            colors={"Allocated": "blue", "Busy": "green", "All": "text"},
        ),
        timeseries(
            "Jobs",
            [query(slurm("jobs_running"), "Running"), query(slurm("jobs_pending"), "Pending")],
            decimals=0,
            colors={"Running": "green", "Pending": "yellow"},
        ),
        timeseries(
            "GPU utilization by host",
            [query(f"avg by (host) ({UTIL})", "{{host}}")],
            unit="percentunit",
            max=1,
            links=host_links("${__field.labels.host}"),
        ),
        timeseries(
            "Hottest GPU by host",
            [query(f"max by (host) ({TEMP})", "{{host}}")],
            unit="celsius",
            links=host_links("${__field.labels.host}"),
        ),
        timeseries(
            "CPU use by host",
            [
                query(
                    "1 - avg by (host) (rate(node_cpu_seconds_total"
                    '{mode="idle", module="node-exporter"}[$__rate_interval]))',
                    "{{host}}",
                )
            ],
            unit="percentunit",
            max=1,
            links=host_links("${__field.labels.host}"),
        ),
        timeseries(
            "Memory use by host",
            [
                query(
                    "1 - max by (host) (node_memory_MemAvailable_bytes) / max by (host) (node_memory_MemTotal_bytes)",
                    "{{host}}",
                )
            ],
            unit="percentunit",
            max=1,
            links=host_links("${__field.labels.host}"),
        ),
    ]
    return dashboard(
        "cluster-overview",
        "Cluster overview",
        panels,
        tags=["cluster"],
        description="The whole cluster on one screen: hosts, open alerts, GPUs, jobs and disks.",
    )
