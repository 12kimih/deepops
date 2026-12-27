"""cluster_tools.actions and `usage actions`: every action a rule's notice is of is kept
for its person, however the delivery went; a notice tried again is one action while it
keeps coming back, and a new one after it cleared; the window's counts are what a login
prints, nothing when no rule acted, and nothing either when Prometheus fails."""

import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
LIBRARY = ROOT / "roles/cluster_tools_lib/files"
sys.path.insert(0, str(LIBRARY))
sys.path.insert(0, str(ROOT / "tests/lib"))
import bounds  # noqa: E402
from ansible_yaml import render, role_variables  # noqa: E402
from cluster_tools import action_usage, actions, i18n, notices, prom, rules, slack  # noqa: E402

DAY = 86400
NOW = 1_800_000_000


class LedgerTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)
        self.ledger = actions.Ledger(
            str(self.dir / "state/actions.json"), str(self.dir / "prom/actions.prom"), 7
        )

    def counts(self):
        values = prom.parse((self.dir / "prom/actions.prom").read_text())
        return {(dict(k[1])["user"], dict(k[1])["rule"], k[0]): float(v) for k, v in values.items() if k[1]}

    def test_a_retry_is_one_action_and_a_return_after_it_cleared_another(self):
        self.ledger.add("kim", [("ssh-rate", "ssh block login1 kim")], NOW)
        for minute in range(5, 60, 5):  # nobody got it: tried each run
            self.ledger.add("kim", [("ssh-rate", "ssh block login1 kim")], NOW + minute * 60)
        self.assertEqual(self.counts()[("kim", "ssh-rate", actions.COUNT)], 1)
        later = NOW + 55 * 60 + notices.CLEARED + 1
        self.ledger.add("kim", [("ssh-rate", "ssh block login1 kim")], later)
        self.assertEqual(self.counts()[("kim", "ssh-rate", actions.COUNT)], 2)
        self.assertEqual(self.counts()[("kim", "ssh-rate", actions.LAST)], later)

    def test_one_notice_of_several_rules_and_jobs_counts_each(self):
        self.ledger.add("kim", [("gpu-idle", 101), ("gpu-idle", 102)], NOW)
        self.ledger.add("kim", [("tunnel", "a"), ("disk", "b")], NOW + 60)
        self.ledger.add("lee", [("gpu-idle", 103)], NOW + 120)
        got = self.counts()
        self.assertEqual(got[("kim", "gpu-idle", actions.COUNT)], 2)
        self.assertEqual(got[("kim", "tunnel", actions.COUNT)], 1)
        self.assertEqual(got[("lee", "gpu-idle", actions.COUNT)], 1)
        self.assertIn(f"{actions.WINDOW} {7 * DAY}\n", (self.dir / "prom/actions.prom").read_text())

    def test_the_window_moves_on_a_publish_and_the_ledger_is_roots_alone(self):
        self.ledger.add("kim", [("gpu-idle", 1)], NOW)
        self.ledger.add("kim", [("gpu-idle", 2)], NOW + 3 * DAY)
        self.ledger.publish(NOW + 7 * DAY + 1)
        self.assertEqual(self.counts()[("kim", "gpu-idle", actions.COUNT)], 1)
        self.ledger.publish(NOW + 10 * DAY + 1)
        self.assertEqual(self.counts(), {})
        self.assertEqual(os.stat(self.ledger.path).st_mode & 0o777, 0o600)

    def test_the_directory_it_makes_is_open_to_nobody_else(self):
        for first in (lambda ledger: ledger.add("kim", [("gpu-idle", 1)], NOW), lambda ledger: ledger.publish(NOW)):  # fmt: skip
            with tempfile.TemporaryDirectory() as tmp:
                ledger = actions.Ledger(f"{tmp}/state/ledger.json", f"{tmp}/x.prom", 7)
                old = os.umask(0o022)
                self.addCleanup(os.umask, old)
                first(ledger)
                self.assertEqual(os.stat(f"{tmp}/state").st_mode & 0o777, 0o700)

    def test_a_damaged_ledger_starts_empty(self):
        Path(self.ledger.path).parent.mkdir(parents=True)
        Path(self.ledger.path).write_text("{not json")
        self.ledger.add("kim", [("gpu-idle", 1)], NOW)
        self.assertEqual(json.loads(Path(self.ledger.path).read_text())["people"]["kim"][0]["key"], "1")

    def test_a_config_without_both_paths_keeps_none(self):
        self.assertIsNone(actions.ledger_of({"actions_file": "", "actions_textfile": "/x"}))
        self.assertIsNotNone(
            actions.ledger_of({"actions_file": "/a", "actions_textfile": "/b", "actions_days": 7})
        )


class DmKeepsTests(unittest.TestCase):
    """Slack.dm keeps the actions first, whatever comes of the message: a person not
    linked, a cluster that tells no one; never in a dry run, and a failed write never
    stops the message."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)
        out = mock.patch("sys.stdout", io.StringIO())
        out.start()
        self.addCleanup(out.stop)

    def ledger(self):
        return actions.Ledger(str(self.dir / "actions.json"), str(self.dir / "actions.prom"), 7)

    def kept(self):
        path = self.dir / "actions.json"
        return json.loads(path.read_text())["people"] if path.exists() else {}

    def test_kept_for_a_person_not_linked_and_where_nobody_is_told(self):
        with self.assertRaises(slack.NotDelivered):
            slack.Slack("", tells=True, ledger=self.ledger()).dm(
                "", "x", kind="ssh", login="kim", events=[("ssh-rate", "k")]
            )
        with self.assertRaises(slack.NotDelivered):
            slack.Slack("", tells=False, ledger=self.ledger()).dm(
                "", "x", kind="idle-cancelled", login="lee", events=[("gpu-idle", 7)]
            )
        self.assertEqual(sorted(self.kept()), ["kim", "lee"])

    def test_nothing_kept_in_a_dry_run_nor_of_a_notice_of_no_action(self):
        with mock.patch("urllib.request.urlopen"), self.assertRaises(slack.NotDelivered):
            slack.Slack("", dry_run=True, tells=True, ledger=self.ledger()).dm(
                "", "x", kind="ssh", login="kim", events=[("ssh-rate", "k")]
            )
        with self.assertRaises(slack.NotDelivered):
            slack.Slack("", tells=True, ledger=self.ledger()).dm("", "x", kind="job", login="kim")
        self.assertEqual(self.kept(), {})

    def test_a_ledger_that_cannot_be_written_never_stops_the_message(self):
        broken = actions.Ledger("/nonexistent-dir/a/actions.json", "/nonexistent-dir/a.prom", 7)
        with mock.patch("os.makedirs", side_effect=PermissionError("no")), \
                mock.patch("sys.stderr", io.StringIO()) as err, self.assertRaises(slack.NotDelivered):  # fmt: skip
            slack.Slack("", tells=True, ledger=broken).dm(
                "", "x", kind="ssh", login="kim", events=[("ssh-rate", "k")]
            )
        self.assertIn("the ssh actions of kim were not kept", err.getvalue())


class FakeProm:
    def __init__(self, window, counts, lasts, fail=False):
        self.window, self.counts, self.lasts, self.fail = window, counts, lasts, fail

    def query(self, expr, at=None):
        if self.fail:
            raise OSError("timed out")
        if expr.startswith("max(" + actions.WINDOW):
            return [{"metric": {}, "value": [NOW, str(self.window)]}] if self.window else []
        table = self.counts if actions.COUNT + "{" in expr and expr.startswith("sum") else self.lasts
        assert 'user="kim"' in expr, expr
        return [{"metric": {"rule": r}, "value": [NOW, str(v)]} for r, v in table.items()]


class UsageActionsTests(unittest.TestCase):
    def run_brief(self, prom_):
        with mock.patch("cluster_tools.usage.context", return_value=("kim", 1000, {}, prom_)), \
                mock.patch("sys.stdout", io.StringIO()) as out:  # fmt: skip
            status = action_usage.main(["--brief"])
        return status, out.getvalue()

    def test_found_lists_each_rule_latest_first_within_the_window(self):
        prom_ = FakeProm(7 * DAY, {"gpu-idle": 2, "ssh-rate": 1, "tunnel": 1},
                         {"gpu-idle": NOW - DAY, "ssh-rate": NOW - 60, "tunnel": NOW - 8 * DAY})  # fmt: skip
        window, got = action_usage.found(prom_, "kim", NOW)
        self.assertEqual(window, 7 * DAY)
        self.assertEqual(
            got, [("ssh-rate", 1, NOW - 60), ("gpu-idle", 2, NOW - DAY)], "a stale count is left out"
        )
        doc = action_usage.document("kim", window, got, NOW)
        self.assertEqual(
            (doc["schema"], doc["command"], doc["status"], doc["window_days"]), (1, "usage actions", 0, 7)
        )
        self.assertEqual(doc["actions"][0]["title"], action_usage.described("ssh-rate")[0])

    def test_a_login_prints_nothing_when_no_rule_acted_or_prometheus_fails(self):
        self.assertEqual(self.run_brief(FakeProm(7 * DAY, {}, {})), (0, ""))
        self.assertEqual(self.run_brief(FakeProm(0, {}, {})), (0, ""))
        self.assertEqual(self.run_brief(FakeProm(7 * DAY, {}, {}, fail=True)), (0, ""))
        self.assertEqual(self.run_brief(None), (0, ""))

    def test_a_login_waits_a_limit_for_all_the_questions_together(self):
        """Each of the three questions had its own second: a slow Prometheus held a login 3 s."""

        class Slow(FakeProm):
            def query(self, *args, **kwargs):
                time.sleep(1)
                return super().query(*args, **kwargs)

        slow = Slow(7 * DAY, {"gpu-idle": 2}, {"gpu-idle": NOW - 60})
        # A parent may leave the signal ignored (git rebase does for what it starts): the limit
        # holds all the same, and what was there is there again.
        self.addCleanup(signal.signal, signal.SIGALRM, signal.getsignal(signal.SIGALRM))
        for left in (signal.SIG_IGN, signal.SIG_DFL):
            signal.signal(signal.SIGALRM, left)
            with mock.patch.object(action_usage, "BRIEF_LIMIT", 0.3):
                began = time.monotonic()
                self.assertEqual(self.run_brief(slow), (0, ""))
                self.assertLess(time.monotonic() - began, 2, "ended in the first question, of 3 s in all")
            self.assertEqual(signal.getsignal(signal.SIGALRM), left)
        with mock.patch.object(action_usage, "BRIEF_LIMIT", 60):
            self.assertIn("2 ", self.run_brief(slow)[1])

    def test_the_login_s_own_wait_ends_what_is_stuck_and_says_nothing(self):
        """timeout -s KILL ends itself with the command, and an interactive shell said "Killed"."""
        role = role_variables("cluster_tools")
        wait = float(role["_cluster_tools_actions_wait"])
        self.assertTrue(
            action_usage.BRIEF_LIMIT < wait < 1, "Python's start between them, less than a second in all"
        )
        with tempfile.TemporaryDirectory() as d:
            stuck = Path(d, "usage")
            stuck.write_text("#!/bin/sh\nexec sleep 20\n")
            stuck.chmod(0o755)
            hook = (ROOT / "roles/cluster_tools/templates/actions-hook.sh.j2").read_text()
            text = render(
                hook,
                {"ansible_managed": "x", "cluster_tools_bin_dir": d, "_cluster_tools_actions_wait": wait},
            )
            Path(d, "hook.sh").write_text(text.replace('[ "$(id -u)" -ne 0 ]', "true"))
            began = time.monotonic()
            shell = f"bash --norc --noprofile -ic '. {d}/hook.sh; echo done'"
            # Not the login's own mark, which says there that the lines were shown already.
            env = {k: v for k, v in os.environ.items() if k != "CLUSTER_ACTIONS_SHOWN"}
            done = subprocess.run(["script", "-qec", shell, "/dev/null"], stdin=subprocess.DEVNULL, env=env,
                                  capture_output=True, text=True, timeout=bounds.CHILD)  # fmt: skip
            self.assertEqual(done.stdout.split(), ["done"])
            self.assertGreater(time.monotonic() - began, wait)

    def test_a_login_nobody_reads_shows_no_trace(self):
        """The interpreter said "Exception ignored in ... BrokenPipeError" at its end: the
        closed pipe was passed over as a slow Prometheus is."""
        code = (
            "import sys, time; from unittest import mock; from cluster_tools import action_usage, cli\n"
            "cli.line_output()\n"
            "prom = mock.Mock(query=lambda e: [{'metric': {'rule': 'disk'}, 'value': [0, str(time.time())]}])\n"
            "with mock.patch('cluster_tools.usage.context', return_value=('kim', 1000, {}, prom)):\n"
            "    sys.exit(action_usage.main(['--brief']))\n"
        )
        reader, writer = os.pipe()
        os.close(reader)
        env = {**os.environ, "PYTHONPATH": str(LIBRARY)}
        with os.fdopen(writer, "wb") as closed:
            done = subprocess.run([sys.executable, "-c", code], stdout=closed, stderr=subprocess.PIPE,
                                  env=env, text=True, check=False)  # fmt: skip
        self.assertEqual(done.stderr, "")

    def test_where_nothing_is_kept_it_says_so_and_names_no_window(self):
        theme = mock.Mock(note=lambda pieces, indent=0: "".join(t for t, _ in pieces))
        self.assertIn("no record", action_usage.text("kim", 0, [], theme, NOW, brief=False))
        self.assertIn("last 7 days", action_usage.text("kim", 7 * DAY, [], theme, NOW, brief=False))

    def test_a_login_prints_each_rule_that_acted(self):
        with mock.patch("time.time", return_value=NOW):
            status, text = self.run_brief(FakeProm(7 * DAY, {"gpu-idle": 2}, {"gpu-idle": NOW - 60}))
        self.assertEqual(status, 0)
        self.assertIn("usage actions", text)
        self.assertIn("Idle GPU jobs", text)

    def test_the_terminal_says_every_rule_in_english(self):
        """2026-12-23: the login screen and `usage actions` named the rules in Korean."""
        with i18n.language(i18n.EN_LANG):
            titles = [action_usage.described(rule)[0] for rule in rules.BY_ID]
        self.assertEqual([t for t in titles if not t.isascii()], [])


if __name__ == "__main__":
    unittest.main()
