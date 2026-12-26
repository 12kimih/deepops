"""A role that restarts a unit in the middle of its tasks judges it by its files' times and
its own start, not only by what this run changed: a run that stopped after the write left
every file right, and no later one restarted anything. A Galera server went on with the
certificate it had (2026-12-26)."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
from ansible_yaml import role_variables  # noqa: E402


class Unread(unittest.TestCase):
    def test_what_changed_since_the_unit_started(self):
        with tempfile.TemporaryDirectory() as tmp:
            old, new, systemctl = Path(tmp, "old"), Path(tmp, "new"), Path(tmp, "systemctl")
            for path, at in ((old, 1e9 - 100), (new, 1e9 + 100)):
                path.touch()
                os.utime(path, (at, at))

            def unread(since):
                systemctl.write_text(f"#!/bin/sh\necho '{since}'\n")
                systemctl.chmod(0o755)
                argv = [
                    *role_variables("deepops_paths")["deepops_unit_unread"],
                    "x.service",
                    old,
                    new,
                    f"{tmp}/none",
                ]
                env = {**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}"}
                done = subprocess.run(
                    argv, env=env, check=True, capture_output=True, text=True, timeout=bounds.CHILD
                )
                return done.stdout.split()

            self.assertEqual(unread("@1000000000"), [str(new)])
            self.assertEqual(unread("@1000000100"), [], "written in the second it started")
            self.assertEqual((unread(""), unread("n/a")), ([], []), "it does not run")


if __name__ == "__main__":
    unittest.main()
