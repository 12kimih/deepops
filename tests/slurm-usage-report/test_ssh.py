"""The SSH rate notices, cluster_tools.usage_report --ssh, from cluster_tools.ssh_rate's
own metrics (no cluster needed)."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "tests/lib"))
from fake_slack import FakeDM, stopped_at  # noqa: E402
from cluster_tools import prom as prom_text  # noqa: E402
from cluster_tools import ssh_rate  # noqa: E402
from cluster_tools import usage_report as report  # noqa: E402

NOW = 1_800_000_000


class Prom:
    """Instant queries over the textfile ssh_rate.metrics writes, as host m."""

    def __init__(self, text):
        self.values = prom_text.parse(text)

    def query(self, expr, at=None):
        name, _, want = expr.partition("{")
        return [{"metric": {**dict(labels), "host": "m"}, "value": [0, v]}
                for (n, labels), v in self.values.items() if n == name]  # fmt: skip


def counts(sessions, blocked=(), start=NOW - 5):
    """The metrics of a login node where each of SESSIONS ({login: n}) opened n new
    sessions and each of BLOCKED is refused, from START."""
    with tempfile.TemporaryDirectory() as d:
        cfg = {"mode": "refuse", "window_minutes": 10, "warn_sessions": 90, "refuse_sessions": 100,
               "block_minutes": 10, "block_max_minutes": 60, "exempt_users": [], "state_dir": d,
               "textfile": os.path.join(d, "out.prom"), "docs_url": ""}  # fmt: skip
        for login, n in sessions.items():
            state = {"sessions": [NOW - 60 + i * 0.1 for i in range(n)]}
            if login in blocked:
                state.update(blocked_until=start + 605, block_start=start)
            Path(d, login).write_text(json.dumps(state))
        ssh_rate.metrics(cfg, NOW)
        return Path(cfg["textfile"]).read_text()


class Run(unittest.TestCase):
    CFG = dict(prometheus_url="", dm_log_channel="", slack_token="t", email_domain="", admin_channel="#admins",
               admin_mention="", user_map={"kim": "UKIM", "lee": "ULEE", "park": "UPARK"}, ssh_rate=True)  # fmt: skip

    def run_ssh(self, text, state, now=NOW, cfg=None):
        posted, made = [], []

        class Slack(FakeDM):
            token = "t"

            def __init__(self, *_, **__):
                made.append(self)

            def post(self, channel, text, blocks=None, thread_ts=None, cls=None):
                posted.append((channel, text))
                return "ts"

        cfg = dict(cfg or self.CFG, state_file=f"{state}/state.json")
        with (
            mock.patch.object(report, "Prometheus", lambda url: Prom(text)),
            mock.patch.object(report, "Slack", Slack),
            mock.patch.object(report.time, "time", lambda: now),
        ):
            report.ssh(cfg, mock.Mock(dry_run=False, to=None))
        # The actions each person's notice was of (cluster_tools.actions), told or not.
        self.kept = {login: got for s in made for login, got in getattr(s, "events", {}).items()}
        return posted

    def test_a_refusal_once_until_it_cleared_no_warning_and_no_channel_line(self):
        """No notice at the warning level; a refusal is told when it
        starts, and again only after it cleared (cluster_tools.notices CLEARED)."""
        text = counts({"kim": 95, "lee": 120, "park": 12}, blocked=("lee",))
        with tempfile.TemporaryDirectory() as d:
            posted = self.run_ssh(text, d)
            self.assertEqual([p[0] for p in posted], ["ULEE"], "kim at the warning level: nothing sent")
            lee = posted[0][1]
            self.assertIn("새 SSH 접속 차단", lee)
            self.assertIn(
                "까지\n이유: 최근 10분 새 접속 120번 (차단 기준 100번)", lee, "the real count, not the level"
            )
            self.assertNotIn("내 현황", lee, "facts only: no line naming a command")
            self.assertEqual(self.run_ssh(text, d, NOW + 300), [], "told already: nothing again")
            later = counts({"kim": 95, "lee": 120, "park": 12}, blocked=("lee",), start=NOW + 1200)
            self.assertEqual(self.run_ssh(later, d, NOW + 1200), [], "blocked again before it cleared")
            self.assertEqual(self.run_ssh(later, d, NOW + 3600), [], "nothing again while it lasts")
            gone = counts({"lee": 12})
            cleared = NOW + 3600 + report.notices.CLEARED
            self.assertEqual(self.run_ssh(gone, d, cleared), [])
            again = self.run_ssh(later, d, cleared + 300)
            self.assertEqual([p[0] for p in again], ["ULEE"], "a new block after it cleared")

    def test_a_record_of_a_warning_is_forgotten(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "ssh.json").write_text(json.dumps({"told": {"ssh warn login kim": NOW - 60}}))
            self.assertEqual(self.run_ssh(counts({"kim": 95}), d), [])
            self.assertEqual(json.loads(Path(d, "ssh.json").read_text())["told"], {})

    def test_a_person_not_linked_to_slack_is_not_recorded_as_told(self):
        """Told is a DM Slack confirmed. One for a person with no Slack
        member reached no one: it is no notice, and the next run tries again."""
        text = counts({"zed": 120, "kim": 120}, blocked=("zed", "kim"))
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual([p[0] for p in self.run_ssh(text, d)], ["UKIM"])
            told = json.loads(Path(d, "ssh.json").read_text())["told"]
            self.assertEqual([k for k in told if "zed" in k], [], "zed was told nothing")
            self.assertTrue([k for k in told if "kim" in k])
            self.assertEqual({login: [rule for rule, _ in got] for login, got in self.kept.items()},
                             {"zed": ["ssh-rate"], "kim": ["ssh-rate"]}, "both refusals kept for their person")  # fmt: skip

    def test_a_run_that_is_stopped_tells_nobody_again_and_the_rest_next(self):
        """Who was told was written once all were: a Ctrl-C in between had them told again."""
        text = counts({"kim": 120, "lee": 120, "park": 120}, blocked=("kim", "lee", "park"))
        with tempfile.TemporaryDirectory() as d:
            with stopped_at("lee"):
                self.run_ssh(text, d)
            self.assertEqual([p[0] for p in self.run_ssh(text, d, NOW + 300)], ["ULEE", "UPARK"])

    def test_off_tells_no_one(self):
        text = counts({"kim": 95})
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(self.run_ssh(text, d, cfg=dict(self.CFG, ssh_rate=False)), [])


if __name__ == "__main__":
    unittest.main()
