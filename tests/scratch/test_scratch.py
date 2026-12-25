"""scripts/deepops/scratch.sh: the one throwaway directory of the repository's own
scripts. A run's directory goes with the run, and a run that was killed outright has its
directory removed by the next run, never a live run's (2026-12-06: thousands of mktemp
directories and worktree copies of killed runs had stayed in /tmp)."""

import os
import re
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
from repo_scan import tracked  # noqa: E402

LIB = ROOT / "scripts" / "deepops" / "scratch.sh"
# Says its directory, then waits for a line before it drops it and ends.
RUN = f'set -euo pipefail; . "{LIB}"; scratch_dir dir run; echo "$dir"; read -r _; scratch_drop "$dir"'


class Scratch(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name) / "root"
        self.env = {**os.environ, "DEEPOPS_SCRATCH_ROOT": str(self.root)}

    def start(self, script=RUN):
        proc = subprocess.Popen(
            ["bash", "-c", script], env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )
        self.addCleanup(self.end, proc)
        return proc, Path(proc.stdout.readline().strip())

    def end(self, proc):
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=bounds.CHILD)
        for stream in (proc.stdin, proc.stdout):
            if stream:
                stream.close()

    def entries(self):
        return sorted(p.name for p in self.root.iterdir())

    def test_only_the_worktrees_of_runs_that_ended_are_removed(self):
        """Two Slurm jobs on one host may have a /tmp each: one job's check removed the
        entry of the other's tree, which it could not see (2026-12-26). A job killed
        outright still leaves its entry to the next run."""
        base = self.root.parent
        repo = base / "repo"
        git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "c"], check=True)
        lib = f'set -euo pipefail; . "{LIB}"; repo="{repo}"; '
        add = 'git -C "$repo" worktree add -q --detach --lock --reason "$(scratch_worktree_reason)" '

        def left():
            subprocess.run(["bash", "-c", lib + 'scratch_prune_worktrees "$repo"'], check=True, env=self.env)
            listed = subprocess.run(
                [*git, "worktree", "list"], check=True, capture_output=True, text=True
            ).stdout
            return {name for name in ("running", "here", "elsewhere") if f"/{name} " in listed}

        run, _ = self.start(lib + add + f'"{base}/running"; echo made; read -r _')
        shutil.rmtree(base / "running")  # not to be seen from here, as in another job's /tmp
        self.assertEqual(left(), {"running"})
        subprocess.run([*git, "worktree", "add", "-q", "--detach", "--lock", "--reason",
                        "scratch run on another-host by 1-1", str(base / "elsewhere")], check=True)  # fmt: skip
        shutil.rmtree(base / "elsewhere")
        subprocess.run(["bash", "-c", lib + add + f'"{base}/here"'], check=True, env=self.env)
        self.assertEqual(left(), {"running", "here", "elsewhere"}, "a directory that is there is swept first")
        shutil.rmtree(base / "here")
        self.assertEqual(left(), {"running", "elsewhere"})
        run.kill()  # as with its job
        run.wait(timeout=bounds.CHILD)
        self.assertEqual(left(), {"elsewhere"})
        old = time.time() - 4 * 86400
        os.utime(repo / ".git/worktrees/elsewhere/locked", (old, old))
        self.assertEqual(left(), set())

    def test_a_run_has_its_directory_under_the_one_root_and_takes_it_along(self):
        proc, path = self.start()
        self.assertEqual(path.parent, self.root)
        self.assertTrue(path.is_dir())
        self.assertEqual(self.entries(), [path.name, path.name + ".lock"])
        self.assertEqual(self.root.stat().st_mode & 0o777, 0o700)
        proc.stdin.write("\n")
        proc.stdin.flush()
        self.assertEqual(proc.wait(timeout=bounds.CHILD), 0)
        self.assertEqual(self.entries(), [])

    def test_a_killed_runs_directory_goes_at_the_next_run(self):
        dead, left = self.start()
        (left / "tree").mkdir()
        (left / "tree" / "file").write_text("x")
        # A read-only tree, as a copy of a Go module cache is.
        (left / "tree").chmod(0o500)
        dead.send_signal(signal.SIGKILL)
        dead.wait(timeout=bounds.CHILD)
        self.assertTrue(left.is_dir(), "nothing removed it: the run could not")
        proc, path = self.start()
        self.assertFalse(left.exists())
        self.assertEqual(self.entries(), [path.name, path.name + ".lock"])

    def test_the_bytecode_python_mirrored_for_a_run_goes_with_it(self):
        """PYTHONPYCACHEPREFIX mirrors a run's paths outside it: 199,000 files of runs long
        gone filled an account's file limit (2026-12-13)."""
        prefix = self.root.parent / "pycache"
        self.env["PYTHONPYCACHEPREFIX"] = str(prefix)
        proc, path = self.start()
        mirrored = Path(f"{prefix}{path}")
        mirrored.mkdir(parents=True)
        (mirrored / "x.pyc").write_text("x")
        proc.stdin.write("\n")
        proc.stdin.flush()
        self.assertEqual(proc.wait(timeout=bounds.CHILD), 0)
        self.assertFalse(mirrored.exists(), "dropped with its run")
        # One left by a run removed before: gone at the next run, a live run's kept.
        stale = Path(f"{prefix}{self.root}/check-gone")
        stale.mkdir(parents=True)
        live, path = self.start()
        kept = Path(f"{prefix}{path}")
        kept.mkdir(parents=True)
        _, _ = self.start()
        self.assertFalse(stale.exists())
        self.assertTrue(kept.exists())

    def test_a_live_runs_directory_stays(self):
        first, kept = self.start()
        second, other = self.start()
        self.assertTrue(kept.is_dir())
        self.assertNotEqual(kept, other)
        second.stdin.write("\n")
        second.stdin.flush()
        self.assertEqual(second.wait(timeout=bounds.CHILD), 0)
        self.assertTrue(kept.is_dir())
        self.assertTrue((self.root / (kept.name + ".lock")).exists())

    def test_a_directory_stays_while_a_process_the_run_started_lives(self):
        # The script is killed; what it started still works in the directory.
        script = f'set -euo pipefail; . "{LIB}"; scratch_dir dir run; echo "$dir"; sleep {bounds.CHILD} & echo $!; wait'
        proc, path = self.start(script)
        child = int(proc.stdout.readline())
        self.addCleanup(lambda: os.kill(child, signal.SIGKILL) if _alive(child) else None)
        proc.send_signal(signal.SIGKILL)
        proc.wait(timeout=bounds.CHILD)
        _, other = self.start()
        self.assertTrue(path.is_dir(), "its child holds the lock")
        os.kill(child, signal.SIGKILL)
        _wait_gone(child)
        _, third = self.start()
        self.assertFalse(path.exists())

    def test_a_stop_signalled_again_while_ending_still_ends_the_run_cleanly(self):
        # The cleanup takes a while (a check ends its steps); a second TERM arrives in it.
        script = (
            f'set -euo pipefail; . "{LIB}"; scratch_dir dir run; '
            'on_exit \'sleep 0.5; scratch_drop "$dir"; echo cleaned >&2\'; echo "$dir"; '
            "while :; do sleep 0.05; done"
        )
        proc = subprocess.Popen(
            ["bash", "-c", script], env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
        self.addCleanup(self.end, proc)
        path = Path(proc.stdout.readline().strip())
        for _ in range(3):
            proc.send_signal(signal.SIGTERM)
            time.sleep(0.1)
        self.assertEqual(proc.wait(timeout=bounds.CHILD), 143)
        self.assertEqual(proc.stderr.read().strip(), "cleaned")
        proc.stderr.close()
        self.assertFalse(path.exists())
        self.assertEqual(self.entries(), [])

    def test_nothing_outside_the_root_is_dropped(self):
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: outside.rmdir() if outside.exists() else None)
        subprocess.run(
            ["bash", "-c", f'. "{LIB}"; scratch_drop "{outside}"; scratch_drop ""'],
            env=self.env, check=True, timeout=bounds.CHILD,
        )  # fmt: skip
        self.assertTrue(outside.is_dir())


class Private(unittest.TestCase):
    """The root has a predictable name in /tmp: used only as this account's own
    directory, never one another account made first (it could hold or redirect what a
    run puts there)."""

    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.base = Path(holder.name)

    def private(self, path):
        return subprocess.run(
            ["bash", "-c", f'. "{LIB}"; private_dir "$1"', "_", str(path)],
            capture_output=True, text=True, timeout=bounds.CHILD,
        )  # fmt: skip

    def test_a_missing_directory_is_made_this_accounts_alone(self):
        done = self.private(self.base / "root")
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        st = (self.base / "root").stat()
        self.assertEqual((st.st_uid, st.st_mode & 0o7777), (os.getuid(), 0o700))

    def test_its_own_directory_is_used_and_closed_to_others(self):
        (self.base / "root").mkdir(mode=0o700)
        (self.base / "root" / "kept").write_text("x")
        self.assertEqual(self.private(self.base / "root").returncode, 0)
        self.assertTrue((self.base / "root" / "kept").exists())
        (self.base / "root").chmod(0o777)
        self.assertEqual(self.private(self.base / "root").returncode, 0)
        self.assertEqual((self.base / "root").stat().st_mode & 0o7777, 0o700)

    def test_another_accounts_directory_a_link_or_a_file_is_refused(self):
        theirs = Path("/usr")  # root's, as one another account made first would be
        done = self.private(theirs)
        self.assertEqual(done.returncode, 1)
        self.assertIn("/usr: owned by uid 0, not this account", done.stderr)
        self.assertEqual(theirs.stat().st_mode & 0o777, 0o755)  # left as it was
        (self.base / "target").mkdir(mode=0o700)
        (self.base / "link").symlink_to(self.base / "target")
        (self.base / "file").write_text("")
        for path in (self.base / "link", self.base / "file"):
            done = self.private(path)
            self.assertEqual(done.returncode, 1, path)
            self.assertIn("not a directory of this account's", done.stderr)

    def test_a_run_refuses_a_root_another_account_made(self):
        done = subprocess.run(
            ["bash", "-c", f'set -euo pipefail; . "{LIB}"; scratch_dir dir run; echo "$dir"'],
            env={**os.environ, "DEEPOPS_SCRATCH_ROOT": "/usr"}, capture_output=True, text=True,
            timeout=bounds.CHILD,
        )  # fmt: skip
        self.assertEqual((done.returncode, done.stdout), (1, ""))
        self.assertIn("owned by uid 0", done.stderr)


@unittest.skipUnless(
    os.access("/dev/shm", os.W_OK) and os.stat("/dev/shm").st_dev != os.stat(tempfile.gettempdir()).st_dev,
    "needs a second filesystem (/dev/shm)",
)
class Caches(unittest.TestCase):
    """A cache on another filesystem than the scratch root moves beside it; one already
    there stays. /dev/shm stands in for the home on another disk."""

    NAMES = "UV_CACHE_DIR PIP_CACHE_DIR PRE_COMMIT_HOME GOCACHE GOMODCACHE XDG_CACHE_HOME".split()

    def setUp(self):
        for name, where in (("near", None), ("far", "/dev/shm")):
            holder = tempfile.TemporaryDirectory(dir=where)
            self.addCleanup(holder.cleanup)
            setattr(self, name, Path(holder.name))
        self.root = self.near / "root"

    def caches(self, home, **env):
        """The variables local_caches leaves set, for a person whose home is HOME."""
        show = "; ".join(f'echo "{n}=${{{n}:-}}"' for n in [*self.NAMES, "PYTHONPYCACHEPREFIX"])
        done = subprocess.run(
            ["bash", "-c", f'set -euo pipefail; . "{LIB}"; local_caches; local_caches; {show}'],
            env={"PATH": os.environ["PATH"], "HOME": str(home), "DEEPOPS_SCRATCH_ROOT": str(self.root), **env},
            check=True, capture_output=True, text=True, timeout=bounds.CHILD,
        )  # fmt: skip
        return dict(line.split("=", 1) for line in done.stdout.splitlines())

    def test_caches_of_a_home_on_another_disk_move(self):
        got = self.caches(self.far, PYTHONPYCACHEPREFIX=str(self.far / "pyc"))
        self.assertEqual(got, {n: f"{self.root}/cache/{n}" for n in [*self.NAMES, "PYTHONPYCACHEPREFIX"]})

    def test_caches_on_the_same_disk_stay(self):
        got = self.caches(self.near)
        self.assertEqual(set(got.values()), {""})

    def test_a_cache_the_person_already_put_there_stays(self):
        mine = str(self.near / "uv")
        got = self.caches(self.far, UV_CACHE_DIR=mine)
        self.assertEqual((got["UV_CACHE_DIR"], got["GOCACHE"]), (mine, f"{self.root}/cache/GOCACHE"))
        self.assertEqual(got["PYTHONPYCACHEPREFIX"], "")  # never set where it was not

    def test_a_root_of_another_account_is_refused(self):
        done = subprocess.run(
            ["bash", "-c", f'. "{LIB}"; local_caches'], env={**os.environ, "DEEPOPS_SCRATCH_ROOT": "/usr"},
            capture_output=True, text=True, timeout=bounds.CHILD,
        )  # fmt: skip
        self.assertEqual(done.returncode, 1)
        self.assertIn("owned by uid 0", done.stderr)


class Slots(unittest.TestCase):
    """At most so many checks of the account at once, the push's check never behind
    hook runs, and a slot whose holder died free again (the kernel's flock)."""

    # Takes a slot (GENERAL general ones), says so, then waits for a line.
    HOLD = f'set -euo pipefail; . "{LIB}"; check_slot_take fd "$1" "$2"; echo "took $(check_slots_held)"; read -r _'

    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.env = {
            **os.environ,
            "DEEPOPS_SCRATCH_ROOT": str(Path(holder.name) / "root"),
            "CHECK_SLOT_SAY": "2",
        }
        self.env.pop("DEEPOPS_CHECK_PRIORITY", None)

    def hold(self, general=1, kind="check", **env):
        proc = subprocess.Popen(
            ["bash", "-c", self.HOLD, "_", str(general), kind], env={**self.env, **env},
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )  # fmt: skip
        self.addCleanup(self.end, proc)
        return proc

    def end(self, proc):
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=bounds.CHILD)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            stream.close()

    def test_a_free_slot_is_taken_at_once(self):
        start = time.monotonic()
        proc = self.hold(general=2)
        self.assertEqual(proc.stdout.readline().strip(), "took 1")
        self.assertLess(time.monotonic() - start, 2)
        self.assertEqual(self.hold(general=2).stdout.readline().strip(), "took 2")

    def test_all_slots_held_it_waits_says_for_whom_then_runs(self):
        first = self.hold()
        self.assertEqual(first.stdout.readline().strip(), "took 1")
        second = self.hold()
        line = second.stderr.readline()
        self.assertIn("check: waiting 0s for one of 1 check slots, held by: pid ", line)
        self.assertIn(", check, ", line)
        self.assertIn("check: waiting 2s", second.stderr.readline())  # said again, never silent
        first.stdin.write("\n")
        first.stdin.flush()
        first.wait(timeout=bounds.CHILD)
        self.assertEqual(second.stdout.readline().strip(), "took 1")
        self.assertIn("check: slot general-0 taken after", second.stderr.readline())

    def waiting(self, **kwargs):
        """A run that has said it waits (its ticket is then in line)."""
        proc = self.hold(**kwargs)
        self.assertIn("check: waiting 0s", proc.stderr.readline())
        return proc

    def release(self, proc):
        proc.stdin.write("\n")
        proc.stdin.flush()
        proc.wait(timeout=bounds.CHILD)

    def test_waiters_are_served_in_the_order_they_came(self):
        first = self.hold()
        self.assertEqual(first.stdout.readline().strip(), "took 1")
        line = [self.waiting() for _ in range(3)]
        self.release(first)
        for i, proc in enumerate(line):
            self.assertEqual(proc.stdout.readline().strip(), "took 1")
            self.assertTrue(all(later.poll() is None for later in line[i + 1 :]))
            self.release(proc)
        self.assertEqual(list((Path(self.env["DEEPOPS_SCRATCH_ROOT"]) / "check-waiters").iterdir()), [])

    def test_a_dead_waiter_holds_no_one_back(self):
        first = self.hold()
        self.assertEqual(first.stdout.readline().strip(), "took 1")
        dead, second = self.waiting(), self.waiting()
        dead.kill()
        dead.wait(timeout=bounds.CHILD)
        self.release(first)
        self.assertEqual(second.stdout.readline().strip(), "took 1")

    def test_a_hook_has_its_own_slot_beside_waiting_checks(self):
        first = self.hold()
        self.assertEqual(first.stdout.readline().strip(), "took 1")
        check = self.waiting()
        hook = self.hold(kind="hook")
        self.assertEqual(hook.stdout.readline().strip(), "took 2")
        second = self.waiting(kind="hook")  # the hooks' is held, and the check came first
        self.release(first)
        self.assertEqual(check.stdout.readline().strip(), "took 2")
        self.release(hook)
        self.assertEqual(second.stdout.readline().strip(), "took 2")

    def test_a_dead_holders_slot_is_free(self):
        dead = self.hold()
        self.assertEqual(dead.stdout.readline().strip(), "took 1")
        dead.kill()
        dead.wait(timeout=bounds.CHILD)
        start = time.monotonic()
        self.assertEqual(self.hold().stdout.readline().strip(), "took 1")
        self.assertLess(time.monotonic() - start, 2)

    def test_a_pushs_check_does_not_wait_behind_the_others(self):
        hook = self.hold()
        self.assertEqual(hook.stdout.readline().strip(), "took 1")
        push = self.hold(DEEPOPS_CHECK_PRIORITY="push")
        self.assertEqual(push.stdout.readline().strip(), "took 3", "the push's slot has two shares")
        # Its own slot held, a push takes a general one when free, else waits too.
        second = self.hold(DEEPOPS_CHECK_PRIORITY="push")
        self.assertIn("waiting 0s for one of 2 check slots", second.stderr.readline())


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _wait_gone(pid):
    """A killed child of a dead parent is reaped by init; until then it holds nothing."""
    for _ in range(bounds.CHILD * 10):
        try:
            with open(f"/proc/{pid}/stat") as f:
                if f.read().rsplit(")", 1)[1].split()[0] == "Z":
                    return
        except (FileNotFoundError, ProcessLookupError):  # reaped before the open, or between it and the read
            return
        time.sleep(0.1)


class Name(unittest.TestCase):
    """What the names must survive: the tests' temporary files live under them."""

    PLAIN = re.compile(r"/[A-Za-z0-9_/-]+")

    def default_root(self):
        env = {k: v for k, v in os.environ.items() if k != "DEEPOPS_SCRATCH_ROOT"}
        return subprocess.run(
            ["bash", "-c", f'. "{LIB}"; scratch_root'], env=env, check=True, capture_output=True, text=True,
            timeout=bounds.CHILD,
        ).stdout.strip()  # fmt: skip

    def handed_out(self, name):
        with tempfile.TemporaryDirectory() as holder:
            root = Path(holder) / "root"
            done = subprocess.run(
                ["bash", "-c", f'. "{LIB}"; scratch_dir dir {name}; echo "$dir"; scratch_drop "$dir"'],
                env={**os.environ, "DEEPOPS_SCRATCH_ROOT": str(root)}, check=True, capture_output=True, text=True,
                timeout=bounds.CHILD,
            )  # fmt: skip
            return Path(done.stdout.strip()).relative_to(root)

    def test_the_default_root_does_not_read_as_made_by_deepops(self):
        """2026-12-06: under /tmp/deepops-<uid> every test file was "named deepops", and
        the removals that tell deepops' files from a site's took the site's too."""
        sys.path.insert(0, str(ROOT / "plugins" / "module_utils"))
        import deepops_marks

        root = self.default_root()
        self.assertTrue(root.startswith("/tmp/"))
        self.assertFalse(deepops_marks.named_deepops(root + "/check-abcdef/tmp/tmpabcd1234/site.allow"))

    def test_the_names_are_plain_characters_only(self):
        """2026-12-06: a run directory "check.XXXXXX" put a dot in every temporary path,
        and a playbook that takes a mount of [A-Za-z0-9_/-] refused its test's fixture."""
        self.assertRegex(self.default_root(), f"^{self.PLAIN.pattern}$")
        for name in ("check", "hook", "config-hook", "push"):
            with self.subTest(name=name):
                self.assertRegex(str(self.handed_out(name)), rf"^{name}-[A-Za-z0-9]+$")

    def test_a_socket_under_a_runs_temporary_directory_has_room(self):
        """A unix socket's path is 108 bytes at most: the run's TMPDIR leaves a test's own
        temporary directory and socket name at least 60 of them."""
        longest = f"{self.default_root()}/config-hook-XXXXXX/tmp"
        self.assertLessEqual(len(longest), 48)


class OneWay(unittest.TestCase):
    """The repository's own scripts make no throwaway directory another way."""

    # A test script may use mktemp once it has put TMPDIR under a directory its EXIT trap
    # removes; the role and deploy scripts (scripts/generic, scripts/k8s, ...) are not the
    # repository's tooling and run once on a host.
    TOOLING = ("scripts/check.sh", "scripts/push.sh", "scripts/deepops/")

    def test_the_tooling_scripts_use_scratch_dir(self):
        offenders = []
        for path in tracked("*.sh"):
            rel = str(path.relative_to(ROOT))
            if not rel.startswith(self.TOOLING) or path == LIB:
                continue
            for number, line in enumerate(path.read_text().splitlines(), 1):
                code = line.split("#", 1)[0]
                if "mktemp -d" in code or "mktemp --directory" in code:
                    offenders.append(f"{rel}:{number}")
        self.assertEqual(offenders, [], "a directory of a run is scratch_dir's (scripts/deepops/scratch.sh)")

    def test_a_test_script_removes_what_its_cases_make(self):
        offenders = []
        for path in tracked("tests/*/run-tests.sh"):
            text = path.read_text()
            if "mktemp" in text and not ("trap 'rm -rf" in text and "EXIT" in text):
                offenders.append(str(path.relative_to(ROOT)))
        self.assertEqual(offenders, [], "a test script's temporary directories go at its exit")


if __name__ == "__main__":
    unittest.main()
