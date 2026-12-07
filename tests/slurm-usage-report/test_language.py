"""Everything the reports say to people (the status channel's posts, the DMs) is Korean,
and shows no Markdown marker (cluster_tools.rich.problems: "*3개*의" in mrkdwn shows its stars):
no English word outside the names it shows (GPU, Slurm, Grafana, a node's state), a
command or path in backticks, a link, a mention or an emoji. The administrators' channel
and what sbatch prints stay English, as every terminal message does."""

import importlib.util
import re
import sys
import unittest
from collections import Counter
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import cards, disk_report, io_report, person_alerts, rich  # noqa: E402
from cluster_tools import usage_report as report  # noqa: E402


# The disk tests' Prometheus stand-in, the same site.
_spec = importlib.util.spec_from_file_location("disk_fixture", Path(__file__).with_name("test_disk.py"))
disk_fixture = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(disk_fixture)

# Names, not words: what the cluster and its tools are called.
NAMES = {"GPU", "QoS", "Slurm", "Grafana", "DM", "Docker", "SSH", "drain", "down", "node_exporter", "normal"}
FIXTURE = {
    "alice",
    "bob",
    "carol",
    "root",
    "mysql",
    "login",
    "nfs",
    "home",
    "shared",
    "datasets",
    "data",
    "old",
}
DROP = re.compile(r"```.*?```|`[^`]*`|<[^>]*>|\(https?://\S+\)|:[a-z_]+:|/\S*", re.S)


def english(text):
    """The English words in TEXT, names and fixtures left out. A table's cells are the
    cluster's (the reason Slurm gave, a QoS): only its header line is ours."""
    headers = " ".join(re.findall(r"```\n([^\n]*)\n.*?```", text, re.S))
    words = re.findall(r"[A-Za-z]{2,}", DROP.sub(" ", text) + " " + headers)
    return sorted({w for w in words if w not in NAMES and w not in FIXTURE})


def strings(node):
    """What a message shows: its blocks as cluster_tools.rich reads them, or its text."""
    if isinstance(node, dict):
        return rich.read([node])
    if isinstance(node, (list, tuple)):
        return " ".join(strings(v) for v in node)
    return node if isinstance(node, str) else ""


def a_job(jid, user, idle):
    return {"id": jid, "label": jid, "user": user, "gpus": [("n1", 0), ("n1", 1)], "gpu_type": "a10",
            "runtime": 9000, "qos": "normal", "util": 0.0 if idle else 50.0, "mem_gib": None, "mem_known": 0,
            "idle": idle, "idle_gpus": 2 if idle else 1, "running": True}  # fmt: skip


class Language(unittest.TestCase):
    def assertKorean(self, what, text):
        self.assertEqual(english(text), [], f"{what}: {text[:300]}")

    def assertShown(self, what, message):
        """MESSAGE (blocks, or a text sent as one) shows no Markdown marker (cluster_tools.rich.problems)."""
        if isinstance(message, str):
            message = rich.message(message)
            message = (message["text"], message["blocks"])
        self.assertEqual(rich.problems(message, what), [])

    def test_the_check_finds_english(self):
        self.assertEqual(
            english("Details in the thread  |  <https://x/|Grafana> `scancel 1`"),
            ["Details", "in", "the", "thread"],
        )
        self.assertEqual(
            english("```\nUSER  GPU\nalice  maintenance\n```"), ["USER"], "a header is checked, cells not"
        )

    def test_the_hourly_report_and_its_thread(self):
        jobs = [a_job("1", "alice", True), a_job("2", "bob", False)]
        data = {"jobs": jobs, "idle": jobs[:1], "total_gpus": 16, "now": 0, "due": ["alice"],
                "reasons": [("n2", "drain", "2026-01-01T00:00:00", "root", "maintenance")],
                "pending": {"carol": {"jobs": 1, "gpus": 2, "reasons": Counter({"Priority": 1}), "wait": 60}},
                "dashboard_url": "https://grafana.example/"}  # fmt: skip
        cfg = {"idle_util_threshold": 5, "idle_hours": 2, "cancel_after_hours": 6}
        idle = [dict(jobs[0], util_peak=0.0, state={"since": -9000, "notified": None})]
        text, summary = report.status_card(data, cfg)
        thread = report.hour_record(data, cfg, jobs[:1], [("n1", ["carol"]), ("n2", [])])
        sample = report.day_sample(data, jobs[:1])
        day = report.day_summary("2026-11-28", [sample, sample], "https://grafana.example/")
        self.assertShown("card", (text, summary))
        self.assertShown("day summary", day)
        for _, blocks in thread:
            self.assertShown("thread", blocks)
        for kind in report.IDLE_LEADS:
            self.assertShown(kind, report.idle_text(kind, idle, cfg, 0))
        self.assertKorean("text", text)
        self.assertKorean("card", strings(summary))
        self.assertKorean("day summary", strings(day))
        for _, blocks in thread:
            self.assertKorean("thread", strings(blocks))
        for kind in report.IDLE_LEADS:
            self.assertKorean(kind, report.idle_text(kind, idle, cfg, 0))

    def test_the_weekly_summary(self):
        rows = [{"user": "alice", "held": 120, "idle": 90}, {"user": "bob", "held": 10, "idle": 0}]
        self.assertKorean("weekly", strings(report.render_week(rows, 5)))
        self.assertShown("weekly", report.render_week(rows, 5))
        self.assertKorean("weekly, none", strings(report.render_week([], 5)))

    def test_the_disk_report_and_its_thread(self):
        announced = disk_fixture.site()
        announced.now["disk_quota_limit_from_timestamp_seconds"] = [
            disk_fixture.row(disk_fixture.NOW + disk_report.DAY, host="login", filesystem="/", user=u)
            for u in ("alice", "bob", "carol")
        ]
        for prom in (disk_fixture.site(), announced):
            data = disk_report.collect(prom, disk_fixture.NOW)
            (text, card), thread = disk_report.render(data, people={"alice", "bob"}, stale_days=60)
            self.assertShown("disk card", (text, card))
            for _, blocks in thread:
                self.assertShown("disk thread", blocks)
            self.assertKorean("text", text)
            self.assertKorean("card", strings(card))
            for _, blocks in thread:
                self.assertKorean("thread", strings(blocks))

    def test_the_dms(self):
        announced = disk_fixture.site()
        announced.now["disk_quota_limit_from_timestamp_seconds"] = [
            disk_fixture.row(disk_fixture.NOW + disk_report.DAY, host="login", filesystem="/", user=u)
            for u in ("alice", "bob")
        ]
        rows = [
            r
            for p in (disk_fixture.site(), announced)
            for r in disk_report.over_warn(disk_report.collect(p, disk_fixture.NOW))
        ]
        for row in rows:
            for holds in (False, True):
                self.assertKorean("disk DM", disk_report.dm_text(row, holds))
                self.assertShown("disk DM", disk_report.dm_text(row, holds))
        entry = {"files": 3, "bytes": 2**31, "next": disk_fixture.NOW, "stale_days": 60, "deferred": 2}
        self.assertKorean("purge DM", disk_report.purge_dm_text(("n1", "alice"), entry))
        self.assertShown("purge DM", disk_report.purge_dm_text(("n1", "alice"), entry))
        # Every DM goes out through cards.notice: the rule's title, then its facts.
        for item in (
            {"rule": "gpu-outside-job", "host": "n1", "user": "alice",
             "labels": {"process": "python", "device": "nvidia0"}},
            {"rule": "container-outside-slurm", "host": "n1", "user": "alice",
             "labels": {person_alerts.CONTAINERS: 2.0, person_alerts.CONTAINER_DAYS: 14.0}},
            {"rule": "container-login-node", "host": "n1", "user": "alice", "labels": {}},
            {"rule": "tunnel", "host": "n1", "user": "alice", "labels": {"process": "ngrok"}},
            {"rule": "exposed-port", "host": "n1", "user": "alice",
             "labels": {"process": "python", "port": "8888", "proto": "tcp", "address": "0.0.0.0"}},
            {"rule": "outbound-ssh", "host": "n1", "user": "alice",
             "labels": {person_alerts.SSH_LIMIT: (20.0, "minute", 30.0)}},
        ):  # fmt: skip
            text, blocks = cards.notice(item["rule"], person_alerts.dm_text(item))
            self.assertKorean(item["rule"], text)
            self.assertShown(item["rule"], (text, blocks))
        jobs_and_login = {"user": "alice", "mount": "/home", "seconds": 0.6, "share": 0.6, "held": 1800,
                          "jobs": [("n1", "10", 0.3), ("n2", "11", 0.1)], "logins": [("srv", 0.2)]}  # fmt: skip
        for item in (jobs_and_login, {**jobs_and_login, "jobs": []}):
            jobs = io_report.targets(item, 0.4)
            said = io_report.dm_text(
                item, 0.4, ["n1"], 10800, io_report.cancel_lines(jobs, 0, 3600, 0) if jobs else ()
            )
            self.assertKorean("I/O DM", said)
            self.assertShown("I/O DM", said)
            gone = io_report.cancelled_text(item, jobs, 0.4, ["n1"], 10800, 3600)
            self.assertKorean("I/O cancel DM", gone)
            self.assertShown("I/O cancel DM", gone)
        self.assertKorean("cancelled", report.job_lines([a_job("1", "alice", True)], "실행 후 취소"))


if __name__ == "__main__":
    unittest.main()
