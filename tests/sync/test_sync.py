"""scripts/deepops/sync.py moves the shared checkouts only forward, only when clean, and
never while a deploy holds its lock. Temporary repositories and lock directories only."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402

sync = in_tree.load("scripts/deepops/sync.py")


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout


def commit(repo, message):
    git(
        repo,
        "-c",
        "user.email=t@example.org",
        "-c",
        "user.name=t",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        message,
    )


class Checkouts(unittest.TestCase):
    """The checkouts locks: the account's one every run shares and, in the directory
    every administrator shares (a temporary one here), one per checkout."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.base = os.path.join(self.dir.name, "account")
        self.shared = os.path.join(self.dir.name, "shared")
        os.mkdir(self.shared, 0o770)
        lock = sync.deploy_lock
        for name, value in (("LOCKS", self.base), ("SHARED", self.shared)):
            self.addCleanup(setattr, lock, name, getattr(lock, name))
            setattr(lock, name, value)

    def close(self, fds):
        for fd in fds:
            os.close(fd)

    def test_a_run_sharing_it_stops_the_sync_and_the_sync_stops_a_run(self):
        fds, moving = sync.deploy_lock.share_checkouts(["/a"])
        self.assertEqual((len(fds), moving), (2, []))
        second, _ = sync.deploy_lock.share_checkouts(["/a"])  # runs do not hold each other back
        held, busy = sync.deploy_lock.hold_checkouts("sync", ["/a"])
        self.assertEqual(held, [])
        self.assertEqual(len(busy), 2)
        self.assertIn(f"pid {os.getpid()}", busy[0])  # named from the kernel's table
        self.close(fds + second)
        held, busy = sync.deploy_lock.hold_checkouts("pid 9, sync", ["/a"])
        self.assertEqual((len(held), busy), (2, []))
        self.assertEqual(sync.deploy_lock.share_checkouts(["/a"]), ([], ["pid 9, sync"] * 2))
        self.close(held)

    def test_a_run_of_another_account_holds_the_shared_checkout_lock(self):
        """Another account's run holds only the shared directory's lock of this
        checkout (its own account's lock is elsewhere): the sync still stops."""
        other = os.path.join(self.dir.name, "other-account")
        fds, _ = sync.deploy_lock.share_checkouts(["/a"], base=other)
        self.addCleanup(self.close, fds)
        held, busy = sync.deploy_lock.hold_checkouts("sync", ["/a"])
        self.assertEqual((held, len(busy)), ([], 1))
        held, busy = sync.deploy_lock.hold_checkouts("sync", ["/b"])  # another checkout moves
        self.assertEqual((len(held), busy), (2, []))
        self.close(held)

    def test_a_run_from_another_clone_does_not_hold_this_clones_sync(self):
        fds, _ = sync.deploy_lock.share_checkouts(["/hook-copy"])  # a commit hook's tree
        self.addCleanup(self.close, fds)
        held, busy = sync.deploy_lock.hold_checkouts("sync", ["/a"])
        self.assertEqual((len(held), busy), (2, []))
        self.close(held)

    def test_without_the_shared_directory_the_accounts_lock_alone(self):
        os.rmdir(self.shared)
        fds, moving = sync.deploy_lock.share_checkouts(["/a"])
        self.assertEqual((len(fds), moving), (1, []))
        self.close(fds)

    def test_main_refuses_while_a_run_holds_it(self):
        fds, _ = sync.deploy_lock.share_checkouts([str(sync.ROOT)], base=os.path.join(self.dir.name, "other"))
        self.addCleanup(self.close, fds)
        self.assertEqual(sync.main(["sync.py", "--dry-run"]), 1)


class Forward(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.origin, self.clone = base / "origin.git", base / "clone"
        seed = base / "seed"
        subprocess.run(["git", "init", "-q", "-b", "main", str(seed)], check=True)
        commit(seed, "one")
        subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(self.origin)], check=True)
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.clone)], check=True)
        self.seed = seed
        git(seed, "remote", "add", "origin", str(self.origin))

    def tearDown(self):
        self.tmp.cleanup()

    def advance(self):
        commit(self.seed, "two")
        git(self.seed, "push", "-q", "origin", "main")

    def test_moves_forward(self):
        self.advance()
        self.assertIn("would move", sync.forward(self.clone, dry_run=True)[0])
        self.assertIn("moved", sync.forward(self.clone, dry_run=False)[0])
        self.assertIn("up to date", sync.forward(self.clone, dry_run=False)[0])

    def test_changed_files_are_left_alone(self):
        Path(self.clone, "f").write_text("x")
        git(self.clone, "add", "f")
        self.advance()
        self.assertIn("left alone", sync.forward(self.clone, dry_run=False)[0])

    def test_local_commits_are_left_alone(self):
        commit(self.clone, "mine")
        self.advance()
        self.assertIn("has commits", sync.forward(self.clone, dry_run=False)[0])


class WritesTheExpectedState(unittest.TestCase):
    """After a move, the expected component state goes where this machine's node_exporter
    reads it; where that directory is not, it is said and the sync goes on."""

    def module(self, where):
        sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
        import component_expected

        class Here:
            State, textfile, write = (
                component_expected.State,
                component_expected.textfile,
                component_expected.write,
            )

            @staticmethod
            def expected_path(config):
                return where

        return Here

    def test_written_into_the_directory_and_said(self):
        with tempfile.TemporaryDirectory() as d:
            where = Path(d) / "component-expected.prom"
            mod = self.module(where)
            said = sync.write_expected(mod, Path(d), mod.State({"n1": {"a": "1"}}, {"n1": {"a": "d"}}), {})
            self.assertEqual(said, f"expected component state: written to {where}")
            self.assertIn('for_host="n1",component="a",source="d"', where.read_text())

    def test_no_directory_is_said_and_nothing_fails(self):
        with tempfile.TemporaryDirectory() as d:
            mod = self.module(Path(d) / "absent" / "component-expected.prom")
            said = sync.write_expected(mod, Path(d), mod.State({}, {}), {})
            self.assertIn("not written", said)
            self.assertIn("the next prometheus.yml run writes it", said)
            self.assertFalse((Path(d) / "absent").exists())


if __name__ == "__main__":
    unittest.main()
