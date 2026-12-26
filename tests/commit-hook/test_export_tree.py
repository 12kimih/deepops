"""scripts/deepops/export-tree.sh: a commit hook's copy of the tree is its own. The site
config it reads is that checkout's committed HEAD, never its working files, which a
peer edits in a shared clone while another person's hook judges them."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402

EXPORT = ROOT / "scripts" / "deepops" / "export-tree.sh"
GIT = ["git", "-c", "user.email=t@example.org", "-c", "user.name=t"]


def sh(script, *args, cwd=None):
    return subprocess.run(["bash", "-c", f'. "{EXPORT}"; {script}', "sh", *args], cwd=cwd,
                          capture_output=True, text=True, check=True, timeout=bounds.CHILD)  # fmt: skip


class Tree(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.repo = self.base / "repo"
        for d in (self.repo, self.repo / "config"):
            subprocess.run(["git", "init", "-q", "-b", "main", str(d)], check=True)
        (self.repo / ".gitignore").write_text("config/\n")
        (self.repo / "a.txt").write_text("committed\n")
        subprocess.run([*GIT, "-C", str(self.repo), "add", "."], check=True)
        subprocess.run([*GIT, "-C", str(self.repo), "commit", "-qm", "one"], check=True)
        (self.repo / "config" / "page.md").write_text("committed\n")
        subprocess.run([*GIT, "-C", str(self.repo / "config"), "add", "."], check=True)
        subprocess.run([*GIT, "-C", str(self.repo / "config"), "commit", "-qm", "one"], check=True)

    def test_the_config_is_its_committed_head_and_goes_with_the_tree(self):
        (self.repo / "config" / "page.md").write_text("a peer's edit\n")
        (self.repo / "config" / "new.md").write_text("untracked\n")
        trees = [self.base / f"w{i}" / "tree" for i in (1, 2)]
        for tree in trees:
            tree.parent.mkdir()
            sh('export_tree "$1" HEAD "$2"', str(self.repo), str(tree))
        for tree in trees:
            self.assertEqual((tree / "config" / "page.md").read_text(), "committed\n")
            self.assertFalse((tree / "config" / "new.md").exists())
            self.assertEqual((tree / "a.txt").read_text(), "committed\n")
        self.assertNotEqual((trees[0] / "config").resolve(), (trees[1] / "config").resolve())
        for tree in trees:
            sh('drop_tree "$1" "$2"', str(self.repo), str(tree))
            self.assertFalse(tree.exists())
            self.assertFalse(Path(f"{tree}.config").exists())
        listed = subprocess.run(["git", "-C", str(self.repo / "config"), "worktree", "list"],
                                capture_output=True, text=True, check=True).stdout  # fmt: skip
        self.assertEqual(len(listed.splitlines()), 1, listed)
        self.assertEqual((self.repo / "config" / "page.md").read_text(), "a peer's edit\n")

    def test_what_no_commit_holds_is_linked_the_environment_too(self):
        """A step looks up .venv in the tree it runs in: in a tree without one no pass of a
        worktree's check was found, and each commit ran every test (2026-12-26)."""
        for name in (".venv", "collections"):
            (self.repo / name).mkdir()
        tree = self.base / "linked" / "tree"
        tree.parent.mkdir()
        sh('export_tree "$1" HEAD "$2"', str(self.repo), str(tree))
        for name in (".venv", "collections"):
            self.assertEqual((tree / name).resolve(), (self.repo / name).resolve())
        sh('drop_tree "$1" "$2"', str(self.repo), str(tree))
        self.assertTrue((self.repo / ".venv").is_dir())

    def test_a_config_named_is_the_trees_and_no_copy_is_made(self):
        """push.sh's: its origin's main with the checkout's own commits, a tree it made itself."""
        named, tree = self.base / "named", self.base / "push" / "tree"
        named.mkdir()
        tree.parent.mkdir()
        sh('export_tree "$1" HEAD "$2" "$3"', str(self.repo), str(tree), str(named))
        self.assertEqual((tree / "config").resolve(), named.resolve())
        self.assertFalse(Path(f"{tree}.config").exists())
        sh('drop_tree "$1" "$2"', str(self.repo), str(tree))
        self.assertTrue(named.is_dir())

    def test_every_submodule_is_the_repositorys_checkout(self):
        """One left an empty directory: thirty steps look at each, and no pass of a commit
        was good for the check of its push."""
        (self.repo / ".gitmodules").write_text(
            "".join(f'[submodule "{n}"]\n\tpath = submodules/{n}\n\turl = ./x\n' for n in ("one", "two"))
        )
        subprocess.run([*GIT, "-C", str(self.repo), "add", ".gitmodules"], check=True)
        for name in ("one", "two"):
            (self.repo / "submodules" / name).mkdir(parents=True)
            (self.repo / "submodules" / name / "f").write_text(name)
            link = f"160000,{'1' * 40},submodules/{name}"
            subprocess.run(
                [*GIT, "-C", str(self.repo), "update-index", "--add", "--cacheinfo", link], check=True
            )
        subprocess.run([*GIT, "-C", str(self.repo), "commit", "-qm", "two"], check=True)
        tree = self.base / "modules" / "tree"
        tree.parent.mkdir()
        sh('export_tree "$1" HEAD "$2"', str(self.repo), str(tree))
        for name in ("one", "two"):
            self.assertEqual((tree / "submodules" / name / "f").read_text(), name)
        sh('drop_tree "$1" "$2"', str(self.repo), str(tree))
        self.assertTrue((self.repo / "submodules" / "two" / "f").exists())

    def test_a_killed_runs_tree_goes_and_no_other_hosts_or_persons(self):
        """The trees are locked with this host's name, so a prune on another host, which
        cannot see this host's /tmp, keeps them; the next run here drops the entry of a
        killed run's tree, and never one of another host's run or a person's own."""
        host = subprocess.run(["uname", "-n"], capture_output=True, text=True, check=True).stdout.strip()
        dead = self.base / "dead" / "tree"
        dead.parent.mkdir()
        sh('export_tree "$1" HEAD "$2"', str(self.repo), str(dead))
        listed = subprocess.run(["git", "-C", str(self.repo), "worktree", "list", "--porcelain"],
                                capture_output=True, text=True, check=True).stdout  # fmt: skip
        self.assertIn(f"worktree {dead}\nHEAD", listed)
        self.assertIn(f"locked scratch run on {host}", listed)
        others = {"theirs": ["--lock", "--reason", "scratch run on another-host"], "mine": []}
        for name, lock in others.items():
            subprocess.run(["git", "-C", str(self.repo), "worktree", "add", "-q", *lock, "--detach",
                            str(self.base / name), "HEAD"], check=True)  # fmt: skip
        for path in (dead.parent, self.base / "theirs", self.base / "mine"):
            subprocess.run(["rm", "-rf", str(path)], check=True)  # gone from this host's view
        next_run = self.base / "next" / "tree"
        next_run.parent.mkdir()
        sh('export_tree "$1" HEAD "$2"', str(self.repo), str(next_run))
        listed = subprocess.run(["git", "-C", str(self.repo), "worktree", "list", "--porcelain"],
                                capture_output=True, text=True, check=True).stdout  # fmt: skip
        self.assertNotIn(str(dead), listed)
        self.assertIn(str(self.base / "theirs"), listed)
        self.assertIn(str(self.base / "mine"), listed)
        sh('drop_tree "$1" "$2"', str(self.repo), str(next_run))
        self.assertNotIn(str(next_run), subprocess.run(["git", "-C", str(self.repo), "worktree", "list"],
                         capture_output=True, text=True, check=True).stdout)  # fmt: skip

    def test_a_config_that_is_no_checkout_of_its_own_is_linked(self):
        plain = self.base / "plain"
        subprocess.run(["git", "clone", "-q", str(self.repo), str(plain)], check=True)
        (plain / "config").mkdir()
        (plain / "config" / "x").write_text("as it is\n")
        tree = self.base / "w" / "tree"
        tree.parent.mkdir()
        sh('export_tree "$1" HEAD "$2"', str(plain), str(tree))
        self.assertEqual((tree / "config").resolve(), (plain / "config").resolve())
        sh('drop_tree "$1" "$2"', str(plain), str(tree))
        self.assertTrue((plain / "config" / "x").exists())


if __name__ == "__main__":
    unittest.main()
