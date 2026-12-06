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
