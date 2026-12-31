#!/usr/bin/env python3
"""Validate a DeepOps monitoring deployment through Prometheus and report a verdict.

Run it after deploying the monitoring playbooks, from a checkout of this repository on
any host that reaches Prometheus (read-only HTTP API; nothing is changed):

    validate_monitoring.py [--url http://localhost:9090] [--json]

Checks:
  ready        Prometheus answers /-/ready.
  targets      every scrape target is up.
  rules        every rule the repository ships is loaded and every rule group evaluates
               without error (one missing is a rollout gap: deploy prometheus.yml).
  alerting     an Alertmanager is attached and the Watchdog alert reaches it (the
               alert that proves the alert path end to end). Watchdog stops for 15
               minutes after Slack refused a notice; slack_refused names the reasons
               Alertmanager counted then (an expired token, the bot not in the channel).
  metrics      every metric the repository's alert rules and dashboards read exists,
               except those that may be absent (ABSENT_OK, by why). A metric missing while
               others from its exporter exist is a rollout gap: a newer rule or
               dashboard reached Prometheus before the exporter config it needs. An
               exporter that reports nothing at all is no failure, as one switched off
               does: not_reporting names each, for a person to say which are meant.
  gpu_join     every host that should have GPUs (Slurm's GRES inventory) reports DCGM
               metrics, and every GPU DCGM reports joins Slurm's device numbering (the
               join the allocation alerts, the dashboard and the energy ledger stand on).
  freshness    no staleness alert fires: every timer writing textfile metrics wrote
               lately (the rules' ...Stale and ...NeverReported alerts and the others on
               the age of a last success, whose windows are the only ones).

Exit codes: 0 = all checks passed, 1 = a check failed, 2 = Prometheus unreachable.
"""

import argparse
import json
import re
import sys
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
# The notices Slack refused within the Watchdog rule's window (rules/monitoring.yml).
SLACK_FAILED = 'increase(alertmanager_notifications_failed_total{integration="slack"}[15m]) > 0'
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "scripts/deepops"))
from cluster_tools import metrics as slurm_metrics  # noqa: E402
from cluster_tools import site  # noqa: E402
from cluster_tools.prometheus import Error as PrometheusError  # noqa: E402
from cluster_tools.prometheus import Prometheus  # noqa: E402
from repo_files import tracked  # noqa: E402
import yaml_load  # noqa: E402

RULES = ROOT / "roles" / "prometheus" / "files" / "rules"
# Every dashboard deepops provisions (grafana_dashboard_sets, roles/prometheus_paths).
DASHBOARDS = [
    ROOT / "src" / "dashboards" / name
    for by_folder in yaml_load.load((ROOT / "roles/prometheus_paths/defaults/main.yml").read_text())[
        "grafana_dashboard_sets"
    ].values()
    for names in by_folder.values()
    for name in names
]
# Metrics whose absence is no failure, by why: the panels reading them stay empty, the
# alerts reading them quiet.
ABSENT_OK = {
    "hardware": (  # only some GPUs, boards, CPUs or fabrics have them
        r"DCGM_FI_DEV_NVLINK_.*|DCGM_FI_PROF_.*|node_infiniband_.*|ipmi_.*|node_power_supply_.*"
        r"|node_hwmon_(?!temp_celsius$|chip_names$|sensor_label$).*|node_cpu_(core|package)_throttles_total"
        r"|DCGM_FI_DEV_MEMORY_(MAX_OP_)?TEMP_CELSIUS"  # HBM GPUs only; GDDR ones report none
    ),
    "kernel": r"node_kernel_hung_tasks_total|node_pressure_irq_.*",  # newer or other kernel builds
    # One series per CPU per IRQ (prometheus-node-exporter); where people may use GPUs
    # outside jobs, on a cluster that lets them (cluster_end_gpu_processes off); what
    # Alertmanagers of one cluster see of each other, where there are several.
    "off by choice": r"node_interrupts_total|host_evidence_gpu_outside_jobs_allowed|alertmanager_cluster_members",
    # A GPU some job holds, an XID or clock event in the exporter's window; each running
    # job's I/O (roles/io_usage).
    "only while in use": (
        r"slurm_gpu_allocated|DCGM_EXP_XID_ERRORS_COUNT|DCGM_EXP_CLOCK_EVENTS_COUNT|DCGM_FI_DEV_XID_ERROR"
        r"|io_usage_job_(local_|storage_)?(read|written)_(bytes|syscalls)_total"
    ),
    # A backup's results; until then its configured time stands in (rules/backup.yml).
    # A node's idle GPU diagnosis; the weekly scan's comparison with the quota counts; the
    # runs a day of the ledger could not place, of a day computed since they are counted.
    "after the first run": (
        r"(slurm|ldap)_backup_(restore_test_)?(status|last_\w+)|gpu_diag_idle_(result|node_last_success_timestamp_seconds)"
        r"|disk_quota_accounting_drift_(bytes|inodes)|energy_ledger_unknown_runs"
    ),
    # A component's source digest, recorded by its first whole deploy since digests were.
    "after the first whole deploy": r"os_updates_component_source_info",
    # A service that serves TLS (rules/tls.yml); a pinned download a role declares (rules/pin-watch.yml).
    "optional component": r".+_tls_cert_not_after_seconds|pinned_download_\w+",
    # Usage is counted from the start; limits exist once the site sets some, and project
    # series only where it declares projects (roles/disk_quota).
    "only with limits": r"disk_quota_limit_(bytes|inodes)|disk_quota_project_\w+",
    # Folders unused past the stale period: none while every folder is in use.
    "only when something is due": r"disk_cleanup_candidate_\w+",
    # A node out of Slurm's service, a unit that ended by itself or was stopped, a process
    # outside a job or left on a login node, a firewall table gone, the first day after a
    # boot; a maintenance window once one is set, a component the site holds back, a
    # last-resort account whose logins are reported; a node in recovery, a lingering
    # user's manager, a notice for someone not linked to Slack, a kept temporary entry,
    # someone whose connections the egress policy refuses, a command of the user-path suite
    # that fails, a package dpkg left half-installed, shared data that cannot be watched;
    # a job that can never run or has another size than its defaults, a part of
    # storcli's answer nothing could be read from.
    "only while there is one": (
        r"slurm_node_out_since_seconds|host_evidence_(unit_(restarted_timestamp_seconds|stopped_info)|boot_unclean"
        r"|gpu_process_bytes|outside_job_processes|login_(leftover|load|stuck)_processes|nft_table_missing_info)"
        r"|deepops_(maintenance_window_expected_timestamp_seconds|component_(held|unported)_info|break_glass_expected_info)"
        r"|node_recovery_(status|last_cycle_timestamp_seconds)|node_user_policy_user_manager_allowed"
        r"|slack_dm_unlinked_total|tmpfiles_entries_since_seconds|egress_policy_user_rejected_packets"
        r"|slurm_job_(off_default|unrunnable)|raid_metrics_part_unread"
        r"|deepops_user_path_failed|os_updates_dpkg_problem_info|shared_data_watch_unmarked_info|maintenance_window_(armed|confirmed|phase|reserved|reservation_needed|work_done|(start|end)_timestamp_seconds)"
    ),
    "Prometheus' own": r"ALERTS|ALERTS_FOR_STATE",
}


def absent_ok(metric):
    """Why METRIC may be absent (an ABSENT_OK key), or None."""
    return next((why for why, pattern in ABSENT_OK.items() if re.fullmatch(pattern, metric)), None)


# Where each metric comes from, first full match wins: a missing metric is a rollout gap
# only when its source reports others (a component switched off reports none). Every
# metric the rules and dashboards read has one (tests), so a new writer cannot go
# unchecked. Three write slurm_ names: the GPU allocation textfile (its names, from the
# writer itself), the backups, and slurmctld.
SLURM_METRICS = set(re.findall(r"^# TYPE (\S+) ", slurm_metrics.textfile({"jobs": []}, {"nodes": []}), re.M))
SOURCES = {
    "slurm_metrics": "|".join(map(re.escape, sorted(SLURM_METRICS))),
    "slurm_backup": r"slurm_backup_\w+",
    "ldap_backup": r"ldap_backup_\w+",  # the directory's dumps off its host (roles/ldap_server)
    # Whether the directory servers hold the same, with more than one (roles/ldap_server).
    "ldap_replication": r"ldap_replication_\w+",
    "slurmctld": r"slurm_\w+",
    "DCGM": r"DCGM_\w+",
    # node_exporter's mountstats, one series per NFS mount: none on a cluster that mounts
    # no NFS (its storage GPFS or Lustre), where nothing reading it is missing.
    "nfs_mounts": r"node_mountstats_nfs_\w+",
    "node": r"node_\w+",
    "ipmi": r"ipmi_\w+",
    "os_updates": r"os_updates_\w+",
    "container_storage_gc": r"container_storage_gc_\w+",
    "rolling_updates": r"rolling_updates_\w+",  # the monthly rolling update (roles/rolling_updates)
    "egress_policy": r"egress_policy_\w+",
    "ingress_policy": r"ingress_policy_\w+",  # strangers in the neighbour tables (roles/ingress_policy)
    "host_drift": r"host_drift_\w+",  # hand changes on each host (roles/host_drift)
    "user_path_check": r"deepops_user_paths?_\w+",  # what people run, proven (roles/user_path_check)
    "cluster_tools_side": r"cluster_tools_(rust\w*|run_seconds|shadow_\w+)",  # which programs run in Rust (roles/cluster_tools_lib)
    "disk_metrics": r"disk_health_\w+",  # each disk's own SMART (roles/disk_metrics)
    "raid_metrics": r"raid_\w+",  # the RAID controller, from storcli (roles/raid_metrics)
    "package_mirror": r"package_mirror_\w+",  # the package mirror's nightly fetch (roles/package_mirror)
    # Each BMC's answer on a BMC network leg (roles/prometheus-ipmi-exporter, cluster_tools.bmc_reachability).
    "bmc_reachability": r"bmc_reachability_\w+",
    # The alerts acknowledged in the config and the silences made by hand (roles/alertmanager,
    # cluster_tools.alert_acknowledged).
    "alert_acknowledged": r"deepops_alert_(acknowledged_\w+|silences_by_hand)",
    # Whether a host runs the one-host services, the lease's textfile (roles/failover_lease).
    "failover_lease": r"deepops_failover_(primary|lease_\w+)",
    "disk_quota": r"disk_quota_\w+",
    "energy_ledger": r"energy_ledger_\w+",  # each job's energy, the month per lab (roles/energy_ledger)
    "scratch_space": r"scratch_space_\w+",  # the scratch cleanup (roles/scratch_space)
    "ssh_rate": r"ssh_rate_\w+",  # new SSH sessions per person (roles/ssh_rate)
    # The image each Warewulf node boots, each such image's packages fingerprint and what it
    # was deployed from (roles/warewulf).
    "warewulf": r"warewulf_(node_image_info|image_(packages_info|component_source_info|recorded|updates_\w+))",
    # Each session of a last-resort account, written only when one opens (roles/break_glass).
    "break_glass": r"break_glass_\w+",
    # Who may have a user manager, written at each deploy (roles/node_user_policy).
    "node_user_policy": r"node_user_policy_\w+",
    # Folders worth cleaning (cluster_tools.cleanup), from disk_quota's scan and the scratch cleanup.
    "disk_cleanup": r"disk_cleanup_\w+",
    # The kept collaboration folders' last use, from the same walks (cluster_tools.cleanup
    # project_values).
    "project_folders": r"project_folder_\w+",
    # Each host's expected component versions and sources, the textfile written at each
    # prometheus.yml run and sync.py move (scripts/deepops/component_expected.py).
    "component_expected": r"deepops:component_(pin|source|state|held|unported):info"
    r"|deepops_component_(expected_\w+|(held|unported)_info)"
    r"|deepops_(maintenance_window|break_glass)_expected_\w+",
    # Each watched NFS mount's latency thresholds, the textfile each prometheus.yml run
    # writes (prometheus_nfs_client_slow_ms, _stall_ms and _stall_hosts, rules io-usage.yml).
    "nfs_client_slow": r"deepops_nfs_client_(slow|stall)_\w+",
    # The hosts' order, the same run's (roles/prometheus): always written.
    "host_order": r"deepops_(host|gpu_type|partition|qos|account)_order",
    # Each measured disk's cost model, the textfile each prometheus.yml run writes from
    # io_fairness_models (rules io-usage.yml: disk time): one series per measured mount,
    # none on a cluster that measures none (no NFS server's disks).
    "io_cost_model": r"deepops_io_cost_seconds",
    # The I/O rule's share and its basis and the size a read counts as sequential, the
    # same run's (slurm_usage_report_io_share, slurm_usage_report_io_basis): always written.
    "io_rule": r"deepops_io_(sequential_bytes|heavy_share|heavy_slow_nodes|basis_measured)",
    # When a node is slow on a parallel filesystem and the load a share counts from, the
    # textfile each prometheus.yml run writes (prometheus_fs_*, rules fs-usage.yml), and the
    # filesystems the I/O rule judges by it: none on a cluster without one.
    "fs_levels": r"deepops_fs_(slow_seconds|waiter_seconds|min_bytes|min_meta_ops)",
    "io_shared_filesystems": r"deepops_io_shared_filesystem",
    # Each job's disk time on each measured mount on each basis, recorded by the rules
    # each prometheus.yml run renders per mount (roles/prometheus templates/rules/io-mounts.yml).
    "io_mounts": r"job_mount:disk_seconds_(estimated|measured):rate5m",
    # What each job, login and service asks of the network filesystems (roles/fs_usage).
    "fs_usage": r"fs_usage_\w+",
    # What each NFS server's nfsd does for each person, by export (roles/nfsd_usage).
    "nfsd_usage": r"nfsd_usage_\w+",
    # How many people's failed user managers are a host's fault, the textfile each
    # prometheus.yml run writes (prometheus_user_managers_failed, rules host.yml).
    "user_managers_failed": r"deepops_user_managers_failed_threshold",
    # How many pending packages call for a maintenance window and how long one may wait, the
    # textfile each prometheus.yml run writes (prometheus_os_updates_*, rules os-updates.yml).
    "os_updates_thresholds": r"deepops_os_updates_(piled_up_threshold|overdue_seconds)",
    # The GPU counts a job may hold on a node, the cluster's and a partition's or a QoS's
    # own, the textfile each prometheus.yml run writes from slurm_job_submit_policy (rules
    # slurm.yml GpuJobPerNodeCount); no sample while nothing limits them.
    "slurm_gpus_per_node": r"deepops_slurm_gpus_per_node_allowed_mask",
    "cluster_bot": r"cluster_bot_\w+",  # the bot token's Slack scopes (roles/cluster_bot, cluster_bot.scopes)
    "slack_apps": r"slack_apps?_\w+",  # the Slack apps kept as their manifests (roles/slack_apps)
    # Each sender's DMs and its last run, and its channel posts (cluster_tools.slack.DmCounts),
    # in node_exporter_unprivileged_dir.
    "slack_dm": r"slack_dm_\w+",
    "slack_posts": r"slack_posts_total",
    "journald": r"journald_\w+",  # how far back the system journal reaches (roles/journald)
    # the oldest entry each deepops tmpfiles.d age rule keeps, by the same run (roles/journald)
    "tmpfiles_age": r"tmpfiles_entries_since_seconds|deepops_tmpfiles_age_seconds",
    "shared_data": r"shared_data_\w+",  # the shared data's export, the bot's rounds (roles/shared_space)
    # when each host's last line reached the log server, by the same run there
    "log_clients": r"rsyslog_server_client_\w+",
    "submit_holds": r"submit_holds_\w+",  # who may not submit (roles/submit_holds)
    "gpu_diag_idle": r"gpu_diag_idle_\w+",  # the GPU diagnostics between jobs (roles/gpu_diag_idle)
    "host_evidence": r"host_evidence_\w+",  # the facts the alerts state (roles/host_evidence)
    # What a rule ended on its own, and whom it left for having no name, each by the check
    # that found it (cluster_tools.forbidden: host_evidence, egress_metrics).
    "rule_ended": r"rule_(ended_timestamp_seconds|unnamed_accounts)",
    "maintenance_window": r"maintenance_window_\w+",  # a window's state (roles/maintenance_window)
    # The disk under each measured mount and the services' I/O on it (roles/io_usage): one
    # series per measured mount, none where io_fairness_models names none.
    "io_usage_mounts": r"io_usage_(device_mount|service_\w+)",
    # The disk time iocost charged a login: only on a disk iocost shares (roles/io_fairness).
    "iocost": r"io_usage_login_cost_seconds_total",
    "io_usage": r"io_usage_\w+",  # each job's and login's I/O (roles/io_usage)
    "io_fairness": r"io_fairness_\w+",  # whether iocost shares a disk (roles/io_fairness)
    "power_policy": r"power_policy_\w+",  # the hosts' power settings held at performance (roles/power_policy)
    "nfs": r"nfs_export_\w+",  # what roles/nfs exports (roles/textfile_keep)
    "nfs_client": r"nfs_client_\w+",  # the mounts the retry could not make (roles/nfs_client)
    "people": r"people_purge_\w+",  # when a leaver's files fall due (roles/people)
    "tls": r"\w+_tls_cert_\w+",  # each service's certificate (rules/tls.yml)
    "pin_watch": r"pinned_download_\w+",  # each pinned download against its URL (roles/pin_watch)
    "prometheus": r"prometheus_\w+|up|scrape_\w+|ALERTS|ALERTS_FOR_STATE",
    "alertmanager": r"alertmanager_\w+",
    "thanos": r"thanos_\w+",  # the Thanos sidecar's and Query's own (roles/thanos)
    "log_search": r"vl_\w+",  # VictoriaLogs' own, where the search runs (roles/log_search)
    "log_search_queue": r"log_search_queue_(max_)?bytes",  # rsyslog's queue to it
    "thanos_endpoints": r"deepops_thanos_(endpoints|peer)",  # the sidecars a Query reads (roles/thanos)
    "process": r"process_\w+",  # every exporter's own process
}


def source(metric):
    """The SOURCES name METRIC comes from, or None."""
    return next((name for name, pattern in SOURCES.items() if re.fullmatch(pattern, metric)), None)


# How recent a sample must be for its metric to count as present (seconds; many scrape
# intervals).
PRESENT_WINDOW = 300
# The alerts saying a textfile writer stopped or never reported (rules/*.yml): by their
# names, or by what they judge, the age of a last success (SlackAppsUnchecked).
FRESHNESS_ALERT = r"\w+(Stale|NeverReported)"
FRESHNESS_EXPR = r"time\(\) - \w+_last_success_timestamp_seconds\s*>\s*\d"
PROMQL_WORDS = {
    "by", "on", "and", "or", "unless", "without", "ignoring", "group_left", "group_right",
    "offset", "bool", "time", "vector", "scalar", "inf", "nan", "le", "count", "sum", "max",
    "min", "avg", "topk", "bottomk", "quantile", "stddev", "rate", "irate", "increase",
    "changes", "delta", "deriv", "resets", "label_replace", "label_join", "abs", "absent",
    "absent_over_time", "clamp_min", "clamp_max", "round", "ceil", "floor", "histogram_quantile",
    "max_over_time", "min_over_time", "avg_over_time", "sum_over_time", "count_over_time",
    "last_over_time", "present_over_time", "timestamp", "sort", "sort_desc", "query_result",
    "label_values", "humanizeDuration", "humanize",
}  # fmt: skip


def metric_names(expr):
    """The metric names an expression reads (selectors, label lists, windows, strings
    and dashboard variables aside)."""
    # Strings first: a brace or bracket inside one (a regex's {1,3}, [.]) closes no selector.
    text = re.sub(r'"(?:[^"\\]|\\.)*"', '""', expr)
    text = re.sub(r'\{[^}]*\}|\[[^]]*\]|""|\$\w+|\$\{[^}]*\}', " ", text)
    # a number with an exponent (1e-12): its e is no metric
    text = re.sub(r"\b\d+(?:\.\d+)?[eE][-+]?\d+\b", " ", text)
    # an offset's duration (offset 1h): its unit is no metric
    text = re.sub(r"\boffset\s+-?\d\w*", " ", text)
    # label lists: by (host), on (instance), group_left (state)
    text = re.sub(r"\b(by|on|without|ignoring|group_left|group_right)\s*\([^)]*\)", " ", text)
    names = set()
    for m in re.finditer(r"[A-Za-z_:][A-Za-z0-9_:]*", text):
        name, rest = m.group(0), text[m.end() :].lstrip()
        if name in PROMQL_WORDS or rest.startswith("(") or re.fullmatch(r"\d.*", name):
            continue
        names.add(name)
    return names


def repo_rules():
    """(file name, rule) for every alert and recording rule the repository ships."""
    for path in tracked(f"{RULES.relative_to(ROOT)}/*.yml"):
        for group in yaml_load.load(path.read_text())["groups"]:
            for rule in group["rules"]:
                yield path.name, rule


def freshness_alerts():
    """The names of the repository's staleness alerts (FRESHNESS_ALERT, FRESHNESS_EXPR)."""
    return sorted(
        r["alert"]
        for _, r in repo_rules()
        if "alert" in r
        and (re.fullmatch(FRESHNESS_ALERT, r["alert"]) or re.search(FRESHNESS_EXPR, r["expr"]))
    )


def repo_metrics():
    """{metric: [where it is read]} over the alert rules and dashboards, recording rules
    expanded to what they read."""
    reads, recorded = {}, {}
    for file, rule in repo_rules():
        if "record" in rule:
            recorded[rule["record"]] = metric_names(rule["expr"])
        for name in metric_names(rule["expr"]):
            reads.setdefault(name, []).append(f"{file}:{rule.get('alert') or rule.get('record')}")
    for path in DASHBOARDS:
        dash = json.loads(path.read_text())
        panels = [p for top in dash.get("panels", []) for p in [top, *top.get("panels", [])]]
        for panel in panels:
            for target in panel.get("targets", []):
                for name in metric_names(target.get("expr", "")):
                    reads.setdefault(name, []).append(f"{path.name}:{panel.get('title')}")
    return reads, recorded


def gpu_join(prom):
    """(ok, detail): every host that should have GPUs (host:gpus_expected:max, Slurm's GRES
    inventory or what DCGM reported within a week) reports DCGM metrics, and every GPU
    DCGM reports joins Slurm's device numbering. With no DCGM metric at all the join held
    vacuously while the cluster's GPUs went unscraped."""
    reporting = {r["metric"].get("host") for r in prom.query("count by (host) (DCGM_FI_DEV_GPU_UTIL_RATIO)")}
    joined = {
        r["metric"].get("host") for r in prom.query("count by (host) (host_gpu:dcgm_slurm_device:info)")
    }
    expected = {r["metric"].get("host") for r in prom.query("host:gpus_expected:max > 0")}
    silent = sorted(expected - reporting)
    return reporting <= joined and not silent, {
        "gpu_hosts": len(reporting),
        "expected": len(expected),
        "silent": silent,
        "unjoined": sorted(reporting - joined),
    }


def check(prom):
    results = {}

    def record(name, ok, detail):
        results[name] = {"ok": ok, "detail": detail}

    targets = prom.get("/api/v1/targets", state="active")["data"]["activeTargets"]
    down = sorted(
        f"{t['labels'].get('job')}/{t['labels'].get('instance')}" for t in targets if t["health"] != "up"
    )
    record("targets", not down and bool(targets), {"total": len(targets), "down": down})

    groups = prom.get("/api/v1/rules")["data"]["groups"]
    broken = [
        f"{g['name']}/{r.get('name')}: {r.get('lastError')}"
        for g in groups
        for r in g["rules"]
        if r.get("health") not in ("ok", None)
    ]
    loaded = {r.get("name") for g in groups for r in g["rules"]}
    unloaded = sorted({r.get("alert") or r.get("record") for _, r in repo_rules()} - loaded)
    record(
        "rules",
        not broken and not unloaded and bool(groups),
        {"groups": len(groups), "errors": broken, "not_loaded": unloaded},
    )

    managers = prom.get("/api/v1/alertmanagers")["data"]["activeAlertmanagers"]
    watchdog = prom.query('ALERTS{alertname="Watchdog", alertstate="firing"}')
    # The Watchdog rule stops while Slack refused a notice within its window: say so, so a
    # silent Watchdog is told apart from a broken alert path.
    refused = prom.query(SLACK_FAILED)
    record(
        "alerting",
        bool(managers) and bool(watchdog),
        {
            "alertmanagers": len(managers),
            "watchdog_firing": bool(watchdog),
            "slack_refused": sorted(r["metric"].get("reason", "") for r in refused),
        },
    )

    # Names with samples now: without a start the API lists every name in the retained
    # data, so a metric gone since (a renamed field, a broken exporter) would count.
    present = set(prom.get("/api/v1/label/__name__/values", start=time.time() - PRESENT_WINDOW)["data"])
    reads, recorded = repo_metrics()
    gaps, allowed, silent = {}, {}, set()
    reporting_sources = {source(m) for m in present}
    for name, where in sorted(reads.items()):
        for metric in sorted(recorded.get(name, {name})):
            if metric in present or metric in recorded:
                continue
            why = absent_ok(metric)
            if why:
                allowed.setdefault(why, set()).add(metric)
                continue
            if source(metric) and source(metric) in reporting_sources:
                gaps.setdefault(metric, sorted(set(where)))
            else:
                silent.add(source(metric) or metric)
    detail = {
        "read": len(reads),
        "missing": gaps,
        "not_reporting": sorted(silent),
        "absent_ok": {w: sorted(m) for w, m in allowed.items()},
    }
    record("metrics", not gaps, detail)

    ok, detail = gpu_join(prom)
    record("gpu_join", ok, detail)

    alerts = freshness_alerts()
    firing = prom.query(f'ALERTS{{alertstate="firing", alertname=~"{"|".join(alerts)}"}}')
    named = [(r["metric"].get("alertname", ""), r["metric"].get("host", "")) for r in firing]
    stale = [f"{a}{{host={h}}}" for a, h in sorted(named, key=lambda n: (n[0], site.host_key(n[1])))]
    record("freshness", not stale, {"alerts": len(alerts), "firing": stale})
    return results


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--url", default="http://localhost:9090", help="Prometheus base URL")
    p.add_argument("--json", action="store_true", help="print one JSON object")
    args = p.parse_args(argv)
    prom = Prometheus(args.url)
    try:
        ready = "Ready" in str(prom.get("/-/ready"))
        results = {"ready": {"ok": ready, "detail": {}}, **check(prom)}
    except (PrometheusError, KeyError) as e:
        error = str(e) if isinstance(e, PrometheusError) else f"{args.url}: no {e} in a reply"
        out = {"ok": False, "error": error}
        print(json.dumps(out) if args.json else out["error"], file=sys.stdout if args.json else sys.stderr)
        return 2
    ok = all(r["ok"] for r in results.values())
    if args.json:
        print(json.dumps({"ok": ok, "checks": results}, indent=2))
    else:
        for name, r in results.items():
            print(f"{'ok  ' if r['ok'] else 'FAIL'} {name}: {json.dumps(r['detail'])}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
