"""cluster_tools.login_load: a program that keeps asking the scheduler is found by what it
starts, whatever its name, and a tool that weighs a tree by the shared directory it has
open; both are ended with what they started, the shell a person types at never."""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "roles/cluster_tools_lib/files"), str(ROOT / "tests/cluster-tools-lib")]
from cluster_tools import login_load as load  # noqa: E402
from cluster_tools import login_leftovers as ll  # noqa: E402
from cluster_tools import slurm  # noqa: E402
from cluster_tools import prom  # noqa: E402
from cluster_tools.config import ConfigError  # noqa: E402
from test_login_leftovers import HZ, NOW, OTHER, UID, Host, scope  # noqa: E402

UPTIME = 10_000.0


def cfg(state, polling="enforce", tree_size="enforce", **over):
    return load.config({"modes": {"polling": polling, "tree-size": tree_size}, "state": str(state),
                        "people_uids": [1000, 60000], "filesystems": ["gpfs", "nfs4"], **over}, "test")  # fmt: skip


class Sample(unittest.TestCase):
    """On the real /proc, with a stand-in squeue."""

    def loop(self, command):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        client = Path(tmp.name) / "squeue"
        client.write_text("#!/bin/sh\nsleep 0.3\n")
        client.chmod(0o755)
        p = subprocess.Popen(["sh", "-c", command.format(squeue=client)], start_new_session=True)
        self.addCleanup(p.wait)
        self.addCleanup(os.killpg, p.pid, 9)
        time.sleep(0.5)
        return p

    def test_each_client_is_its_loops_through_shells_that_come_and_go(self):
        p = self.loop("while :; do sh -c '{squeue}; :'; done")
        seen = load.sample(seconds=3, step=0.05)
        mine = [n for key, n in seen.items() if key.startswith(f"{p.pid}:")]
        self.assertEqual(len(mine), 1, seen)
        self.assertGreaterEqual(mine[0], 5)

    def test_what_counts_is_the_same_question_asked_again(self):
        """One redraw of `sq` asks several things of each cluster: it is one asking of each."""
        p = self.loop("while :; do for q in nodes jobs parts; do {squeue} show $q & done; wait; done")
        many = self.loop("i=0; while :; do {squeue} -j $i; i=$((i+1)); done")
        seen = {int(k.split(":")[0]): n for k, n in load.sample(seconds=3, step=0.05).items()}
        self.assertLessEqual(seen[p.pid], 11)  # three clients every 0.3 s, one of each question
        self.assertGreaterEqual(seen[many.pid], 5, "a loop over the jobs asks one question")

    def test_a_program_that_asks_nothing_is_not_counted(self):
        p = self.loop("while :; do sleep 0.1; done")
        self.assertFalse([k for k in load.sample(seconds=1, step=0.05) if k.startswith(f"{p.pid}:")])


class Rule(unittest.TestCase):
    def setUp(self):
        self.h = Host(self)
        self.state = self.h.d / "state.json"
        (self.h.d / "proc/uptime").write_text(f"{UPTIME} 0\n")

    def judge(self, c, seen=(), sizes=(), state=None, now=NOW):
        state = {} if state is None else state
        return load.judge(c, ll.read(self.h.proc), dict(seen), set(sizes), state, now, UPTIME), state

    def test_a_loop_is_found_once_it_has_gone_on_for_the_whole_span(self):
        key = self.h.process(10, 1, "watch")
        c, state = cfg(self.state), {}
        for minute in range(10):
            found, state = self.judge(c, {key: 10}, state=state, now=NOW + minute * 60)
            self.assertEqual(found, [], minute)
        found, _ = self.judge(c, {key: 10}, state=state, now=NOW + 600)
        self.assertEqual([(f.kind, f.top.comm) for f in found], [("polling", "watch")])
        self.assertIn("the same 60 times a minute for 10 minutes", found[0].reason)

    def test_a_slow_asker_never_and_a_pause_starts_the_span_again(self):
        key = self.h.process(10, 1, "nextflow")
        c = cfg(self.state)
        old = {key: {"since": NOW - 3600, "last": NOW - 60}}
        every = int(load.SAMPLE / slurm.ASK_SECONDS)
        for count in (3, every, every + 1):  # every + 1: a sample that begins with a question
            self.assertEqual(self.judge(c, {key: count}, state=dict(old))[0], [], count)
        self.assertTrue(self.judge(c, {key: every + 2}, state=dict(old))[0])
        _, state = self.judge(c, {}, state=dict(old))
        self.assertIn(key, state, "missed once: forgiven")
        _, state = self.judge(c, {key: 10}, state={key: {"since": NOW - 3600, "last": NOW - 300}})
        self.assertEqual(state[key]["since"], NOW)

    def test_only_a_persons_login_process_is_judged(self):
        old = lambda key: {key: {"since": NOW - 3600, "last": NOW - 60}}  # noqa: E731
        for pid, how in ((20, {"uid": 0}), (21, {"cgroup": "0::/system.slice/x.service"}),
                         (22, {"cgroup": "0::/system.slice/slurmstepd.scope/job_5/step_0/user/task_0"})):  # fmt: skip
            key = self.h.process(pid, 1, "watch", **how)
            with self.subTest(how=how):
                self.assertEqual(self.judge(cfg(self.state), {key: 10}, state=old(key))[0], [])

    def test_a_tool_that_weighs_a_shared_tree_past_its_seconds(self):
        # started 1000 + pid ticks after the boot
        self.h.process(30, 1, "du", exe="/usr/bin/du")
        young = self.h.process(31, 1, "du", exe="/usr/bin/du")
        stat = self.h.d / "proc/31/stat"
        stat.write_text(stat.read_text().replace(" 1031\n", f" {int((UPTIME - 5) * HZ)}\n"))
        self.assertTrue(young)
        found, _ = self.judge(cfg(self.state), sizes=(30, 31))
        self.assertEqual([(f.kind, f.top.pid) for f in found], [("tree-size", 30)])

    def test_what_a_schedule_started_is_left_to_finish(self):
        """A nightly backup's du was ended; the script read no size and passed over its own
        safety check, three nights on (2026-12-26)."""
        du = {"exe": "/usr/bin/du"}
        self.h.process(60, 1, "cron", uid=0, cgroup="0::/system.slice/cron.service")
        self.h.process(61, 60, "backup")
        self.h.process(62, 61, "du", **du)
        own = f"0::/user.slice/user-{UID}.slice/user@{UID}.service/app.slice/x.service"
        self.h.process(63, 1, "du", cgroup=own, **du)
        self.h.process(64, 1, "du", cgroup=own, tty=34816, **du)  # a desktop's terminal
        self.h.process(65, 1, "bash", tty=34817, exe="/usr/bin/bash")
        self.h.process(66, 65, "du", tty=34817, **du)
        found, _ = self.judge(cfg(self.state), sizes=(62, 63, 64, 66))
        self.assertEqual([f.top.pid for f in found], [64, 66])

    def test_a_shared_directory_open_now_is_what_counts(self):
        shared, local = self.h.d / "data", self.h.d / "local"
        for i, d in enumerate((shared, local)):
            (d / "x").mkdir(parents=True)
            (d / "f").write_text("")
            self.h.process(40 + i, 1, "du")
            (self.h.d / f"proc/{40 + i}/fd").mkdir()
            os.symlink(d / "x", self.h.d / f"proc/{40 + i}/fd/3")
            (self.h.d / f"proc/{40 + i}/fdinfo").mkdir()
            (self.h.d / f"proc/{40 + i}/fdinfo/3").write_text(
                f"pos:\t0\nflags:\t0{os.O_DIRECTORY:o}\nmnt_id:\t1\n"
            )
        self.h.process(42, 1, "du")
        (self.h.d / "proc/42/fd").mkdir()
        os.symlink(shared / "f", self.h.d / "proc/42/fd/3")
        (self.h.d / "proc/42/fdinfo").mkdir()
        (self.h.d / "proc/42/fdinfo/3").write_text("pos:\t0\nflags:\t0100000\nmnt_id:\t1\n")
        read = [load.reads_shared(pid, [str(shared)], self.h.proc) for pid in (40, 41, 42, 99)]
        self.assertEqual(read, [True, False, False, False], "a file of it open is no walk")
        mounts = self.h.d / "mounts"
        mounts.write_text("a /data gpfs rw 0 0\nb / xfs rw 0 0\nc /my\\040home\\134x nfs4 rw 0 0\n")
        self.assertEqual(load.shared_mounts(["gpfs", "nfs4"], mounts), ["/data", "/my home\\x"])

    def run_rule(self, c, seen):
        ends = []
        real = load.end_login
        load.end_login = lambda rule, f, user, *a, **k: (
            ends.append((rule, f.kind, f.top.pid, len(f.procs))) or True
        )
        self.addCleanup(setattr, load, "end_login", real)
        values = load.run(c, {}, NOW, log=lambda line: None, proc_root=self.h.proc, names=lambda uid: f"u{uid}",
                          look=lambda root: seen, mounts=lambda types: [])  # fmt: skip
        return ends, values

    def remember(self, key):
        self.state.write_text(json.dumps({key: {"since": NOW - 3600, "last": NOW - 60}}))

    def test_enforce_ends_the_program_and_what_it_started_and_publishes_the_end(self):
        key = self.h.process(10, 1, "watch")
        self.h.process(11, 10, "sh")
        self.remember(key)
        ends, values = self.run_rule(cfg(self.state), {key: 10})
        self.assertEqual(ends, [("login-load", "polling", 10, 2)])
        self.assertEqual(values, {prom.key("rule_ended_timestamp_seconds", rule="login-load", user=f"u{UID}",
                                           kind="polling", process="watch"): int(NOW)})  # fmt: skip
        self.assertEqual(json.loads(self.state.read_text()), {})

    def test_nothing_is_ended_of_one_the_directory_does_not_name(self):
        key = self.h.process(10, 1, "watch")
        self.remember(key)
        with mock.patch.object(ll.forbidden, "end", return_value=True) as end:
            values = load.run(cfg(self.state), {}, NOW, log=lambda line: None, proc_root=self.h.proc, names=str,
                              look=lambda root: {key: 10}, mounts=lambda types: [])  # fmt: skip
        end.assert_not_called()
        self.assertEqual(values.pop(prom.key("rule_unnamed_accounts", rule="login-load")), 1)
        self.assertEqual(list(values.values()), [1], "it is still counted")

    def test_report_and_a_terminals_own_shell_are_published_and_left(self):
        key = self.h.process(10, 1, "watch")
        self.remember(key)
        ends, values = self.run_rule(cfg(self.state, polling="report"), {key: 10})
        self.assertEqual((ends, list(values.values())), ([], [1]))
        self.h.process(50, 1, "sshd", uid=OTHER, cgroup=scope(OTHER))
        shell = self.h.process(51, 50, "bash", uid=OTHER, tty=34816, exe="/usr/bin/bash", cgroup=scope(OTHER))
        self.remember(shell)
        ends, values = self.run_rule(cfg(self.state), {shell: 10})
        self.assertEqual(ends, [])
        self.assertEqual([dict(k[1])["process"] for k in values], ["bash"])

    def test_a_config_is_whole_and_off_does_not_look(self):
        for bad in ({"modes": {"polling": "enforce"}}, {"polling_minutes": 0}, {"mounts": []}):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                cfg(self.state, **{**bad}) if "modes" not in bad else load.config(
                    {**cfg(self.state), **bad}, "t"
                )
        looked = []
        load.run(cfg(self.state, polling="off", tree_size="off"), {}, NOW, proc_root=self.h.proc,
                 look=lambda root: looked.append(1), mounts=lambda t: looked.append(2))  # fmt: skip
        self.assertEqual(looked, [])


if __name__ == "__main__":
    unittest.main()
