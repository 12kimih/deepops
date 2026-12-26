"""cluster_tools.forbidden: what a rule forbids is ended, the thing that was judged and no
other, and only where the rule is on enforce."""

import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import forbidden, prom  # noqa: E402


def stat(pid):
    return Path(f"/proc/{pid}/stat").read_text()


@unittest.skipUnless(hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"), "no pidfd here")
class End(unittest.TestCase):
    def child(self, *argv, **kw):
        child = subprocess.Popen(argv, **kw)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        return child

    def test_it_is_told_to_end_then_made_to(self):
        child = self.child("sleep", "300")
        self.assertTrue(forbidden.end(child.pid, forbidden.start_of(stat(child.pid)), lambda: None))
        self.assertEqual(child.wait(timeout=5), -signal.SIGTERM)
        stubborn = self.child(sys.executable, "-c", "import signal,time; signal.signal(15, signal.SIG_IGN); "
                              "print(1, flush=True); time.sleep(300)", stdout=subprocess.PIPE)  # fmt: skip
        self.addCleanup(stubborn.stdout.close)
        stubborn.stdout.read(1)  # it ignores SIGTERM by now
        start = forbidden.start_of(stat(stubborn.pid))
        self.assertTrue(forbidden.end(stubborn.pid, start, lambda: None, grace=0.5))
        self.assertEqual(stubborn.wait(timeout=5), -signal.SIGKILL)

    def test_another_process_with_the_pid_or_one_the_judge_refuses_is_left_alone(self):
        child = self.child("sleep", "300")
        start = int(forbidden.start_of(stat(child.pid)))
        self.assertTrue(forbidden.end(child.pid, start + 1, self.fail), "that process is gone")

        def refuse():
            raise PermissionError("a job's now")

        with self.assertRaises(PermissionError):
            forbidden.end(child.pid, start, refuse)
        self.assertIsNone(child.poll())

    def test_how_long_a_process_has_run(self):
        line = "7 (a (b) c) S 1 1 1 0 " + "0 " * 14 + f"{90 * os.sysconf('SC_CLK_TCK')} 0"
        self.assertEqual(forbidden.running_for(line, 100), 10)
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(forbidden.gone(d, 7, "1"), "nothing has the pid")


class Act(unittest.TestCase):
    FOUND = ({"user": "kim", "what": "a"}, {"user": "lee", "what": "b"}, {"user": "kim", "what": "c"})

    def test_nothing_is_ended_but_on_enforce_and_one_failure_stops_no_other(self):
        tried, said = [], []

        def end_one(item):
            tried.append(item["what"])
            if item["what"] == "b":
                raise PermissionError("no")
            return item["what"] == "a"

        for mode in ("report", "off"):
            self.assertEqual(
                forbidden.act(mode, "r", self.FOUND, end_one, said.append), ([], list(self.FOUND))
            )
        self.assertEqual((tried, said), ([], []))
        ended, left = forbidden.act("enforce", "r", self.FOUND, end_one, said.append)
        self.assertEqual(([i["what"] for i in ended], [i["what"] for i in left]), (["a"], ["b", "c"]))
        self.assertEqual(said, ["r: a of kim: ended", "r: b of lee: not ended: no", "r: c of kim: still there after SIGKILL"])  # fmt: skip

    def test_nothing_is_ended_of_an_account_without_a_name(self):
        """2026-12-26: a silent directory made an exempt administrator a number, and the
        rule ended the processes of 2004, no name of the exempt."""
        found = [
            {"user": "2004", "what": "a"},
            {"user": "kim", "what": "b"},
            {"user": "2004", "what": "c"},
            {"user": "2009", "what": "d", "listed": True},
        ]
        said = []
        self.assertEqual(forbidden.act("report", "r", found, self.fail, said.append), ([], found))
        self.assertEqual(forbidden.ended_series("r", [], {}, 1000), {}, "nothing stands still on report")
        ended, left = forbidden.act("enforce", "r", found, lambda item: True, said.append)
        self.assertEqual(([i["what"] for i in ended], [i["what"] for i in left]), (["b", "d"], ["a", "c"]))
        forbidden.act("enforce", "r", found[:1], self.fail, said.append)
        self.assertEqual(
            [line for line in said if "no name" in line],
            [
                "r: nothing ended of UID 2004: no name here (the directory does not answer, or the account is gone)"
            ],
            "once a run",
        )
        self.assertEqual(forbidden.ended_series("other", [], {}, 1000), {})
        self.assertEqual(
            forbidden.ended_series("r", [], {}, 1000), {prom.key("rule_unnamed_accounts", rule="r"): 1}
        )

    def test_an_end_is_published_until_it_is_old(self):
        def key(user):
            return prom.key(forbidden.SERIES, rule="r", user=user, process="x")

        kept = {key("new"): "900", key("old"): str(1000 - forbidden.KEEP), key("ahead"): "2000",
                prom.key(forbidden.SERIES, rule="other", user="a", process="x"): "900", prom.key("m"): "900"}  # fmt: skip
        got = forbidden.ended_series("r", [{"user": "now", "process": "x"}], kept, 1000)
        self.assertEqual(got, {key("new"): 900, key("now"): 1000})


class Say(unittest.TestCase):
    def test_a_run_goes_on_when_nobody_reads(self):
        """The ends are carried out before they are said: what follows publishes them."""
        run = (
            "import sys; sys.path.insert(0, sys.argv[1])\n"
            "from cluster_tools import cli, forbidden\n"
            "cli.line_output()\n"
            "row = {'user': 'user1', 'what': 'x'}\n"
            "ended, _ = forbidden.act('enforce', 'r', [row, row], lambda i: True, forbidden.say)\n"
            "print(len(ended), 'published', file=sys.stderr)\n"
        )
        ours, theirs = os.pipe()
        os.close(ours)
        lib = str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files")
        done = subprocess.run([sys.executable, "-B", "-c", run, lib], stdout=theirs, stderr=subprocess.PIPE)
        os.close(theirs)
        self.assertEqual((done.returncode, done.stderr), (0, b"2 published\n"))


if __name__ == "__main__":
    unittest.main()
