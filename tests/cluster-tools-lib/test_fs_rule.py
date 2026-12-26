"""cluster_tools.fs_rule: what the filesystem rule ends, by its modes, from a stand-in
Prometheus and /proc; nothing is cancelled or signalled here."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import fs_rule  # noqa: E402

NOW = 1_800_000_000


class Prom:
    """Answers the rule's two queries: the holders, and a login holder's measures."""

    def __init__(self, holders, measures=None):
        self.holders, self.measures, self.asked = holders, measures or {}, []

    def query(self, expr):
        self.asked.append(expr)
        if expr.startswith("source_mount:fs_share:heavy"):
            return [{"metric": labels, "value": [NOW, str(share)]} for labels, share in self.holders]
        return [{"metric": {"measure": m}, "value": [NOW, str(v)]} for m, v in self.measures.items()]


JOB = (
    {"source": "job", "job_id": "77", "user": "u1", "account": "a", "partition": "p", "mountpoint": "/fs"},
    0.8,
)
LOGIN = ({"source": "login", "host": "login1", "user": "u2", "mountpoint": "/fs"}, 0.6)


def config(**kw):
    return {"fs_minutes": 15, "fs_cancel_jobs": "report", "fs_end_processes": "report", **kw}


class Holders(unittest.TestCase):
    def test_held_every_minute_of_the_rules_minutes(self):
        prom = Prom([JOB, LOGIN])
        got = fs_rule.holders(prom, 15)
        self.assertEqual(
            prom.asked,
            ["source_mount:fs_share:heavy and count_over_time(source_mount:fs_share:heavy[15m:1m]) >= 15"],
        )
        self.assertEqual([fs_rule.key(h) for h in got], ["job 77", "login login1 u2 /fs"])
        self.assertEqual(got[0]["share"], 0.8)


class Act(unittest.TestCase):
    def test_on_report_it_says_once_what_it_would_end_and_ends_nothing(self):
        state = {}
        found = {"key": "40:9", "pid": 40, "comm": "find", "moved": 900}
        with (
            mock.patch.object(fs_rule.ladder, "cancel") as cancel,
            mock.patch.object(fs_rule.login_procs, "end") as end,
        ):
            lines, failures = fs_rule.act(config(), Prom([JOB, LOGIN], {"meta": 0.6, "bytes": 0.1}), state, NOW, None,
                                          here="login1", uid_of=lambda u: 1003,
                                          find=lambda uid, mount, measure: found if measure == "meta" else None)  # fmt: skip
            again, _ = fs_rule.act(config(), Prom([JOB, LOGIN], {"meta": 0.6}), state, NOW + 60, None,
                                   here="login1", uid_of=lambda u: 1003, find=lambda *a: found)  # fmt: skip
        cancel.assert_not_called()
        end.assert_not_called()
        self.assertEqual(failures, [])
        self.assertEqual(lines, [
            "would end job 77 of u1 (fs-heavy: 80% of /fs while it was slow, 15 minutes)",
            "would end process 40 (find) of u2 on login1 (fs-heavy: 60% of /fs while it was slow, 15 minutes)",
        ])  # fmt: skip
        self.assertEqual(again, [], "said once a source")
        self.assertEqual(sorted(state["would"]), ["job 77", "login login1 u2 /fs"])

    def test_on_enforce_a_job_is_cancelled_under_the_rule_and_not_twice(self):
        state = {}
        with mock.patch.object(fs_rule.ladder, "cancel", return_value=True) as cancel:
            lines, failures = fs_rule.act(config(fs_cancel_jobs="enforce", fs_end_processes="off"),
                                          Prom([JOB, LOGIN]), state, NOW, "run", here="login1")  # fmt: skip
            again, _ = fs_rule.act(config(fs_cancel_jobs="enforce"), Prom([JOB]), state, NOW + 60, "run")
        cancel.assert_called_once_with("77", "fs-heavy", [], "run", user="u1")
        self.assertEqual(lines, ["ended job 77 of u1 (fs-heavy: 80% of /fs while it was slow, 15 minutes)"])
        self.assertEqual((failures, again), ([], []))

    def test_a_login_elsewhere_is_said_and_left(self):
        lines, _ = fs_rule.act(config(fs_end_processes="enforce"), Prom([LOGIN]), {}, NOW, None, here="hub")
        self.assertEqual(lines, ["u2's logins on login1 hold /fs (60%): not ended, they are on another host"])

    def test_on_enforce_the_login_process_is_ended_and_a_failure_said(self):
        found = {"key": "40:9", "pid": 40, "comm": "cp", "moved": 900}
        with mock.patch.object(fs_rule.login_procs, "end", return_value=False) as end:
            lines, failures = fs_rule.act(config(fs_end_processes="enforce"), Prom([LOGIN]), {}, NOW, None,
                                          here="login1", uid_of=lambda u: 1003, find=lambda *a: found)  # fmt: skip
        end.assert_called_once_with("40:9", 1003)
        self.assertEqual(lines, [])
        self.assertEqual(failures, ["ending process 40 (cp) of u2 on login1: still there after SIGKILL"])

    def test_a_preview_records_nothing(self):
        state = {"would": {}}
        lines, _ = fs_rule.act(config(fs_cancel_jobs="enforce"), Prom([JOB]), state, NOW, None, preview=True)
        self.assertEqual(len(lines), 1)
        self.assertEqual(state, {"would": {}})


def proc(root, pid, comm, *, uid=1003, rchar=0, syscr=0, cwd=None, session=1, tty=0):
    base = Path(root, str(pid))
    base.mkdir(parents=True, exist_ok=True)
    rest = ["S", "1", str(pid), str(session), str(tty)] + ["0"] * 14 + ["7"] + ["0"] * 10
    (base / "stat").write_text(f"{pid} ({comm}) {' '.join(rest)}\n")
    (base / "status").write_text(f"Name:\t{comm}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
    (base / "io").write_text(
        f"rchar: {rchar}\nwchar: 0\nsyscr: {syscr}\nsyscw: 0\nread_bytes: 0\nwrite_bytes: 0\n"
    )
    (base / "cgroup").write_text(f"0::/user.slice/user-{uid}.slice/session-3.scope\n")
    (base / "fd").mkdir(exist_ok=True)
    if cwd and not (base / "cwd").exists():
        os.symlink(cwd, base / "cwd")
    (base / "mountinfo").write_text(Path("/proc/self/mountinfo").read_text())


class LoginProcess(unittest.TestCase):
    def test_the_process_on_the_filesystem_that_did_the_most_of_the_measure(self):
        with tempfile.TemporaryDirectory() as d:
            mount, procs = Path(d, "fs"), Path(d, "proc")
            mount.mkdir()
            proc(procs, 10, "cp", rchar=0, syscr=0, cwd=mount)
            proc(procs, 11, "find", rchar=0, syscr=0, cwd=mount)
            proc(procs, 12, "bash", cwd=mount, session=12, tty=34816)  # a login shell: kept

            def later(_seconds):
                proc(procs, 10, "cp", rchar=10**9, syscr=100, cwd=mount)
                proc(procs, 11, "find", rchar=10**6, syscr=5000, cwd=mount)

            got = fs_rule.login_process(1003, str(mount), "bytes", proc_root=str(procs), sleep=later)
            self.assertEqual((got["pid"], got["comm"]), (10, "cp"))
            proc(procs, 10, "cp", rchar=0, syscr=0)
            proc(procs, 11, "find", rchar=0, syscr=0)
            got = fs_rule.login_process(1003, str(mount), "meta", proc_root=str(procs), sleep=later)
            self.assertEqual((got["pid"], got["comm"]), (11, "find"))
            self.assertIsNone(fs_rule.login_process(1003, str(mount), "meta", proc_root=str(procs),
                                                    sleep=lambda s: None))  # fmt: skip


if __name__ == "__main__":
    unittest.main()
