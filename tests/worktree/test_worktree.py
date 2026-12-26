"""scripts/deepops/worktree.py: a worktree with what no commit holds, and one Python
environment for the worktrees at the same uv.lock (2026-12-06: each worktree's own .venv
was 12,800 files, ten of them a hundred thousand under a per-person file limit).

Each test has a throwaway clone and a stand-in uv that makes the environment it is told
to and records the call."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402

TOOL = ROOT / "scripts" / "deepops" / "worktree.py"
UV = """#!/bin/sh
echo "$PWD $UV_PROJECT_ENVIRONMENT $*" >> "$UV_CALLS"
mkdir -p "$UV_PROJECT_ENVIRONMENT/bin" && : > "$UV_PROJECT_ENVIRONMENT/pyvenv.cfg"
"""
GIT = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
}


class Base(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.tmp = Path(holder.name)
        (self.tmp / "bin").mkdir()
        (self.tmp / "bin" / "uv").write_text(UV)
        (self.tmp / "bin" / "uv").chmod(0o755)
        self.calls = self.tmp / "uv-calls"
        self.env = {
            **{
                k: v
                for k, v in os.environ.items()
                if k not in ("DEEPOPS_WORKTREE_ENVS", "DEEPOPS_WORKTREES") and not k.startswith("GIT_")
            },
            **GIT,
            "PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}",
            "UV_CALLS": str(self.calls),
        }
        origin = self.tmp / "origin.git"
        self.git(self.tmp, "init", "-q", "--bare", "-b", "main", str(origin))
        self.clone = self.tmp / "clone"
        self.git(self.tmp, "clone", "-q", str(origin), str(self.clone))
        (self.clone / "uv.lock").write_text("lock 1\n")
        (self.clone / ".gitignore").write_text((ROOT / ".gitignore").read_text())
        self.git(self.clone, "add", "-A")
        self.git(self.clone, "commit", "-q", "-m", "base")
        self.git(self.clone, "push", "-q", "origin", "HEAD:main")
        # What no commit holds, in the clone's own checkout.
        (self.clone / "config").mkdir()
        (self.clone / "collections").mkdir()
        (self.clone / "roles" / "galaxy").mkdir(parents=True)
        (self.clone / ".venv").mkdir()
        self.envs = self.tmp / "clone.venvs"

    def git(self, cwd, *args):
        return subprocess.run(
            ["git", *args], cwd=cwd, env=getattr(self, "env", {**os.environ, **GIT}), check=True,
            capture_output=True, text=True, timeout=bounds.CHILD,
        ).stdout.strip()  # fmt: skip

    def tool(self, *args, cwd=None, check=True):
        return subprocess.run(
            [sys.executable, str(TOOL), *args], cwd=cwd or self.clone, env=self.env, check=check,
            capture_output=True, text=True, timeout=bounds.CHILD,
        )  # fmt: skip

    def add(self, name):
        self.tool("add", str(self.tmp / name))
        return self.tmp / name


class Add(Base):
    def test_a_bare_name_is_the_clones_worktree_of_that_name_beside_it(self):
        """`add NAME` makes <clone>.worktrees/NAME on branch NAME, from the clone or from
        one of its worktrees; `remove NAME` finds it there."""
        made = self.tool("add", "topic").stdout.strip().splitlines()[-1]
        tree = self.tmp / "clone.worktrees" / "topic"
        self.assertEqual(Path(made), tree)
        self.assertEqual(self.git(tree, "rev-parse", "--abbrev-ref", "HEAD"), "topic")
        self.tool("add", "other", cwd=tree)
        self.assertTrue(
            (self.tmp / "clone.worktrees" / "other").is_dir(), "from a worktree: still the clone's"
        )
        self.tool("remove", "topic")
        self.assertFalse(tree.exists())
        self.assertEqual(self.git(self.clone, "branch", "--list", "topic"), "")

    def test_a_submodule_the_clone_holds_comes_from_the_clone(self):
        """Its origin gone: Kubespray was fetched over the network for each new worktree, a
        push's check among them, minutes on a bad evening (2026-12-26)."""
        sub = self.tmp / "sub"
        self.git(self.tmp, "init", "-q", "-b", "main", str(sub))
        (sub / "f").write_text("x\n")
        self.git(sub, "add", "f")
        self.git(sub, "commit", "-q", "-m", "sub")
        allowed = ("-c", "protocol.file.allow=always")
        self.git(self.clone, *allowed, "submodule", "add", "-q", str(sub), "submodules/sub")
        self.git(self.clone, "commit", "-q", "-m", "with a submodule")
        self.git(self.clone, "push", "-q", "origin", "HEAD:main")
        sub.rename(self.tmp / "gone")
        tree = self.add("wt-a")
        self.assertEqual((tree / "submodules" / "sub" / "f").read_text(), "x\n")

    def test_a_worktree_has_the_links_and_the_environment_of_its_lock(self):
        tree = self.add("wt-a")
        self.assertEqual(self.git(tree, "rev-parse", "--abbrev-ref", "HEAD"), "wt-a")
        self.assertEqual(
            self.git(tree, "rev-parse", "HEAD"), self.git(self.clone, "rev-parse", "origin/main")
        )
        for name in ("config", "collections", "roles/galaxy"):
            with self.subTest(link=name):
                self.assertEqual((tree / name).resolve(), (self.clone / name).resolve())
        env = Path(os.readlink(tree / ".venv"))
        self.assertEqual(env.parent, self.envs)
        self.assertRegex(env.name, r"^[0-9a-f]{16}$")
        self.assertTrue((env / "pyvenv.cfg").is_file())
        self.assertEqual(
            self.git(tree, "status", "--porcelain"), "", "the links are ignored: push.sh takes a clean tree"
        )

    def test_head_and_the_links_are_the_checkouts_it_runs_from(self):
        # push.sh runs `add --from HEAD` in a worktree: the worktree's HEAD and site config,
        # not the clone's checkout's (2026-12-14: an old commit was checked).
        first = self.add("wt-a")
        (first / "new").write_text("x\n")
        self.git(first, "add", "new")
        self.git(first, "commit", "-q", "-m", "ahead")
        (first / "config").unlink()
        (self.tmp / "other-config").mkdir()
        (first / "config").symlink_to(self.tmp / "other-config")
        tree = self.tmp / "wt-b"
        self.tool("add", str(tree), "--from", "HEAD", cwd=first)
        self.assertEqual(self.git(tree, "rev-parse", "HEAD"), self.git(first, "rev-parse", "HEAD"))
        self.assertNotEqual(self.git(tree, "rev-parse", "HEAD"), self.git(self.clone, "rev-parse", "HEAD"))
        self.assertEqual((tree / "config").resolve(), (self.tmp / "other-config").resolve())
        self.assertEqual((tree / "collections").resolve(), (self.clone / "collections").resolve())

    def test_worktrees_at_one_lock_share_one_environment(self):
        first, second = self.add("wt-a"), self.add("wt-b")
        self.assertEqual(os.readlink(first / ".venv"), os.readlink(second / ".venv"))
        self.assertEqual([p.name for p in self.envs.iterdir()], [Path(os.readlink(first / ".venv")).name])

    def test_the_real_ignore_file_ignores_the_links(self):
        for name in (".venv", "config", "collections", "roles/galaxy"):
            with self.subTest(link=name):
                done = subprocess.run(
                    ["git", "check-ignore", "-q", name], cwd=ROOT, timeout=bounds.CHILD, check=False
                )
                self.assertEqual(
                    done.returncode, 0, "a link is a file to git: no trailing slash in its pattern"
                )

    def test_a_path_that_is_there_is_refused(self):
        (self.tmp / "taken").mkdir()
        done = self.tool("add", str(self.tmp / "taken"), check=False)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("already there", done.stderr)


class Env(Base):
    def test_a_changed_lock_gets_its_own_environment_and_leaves_the_others(self):
        first, second = self.add("wt-a"), self.add("wt-b")
        shared = os.readlink(first / ".venv")
        (second / "uv.lock").write_text("lock 2\n")
        self.tool("env", "--quiet", str(second))
        self.assertNotEqual(os.readlink(second / ".venv"), shared)
        self.assertEqual(os.readlink(first / ".venv"), shared)
        self.assertEqual(len(list(self.envs.iterdir())), 2)
        last = self.calls.read_text().splitlines()[-1]
        self.assertEqual(
            last.split()[:2], [str(second), os.readlink(second / ".venv")], "uv worked on the new one"
        )

    def test_an_environment_in_step_is_not_touched(self):
        tree = self.add("wt-a")
        before = self.calls.read_text()
        done = self.tool("env", "--quiet", str(tree))
        self.assertEqual((done.stdout, self.calls.read_text()), ("", before))

    def test_a_directory_of_its_own_and_a_link_elsewhere_are_left(self):
        self.tool("env", "--quiet", str(self.clone))
        self.assertTrue((self.clone / ".venv").is_dir() and not (self.clone / ".venv").is_symlink())
        tree = self.add("wt-a")
        (tree / ".venv").unlink()
        (tree / ".venv").symlink_to(self.clone / ".venv")
        self.tool("env", "--quiet", str(tree))
        self.assertEqual(os.readlink(tree / ".venv"), str(self.clone / ".venv"))

    def test_another_place_for_the_environments(self):
        self.env["DEEPOPS_WORKTREE_ENVS"] = str(self.tmp / "elsewhere")
        tree = self.add("wt-a")
        self.assertEqual(Path(os.readlink(tree / ".venv")).parent, self.tmp / "elsewhere")


class Prune(Base):
    def test_only_an_environment_nobody_uses_goes(self):
        first, second = self.add("wt-a"), self.add("wt-b")
        (second / "uv.lock").write_text("lock 2\n")
        self.tool("env", "--quiet", str(second))
        old, new = Path(os.readlink(first / ".venv")), Path(os.readlink(second / ".venv"))
        (self.envs / "notes").mkdir()
        self.assertEqual(self.tool("prune").stdout, "", "both are used")
        listed = self.tool("envs").stdout
        self.assertIn(f"{old}: {first}", listed)
        self.assertIn(f"{new}: {second}", listed)
        self.git(self.clone, "worktree", "remove", "--force", str(first))
        self.assertIn(f"{old}: unused", self.tool("envs").stdout)
        self.assertEqual(self.tool("prune").stdout.strip(), f"removed {old}")
        self.assertFalse(old.exists())
        self.assertTrue(new.is_dir())
        self.assertTrue((self.envs / "notes").is_dir(), "not an environment's name: not this tool's")

    def test_a_worktree_whose_link_lags_its_lock_keeps_its_next_environment(self):
        # The lock changed and the link has not moved yet: the environment of the new
        # lock, made by another worktree, is wanted here too.
        first, second = self.add("wt-a"), self.add("wt-b")
        (second / "uv.lock").write_text("lock 2\n")
        self.tool("env", "--quiet", str(second))
        new = Path(os.readlink(second / ".venv"))
        (first / "uv.lock").write_text("lock 2\n")
        self.git(self.clone, "worktree", "remove", "--force", str(second))
        self.assertEqual(self.tool("prune").stdout, "")
        self.assertTrue(new.is_dir())


class Remove(Base):
    """2026-12-09: each finished worktree was checked and removed by hand, and Python's
    compiled files of every removed one stayed under PYTHONPYCACHEPREFIX (86,000 files,
    near the person's file limit on the disk)."""

    def test_a_worktree_main_holds_goes_with_its_branch_and_its_compiled_python(self):
        tree = self.add("wt-a")
        prefix = self.tmp / "pycache"
        mirror = prefix / tree.relative_to(tree.anchor) / "x"
        mirror.mkdir(parents=True)
        self.env["PYTHONPYCACHEPREFIX"] = str(prefix)
        self.tool("remove", str(tree))
        self.assertFalse(tree.exists())
        self.assertEqual(self.git(self.clone, "branch", "--list", "wt-a"), "")
        self.assertFalse((prefix / tree.relative_to(tree.anchor)).exists())
        self.assertTrue(prefix.is_dir(), "only the removed tree's part goes")

    def test_what_another_repository_borrows_from_it_is_copied_first(self):
        tree = self.add("wt-a")
        admin = Path(self.git(tree, "rev-parse", "--path-format=absolute", "--git-dir"))
        work = self.tmp / "work"
        self.git(self.tmp, "init", "-q", "-b", "main", str(work))
        (work / "f").write_text("x\n")
        self.git(work, "add", "f")
        self.git(work, "commit", "-q", "-m", "sub")
        sha = self.git(work, "rev-parse", "HEAD")
        lender = admin / "modules" / "sub"  # a submodule of the worktree
        self.git(self.tmp, "clone", "-q", "--bare", str(work), str(lender))
        borrower = (
            Path(self.git(self.clone, "rev-parse", "--path-format=absolute", "--git-common-dir"))
            / "modules"
            / "dep"
        )
        self.git(self.tmp, "init", "-q", "--bare", str(borrower))
        (borrower / "objects/info/alternates").write_text(f"{lender / 'objects'}\n")
        self.git(self.tmp, "--git-dir", str(borrower), "update-ref", "refs/heads/main", sha)
        self.tool("remove", str(tree))
        self.assertFalse(lender.exists())
        self.assertFalse((borrower / "objects/info/alternates").exists())
        self.git(self.tmp, "--git-dir", str(borrower), "cat-file", "-e", f"{sha}:f")

    def test_work_main_does_not_hold_or_no_commit_holds_stays(self):
        tree = self.add("wt-a")
        (tree / "new.txt").write_text("x\n")
        done = self.tool("remove", str(tree), check=False)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("changes no commit holds", done.stderr)
        self.git(tree, "add", "new.txt")
        self.git(tree, "commit", "-q", "-m", "local")
        done = self.tool("remove", str(tree), check=False)
        self.assertIn("does not hold", done.stderr)
        self.assertTrue(tree.is_dir())
        done = self.tool("remove", str(self.clone), check=False)
        self.assertIn("own checkout", done.stderr)

    def test_work_main_holds_as_another_commit_goes(self):
        tree = self.add("wt-a")
        (tree / "new.txt").write_text("x\n")
        self.git(tree, "add", "new.txt")
        self.git(tree, "commit", "-q", "-m", "local")
        # Landed by another tree's push: cherry-picked, so another commit.
        self.git(self.clone, "cherry-pick", "-x", self.git(tree, "rev-parse", "HEAD"))
        self.git(self.clone, "push", "-q", "origin", "HEAD:main")
        self.assertNotEqual(self.git(tree, "rev-parse", "HEAD"), self.git(self.clone, "rev-parse", "HEAD"))
        self.tool("remove", str(tree))
        self.assertFalse(tree.exists())


if __name__ == "__main__":
    unittest.main()
