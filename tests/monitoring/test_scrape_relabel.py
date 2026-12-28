"""roles/prometheus's scrape of the exporters: node_exporter's mountstats keeps its
per-mount counters with the mountpoint the host names, and drops the rest.

node_exporter reads its own process's mount table, and its container sees the host's
mounts under node_exporter_rootfs (/host/home for /home), so the scrape strips that.
Prometheus joins the source labels with ";" and anchors the regex at both ends; the
rules are applied here that way, on the rendered file."""

import re
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import render, role_defaults  # noqa: E402

TEMPLATE = (ROOT / "roles/prometheus/templates/prometheus.yml.j2").read_text()


# A host with the cluster's one Alertmanager (alertmanager_hosts, roles/prometheus_paths).
LONE = {"alertmanager_clustered": False, "_prometheus_alertmanagers": ["localhost:9093"]}


def scrape_job(name="cluster", **values):
    values = {**role_defaults("prometheus_paths"), **role_defaults("prometheus"), **LONE, "ansible_managed": "",
              "inventory_hostname": "m", "prometheus_slurmctld_targets": [], "_prometheus_secrets_subdir": "secrets", **values}  # fmt: skip
    cfg = yaml.safe_load(render(TEMPLATE, values))
    return next(job for job in cfg["scrape_configs"] if job["job_name"] == name)


def relabel(rules, labels):
    """LABELS after RULES (the action subset these rules use: drop, replace, labeldrop)."""
    labels = dict(labels)
    for rule in rules:
        value = ";".join(labels.get(name, "") for name in rule.get("source_labels", []))
        match = re.fullmatch(rule["regex"], value)
        action = rule.get("action", "replace")
        if action == "drop" and match:
            return None
        if action == "labeldrop":
            labels = {k: v for k, v in labels.items() if not re.fullmatch(rule["regex"], k)}
            continue
        if action == "replace" and match:
            labels[rule["target_label"]] = match.expand(rule.get("replacement", "$1").replace("$", "\\"))
    return labels


class Intervals(unittest.TestCase):
    def test_the_ipmi_exporter_has_a_minute_with_a_password_or_without(self):
        """Its tools run one after another: a scrape of 10 s and more was cut off (2026-12-28)."""
        for password in ("secret", ""):
            with self.subTest(password=bool(password)):
                job = scrape_job("ipmi-exporter", ipmi_exporter_web_password=password)
                self.assertEqual((job["scrape_interval"], job["scrape_timeout"]), ("1m", "30s"))
                self.assertEqual("basic_auth" in job, bool(password))
                shared = scrape_job(ipmi_exporter_web_password=password)
                self.assertNotIn("scrape_interval", shared, "every other exporter's stays")
                dropped = [r["regex"] for r in shared["relabel_configs"] if r.get("action") == "drop"]
                self.assertIn("ipmi-exporter", dropped, "and it is scraped once")


class Mountstats(unittest.TestCase):
    def setUp(self):
        self.rules = scrape_job()["metric_relabel_configs"]

    def test_the_mountpoint_is_the_hosts(self):
        out = relabel(
            self.rules, {"__name__": "node_mountstats_nfs_mountpoint_info", "mountpoint": "/host/home"}
        )
        self.assertEqual(out["mountpoint"], "/home")
        nested = relabel(
            self.rules, {"__name__": "node_mountstats_nfs_mountpoint_info", "mountpoint": "/host/a/b"}
        )
        self.assertEqual(nested["mountpoint"], "/a/b")

    def test_only_the_per_mount_counters_and_the_named_operations_latency_stay(self):
        ops = role_defaults("prometheus")["prometheus_nfs_client_operations"]
        self.assertIn("WRITE", ops)
        for name, op, kept in (("node_mountstats_nfs_total_read_bytes_total", "", True),
                               ("node_mountstats_nfs_operations_requests_total", "WRITE", True),
                               ("node_mountstats_nfs_operations_response_time_seconds_total", "READ", True),
                               ("node_mountstats_nfs_operations_queue_time_seconds_total", "GETATTR", True),
                               ("node_mountstats_nfs_operations_major_timeouts_total", "COMMIT", True),
                               ("node_mountstats_nfs_operations_requests_total", "READDIRPLUS", False),
                               ("node_mountstats_nfs_operations_sent_bytes_total", "WRITE", False),
                               ("node_mountstats_nfs_operations_requests_total", "", False),
                               ("node_mountstats_nfs_transport_sends_total", "", False),
                               ("node_mountstats_nfs_event_vfs_open_total", "", False),
                               ("node_load1", "", True)):  # fmt: skip
            with self.subTest(name=name, operation=op):
                labels = {"__name__": name, **({"operation": op} if op else {})}
                out = relabel(self.rules, labels)
                self.assertEqual(out is not None, kept)
                if out:
                    self.assertNotIn("__tmp_nfs_keep", out, "the mark goes")

    def test_other_metrics_keep_their_mountpoint(self):
        out = relabel(self.rules, {"__name__": "node_filesystem_avail_bytes", "mountpoint": "/host/home"})
        self.assertEqual(out["mountpoint"], "/host/home")


class Slurmctld(unittest.TestCase):
    def test_each_set_is_scraped_at_the_interval_metrics_html_advises(self):
        # metrics.html "Performance Impact": each request takes slurmctld's locks; 60-120 s.
        values = {**role_defaults("prometheus_paths"), **role_defaults("prometheus"), **LONE, "ansible_managed": "",
                  "inventory_hostname": "m", "prometheus_slurmctld_targets": ["ctl:6817"]}  # fmt: skip
        cfg = yaml.safe_load(render(TEMPLATE, values))
        jobs = [j for j in cfg["scrape_configs"] if j["job_name"].startswith("slurmctld-")]
        self.assertEqual(len(jobs), len(values["prometheus_slurmctld_metrics"]))
        for job in jobs:
            seconds = int(job["scrape_interval"].rstrip("s"))
            self.assertTrue(60 <= seconds <= 120, job)
        self.assertNotIn("scrape_interval", scrape_job(), "the other jobs keep the global interval")


class Passwords(unittest.TestCase):
    """An endpoint behind basic authentication (roles/prometheus_paths) gets its password
    in a job of its own, never sent to another exporter, and Alertmanager its own."""

    def config(self, am="", ipmi=""):
        values = {**role_defaults("prometheus_paths"), **role_defaults("prometheus"), **LONE, "ansible_managed": "",
                  "inventory_hostname": "m", "prometheus_slurmctld_targets": [], "_prometheus_secrets_subdir": "secrets",
                  "alertmanager_web_password": am, "ipmi_exporter_web_password": ipmi}  # fmt: skip
        return yaml.safe_load(render(TEMPLATE, values))

    def test_open_endpoints_have_no_credentials(self):
        cfg = self.config()
        self.assertNotIn("basic_auth", str(cfg))

    def test_each_password_goes_only_where_it_is_asked(self):
        cfg = self.config(am="a", ipmi="i")
        jobs = {j["job_name"]: j for j in cfg["scrape_configs"]}
        self.assertEqual(
            jobs["ipmi-exporter"]["basic_auth"]["password_file"], "/etc/prometheus/secrets/ipmi-exporter"
        )
        self.assertIn(
            {"source_labels": ["module"], "regex": "ipmi-exporter", "action": "keep"},
            jobs["ipmi-exporter"]["relabel_configs"],
        )
        self.assertIn(
            {"source_labels": ["module"], "regex": "ipmi-exporter", "action": "drop"},
            jobs["cluster"]["relabel_configs"],
        )
        self.assertNotIn("basic_auth", jobs["cluster"])
        self.assertEqual(
            jobs["alertmanager"]["basic_auth"]["password_file"], "/etc/prometheus/secrets/alertmanager"
        )
        self.assertEqual(cfg["alerting"]["alertmanagers"][0]["basic_auth"]["username"], "prometheus")


if __name__ == "__main__":
    unittest.main()
