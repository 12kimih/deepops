"""scripts/deepops/land.py: edits to origin's main in one command, through the commit's
hooks, push.sh's check (in a batch job where there are any) and push.sh itself.

The clone, its origin and the stub check are tests/push's; the hook is a stub that runs the
check as pre-commit.sh does, and sbatch one that runs the job's script at once.
"""

import os
import shutil
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
sys.path.insert(0, str(ROOT / "tests" / "push"))
import bounds  # noqa: E402
import test_push  # noqa: E402

# What a check leaves: the run it was, and a full pass's record, as check.sh keeps it.
CHECK = """
. scripts/deepops/scratch.sh
echo "${DEEPOPS_CHECK_WHOLE:+whole }$*" >>"$CHECKS"
! git ls-files --error-unmatch fail >/dev/null 2>&1 || { echo "FAILED 1s a step"; exit 1; }
printf '3\\t2\\t40\\t0\\t2 a slow step\\tNot taken: 2 a.txt\\t7\\n' >>"$DEEPOPS_CHECK_SUMMARY"
key="$(check_pass_key . none "${DEEPOPS_CHECK_TREE:-}")"
mkdir -p "$(dirname "$(check_pass_file "$key")")"; date >"$(check_pass_file "$key")"
"""
HOOK = """#!/bin/bash
export DEEPOPS_CHECK_TREE="$(git write-tree)"
exec bash scripts/check.sh --fast
"""
SBATCH = """#!/bin/bash
echo "$@" >>"$JOBS"
for a in "$@"; do case "$a" in --output=*) out="${a#--output=}" ;; esac; done
echo 42
IN_JOB=1 exec bash >"$out" 2>&1
"""


class Land(test_push.Base):
    def setUp(self):
        super().setUp()
        for name in ("land.py", "check_cache.py", "cli.py", "commit_message.py", "push_range.py"):
            shutil.copy(ROOT / "scripts/deepops" / name, self.clone / "scripts/deepops" / name)
        (self.clone / "scripts/check.sh").write_text("#!/bin/bash" + CHECK)
        self.git(self.clone, "add", "-A")
        self.git(self.clone, "commit", "-qm", "the tool")
        self.git(self.clone, "push", "-q", "origin", "HEAD:main")
        self.git(self.wt, "checkout", "-q", "-b", "topic", "origin/main")
        hook = self.clone / ".git/hooks/pre-commit"
        hook.write_text(HOOK)
        hook.chmod(0o755)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        # A batch job that left no result is cancelled: never one of this host's.
        (self.bin / "scancel").write_text("#!/bin/sh\n")
        (self.bin / "scancel").chmod(0o755)
        self.checks, self.jobs = self.tmp / "checks", self.tmp / "jobs"
        self.env = {
            **test_push.ENV,
            "DEEPOPS_CONFIG_DIR": "none",
            "CHECKS": str(self.checks),
            "JOBS": str(self.jobs),
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "PYTHONDONTWRITEBYTECODE": "1",
        }  # fmt: skip  the clone has no .gitignore for it
        self.env.pop("DEEPOPS_PUSH_GATE")

    git = staticmethod(test_push.git)

    def land(self, *args, status=0):
        done = subprocess.run(
            [sys.executable, "scripts/deepops/land.py", *args], cwd=self.wt, env=self.env, capture_output=True,
            text=True, errors="replace", timeout=bounds.CHILD,
        )  # fmt: skip
        self.assertEqual(done.returncode, status, done.stdout + done.stderr)
        return done.stdout + done.stderr

    def ran(self):
        return self.checks.read_text().splitlines() if self.checks.exists() else []

    def elsewhere(self, name):
        """Another checkout's commit on origin's main."""
        (self.clone / name).write_text(name)
        self.git(self.clone, "add", name)
        self.git(self.clone, "commit", "-q", "--no-verify", "-m", name)
        self.git(self.clone, "push", "-q", "origin", "HEAD:main")

    def test_one_check_for_the_commit_and_the_push(self):
        (self.wt / "a").write_text("a")
        said = self.land("--here", "-m", "fix: a", "a")
        self.assertEqual(self.ran(), ["whole --fast"])
        self.assertIn("a", self.origin_files())
        self.assertRegex(
            said,
            r"commit ok in \d+ s: 2 steps ran, 40 from the cache; longest 2 s, a slow step; 7 tests skipped [^\n]+\n +Not taken: 2 a.txt",
        )
        self.assertRegex(said, r"check ok in \d+ s: nothing to run")
        self.assertRegex(said, r"fix: a is on main, \d+ s in all")

    def test_a_branch_behind_main_moves_first_so_the_proof_is_of_what_lands(self):
        self.elsewhere("other")
        (self.wt / "a").write_text("a")
        self.land("--here", "-m", "fix: a", "a")
        self.assertEqual(self.ran(), ["whole --fast"])
        self.assertLessEqual({"a", "other"}, set(self.origin_files()))

    def test_commits_of_its_own_are_rebased_and_checked_as_they_land(self):
        (self.wt / "a").write_text("a")
        self.git(self.wt, "add", "a")
        self.git(self.wt, "commit", "-q", "--no-verify", "-m", "a")
        self.elsewhere("other")
        self.land("--here")
        self.assertEqual(self.ran(), [""], "the full check, once")
        self.assertLessEqual({"a", "other"}, set(self.origin_files()))

    def test_a_failure_lands_nothing_and_shows_its_end(self):
        (self.wt / "fail").write_text("")
        said = self.land("--here", "-m", "fix: a", "fail", status=1)
        self.assertIn("FAILED 1s a step", said)
        self.assertIn("commit.log", said)
        self.assertNotIn("fail", self.origin_files())

    def test_check_alone_pushes_nothing_and_the_push_after_it_checks_nothing(self):
        (self.wt / "a").write_text("a")
        self.land("--here", "--check", "-m", "fix: a", "a")
        self.assertNotIn("a", self.origin_files())
        self.land("--here")
        self.assertEqual(self.ran(), ["whole --fast"])
        self.assertIn("a", self.origin_files())

    def test_gits_upkeep_runs_in_none_of_it(self):
        """In a batch job it is killed with the job, holding the clone's packed-refs.lock."""
        trace = self.tmp / "trace"
        self.env["GIT_TRACE"] = str(trace)
        (self.wt / "a").write_text("a")
        self.elsewhere("other")
        self.land("--here", "--check", "-m", "fix: a", "a")
        said = trace.read_text()
        self.assertIn("rebase", said)
        self.assertNotRegex(said, r"(maintenance run|gc) --auto")

    def test_what_the_commit_would_leave_behind_is_refused_before_anything_runs(self):
        (self.wt / "a").write_text("a")
        (self.wt / "b").write_text("b")
        self.assertIn("?? b", self.land("--here", "-m", "fix: a", "a", status=2))
        self.assertIn("needs its message", self.land("--here", "a", status=2))
        self.git(self.wt, "reset", "-q")
        said = self.land("--here", "-m", "a, without its type\n\n" + "x " * 40, "a", status=2)
        self.assertRegex(said, r"the message: subject: not .*; line 3: \d+ characters")
        self.assertIn("nothing is staged", self.land("--here", "-m", "fix: a", status=2))
        self.assertEqual(self.ran(), [])

    def test_the_checks_run_in_a_batch_job_and_the_push_here(self):
        (self.bin / "sbatch").write_text(SBATCH)
        (self.bin / "sbatch").chmod(0o755)
        setup = self.tmp / "setup"
        setup.write_text('echo "set up" >>"$CHECKS"\n')
        self.git(self.wt, "config", "deepops.landSetup", str(setup))
        self.git(self.wt, "config", "deepops.landJob", "--account 'a b'")
        (self.wt / "a").write_text("a")
        # A clone on this host's own disk is no other host's: checked here all the same.
        self.assertNotIn("batch job", self.land("--check", "-m", "fix: a", "a"))
        self.assertFalse(self.jobs.exists())
        self.checks.unlink()
        shared = self.wt / "scripts/deepops/land.py"
        shared.write_text(
            shared.read_text().replace("os.stat(ROOT).st_dev in check_cache.digests().shared", "True")
        )
        (self.wt / "b").write_text("b")
        said = self.land("--cpus", "8", "-m", "fix: b", "b", "scripts")
        self.assertIn("batch job 42, 8 CPUs", said)
        self.assertEqual(self.ran(), ["set up", "whole --fast"])
        self.assertIn("--cpus-per-task=8", self.jobs.read_text())
        self.assertIn("--account a b", self.jobs.read_text())
        self.assertLessEqual({"a", "b"}, set(self.origin_files()))

    def test_a_series_is_a_commit_each_and_one_proof(self):
        for name in ("a", "b", "c"):
            (self.wt / name).write_text(name)
        said = self.land(
            "--here", "-m", "fix: a", "a", "--then", "b", "-m", "fix: b", "--then", "-m", "fix: c", "c"
        )
        self.assertEqual(self.ran(), ["--fast", "--fast", "whole --fast"])
        self.assertRegex(said, r"commit-2-of-3 ok")
        self.assertNotIn("Warning", said)
        self.assertRegex(said, r"check ok in \d+ s: nothing to run")
        log = self.git(self.wt, "log", "--format=%s", "--name-only", "-3", "origin/main").split()
        self.assertEqual(log, ["fix:", "c", "c", "fix:", "b", "b", "fix:", "a", "a"])

    def test_a_series_is_looked_over_before_anything_runs(self):
        for name in ("a", "b", "c"):
            (self.wt / name).write_text(name)
        a, then = ("--here", "-m", "fix: a", "a"), ("--then", "-m", "fix: b")
        for rest, word in (
            ((*then, "a", "b"), "a is in commit 1 and in commit 2"),
            ((*then, "scripts"), "commit 2 holds nothing"),
            (then, "commit 2 of the series names no path"),
            ((*then, "b"), "part of no commit.*\n.*c"),
            (("--then", "b"), "needs its message"),
        ):
            with self.subTest(rest=rest):
                self.assertRegex(self.land(*a, *rest, status=2), word)
        self.assertEqual((self.ran(), self.git(self.wt, "log", "--oneline", "origin/main..")), ([], ""))

    def test_a_series_that_fails_keeps_what_was_made_and_goes_on(self):
        (self.wt / "a").write_text("a")
        (self.wt / "fail").write_text("")
        said = self.land("--here", "-m", "fix: a", "a", "--then", "-m", "fix: b", "fail", status=1)
        self.assertIn("commit-2-of-2 FAILED", said)
        self.assertEqual(self.git(self.wt, "log", "--format=%s", "origin/main.."), "fix: a")
        self.git(self.wt, "reset", "-q")
        (self.wt / "fail").rename(self.wt / "b")
        self.land("--here", "-m", "fix: b", "b")
        self.assertLessEqual({"a", "b"}, set(self.origin_files()))

    def test_a_job_that_waits_says_for_what_once(self):
        (self.bin / "sbatch").write_text(SBATCH.replace("IN_JOB=1", "sleep 2.5\nIN_JOB=1"))
        (self.bin / "squeue").write_text('#!/bin/sh\necho "$@" >>"$JOBS.asked"\necho PENDING Priority\n')
        for name in ("sbatch", "squeue"):
            (self.bin / name).chmod(0o755)
        shared = self.wt / "scripts/deepops/land.py"
        shared.write_text(
            shared.read_text().replace("os.stat(ROOT).st_dev in check_cache.digests().shared", "True")
            .replace("FIRST_ASKED, ASK_SECONDS = 5, 60", "FIRST_ASKED, ASK_SECONDS = 0, 1")
        )  # fmt: skip
        said = self.land("-m", "fix: b", "scripts")
        self.assertEqual(said.count("the job waits for its turn: Priority"), 1)
        self.assertGreater(len(Path(f"{self.jobs}.asked").read_text().splitlines()), 1)

    def test_a_job_that_ends_without_a_result_is_said(self):
        (self.bin / "sbatch").write_text(SBATCH.replace("exec bash >", "exec echo no room >"))
        (self.bin / "sbatch").chmod(0o755)
        shared = self.wt / "scripts/deepops/land.py"
        shared.write_text(
            shared.read_text().replace("os.stat(ROOT).st_dev in check_cache.digests().shared", "True")
        )
        said = self.land("-m", "fix: b", "scripts", status=1)
        self.assertIn("ended without a result", said)
        self.assertIn("no room", said)

    def test_a_landing_that_is_stopped_takes_its_job_with_it(self):
        (self.bin / "sbatch").write_text("#!/bin/sh\necho 42\nexec sleep 60\n")
        (self.bin / "scancel").write_text('#!/bin/sh\nsleep 1\necho "cancelled $1" >>"$JOBS"\n')
        for name in ("sbatch", "scancel"):
            (self.bin / name).chmod(0o755)
        shared = self.wt / "scripts/deepops/land.py"
        shared.write_text(
            shared.read_text().replace("os.stat(ROOT).st_dev in check_cache.digests().shared", "True")
        )
        # A signal to the whole group (timeout, Ctrl-C) may end sbatch before land.py looks:
        # then sbatch has ended without a result, and the job may run on all the same.
        for alone, status in ((False, 130), (True, 1)):
            with self.subTest(sbatch_ends_first=alone):
                self.jobs.unlink(missing_ok=True)
                landing = self.spawn(
                    [sys.executable, "scripts/deepops/land.py", "-m", "fix: b", "scripts"], cwd=self.wt, env=self.env,
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, errors="replace",
                )  # fmt: skip
                self.addCleanup(landing.stdout.close)
                self.assertIn("batch job 42", landing.stdout.readline())
                if alone:
                    subprocess.run(["pkill", "-x", "sleep", "-P", str(landing.pid)], check=True)
                else:  # as who stops a whole tree does it: again, while scancel is at work
                    for _ in range(3):
                        os.killpg(landing.pid, signal.SIGTERM)
                        time.sleep(0.3)
                self.assertEqual(landing.wait(timeout=bounds.CHILD), status)
                self.assertEqual(self.jobs.read_text(), "cancelled 42\n")

    def test_main_that_moves_under_the_push_is_checked_again_and_lands(self):
        (self.wt / "a").write_text("a")
        # Another's commit lands between the check and the push: the first push.sh finds it.
        first = self.tmp / "first"
        push = self.wt / "scripts/push.sh"
        moved = (
            f'if [ "${{DEEPOPS_PUSH_GATE:-}}" = passed ] && [ ! -e {first} ]; then touch {first}; '
            f"(cd {self.clone}; echo x >x; git add x; git commit -qnm x; git push -q origin HEAD:main); fi\n"
        )
        push.write_text(push.read_text().replace("set -euo pipefail\n", "set -euo pipefail\n" + moved, 1))
        said = self.land("--here", "-m", "fix: a", "a", "scripts/push.sh")
        self.assertIn("main moved meanwhile", said)
        self.assertEqual(self.ran(), ["whole --fast", ""])
        self.assertLessEqual({"a", "x"}, set(self.origin_files()))


if __name__ == "__main__":
    unittest.main()
