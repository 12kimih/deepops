"""scripts/deepops/sync.py moves the shared checkouts only forward, only when clean, and
never while a deploy holds its lock. Temporary repositories and lock directories only."""

import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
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

    def test_the_checkouts_are_held_alone_for_the_moves_only(self):
        """The report after the moves took minutes on a loaded host, all of it with the
        locks held alone: a deploy started then was refused. Now runs may start once the
        checkouts moved; another sync still may not move them under the report."""
        seen = {}
        lock = sync.deploy_lock
        repos = [str(sync.ROOT)] + (
            [str(sync.ROOT / "config")] if (sync.ROOT / "config" / ".git").exists() else []
        )

        def forward(repo, dry_run):
            fds, moving = lock.share_checkouts(repos, base=os.path.join(self.dir.name, "run"))
            seen.setdefault("run while moving", moving and "refused")
            self.close(fds)
            return "moved", "a", "b"

        def report(config, revs, dry_run):
            fds, moving = lock.share_checkouts(repos, base=os.path.join(self.dir.name, "run"))
            seen["run while reporting"] = "runs" if not moving else "refused"
            self.close(fds)
            held, busy = lock.hold_checkouts("another sync", repos, base=os.path.join(self.dir.name, "sync2"))
            seen["another sync while reporting"] = "refused" if busy else "moves"
            self.close(held)
            return ["reported"]

        for name, value in (("forward", forward), ("expected_report", report), ("fetch", lambda repo: None)):
            self.addCleanup(setattr, sync, name, getattr(sync, name))
            setattr(sync, name, value)
        self.assertEqual(sync.main(["sync.py"]), 0)
        self.assertEqual(
            seen,
            {
                "run while moving": "refused",
                "run while reporting": "runs",
                "another sync while reporting": "refused",
            },
        )

    def test_main_refuses_while_a_run_holds_it(self):
        fds, _ = sync.deploy_lock.share_checkouts([str(sync.ROOT)], base=os.path.join(self.dir.name, "other"))
        self.addCleanup(self.close, fds)
        self.addCleanup(setattr, sync, "fetch", sync.fetch)
        sync.fetch = lambda repo: None  # main fetches first: not from the real origin
        self.assertEqual(sync.main(["sync.py", "--dry-run"]), sync.BUSY)

    def test_config_only_leaves_deepops_where_it_is(self):
        """An account brings no newer deepops onto the hosts with it (people.py --apply)."""
        moved, asked = [], []
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            subprocess.run(["git", "init", "-q", "-b", "main", str(config)], check=True)
            commit(config, "one")
            with mock.patch.object(sync, "ROOT", Path(tmp)), \
                    mock.patch.object(sync, "git", lambda repo, *a, **k: mock.Mock(stdout="here\n")), \
                    mock.patch.object(sync, "fetch", lambda repo: ""), \
                    mock.patch.object(sync, "forward", lambda repo, dry: moved.append(repo) or ("said", "a", "b")), \
                    mock.patch.object(sync, "expected_report", lambda config, revs, dry: asked.append(revs) or []), \
                    mock.patch.object(sync.deploy_lock, "hold_checkouts", lambda holder, repos, **k: ([], [])), \
                    mock.patch.object(sync.deploy_lock, "share_held", lambda held: None):  # fmt: skip
                self.assertEqual(sync.main(["sync.py", "--config-only"]), 0)
            self.assertEqual(moved, [config])
            self.assertEqual(asked, [{Path(tmp): ("here", "here"), config: ("a", "b")}])


class Forward(unittest.TestCase):
    def forward(self, repo, dry_run):
        sync.fetch(repo)
        return sync.forward(repo, dry_run)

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

    def test_an_origin_that_cannot_be_read_stops_the_sync(self):
        # A checkout that could not be fetched looked up to date, and an old config deployed.
        self.assertEqual(sync.fetch(self.clone), "")
        git(self.clone, "remote", "set-url", "origin", os.path.join(str(self.clone), "gone"))
        self.assertIn("gone", sync.fetch(self.clone))

    def test_moves_forward(self):
        self.advance()
        self.assertIn("would move", self.forward(self.clone, dry_run=True)[0])
        self.assertIn("moved", self.forward(self.clone, dry_run=False)[0])
        self.assertIn("up to date", self.forward(self.clone, dry_run=False)[0])

    def test_a_submodule_follows_to_the_commit_recorded(self):
        """A bump of Kubespray moved the record alone: the clone then read as changed by
        hand, and no later sync moved it."""
        files = {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "protocol.file.allow",
            "GIT_CONFIG_VALUE_0": "always",
        }
        with mock.patch.dict(os.environ, files):
            lib = Path(self.tmp.name) / "lib"
            subprocess.run(["git", "init", "-q", "-b", "main", str(lib)], check=True)
            commit(lib, "a")
            git(self.seed, "submodule", "--quiet", "add", str(lib), "lib")
            commit(self.seed, "the submodule")
            git(self.seed, "push", "-q", "origin", "main")
            self.assertNotIn("lib", self.forward(self.clone, dry_run=False)[0], "never checked out here")
            git(self.clone, "submodule", "--quiet", "update", "--init")

            def bump(message):
                commit(lib, message)
                git(self.seed / "lib", "pull", "-q", "origin", "main")
                git(self.seed, "add", "lib")
                commit(self.seed, message)
                git(self.seed, "push", "-q", "origin", "main")
                return git(lib, "rev-parse", "HEAD")

            new = bump("b")
            self.assertIn("lib moved too", self.forward(self.clone, dry_run=False)[0])
            self.assertEqual(git(self.clone / "lib", "rev-parse", "HEAD"), new)
            self.assertRegex(self.forward(self.clone, dry_run=False)[0], "up to date at [0-9a-f]{8}$")
            bump("c")  # one left behind by an earlier sync catches up at the next
            git(self.clone, "pull", "-q", "--no-recurse-submodules")
            self.assertIn("up to date", said := self.forward(self.clone, dry_run=False)[0])
            self.assertIn("lib moved too", said)
            commit(self.clone / "lib", "mine")
            mine = git(self.clone / "lib", "rev-parse", "HEAD")
            bump("d")
            self.assertIn("commits no remote has", self.forward(self.clone, dry_run=False)[0])
            self.assertEqual(git(self.clone / "lib", "rev-parse", "HEAD"), mine)

    def test_changed_files_are_left_alone(self):
        Path(self.clone, "f").write_text("x")
        git(self.clone, "add", "f")
        self.advance()
        self.assertIn("left alone", self.forward(self.clone, dry_run=False)[0])

    def test_local_commits_are_left_alone(self):
        commit(self.clone, "mine")
        self.advance()
        self.assertIn("has commits", self.forward(self.clone, dry_run=False)[0])

    def test_a_branch_on_no_remote_is_left_alone(self):
        git(self.clone, "checkout", "-q", "-b", "mine")
        self.assertIn("mine is on no remote, left alone", self.forward(self.clone, dry_run=False)[0])

    def test_a_file_the_deploy_wrote_comes_back_as_a_commit(self):
        """A new secret a deploy wrote into the config was committed from another clone: git
        refused to move over the same file, and the sync ended in a traceback (2026-12-28)."""
        secret = "the vaulted key\n"
        Path(self.seed, "key").write_text(secret)
        git(self.seed, "add", "key")
        self.advance()
        Path(self.clone, "key").write_text("another one\n")
        said, old, new = self.forward(self.clone, dry_run=False)
        self.assertIn("key here, untracked, is not what origin/main brings, left alone", said)
        self.assertEqual((old, Path(self.clone, "key").read_text()), (new, "another one\n"))
        Path(self.clone, "key").write_text(secret)
        self.assertIn("would move", self.forward(self.clone, dry_run=True)[0])
        self.assertIn("moved", self.forward(self.clone, dry_run=False)[0])
        self.assertEqual(Path(self.clone, "key").read_text(), secret)
        self.assertEqual(git(self.clone, "status", "--porcelain"), "")


class Uninstalled(unittest.TestCase):
    def test_a_collection_pinned_anew_is_said_with_what_installs_it(self):
        sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
        import galaxy

        with mock.patch.object(galaxy, "problems", lambda: ["collection a.b: want 2, have 1"]):
            self.assertEqual(
                sync.uninstalled(), ["collection a.b: want 2, have 1: uv run scripts/deepops/galaxy.py"]
            )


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
