"""Unit tests for validate_monitoring.py against a stand-in Prometheus (no network)."""

import importlib.util
import os
import unittest

SCRIPTS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("vm", os.path.join(SCRIPTS_DIR, "validate_monitoring.py"))
vm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vm)


# Every rule the repository ships, loaded and healthy.
LOADED = [
    {
        "name": "g",
        "rules": [
            {"name": n, "health": "ok"}
            for n in {r.get("alert") or r.get("record") for _, r in vm.repo_rules()}
        ],
    }
]


class FakePrometheus:
    def __init__(self, names, queries=None, targets=None, rules=None):
        self.names, self.queries = names, queries or {}
        self.targets = targets if targets is not None else [{"health": "up", "labels": {}}]
        self.rules = rules if rules is not None else LOADED

    def get(self, path, **params):
        self.params = getattr(self, "params", {})
        self.params[path] = params
        return {
            "/api/v1/targets": {"data": {"activeTargets": self.targets}},
            "/api/v1/rules": {"data": {"groups": self.rules}},
            "/api/v1/alertmanagers": {"data": {"activeAlertmanagers": [{}]}},
            "/api/v1/label/__name__/values": {"data": sorted(self.names)},
        }[path]

    def query(self, expr):
        return self.queries.get(expr, [])


WATCHDOG = 'ALERTS{alertname="Watchdog", alertstate="firing"}'


class MetricNames(unittest.TestCase):
    def test_selectors_windows_functions_and_variables_are_not_metrics(self):
        expr = 'sum by (host) (rate(node_cpu_seconds_total{mode!="idle", instance="$node"}[5m])) / on (host) count(up)'
        self.assertEqual(vm.metric_names(expr), {"node_cpu_seconds_total", "up"})

    def test_an_offsets_duration_is_not_a_metric(self):
        expr = "slack_dm_messages_total > 0 unless slack_dm_messages_total offset 1h"
        self.assertEqual(vm.metric_names(expr), {"slack_dm_messages_total"})

    def test_a_numbers_exponent_is_not_a_metric(self):
        expr = "(job_weight + 1e-12) / 2.5E+3"
        self.assertEqual(vm.metric_names(expr), {"job_weight"})

    def test_the_repository_reads_metrics(self):
        reads, recorded = vm.repo_metrics()
        self.assertIn("DCGM_FI_DEV_GPU_UTIL_RATIO", reads)
        self.assertIn("host_device:slurm_gpu_allocated:max", recorded)


class Checks(unittest.TestCase):
    def test_a_field_missing_beside_its_exporters_others_is_a_rollout_gap(self):
        names = {"DCGM_FI_DEV_GPU_UTIL_RATIO", "node_uname_info", "up"}
        result = vm.check(FakePrometheus(names, {WATCHDOG: [{}]}))
        self.assertFalse(result["metrics"]["ok"])
        self.assertIn("DCGM_FI_DEV_GPU_MINOR_NUMBER", result["metrics"]["detail"]["missing"])
        self.assertNotIn(
            "DCGM_FI_DEV_NVLINK_THROUGHPUT_BYTES_PER_SECOND", result["metrics"]["detail"]["missing"]
        )
        self.assertNotIn("slurm_gpu_allocated", result["metrics"]["detail"]["missing"])

    def test_a_source_switched_off_is_not_a_gap_beside_another_writing_slurm_names(self):
        # slurmctld, the GPU allocation textfile and the backups all write slurm_ names:
        # one present says nothing about the others (backups or the textfile off).
        names = {"slurm_nodes", "slurm_jobs_running", "up"}
        missing = vm.check(FakePrometheus(names, {WATCHDOG: [{}]}))["metrics"]["detail"]["missing"]
        self.assertNotIn("slurm_backup_destination_configured_timestamp_seconds", missing)
        self.assertNotIn("slurm_metrics_updated_timestamp_seconds", missing)
        self.assertIn("slurm_nodes_down", missing, "slurmctld's own names are one source")
        silent = vm.check(FakePrometheus(names, {WATCHDOG: [{}]}))["metrics"]["detail"]["not_reporting"]
        self.assertLessEqual({"slurm_backup", "slurm_metrics"}, set(silent), "but each is named")
        self.assertNotIn("slurmctld", silent)
        self.assertEqual(vm.source("slurm_gpu_configured"), "slurm_metrics")
        self.assertEqual(vm.source("slurm_node_gpus"), "slurmctld")
        self.assertEqual(vm.source("slurm_backup_last_status"), "slurm_backup")
        self.assertEqual(vm.source("prometheus_tsdb_compactions_failed_total"), "prometheus")

    def test_a_cluster_without_nfs_is_asked_for_no_nfs_metric(self):
        """A cluster on GPFS reported every NFS mount statistic and measured-disk series
        the rules read as missing: node_exporter writes those only where an NFS mount, a
        measured mount (io_fairness_models) or iocost is."""
        names = {"node_uname_info", "up", "io_usage_job_read_bytes_total", "deepops_io_heavy_share"}
        missing = vm.check(FakePrometheus(names, {WATCHDOG: [{}]}))["metrics"]["detail"]["missing"]
        for metric in ("node_mountstats_nfs_total_read_bytes_total", "deepops_io_cost_seconds",
                       "io_usage_device_mount", "io_usage_login_cost_seconds_total"):  # fmt: skip
            self.assertNotIn(metric, missing)
        self.assertIn("node_filesystem_avail_bytes", missing, "node_exporter's own names stay one source")
        # Where the cluster mounts NFS, a mount statistic missing beside the others is a gap.
        names |= {"node_mountstats_nfs_total_read_bytes_total"}
        missing = vm.check(FakePrometheus(names, {WATCHDOG: [{}]}))["metrics"]["detail"]["missing"]
        self.assertIn("node_mountstats_nfs_operations_requests_total", missing)

    def test_a_brace_or_bracket_inside_a_string_closes_no_selector(self):
        expr = 'unit_state{name=~"user@[0-9]{1,3}[.]service", state="active"} == 1 unless on (name) allowed'
        self.assertEqual(sorted(vm.metric_names(expr)), ["allowed", "unit_state"])

    def test_every_metric_the_repository_reads_has_a_source(self):
        # A metric without one is never a gap: a new writer must name its source.
        reads, recorded = vm.repo_metrics()
        sourceless = sorted(
            metric
            for name in reads
            for metric in recorded.get(name, {name})
            if metric not in recorded and vm.source(metric) is None
        )
        self.assertEqual(sourceless, [], "add each to validate_monitoring.SOURCES")
        self.assertEqual(vm.source("web_gateway_tls_cert_not_after_seconds"), "tls")

    def test_metrics_that_may_be_absent_are_listed_by_why_not_missing(self):
        names = {"DCGM_FI_DEV_GPU_UTIL_RATIO", "node_uname_info", "up"}
        detail = vm.check(FakePrometheus(names, {WATCHDOG: [{}]}))["metrics"]["detail"]
        for metric, why in (
            ("node_hwmon_fan_rpm", "hardware"),
            ("DCGM_FI_DEV_MEMORY_TEMP_CELSIUS", "hardware"),
            ("node_pressure_irq_stalled_seconds_total", "kernel"),
            ("node_interrupts_total", "off by choice"),
            ("slurm_backup_restore_test_status", "after the first run"),
            ("maintenance_window_phase", "only while there is one"),
            # A lone Alertmanager, a cluster whose GPUs are Slurm's and one with no job Slurm
            # refuses for good are as they should be: the verdict was "failed" on each.
            ("alertmanager_cluster_members", "off by choice"),
            ("host_evidence_gpu_outside_jobs_allowed", "off by choice"),
            ("slurm_job_unrunnable", "only while there is one"),
            ("slurm_job_off_default", "only while there is one"),
        ):
            self.assertNotIn(metric, detail["missing"])
            self.assertIn(metric, detail["absent_ok"][why])
        # The base hwmon series every board has, and the backups' configured times, count.
        self.assertIsNone(vm.absent_ok("node_hwmon_temp_celsius"))
        self.assertIsNone(vm.absent_ok("maintenance_window_last_success_timestamp_seconds"))
        self.assertIsNone(vm.absent_ok("slurm_backup_restore_test_configured_timestamp_seconds"))

    def test_a_count_of_dpkgs_is_missed_only_where_a_host_reports_one(self):
        missing = vm.check(FakePrometheus({"os_updates_pending_packages", "up"}, {WATCHDOG: [{}]}))["metrics"]
        self.assertNotIn("os_updates_dpkg_problems", missing["detail"]["missing"])
        self.assertIn("os_updates_package_info", missing["detail"]["missing"])

    def test_only_names_sampled_recently_count_as_present(self):
        # Without a start the API lists every name in the retained data, a renamed or
        # vanished metric included.
        prom = FakePrometheus({"up"}, {WATCHDOG: [{}]})
        vm.check(prom)
        start = prom.params["/api/v1/label/__name__/values"]["start"]
        self.assertAlmostEqual(start, vm.time.time() - vm.PRESENT_WINDOW, delta=60)

    def test_down_targets_rule_errors_and_a_silent_watchdog_fail(self):
        prom = FakePrometheus(
            {"up"},
            targets=[{"health": "down", "labels": {"job": "cluster", "instance": "n1:9100"}}],
            rules=[{"name": "g", "rules": [{"name": "r", "health": "err", "lastError": "bad"}]}],
        )
        result = vm.check(prom)
        self.assertEqual(result["targets"]["detail"]["down"], ["cluster/n1:9100"])
        self.assertFalse(result["rules"]["ok"])
        self.assertFalse(result["alerting"]["ok"])

    def test_a_watchdog_stopped_by_slack_says_why(self):
        # The Watchdog rule stops while Slack refused a notice (rules/monitoring.yml):
        # the validator fails alerting and names what Alertmanager counted.
        refused = [{"metric": {"integration": "slack", "reason": "clientError"}}]
        result = vm.check(FakePrometheus({"up"}, {vm.SLACK_FAILED: refused}))
        self.assertFalse(result["alerting"]["ok"])
        self.assertEqual(result["alerting"]["detail"]["slack_refused"], ["clientError"])
        healthy = vm.check(FakePrometheus({"up"}, {WATCHDOG: [{}]}))["alerting"]
        self.assertTrue(healthy["ok"])
        self.assertEqual(healthy["detail"]["slack_refused"], [])
        rule = next(r for _, r in vm.repo_rules() if r.get("alert") == "Watchdog")
        self.assertIn(vm.SLACK_FAILED, rule["expr"], "the validator reads the rule's own window")

    def test_a_firing_staleness_alert_fails_freshness(self):
        # The rules hold each writer's window; the validator only asks which fire.
        alerts = vm.freshness_alerts()
        self.assertIn("SlurmGpuMetricsStale", alerts)
        self.assertIn("ContainerStorageCleanupNeverReported", alerts)
        self.assertIn("SlurmBackupStale", alerts)
        # Named otherwise, and as much a writer that stopped.
        self.assertLessEqual(
            {"SlackAppsUnchecked", "SharedDataWatchSilent", "JournalRetentionUnmeasured"}, set(alerts)
        )
        self.assertNotIn("NodePowerCycled", alerts, "a time that is no program's last run")
        expr = f'ALERTS{{alertstate="firing", alertname=~"{"|".join(alerts)}"}}'
        firing = [{"metric": {"alertname": "OsUpdatesMetricsStale", "host": "n1"}}]
        result = vm.check(FakePrometheus({"up"}, {WATCHDOG: [{}], expr: firing}))
        self.assertEqual(result["freshness"]["detail"]["firing"], ["OsUpdatesMetricsStale{host=n1}"])
        self.assertFalse(result["freshness"]["ok"])
        self.assertTrue(vm.check(FakePrometheus({"up"}, {WATCHDOG: [{}]}))["freshness"]["ok"])

    def test_a_shipped_rule_prometheus_has_not_loaded_is_a_rollout_gap(self):
        self.assertTrue(vm.check(FakePrometheus({"up"}, {WATCHDOG: [{}]}))["rules"]["ok"])
        rules = [{"name": "g", "rules": [r for r in LOADED[0]["rules"] if r["name"] != "SlurmBackupStale"]}]
        result = vm.check(FakePrometheus({"up"}, {WATCHDOG: [{}]}, rules=rules))
        self.assertFalse(result["rules"]["ok"])
        self.assertEqual(result["rules"]["detail"]["not_loaded"], ["SlurmBackupStale"])

    def test_a_gpu_host_without_the_slurm_join_fails(self):
        queries = {
            WATCHDOG: [{}],
            "count by (host) (DCGM_FI_DEV_GPU_UTIL_RATIO)": [
                {"metric": {"host": "n1"}},
                {"metric": {"host": "n2"}},
            ],
            "count by (host) (host_gpu:dcgm_slurm_device:info)": [{"metric": {"host": "n1"}}],
        }
        result = vm.check(FakePrometheus({"up"}, queries))
        self.assertEqual(result["gpu_join"]["detail"]["unjoined"], ["n2"])


if __name__ == "__main__":
    unittest.main()
