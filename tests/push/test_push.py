"""scripts/push.sh: checkouts of one clone check and push one at a time, in the order
they came; what is pushed is always what was checked.

Each test builds a throwaway origin (bare), a clone with a worktree beside it, and a
stub scripts/check.sh, and runs the real push.sh copied into the clone.
"""

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402

PUSH = ROOT / "scripts" / "push.sh"
ENV = {
    # Not the caller's own push settings: the suite also runs inside a push's check.
    **{
        k: v
        for k, v in os.environ.items()
        if not k.startswith("DEEPOPS_PUSH_") and k not in ("DEEPOPS_CONFIG_DIR", "DEEPOPS_CHECK_PRIORITY")
    },
    # The gate before the queue runs the check once more; the cases of the gate set it.
    "DEEPOPS_PUSH_GATE": "0",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
}


def git(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=cwd, env=ENV, check=True, capture_output=True, text=True, timeout=bounds.CHILD
    ).stdout.strip()


class Base(unittest.TestCase):
    """A throwaway origin, a clone with a worktree beside it, and the real push.sh."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.origin = self.tmp / "origin.git"
        git(self.tmp, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.clone = self.tmp / "clone"
        git(self.tmp, "clone", "-q", str(self.origin), str(self.clone))
        (self.clone / "scripts" / "deepops").mkdir(parents=True)
        shutil.copy(PUSH, self.clone / "scripts" / "push.sh")
        for name in ("scratch.sh", "export-tree.sh", "config-tree.sh"):
            shutil.copy(ROOT / "scripts" / "deepops" / name, self.clone / "scripts" / "deepops" / name)
        self.check(self.clone, "true")
        self.guards(self.clone, "cat >/dev/null")
        git(self.clone, "add", "-A")
        git(self.clone, "commit", "-q", "-m", "base")
        git(self.clone, "push", "-q", "origin", "HEAD:main")
        self.wt = self.tmp / "wt"
        git(self.clone, "worktree", "add", "-q", "--detach", str(self.wt), "origin/main")

    def check(self, checkout, body):
        path = checkout / "scripts" / "check.sh"
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    def guards(self, checkout, body):
        """A stub of the push guards (scripts/deepops/pre-push.sh), the refs on stdin."""
        path = checkout / "scripts" / "deepops" / "pre-push.sh"
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    def commit(self, checkout, name):
        (checkout / name).write_text(name)
        git(checkout, "add", name)
        git(checkout, "commit", "-q", "-m", name)

    def push(self, checkout, env=None, **kwargs):
        """push.sh in CHECKOUT; with no ENV, with no site config (none)."""
        return subprocess.run(
            ["bash", "scripts/push.sh"], cwd=checkout, env=env or {**ENV, "DEEPOPS_CONFIG_DIR": "none"},
            capture_output=True, text=True,
            timeout=bounds.CHILD, **kwargs,
        )  # fmt: skip

    def spawn(self, argv, **kwargs):
        """ARGV started in a session of its own, killed with everything it started when
        the test ends: a failed case must leave no lock holder or check behind (one
        holder's shell outlived its flock for eleven hours, 2026-11-24)."""
        proc = subprocess.Popen(argv, start_new_session=True, **kwargs)

        def stop():
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()

        self.addCleanup(stop)
        return proc

    def origin_files(self):
        return sorted(git(self.origin, "ls-tree", "--name-only", "main").split())


class Push(Base):
    def test_rebases_checks_and_pushes(self):
        self.commit(self.clone, "a")
        git(self.clone, "push", "-q", "origin", "HEAD:main")
        self.commit(self.wt, "b")
        out = self.push(self.wt)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("pushed", out.stdout)
        self.assertEqual(self.origin_files(), ["a", "b", "scripts"])
        self.assertIn("nothing to push", self.push(self.wt).stdout)

    def test_a_failed_check_pushes_nothing(self):
        self.commit(self.wt, "b")
        self.check(self.wt, "exit 1")
        git(self.wt, "commit", "-q", "-am", "failing check")
        self.assertNotEqual(self.push(self.wt).returncode, 0)
        self.assertEqual(self.origin_files(), ["scripts"])

    def test_uncommitted_changes_are_refused(self):
        (self.wt / "loose").write_text("x")
        out = self.push(self.wt)
        self.assertEqual(out.returncode, 2)
        self.assertIn("uncommitted changes", out.stderr)

    def test_a_dead_lock_of_gits_is_said_by_name(self):
        """git said "Unable to create packed-refs.lock: File exists" to everybody for a quarter
        of an hour, of a file a batch job's end had left (2026-12-26)."""
        self.commit(self.wt, "a")
        lock = self.clone / ".git" / "packed-refs.lock"
        lock.touch()
        os.utime(lock, (time.time() - 900,) * 2)
        done = self.push(self.wt)
        self.assertEqual(done.returncode, 1)
        self.assertIn(f"in the way: {lock}", done.stderr)
        self.assertRegex(done.stderr, r"made \d{4}-\d\d-\d\d .* by \w.*, 15 min ago")
        self.assertRegex(done.stderr, r"was killed holding it|may be held by process \d+")
        self.assertNotIn("a", self.origin_files())
        lock.unlink()
        young = self.clone / ".git" / "config.lock"  # a git at work holds one for a moment
        young.touch()
        self.assertEqual(self.push(self.wt).returncode, 0)

    def test_a_second_checkout_waits_for_the_first(self):
        lock = Path(git(self.clone, "rev-parse", "--absolute-git-dir")) / "deepops-push.lock"
        lock.write_text("pid 1, someone, /elsewhere, since then\n")
        # The holder keeps the lock until the push is blocked on it (the kernel lists the
        # waiting request in /proc/locks, "->" with the file's inode): the check needs no
        # lock, the push does. Released on that event, never after a time, so a loaded
        # host cannot make the push arrive after the holder has gone.
        waiting = f"grep -- '->' /proc/locks | grep -q ':{lock.stat().st_ino} '"
        holder = self.spawn(["flock", str(lock), "sh", "-c", f"until {waiting}; do sleep 0.1; done"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip
        while subprocess.run(["flock", "-n", str(lock), "true"]).returncode == 0:
            time.sleep(0.1)
        self.commit(self.wt, "b")
        out = self.push(self.wt)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("waiting to check and push for pid 1, someone", out.stderr)
        self.assertIsNotNone(holder.poll(), "pushed only after the holder let go")
        self.assertEqual(self.origin_files(), ["b", "scripts"])

    def test_origin_moving_during_the_check_checks_again(self):
        # The first check pushes another commit to origin from a second clone, as a push
        # made without push.sh would; the script rebases onto it and checks again.
        other = self.tmp / "other"
        git(self.tmp, "clone", "-q", str(self.origin), str(other))
        self.commit(other, "c")
        flag = self.tmp / "moved"
        self.check(
            self.wt,
            f"[ -e {flag} ] || {{ touch {flag}; git -C {other} push -q origin HEAD:main; }}",
        )
        git(self.wt, "commit", "-q", "-am", "check that moves origin once")
        self.commit(self.wt, "b")
        out = self.push(self.wt)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("deepops' origin moved since the check", out.stderr)
        self.assertEqual(self.origin_files(), ["b", "c", "scripts"])

    def test_checkouts_check_one_at_a_time_in_the_order_they_came_each_once(self):
        """2026-12-06: checks ran at the same time and pushed in turn, so each push made
        the checks of all the others stale: the later of two always checked twice, and
        ten starved each other for hours. A push now waits its turn in a queue and holds
        the lock through its one check: three checkouts, three checks, never two at
        once, each on the push before it."""
        log = self.tmp / "log"
        log.mkdir()
        self.check(
            self.clone,
            f"""[ -z "$(ls {log} | grep running)" ] || echo overlap >> {log}/overlaps
touch {log}/$(git log -1 --format=%s).running
sleep 0.5
echo "$(git log -1 --format=%s) $(git rev-parse HEAD^)" >> {log}/runs
rm {log}/$(git log -1 --format=%s).running""",
        )
        git(self.clone, "commit", "-q", "-am", "check that sees an overlap")
        git(self.clone, "push", "-q", "origin", "HEAD:main")
        base = git(self.origin, "rev-parse", "main")
        trees = [self.wt, self.tmp / "wt2", self.tmp / "wt3"]
        for tree in trees[1:]:
            git(self.clone, "worktree", "add", "-q", "--detach", str(tree), "origin/main")
        git(self.wt, "checkout", "-q", "--detach", "origin/main")
        runs = []
        for tree, name in zip(trees, "bcd"):
            self.commit(tree, name)
            runs.append(self.spawn(["bash", "scripts/push.sh"], cwd=tree,
                                   env={**ENV, "DEEPOPS_CONFIG_DIR": "none", "DEEPOPS_PUSH_TRAIN": "0"},
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))  # fmt: skip
            queue = Path(git(self.clone, "rev-parse", "--absolute-git-dir")) / "deepops-push.queue"
            while not (
                queue.is_dir()
                and len(list(queue.iterdir())) + sum(p.poll() is not None for p in runs) >= len(runs)
            ):
                time.sleep(0.05)  # its ticket is taken before the next one starts: the order is the tests'
        outs = [p.communicate(timeout=bounds.CHILD) for p in runs]
        self.assertEqual([p.returncode for p in runs], [0, 0, 0], outs)
        self.assertEqual(self.origin_files(), ["b", "c", "d", "scripts"])
        self.assertFalse((log / "overlaps").exists(), "never two checks at once")
        lines = (log / "runs").read_text().splitlines()
        self.assertEqual(
            [line.split()[0] for line in lines],
            ["b", "c", "d"],
            "one check each, in the order they came",
        )
        pushed = [base, git(self.origin, "rev-parse", "main~2"), git(self.origin, "rev-parse", "main~1")]
        self.assertEqual([line.split()[1] for line in lines], pushed, "each checked on the push before it")
        self.assertFalse(
            any("deepops' origin moved since the check" in err for _, err in outs), "no check was wasted"
        )
        self.assertEqual(sum("waiting in the queue behind" in err for _, err in outs), 2)
        self.assertEqual(list(queue.iterdir()), [], "a push leaves the queue when it ends")

    def queued(self, trees, names, check, env=None):
        """Pushes of TREES (each with one commit named from NAMES) that all wait in the
        queue before the first may check: the lock is held until every ticket is there.
        Returns (processes' (returncode, stdout, stderr), the check's log lines)."""
        log = self.tmp / "log"
        log.mkdir()
        self.check(
            self.clone,
            f'echo "$(basename "$PWD") $(ls | tr "\\n" " ")$(env | grep -o TRAIN_OF)" >> {log}/runs\n{check}',
        )
        git(self.clone, "commit", "-q", "-am", "check that logs")
        git(self.clone, "push", "-q", "origin", "HEAD:main")
        gitdir = Path(git(self.clone, "rev-parse", "--absolute-git-dir"))
        lock, queue = gitdir / "deepops-push.lock", gitdir / "deepops-push.queue"
        lock.write_text("pid 1, the test, /elsewhere, since then\n")
        release = self.tmp / "release"
        self.spawn(["flock", str(lock), "sh", "-c", f"until [ -e {release} ]; do sleep 0.05; done"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip
        while subprocess.run(["flock", "-n", str(lock), "true"]).returncode == 0:
            time.sleep(0.05)
        runs = []
        for tree, name in zip(trees, names):
            if not tree.exists():
                git(self.clone, "worktree", "add", "-q", "--detach", str(tree), "origin/main")
            else:
                git(tree, "checkout", "-q", "--detach", "origin/main")
            if callable(name):
                name(tree)
            else:
                self.commit(tree, name)
            runs.append(self.spawn(["bash", "scripts/push.sh"], cwd=tree,
                                   env={**ENV, "DEEPOPS_CONFIG_DIR": "none", **(env or {})},
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))  # fmt: skip
            while not (queue.is_dir() and len(list(queue.iterdir())) >= len(runs)):
                if runs[-1].poll() is not None:  # it ended without a place: never wait for it
                    release.touch()
                    self.fail(f"a push ended before it queued: {runs[-1].communicate()}")
                time.sleep(0.05)
        release.touch()
        outs = [p.communicate(timeout=bounds.CHILD) for p in runs]
        lines = (log / "runs").read_text().splitlines() if (log / "runs").exists() else []
        self.assertEqual(list(queue.iterdir()), [], "a push leaves the queue when it ends")
        return [(p.returncode, *out) for p, out in zip(runs, outs)], lines

    def test_the_pushes_waiting_ride_with_the_first_in_one_check(self):
        """2026-12-06: a dozen checkouts pushed one after another, a full check each,
        forty minutes a check on a shared host. The pushes waiting behind the first
        are now checked with it, once, and pushed together."""
        outs, lines = self.queued([self.wt, self.tmp / "wt2", self.tmp / "wt3"], "bcd", "true")
        self.assertEqual([rc for rc, _, _ in outs], [0, 0, 0], outs)
        self.assertEqual(self.origin_files(), ["b", "c", "d", "scripts"])
        self.assertEqual(len(lines), 1, "one check for the three")
        self.assertEqual(lines[0].split()[1:], ["b", "c", "d", "scripts"], "the check saw all of them")
        self.assertIn("carrying 2 waiting push(es)", outs[0][2])
        self.assertNotIn("TRAIN_OF", lines[0], "the check does not inherit the train's mark")
        for _, out, _ in outs[1:]:
            self.assertIn("already holds this checkout's changes", out)
        for tree in (self.wt, self.tmp / "wt2", self.tmp / "wt3"):
            self.assertEqual(git(tree, "rev-parse", "HEAD"), git(self.origin, "rev-parse", "main"))
        self.assertEqual(git(self.clone, "worktree", "list").count("\n"), 3, "the train's tree is gone")
        self.assertNotIn("push-train", git(self.clone, "branch", "--list"))

    def test_a_train_whose_check_fails_pushes_nothing_and_is_tried_with_half(self):
        outs, lines = self.queued(
            [self.wt, self.tmp / "wt2", self.tmp / "wt3"], "bcd", "[ ! -e d ]"
        )  # d is the bad one
        self.assertEqual([rc == 0 for rc, _, _ in outs], [True, True, False], outs)
        self.assertEqual(self.origin_files(), ["b", "c", "scripts"])
        self.assertIn("trying with half of them", outs[0][2])
        seen = [line.split()[1:] for line in lines]
        self.assertEqual(
            seen,
            [["b", "c", "d", "scripts"], ["b", "c", "scripts"]] + [["b", "c", "d", "scripts"]] * 2,
            "the three together; the first two (pushed); the second, at the head with nothing "
            "left of its own, carrying the bad one; the bad one alone",
        )

    def test_a_single_rider_of_a_failed_train_is_checked_alone(self):
        outs, lines = self.queued([self.wt, self.tmp / "wt2", self.tmp / "wt3"], "bdc", "[ ! -e d ]")
        self.assertEqual([rc == 0 for rc, _, _ in outs], [True, False, True], outs)
        self.assertEqual(self.origin_files(), ["b", "c", "scripts"])
        seen = [line.split()[1:] for line in lines]
        self.assertEqual(seen[:3], [["b", "c", "d", "scripts"], ["b", "d", "scripts"], ["b", "scripts"]],
                         "the three together, the head with its first rider, the head alone")  # fmt: skip
        self.assertIn(["b", "d", "scripts"], seen[3:], "the marked rider is checked alone, and fails")
        self.assertIn("each of the two is now checked alone", outs[0][2])

    def test_a_rider_that_does_not_apply_waits_its_turn(self):
        def write(text):
            def change(tree):
                (tree / "same").write_text(text)
                git(tree, "add", "same")
                git(tree, "commit", "-q", "-m", text)

            return change

        outs, lines = self.queued(
            [self.wt, self.tmp / "wt2", self.tmp / "wt3"], ["b", write("one"), write("two")], "true"
        )
        self.assertEqual([rc == 0 for rc, _, _ in outs], [True, True, False], outs)
        self.assertEqual(git(self.origin, "show", "main:same"), "one")
        self.assertIn("carrying 1 waiting push(es)", outs[0][2])
        self.assertEqual(len(lines), 1, "the one that does not apply cost no check")

    def test_a_waiting_push_of_an_older_script_is_not_carried(self):
        gitdir = Path(git(self.clone, "rev-parse", "--absolute-git-dir"))
        queue = gitdir / "deepops-push.queue"
        queue.mkdir()
        sleeper = self.spawn(["sleep", "600"])
        (queue / f"9{time.time_ns()}-{sleeper.pid}").write_text("pid of an older push.sh, no second line\n")
        self.commit(self.wt, "b")
        out = self.push(self.wt)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn("carrying", out.stderr)
        self.assertEqual(self.origin_files(), ["b", "scripts"])

    def test_what_is_pushed_is_the_commit_that_was_checked(self):
        """The check reads a worktree of the commit, never the checkout: an edit there
        while it runs is not read (2026-12-14: half-written changes failed a push's
        check), and a commit made there meanwhile stays behind and is said."""
        log = self.tmp / "log"
        log.mkdir()
        self.check(
            self.clone,
            f"""touch {log}/started
while [ ! -e {log}/go ]; do sleep 0.05; done
[ "$(cat b)" = b ]""",
        )
        git(self.clone, "commit", "-q", "-am", "check that waits")
        git(self.clone, "push", "-q", "origin", "HEAD:main")
        git(self.wt, "checkout", "-q", "--detach", "origin/main")
        self.commit(self.wt, "b")
        run = self.spawn(["bash", "scripts/push.sh"], cwd=self.wt,
                         env={**ENV, "DEEPOPS_CONFIG_DIR": "none", "DEEPOPS_PUSH_GATE": "0"},
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)  # fmt: skip
        deadline = time.monotonic() + bounds.CHILD
        while not (log / "started").exists():
            self.assertIsNone(run.poll(), "the check never started")
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)
        (self.wt / "b").write_text("half-written")
        self.commit(self.wt, "late")
        (log / "go").touch()
        _, err = run.communicate(timeout=bounds.CHILD)
        self.assertEqual(run.returncode, 0, err)
        self.assertEqual(self.origin_files(), ["b", "scripts"])
        self.assertEqual(git(self.origin, "show", "main:b"), "b")
        self.assertIn("is not pushed", err)

    def test_a_push_that_died_holds_no_place(self):
        queue = Path(git(self.clone, "rev-parse", "--absolute-git-dir")) / "deepops-push.queue"
        queue.mkdir()
        dead = subprocess.Popen(["true"])
        dead.wait()
        (queue / f"1000000000000000000-{dead.pid}").write_text("pid of a push that was killed\n")
        self.commit(self.wt, "b")
        out = self.push(self.wt)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(list(queue.iterdir()), [])

    def test_an_unmoved_origin_pushes_without_checking_again(self):
        runs = self.tmp / "runs"
        self.check(self.wt, f"echo run >> {runs}")
        git(self.wt, "commit", "-q", "-am", "counting check")
        out = self.push(self.wt)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(runs.read_text(), "run\n")


class Gate(Base):
    """Only a commit whose tree passed the full check takes a place in the queue; the
    queue's check is skipped when that tree passed with that config; an urgent push
    goes first and alone."""

    def counting(self, checkout, body="true"):
        runs = self.tmp / "runs"
        self.check(checkout, f'echo "$CHECK_FAIL_FAST $DEEPOPS_CHECK_PRIORITY" >> {runs}; {body}')
        git(checkout, "commit", "-q", "-am", "counting check")
        return runs

    def gated(self):
        return {**ENV, "DEEPOPS_CONFIG_DIR": "none", "DEEPOPS_PUSH_GATE": "1"}

    def record(self, checkout, config="none"):
        tree = git(checkout, "rev-parse", "HEAD^{tree}")
        passes = (
            Path(git(checkout, "rev-parse", "--path-format=absolute", "--git-common-dir"))
            / "deepops-check-passes"
        )
        passes.mkdir(exist_ok=True)
        (passes / f"{tree}-{config}").write_text("earlier\n")

    def test_an_unchecked_commit_is_checked_before_it_queues(self):
        runs = self.counting(self.wt)
        out = self.push(self.wt, env=self.gated())
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("checking it before it joins the queue", out.stderr)
        # Once before the queue (a hook's slot), once in it (the push's, fail-fast).
        self.assertEqual(runs.read_text(), "1 \n1 push\n")

    def test_the_pushs_settings_reach_no_check(self):
        """land.py's push checked the config's steps anew: they had no pass under its setting."""
        seen = self.tmp / "seen"
        self.check(self.wt, f"env | grep ^DEEPOPS_PUSH_ >>'{seen}'; true")
        git(self.wt, "commit", "-qam", "a check that tells")
        settings = {"DEEPOPS_PUSH_URGENT": "1", "DEEPOPS_PUSH_TRAIN": "2", "DEEPOPS_PUSH_GATE": "1"}
        out = self.push(self.wt, env={**self.gated(), **settings})
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(seen.read_text(), "")

    def test_the_push_guards_refuse_before_any_check(self):
        # They read only the commits; a refusal at the push came after a full check.
        runs, seen = self.counting(self.wt), self.tmp / "seen"
        self.guards(self.wt, f"cat >> {seen}; exit 1")
        git(self.wt, "commit", "-q", "-am", "refusing guards")
        for env, said in ((self.gated(), "not queued"), (None, "not pushed")):
            out = self.push(self.wt, env=env)
            self.assertEqual(out.returncode, 1, out.stderr)
            self.assertIn(f"the push guards refuse what this push sends (above); {said}", out.stderr)
            self.assertFalse(runs.exists())
        # What the push would send, from the commit after its rebase to origin's main.
        sent = f"HEAD {git(self.wt, 'rev-parse', 'HEAD')} refs/heads/main {git(self.wt, 'rev-parse', 'origin/main')}"
        self.assertEqual(seen.read_text().splitlines(), [sent, sent])
        self.assertEqual(self.origin_files(), ["scripts"])

    def test_a_failing_check_never_queues(self):
        runs = self.counting(self.wt, "exit 1")
        out = self.push(self.wt, env=self.gated())
        self.assertEqual(out.returncode, 1)
        self.assertIn("the check failed (above); not queued", out.stderr)
        self.assertEqual(runs.read_text(), "1 \n")
        queue = (
            Path(git(self.wt, "rev-parse", "--path-format=absolute", "--git-common-dir"))
            / "deepops-push.queue"
        )
        self.assertEqual(list(queue.glob("*")) if queue.exists() else [], [])
        self.assertEqual(self.origin_files(), ["scripts"])

    def test_a_passed_tree_queues_and_its_unmoved_pair_is_not_checked_again(self):
        runs = self.counting(self.wt)
        self.record(self.wt)
        out = self.push(self.wt, env=self.gated())
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("this tree passed the full check at earlier; queueing", out.stderr)
        self.assertIn("not checking it again", out.stderr)
        self.assertFalse(runs.exists())

    def test_a_passed_tree_whose_base_moved_is_checked_again_before_it_queues(self):
        runs = self.counting(self.wt)
        self.record(self.wt)
        self.commit(self.clone, "a")
        git(self.clone, "push", "-q", "origin", "HEAD:main")
        out = self.push(self.wt, env=self.gated())
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(runs.read_text(), "1 \n1 push\n")  # the rebased tree is another tree

    def test_a_branch_that_does_not_rebase_never_queues(self):
        runs = self.counting(self.wt)
        self.commit(self.clone, "same")
        git(self.clone, "push", "-q", "origin", "HEAD:main")
        (self.wt / "same").write_text("other")
        git(self.wt, "add", "same")
        git(self.wt, "commit", "-q", "-m", "conflicts")
        head = git(self.wt, "rev-parse", "HEAD")
        out = self.push(self.wt, env=self.gated())
        self.assertEqual(out.returncode, 1, out.stdout)
        self.assertIn("does not rebase onto origin/main", out.stderr)
        self.assertFalse(runs.exists())  # found before any check
        self.assertEqual(git(self.wt, "rev-parse", "HEAD"), head)  # left as it was

    def test_the_check_before_the_queue_reads_the_rebased_tree(self):
        runs = self.counting(self.wt)
        self.commit(self.clone, "a")
        git(self.clone, "push", "-q", "origin", "HEAD:main")
        out = self.push(self.wt, env=self.gated())
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(runs.read_text(), "1 \n1 push\n")
        self.assertIn("a", self.origin_files())

    def test_an_urgent_push_goes_first_and_alone(self):
        runs = self.counting(self.wt)
        out = self.push(self.wt, env={**self.gated(), "DEEPOPS_PUSH_URGENT": "1"})
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(runs.read_text(), "1 push\n")  # no check before the queue: at its head
        self.assertNotIn("carrying", out.stderr)
        # Its ticket's name sorts before any other's.
        script = (ROOT / "scripts" / "push.sh").read_text()
        self.assertIn('ticket="${queue}/${urgent:+0}$(date +%s%N)-$$"', script)
        self.assertIn('[[ -z "${urgent}" ]] || carry=0', script)


class SiteConfig(Base):
    """The check reads the site config at its origin's main, with the checkout's own
    unpushed commits on top, and never moves the checkout (a deploy may run from it)."""

    def setUp(self):
        super().setUp()
        self.config_origin = self.tmp / "config.git"
        git(self.tmp, "init", "-q", "--bare", "-b", "main", str(self.config_origin))
        self.config = self.tmp / "config"
        git(self.tmp, "clone", "-q", str(self.config_origin), str(self.config))
        (self.config / "setting").write_text("old\n")
        git(self.config, "add", "setting")
        git(self.config, "commit", "-q", "-m", "config base")
        git(self.config, "push", "-q", "origin", "HEAD:main")
        self.seen = self.tmp / "seen"
        self.check(self.wt, f'cat "$DEEPOPS_CONFIG_DIR/setting" > {self.seen}')
        git(self.wt, "add", "-A")
        git(self.wt, "commit", "-q", "-m", "check reads the config")

    def push_with_config(self):
        return self.push(self.wt, env={**ENV, "DEEPOPS_CONFIG_DIR": str(self.config)})

    def land_in_config(self, value):
        peer = self.tmp / "config-peer"
        if not peer.exists():
            git(self.tmp, "clone", "-q", str(self.config_origin), str(peer))
        git(peer, "pull", "-q", "--ff-only")
        (peer / "setting").write_text(value)
        git(peer, "commit", "-q", "-am", "peer")
        git(peer, "push", "-q", "origin", "HEAD:main")

    def test_a_config_change_a_peer_landed_is_checked_and_the_checkout_stays(self):
        self.land_in_config("new\n")
        head = git(self.config, "rev-parse", "HEAD")
        out = self.push_with_config()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.seen.read_text(), "new\n")
        self.assertEqual(git(self.config, "rev-parse", "HEAD"), head, "the checkout did not move")
        self.assertEqual((self.config / "setting").read_text(), "old\n")
        self.assertEqual(git(self.config, "worktree", "list").count("\n"), 0, "the throwaway tree is gone")

    def test_the_check_before_the_queue_reads_the_config_at_its_origin(self):
        self.check(self.wt, f'cat "$DEEPOPS_CONFIG_DIR/setting" >> {self.seen}')
        git(self.wt, "commit", "-q", "-am", "each check notes the config it read")
        self.land_in_config("new\n")
        out = self.push(
            self.wt, env={**ENV, "DEEPOPS_CONFIG_DIR": str(self.config), "DEEPOPS_PUSH_GATE": "1"}
        )
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("checking it before it joins the queue", out.stderr)
        self.assertEqual(self.seen.read_text(), "new\nnew\n", "both checks read the config's origin")
        self.assertEqual((self.config / "setting").read_text(), "old\n", "the checkout did not move")
        self.assertEqual(git(self.config, "worktree", "list").count("\n"), 0, "the throwaway tree is gone")

    def lands_once(self, push):
        """A check that notes its mode and the config it read, and runs PUSH the first time."""
        flag = self.tmp / "landed"
        self.check(self.wt, f'echo "${{1:-full}} $(cat "$DEEPOPS_CONFIG_DIR/setting")" >> {self.seen}; '
                            f"[ -e {flag} ] || {{ touch {flag}; {push}; }}")  # fmt: skip
        git(self.wt, "commit", "-q", "-am", "check that lands a change once")

    def config_peer(self):
        peer = self.tmp / "config-peer"
        git(self.tmp, "clone", "-q", str(self.config_origin), str(peer))
        (peer / "setting").write_text("new\n")
        git(peer, "commit", "-q", "-am", "peer")
        return f"git -C {peer} push -q origin HEAD:main"

    def test_a_config_change_landed_during_the_check_reruns_the_config_steps_only(self):
        self.lands_once(self.config_peer())
        out = self.push_with_config()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("only the site config's origin moved since the check", out.stderr)
        self.assertIn("running only the steps that judge the config", out.stderr)
        self.assertEqual(self.seen.read_text(), "full old\n--config new\n")

    def test_deepops_moving_during_the_check_redoes_all_of_it(self):
        self.commit(self.clone, "a")
        self.lands_once(f"git -C {self.clone} push -q origin HEAD:main; {self.config_peer()}")
        out = self.push_with_config()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("deepops' origin moved since the check", out.stderr)
        self.assertEqual(self.seen.read_text(), "full old\nfull new\n")

    def test_a_config_the_tree_fails_with_pushes_nothing(self):
        self.lands_once(self.config_peer())
        self.check(
            self.wt, (self.wt / "scripts/check.sh").read_text().split("\n", 1)[1] + '[ "$1" != --config ]'
        )
        git(self.wt, "commit", "-q", "-am", "the config steps fail")
        self.assertNotEqual(self.push_with_config().returncode, 0)
        self.assertEqual(self.seen.read_text(), "full old\n--config new\n")
        self.assertEqual(self.origin_files(), ["scripts"])

    def test_an_unpushed_config_commit_is_checked_on_top(self):
        self.land_in_config("new\n")
        (self.config / "other").write_text("mine\n")
        git(self.config, "add", "other")
        git(self.config, "commit", "-q", "-m", "my half of a pair")
        self.check(self.wt, f'cat "$DEEPOPS_CONFIG_DIR/setting" "$DEEPOPS_CONFIG_DIR/other" > {self.seen}')
        git(self.wt, "commit", "-q", "-am", "check reads both")
        out = self.push_with_config()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.seen.read_text(), "new\nmine\n")

    def test_uncommitted_config_edits_are_not_read(self):
        (self.config / "setting").write_text("half done\n")
        out = self.push_with_config()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.seen.read_text(), "old\n")
        self.assertEqual((self.config / "setting").read_text(), "half done\n")

    def test_a_config_commit_that_does_not_rebase_is_refused(self):
        self.land_in_config("theirs\n")
        (self.config / "setting").write_text("mine\n")
        git(self.config, "commit", "-q", "-am", "conflicting")
        out = self.push_with_config()
        self.assertEqual(out.returncode, 2)
        self.assertIn("do not rebase", out.stderr)
        self.assertEqual(self.origin_files(), ["scripts"], "nothing pushed")


# A stand-in for scripts/docs/generate.py: the site's page states deepops' "facts" file.
GENERATE = """import os, pathlib, sys
config = pathlib.Path(os.environ["DEEPOPS_CONFIG_DIR"])
want = pathlib.Path("facts").read_text()
page = config / "page"
if "--check" in sys.argv:
    sys.exit(0 if page.read_text() == want else 1)
page.write_text(want)
"""


class FindsTheConfig(Base):
    """A worktree has no config/ of its own: it checks with the clone's, and with no
    config anywhere it refuses unless told to check without one. Pushed from a worktree,
    the check had read no site config at all and passed a change that left its pages
    stale (2026-11-26)."""

    def setUp(self):
        super().setUp()
        self.seen = self.tmp / "seen"
        self.check(
            self.wt, f'cat "$DEEPOPS_CONFIG_DIR/setting" > {self.seen} 2>/dev/null || echo none > {self.seen}'
        )
        git(self.wt, "commit", "-q", "-am", "check reads the config")

    def test_a_worktree_checks_with_the_clones_config(self):
        # The clone's config: its own repository, as the site config is.
        origin = self.tmp / "config.git"
        git(self.tmp, "init", "-q", "--bare", "-b", "main", str(origin))
        git(self.tmp, "clone", "-q", str(origin), str(self.clone / "config"))
        (self.clone / "config" / "setting").write_text("the clone's\n")
        git(self.clone / "config", "add", "setting")
        git(self.clone / "config", "commit", "-q", "-m", "config")
        git(self.clone / "config", "push", "-q", "origin", "HEAD:main")
        out = self.push(self.wt, env=ENV)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.seen.read_text(), "the clone's\n")

    def test_no_config_anywhere_is_refused_unless_said(self):
        out = self.push(self.wt, env=ENV)
        self.assertEqual(out.returncode, 2)
        self.assertIn("no site config to check with", out.stderr)
        self.assertEqual(self.origin_files(), ["scripts"], "nothing pushed")
        out = self.push(self.wt, env={**ENV, "DEEPOPS_CONFIG_DIR": "none"})
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.seen.read_text(), "none\n")


class SitePages(Base):
    """A deepops change that makes the site's generated pages stale pushes them, already
    regenerated and checked, to the config's origin right after deepops."""

    def setUp(self):
        super().setUp()
        self.config_origin = self.tmp / "config.git"
        git(self.tmp, "init", "-q", "--bare", "-b", "main", str(self.config_origin))
        self.config = self.tmp / "config"
        git(self.tmp, "clone", "-q", str(self.config_origin), str(self.config))
        (self.config / "page").write_text("old\n")
        git(self.config, "add", "page")
        git(self.config, "commit", "-q", "-m", "config base")
        git(self.config, "push", "-q", "origin", "HEAD:main")
        (self.wt / "scripts" / "docs").mkdir()
        (self.wt / "scripts" / "docs" / "generate.py").write_text(GENERATE)
        (self.wt / "facts").write_text("old\n")
        self.check(self.wt, f'"{sys.executable}" scripts/docs/generate.py --check')
        git(self.wt, "add", "-A")
        git(self.wt, "commit", "-q", "-m", "pages from facts")
        self.env = {**ENV, "DEEPOPS_CONFIG_DIR": str(self.config), "DEEPOPS_PYTHON": sys.executable}

    def config_page(self):
        return git(self.config_origin, "show", "main:page")

    def test_a_change_that_stales_the_pages_pushes_them_with_it(self):
        head = git(self.config, "rev-parse", "HEAD")
        (self.wt / "facts").write_text("new\n")
        git(self.wt, "commit", "-q", "-am", "facts change")
        out = self.push(self.wt, env=self.env)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("pushed the site config's pages", out.stdout)
        self.assertEqual(git(self.origin, "show", "main:facts"), "new")
        self.assertEqual(self.config_page(), "new")
        message = git(self.config_origin, "log", "-1", "--format=%s", "main")
        self.assertEqual(
            message,
            f"docs: regenerate the pages from deepops {git(self.wt, 'rev-parse', '--short=12', 'HEAD')}",
        )
        self.assertEqual(git(self.config, "rev-parse", "HEAD"), head, "the checkout did not move")

    def test_pages_the_configs_hook_refuses_stop_the_push(self):
        hook = self.config / ".git" / "hooks" / "pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\necho no such deepops >&2\nexit 1\n")
        hook.chmod(0o755)
        (self.wt / "facts").write_text("new\n")
        git(self.wt, "commit", "-q", "-am", "facts change")
        before = git(self.origin, "rev-parse", "main")
        out = self.push(self.wt, env=self.env)
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("hook refused the pages", out.stderr)
        self.assertEqual(git(self.origin, "rev-parse", "main"), before)

    def test_pages_already_current_push_nothing_to_the_config(self):
        self.commit(self.wt, "b")
        before = git(self.config_origin, "rev-parse", "main")
        out = self.push(self.wt, env=self.env)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn("site config's pages", out.stdout + out.stderr)
        self.assertEqual(git(self.config_origin, "rev-parse", "main"), before)

    def peers_commit(self):
        """Another's commit on the config's origin, which this checkout has not."""
        peer = self.tmp / "config-peer"
        git(self.tmp, "clone", "-q", str(self.config_origin), str(peer))
        (peer / "other").write_text("theirs\n")
        git(peer, "add", "other")
        git(peer, "commit", "-q", "-m", "peer")
        git(peer, "push", "-q", "origin", "HEAD:main")

    def test_a_config_checkout_only_behind_its_origin_stops_no_push(self):
        self.peers_commit()
        (self.wt / "facts").write_text("new\n")
        git(self.wt, "commit", "-q", "-am", "facts change")
        out = self.push(self.wt, env=self.env)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(
            (self.config_page(), git(self.config_origin, "show", "main:other")), ("new", "theirs")
        )

    def test_a_commits_whole_check_is_of_the_config_its_push_will_leave(self):
        """Judged by the checkout's own config, a commit was refused for pages another's push
        had already made anew. The pass is the push's by the config's tree."""
        self.peers_commit()
        (self.wt / "facts").write_text("new\n")
        (self.config / ".git/hooks/pre-commit").write_text("#!/bin/sh\nexit 1\n")
        (self.config / ".git/hooks/pre-commit").chmod(0o755)
        script = (
            "set -euo pipefail; . scripts/deepops/scratch.sh; remote=origin branch=main said_by=commit pages=judged; "
            f"config={self.config}; . scripts/deepops/config-tree.sh; make_config_tree; "
            'echo "$(cat "$config_tree_dir/page" "$config_tree_dir/other" | paste -sd,)'
            '|$(git -C "$config_tree_dir" status --porcelain)|$(git -C "$config_tree_dir" rev-parse "HEAD^{tree}")"; '
            'drop_config_tree; echo "$(git -C "$config" worktree list | wc -l)"'
        )
        out = subprocess.run(["bash", "-c", script], cwd=self.wt, env=self.env, capture_output=True, text=True,
                             timeout=bounds.CHILD)  # fmt: skip
        self.assertEqual(out.returncode, 0, out.stderr)
        judged, left = out.stdout.split()
        page, changed, tree = judged.split("|")
        self.assertEqual((page, changed, left), ("new,theirs", "", "1"))
        (self.config / ".git/hooks/pre-commit").unlink()
        git(self.wt, "commit", "-q", "-am", "facts change")
        self.assertEqual(self.push(self.wt, env=self.env).returncode, 0)
        self.assertEqual(git(self.config_origin, "rev-parse", "main^{tree}"), tree)

    def test_unpushed_config_commits_behind_origin_are_refused(self):
        self.peers_commit()
        (self.config / "mine").write_text("mine\n")
        git(self.config, "add", "mine")
        git(self.config, "commit", "-q", "-m", "mine")
        (self.wt / "facts").write_text("new\n")
        git(self.wt, "commit", "-q", "-am", "facts change")
        out = self.push(self.wt, env=self.env)
        self.assertEqual(out.returncode, 2)
        self.assertIn("rebase or push them first", out.stderr)
        self.assertEqual(self.config_page(), "old")


if __name__ == "__main__":
    unittest.main()
