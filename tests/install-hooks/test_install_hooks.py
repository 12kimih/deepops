"""scripts/deepops/install-hooks.sh: deepops's hooks in this clone, and the configuration's
in any clone of it. setup.sh installed them only in config/, so a second clone of the
configuration committed unchecked (2026-12-14: a commit with a non-conventional subject
reached its remote before the hooks were linked there by hand)."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "scripts" / "deepops" / "install-hooks.sh"
GIT = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
}
CONFIG_HOOKS = {
    "pre-commit": "config-pre-commit.sh",
    "reference-transaction": "branch-guard.sh",
    "commit-msg": "commit_message.py",
    "pre-push": "commit_message.py",
}


class InstallHooks(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.tmp = Path(holder.name)
        self.env = {**os.environ, **GIT}
        self.deepops = self.repo("deepops")
        (self.deepops / "scripts" / "deepops").mkdir(parents=True)
        shutil.copy2(TOOL, self.deepops / "scripts" / "deepops" / TOOL.name)
        self.git(self.deepops, "add", "-A")
        self.git(self.deepops, "commit", "-qm", "x")

    def git(self, where, *args):
        subprocess.run(["git", "-C", where, *args], check=True, env=self.env, capture_output=True)

    def repo(self, name):
        path = self.tmp / name
        self.git(self.tmp, "init", "-q", path)
        return path

    def run_tool(self, tree, *args):
        return subprocess.run(
            [tree / "scripts" / "deepops" / TOOL.name, *args], env=self.env, capture_output=True, text=True
        )

    def hooks(self, repo):
        hooks = repo / ".git" / "hooks"
        return {p.name: os.readlink(p) for p in hooks.iterdir() if p.is_symlink()}

    def test_gits_upkeep_ends_with_its_command_in_both(self):
        """Detached, a batch job's end killed it holding packed-refs.lock."""
        config = self.repo("config")
        self.assertEqual(self.run_tool(self.deepops).returncode, 0)
        self.assertEqual(self.run_tool(self.deepops, "--config", config).returncode, 0)
        for repo in (self.deepops, config):
            for name in ("gc.autoDetach", "maintenance.autoDetach"):
                said = subprocess.run(
                    ["git", "-C", repo, "config", "--local", name],
                    env=self.env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(said.stdout.strip(), "false", name)

    def test_any_clone_of_the_configuration(self):
        first, second = self.repo("config"), self.repo("private")
        done = self.run_tool(self.deepops, "--config", first, second)
        self.assertEqual(done.returncode, 0, done.stderr)
        for clone in (first, second):
            want = {
                h: str(self.deepops.resolve() / "scripts" / "deepops" / s) for h, s in CONFIG_HOOKS.items()
            }
            self.assertEqual(self.hooks(clone), want)

    def test_this_clone(self):
        self.assertEqual(self.run_tool(self.deepops).returncode, 0)
        self.assertEqual(
            set(self.hooks(self.deepops)), {"pre-commit", "commit-msg", "pre-push", "reference-transaction"}
        )

    def test_never_from_a_linked_worktree(self):
        linked = self.tmp / "linked"
        self.git(self.deepops, "worktree", "add", "-q", linked)
        config = self.repo("config")
        done = self.run_tool(linked, "--config", config)
        self.assertEqual(done.returncode, 0)
        self.assertIn("main worktree", done.stderr)
        self.assertEqual(self.hooks(config), {})

    def test_a_hook_of_someone_elses_is_kept_and_said(self):
        config = self.repo("config")
        (config / ".git" / "hooks" / "pre-commit").write_text("#!/bin/sh\n")
        done = self.run_tool(self.deepops, "--config", config)
        self.assertIn("is another hook", done.stderr)
        self.assertEqual((config / ".git" / "hooks" / "pre-commit").read_text(), "#!/bin/sh\n")

    def test_not_a_repository_is_refused(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        done = self.run_tool(self.deepops, "--config", plain)
        self.assertEqual(done.returncode, 1)
        self.assertIn("not a git repository", done.stderr)


if __name__ == "__main__":
    unittest.main()
