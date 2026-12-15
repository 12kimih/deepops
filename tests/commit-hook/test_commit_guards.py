"""scripts/deepops/commit-guards.sh: the push guards judge a commit as it is made, so a
reversal a push would refuse fails the commit, not a push after its full check."""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
import host_guard  # noqa: E402

# The real guards, but the one that needs the site's private rules.
COPIED = (
    "commit-guards.sh",
    "pre-push.sh",
    "no_silent_revert.py",
    "commit_message.py",
    "push_range.py",
    "cli.py",
)
ENV = {
    "PATH": host_guard.path("/usr/bin:/bin"),
    "HOME": "/nonexistent",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
}


class Guards(unittest.TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp(prefix="commit-guards-"))
        self.addCleanup(shutil.rmtree, self.repo, ignore_errors=True)
        self.git("init", "-q", "-b", "main")
        deepops = self.repo / "scripts" / "deepops"
        deepops.mkdir(parents=True)
        for name in COPIED:
            shutil.copy(ROOT / "scripts" / "deepops" / name, deepops / name)
        (deepops / "sensitive_guard.py").write_text("#!/bin/sh\ncat >/dev/null\n")
        (deepops / "sensitive_guard.py").chmod(0o755)
        hook = self.repo / ".git" / "hooks" / "commit-msg"
        hook.write_text('#!/bin/sh\nexec scripts/deepops/commit-guards.sh "$1" "$PPID"\n')
        hook.chmod(0o755)
        self.commit("a.txt", "one\n", "feat(a): one")
        self.first = self.git("rev-parse", "HEAD")
        self.commit("a.txt", "two\n", "feat(a): two")

    def git(self, *args, check=True):
        run = subprocess.run(["git", *args], cwd=self.repo, env=ENV, capture_output=True, text=True,
                             timeout=bounds.CHILD, check=False)  # fmt: skip
        if check and run.returncode != 0:
            self.fail(f"git {' '.join(args)}: {run.stderr}")
        return run.stdout.strip() if check else run

    def commit(self, name, text, message, *flags, check=True):
        """The commit's run (its stderr is what the hook said)."""
        (self.repo / name).write_text(text)
        self.git("add", name)
        run = self.git("commit", "-q", *flags, "-m", message, check=False)
        if check and run.returncode != 0:
            self.fail(f"commit {message}: {run.stderr}")
        return run

    def test_a_silent_reversal_fails_the_commit_and_a_named_one_passes(self):
        head = self.git("rev-parse", "HEAD")
        run = self.commit("a.txt", "one\n", "fix(a): back to one", check=False)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("undoes newer commits without saying so", run.stderr)
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.commit("a.txt", "one\n", f"fix(a): back to one\n\nThis reverts commit {head}.")

    def test_a_message_against_the_standard_fails_the_commit(self):
        run = self.commit("b.txt", "b\n", "no type here", check=False)
        self.assertNotEqual(run.returncode, 0)

    def test_an_earlier_commit_origin_lacks_fails_the_commit_too(self):
        # A stack is pushed whole: what a push would refuse in it fails the next commit.
        self.git("update-ref", "refs/remotes/origin/main", self.first)
        self.git("commit", "-q", "--amend", "--no-verify", "-m", "no type here")
        head = self.git("rev-parse", "HEAD")
        run = self.commit("b.txt", "b\n", "feat(b): b", check=False)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("would be refused for those named above", run.stderr)
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        # Once origin holds it, the same commit passes, and nothing is said.
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        run = self.commit("b.txt", "b\n", "feat(b): b")
        self.assertEqual(run.stderr, "")

    def test_an_amend_is_judged_against_the_parents_it_will_have(self):
        # Amended back to one (and a file added), the commit leaves its parent's a.txt as
        # it was: no reversal, though HEAD before the amend had it otherwise.
        (self.repo / "c.txt").write_text("c\n")
        self.git("add", "c.txt")
        self.commit("a.txt", "one\n", "feat(c): c instead", "--amend")
        self.assertEqual(self.git("rev-parse", "HEAD~1"), self.first)


if __name__ == "__main__":
    unittest.main()
