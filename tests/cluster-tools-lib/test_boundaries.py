"""Architecture checks: every process is bounded, and Slurm is reached through slurm.run.

A throttled Slurm RPC never fails, it stalls (the client library retries it for ever),
and a read from a hung NFS mount never returns, so an unbounded call hangs whatever
made it. cluster_tools.proc.run is the one way to start a process and refuses one
without a timeout; cluster_tools.slurm.run is the one way to call Slurm.
"""

import ast
import os
import re
import signal
import subprocess
import sys
import time
import unittest
import warnings
from pathlib import Path
from unittest import mock

ROLES = Path(__file__).resolve().parents[2] / "roles"
sys.path.insert(0, str(ROLES / "cluster_tools_lib/files"))
from cluster_tools import cli, proc, slurm  # noqa: E402

sys.path.insert(0, str(ROLES.parent / "tests/lib"))
from repo_scan import tracked  # noqa: E402

# All of the cluster's own Python: the cluster_tools package.
SOURCES = tracked("roles/cluster_tools_lib/files/*.py")
READER = ROLES / "cluster_tools_lib/files/cluster_tools/slurm.py"
PROC = ROLES / "cluster_tools_lib/files/cluster_tools/proc.py"
SLURM = (
    "scontrol", "squeue", "sinfo", "sacctmgr", "sacct", "scancel", "sprio", "sshare", "srun", "sbatch",
    "salloc", "sstat", "sdiag", "sreport", "scrontrol", "strigger", "sattach",
)  # fmt: skip


class BoundaryTests(unittest.TestCase):
    def test_only_proc_starts_processes(self):
        self.assertTrue(SOURCES, "no sources found")
        offenders = [
            f"{p.relative_to(ROLES)}:{n}"
            for p in SOURCES
            if p != PROC
            for n, line in enumerate(p.read_text().splitlines(), 1)
            if re.search(
                r"(subprocess|os\.system|os\.popen|os\.exec\w*|os\.spawn\w*|os\.posix_spawn\w*)\b", line
            )
        ]
        self.assertEqual(offenders, [], "start processes with cluster_tools.proc.run, which is bounded")

    def test_a_process_no_signal_ends_never_holds_the_caller(self):
        """One stuck in the kernel (nvidia-smi on a dead card): run() waited for it for ever."""
        ends, child = os.killpg, []
        with mock.patch.object(proc.os, "killpg", lambda pid, sig: child.append(pid)):
            with mock.patch.object(proc, "REAP_TIMEOUT", 0.2):
                began = time.monotonic()
                with warnings.catch_warnings(), self.assertRaises(proc.TimeoutExpired):
                    warnings.simplefilter("ignore", ResourceWarning)
                    proc.run(["sleep", "20"], timeout=0.2, capture_output=True)
        self.addCleanup(ends, child[0], signal.SIGKILL)
        self.assertLess(time.monotonic() - began, 5)

    def test_a_timeout_kills_what_the_process_started(self):
        # subprocess.run kills only its own child: a pipeline's members (a dump and its
        # gzip) outlived it and kept writing.
        marker = f"{os.getpid()}.25"
        with self.assertRaises(proc.TimeoutExpired):
            proc.run(["bash", "-o", "pipefail", "-c", '"$@" | cat', "bash", "sleep", marker], timeout=0.5)
        # Gone within a deadline, not a fixed pause: on a loaded host the killed process
        # may take longer than 0.2 s to leave the process table.
        deadline = time.monotonic() + 10
        while True:
            alive = subprocess.run(["pgrep", "-x", "-f", f"sleep {marker}"], capture_output=True, text=True)
            if not alive.stdout or time.monotonic() > deadline:
                break
            time.sleep(0.1)
        self.assertEqual(alive.stdout, "")

    def test_a_stream_gives_lines_as_printed_and_ends_its_session(self):
        """proc.stream: a program that runs until stopped (the nfsd probe) is bounded by its
        silence; whatever the block's end, nothing it started survives."""
        marker = f"{os.getpid()}.31"
        with proc.stream(["bash", "-c", 'printf "a\\377\\nb\\n"; sleep "$0" & wait', marker], silence=5) as (
            child,
            lines,
        ):
            self.assertEqual([next(lines), next(lines)], ["a\ufffd", "b"])
        self.assertIsNotNone(child.poll(), "the program ended with the block")
        deadline = time.monotonic() + 10
        while True:
            alive = subprocess.run(["pgrep", "-x", "-f", f"sleep {marker}"], capture_output=True, text=True)
            if not alive.stdout or time.monotonic() > deadline:
                break
            time.sleep(0.1)
        self.assertEqual(alive.stdout, "", "what it started is gone too")
        # The block ending while the program is still starting its child: a child forked
        # as the SIGTERM went out escaped it (a loaded host, 2026-12-07), the SIGKILL after
        # takes it.
        for _ in range(5):
            with proc.stream(["bash", "-c", 'sleep "$0" & wait', marker], silence=5):
                pass
        deadline = time.monotonic() + 10
        while True:
            alive = subprocess.run(["pgrep", "-x", "-f", f"sleep {marker}"], capture_output=True, text=True)
            if not alive.stdout or time.monotonic() > deadline:
                break
            time.sleep(0.1)
        self.assertEqual(alive.stdout, "", "nothing it started outlives the block")
        with self.assertRaises(proc.TimeoutExpired):
            with proc.stream(["sleep", "30"], silence=0.3) as (_, lines):
                list(lines)
        with proc.stream(["printf", "last"], silence=5) as (child, lines):
            self.assertEqual(list(lines), [], "a line with no newline is not a line")
            self.assertEqual(child.wait(), 0)
        with self.assertRaises(ValueError):
            with proc.stream(["true"], silence=0):
                pass

    def test_a_stream_waits_for_no_end_without_a_bound(self):
        """A program that closes its output and runs on, or is stuck in the kernel past any
        signal: both held the reader (and the unit's stop) for as long as they lived."""
        for script, said in (("exit 3", "exited 3"), ("kill -9 $$", "exited -9")):
            with proc.stream(["sh", "-c", script], silence=5) as (child, lines):
                self.assertEqual((list(lines), proc.ending(child)), ([], said))
            self.assertIsNotNone(child.returncode)
        began = time.monotonic()
        with mock.patch.object(proc, "REAP_TIMEOUT", 0.2):
            with proc.stream(["sh", "-c", "exec >&-; sleep 8"], silence=5) as (child, lines):
                self.assertEqual(list(lines), [])
                self.assertIn("closed its output and did not exit in 0.2 s", proc.ending(child))
            self.assertIsNotNone(child.returncode, "ended with the block all the same")
            with mock.patch.object(os, "killpg"):  # no signal ends it
                with proc.stream(["sleep", "8"], silence=5) as (stuck, _):
                    pass
        self.assertLess(time.monotonic() - began, 5)
        os.killpg(stuck.pid, signal.SIGKILL)
        os.waitpid(stuck.pid, 0)

    def test_proc_refuses_an_unbounded_call(self):
        for timeout in (None, 0, -1):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                proc.run(["true"], timeout=timeout)

    def test_proc_text_survives_bytes_that_are_not_utf8(self):
        out = proc.run(["printf", "job\\377name"], timeout=5, capture_output=True, text=True).stdout
        self.assertEqual(out, "job\ufffdname")

    def test_outcome_reports_instead_of_raising(self):
        # The validators' form: a failed probe is a finding, never a traceback.
        self.assertEqual(
            proc.outcome(["sh", "-c", "echo out; echo err >&2; exit 3"], timeout=5), (3, "out", "err")
        )
        self.assertEqual(proc.outcome(["printf", "a\\377"], timeout=5), (0, "a\ufffd", ""))
        self.assertEqual(proc.outcome(["cat"], timeout=5, input="in\n"), (0, "in", ""))
        self.assertEqual(proc.outcome(["sleep", "5"], timeout=0.2), (124, "", "timeout after 0.2s"))
        self.assertEqual(proc.outcome(["no-such-command-x"], timeout=5)[0], 127)
        self.assertEqual(proc.outcome(["/"], timeout=5)[0], 126)

    @staticmethod
    def slurm_argvs(tree):
        """Lines of every argv (a list or tuple literal) that starts with a Slurm command,
        wherever it is built: on the proc.run line or before it."""
        for node in ast.walk(tree):
            first = node.elts[0] if isinstance(node, (ast.List, ast.Tuple)) and node.elts else None
            # A bare name or an absolute path to one (/usr/bin/scancel).
            if isinstance(first, ast.Constant) and str(first.value).rsplit("/", 1)[-1] in SLURM:
                yield node.lineno

    def test_only_the_reader_calls_slurm(self):
        # slurm.run("scancel", id) is the way; an argv for proc.run, built on the same
        # line or anywhere before it, is not. cli.py only names commands for completion.
        offenders = [
            f"{p.relative_to(ROLES)}:{n}"
            for p in SOURCES
            if p not in (READER, ROLES / "cluster_tools_lib/files/cluster_tools/cli.py")
            for n in self.slurm_argvs(ast.parse(p.read_text()))
        ]
        self.assertEqual(offenders, [], "call Slurm through cluster_tools.slurm.run")

    def test_the_check_sees_an_argv_built_apart(self):
        tree = ast.parse(
            'argv = ["scancel", job]\nproc.run(argv, timeout=5)\nx = ("sinfo",)\ny = ["/usr/bin/srun"]\n'
        )
        self.assertEqual(list(self.slurm_argvs(tree)), [1, 3, 4])

    @staticmethod
    def job_calls(tree):
        """Lines of every call that names jobs to Slurm by id: one whose arguments begin
        with scancel, or with scontrol and, before anything not a literal, a job verb,
        `show job` or an update's JobId or JobName."""
        verbs = {"hold", "uhold", "holdu", "release", "requeue", "requeuehold", "suspend", "resume", "top",
                 "notify", "job", "jobs"}  # fmt: skip
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args or not isinstance(node.args[0], ast.Constant):
                continue
            words = [ast.unparse(a).strip("f'\"") for a in node.args]
            tool = words[0].rsplit("/", 1)[-1]
            if tool == "scancel" or (
                tool == "scontrol"
                and any(w in verbs or re.match(r"(?i)job(id|name)?=", w) for w in words[1:])
            ):
                yield node.lineno

    def test_only_the_reader_names_a_job_to_slurm(self):
        """A bare id can be a whole array (cluster_tools.slurm, Acting on one job)."""
        offenders = [
            f"{p.relative_to(ROLES)}:{n}"
            for p in tracked("roles/*/files/*.py")
            if p != READER
            for n in self.job_calls(ast.parse(p.read_text()))
        ]
        self.assertEqual(
            offenders, [], "act on a job with slurm.cancel or slurm.comment, read it with job_records"
        )
        acting = {
            f.name
            for f in ast.walk(ast.parse(READER.read_text()))
            if isinstance(f, ast.FunctionDef) and list(self.job_calls(f))
        }
        self.assertEqual(
            acting,
            {"cancel", "cancel_marked", "comment", "judge_again", "offer"},
            "each takes a record and names it by address()",
        )

    def test_the_check_sees_each_way_to_name_a_job(self):
        tree = ast.parse(
            'run("scancel", j)\nrun("scontrol", "update", f"JobId={j}", "x=1")\nrun("scontrol", "requeue", j)\n'
            'run("scontrol", "--json", "show", "job", j)\nhost.slurm("/usr/bin/scancel", *ids)\n'
            'run("scontrol", "update", f"nodename={n}", "state=drain")\nrun("scontrol", "show", "reservation", r)\n'
        )
        self.assertEqual(list(self.job_calls(tree)), [1, 2, 3, 4, 5])

    # Directory reads outside cluster_tools.cleanup, and why each may move an access time.
    OWN_LISTING = {
        "cleanup.py": "the shared walker itself",
        "scratch_space.py": "a descriptor cleanup.open_dir opened",
        "slurm_backup.py": "slurmctld's state directory: small, its own",
        "maintenance_window.py": "a cgroup's directory: no disk",
        "fs_usage.py": "the cgroup tree: no disk",
        "job_cgroup.py": "the cgroup hierarchy's slices and Slurm's scope: no disk",
        "package_mirror.py": "the mirror's own trees, which it wrote, once a day",
    }

    def test_trees_are_walked_through_the_shared_walker(self):
        """A listing moves the directory's access time: the weekly scan of a home server
        wrote 1.6 million inodes that way (2026-12-07). cleanup.walk, scandir and names
        read without."""
        found = {
            p.name
            for p in tracked("roles/cluster_tools_lib/files/cluster_tools/*.py")
            if re.search(r"\bos\.(scandir|walk|fwalk)\(|\.rglob\(", p.read_text())
        }
        self.assertEqual(found, set(self.OWN_LISTING))

    def test_the_reader_bounds_every_call(self):
        calls = [
            node
            for node in ast.walk(ast.parse(READER.read_text()))
            if isinstance(node, ast.Call) and ast.unparse(node.func) == "proc.run"
        ]
        self.assertTrue(calls, "the reader starts no process?")
        for call in calls:
            with self.subTest(line=call.lineno):
                self.assertIn("timeout", [k.arg for k in call.keywords])
        self.assertGreater(slurm.TIMEOUT, 0)

    def test_completers_are_bounded(self):
        for name, command in cli.COMPLETERS.items():
            if any(re.search(rf"\b{c}\b", command) for c in SLURM):
                with self.subTest(completer=name):
                    self.assertTrue(command.startswith("timeout "), command)


if __name__ == "__main__":
    unittest.main()
