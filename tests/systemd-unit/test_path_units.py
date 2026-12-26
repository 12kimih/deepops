"""The service of a path unit (PathChanged=) misses no change (roles/deepops_paths
deepops_until_unchanged, deepops_path_service_unit). systemd takes the watch off the files
while the service runs, so what changed meanwhile started nothing: with two passwords set
within one run of the directory's mirror the second never reached the directory
(2026-12-26, measured with a user's systemd). And five starts in ten seconds, systemd's
default limit, ended the path unit itself."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
from ansible_yaml import role_defaults  # noqa: E402
from repo_scan import tracked  # noqa: E402

WORDS = role_defaults("deepops_paths")["deepops_until_unchanged"]


def run(*words):
    return subprocess.run([*WORDS, *map(str, words)], capture_output=True, text=True, timeout=bounds.CHILD)


class UntilUnchanged(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for name in ("a", "b"):
            (self.dir / name).write_text("0\n")

    def command(self, body):
        path = self.dir / "command"
        path.write_text(f"#!/bin/sh\ncd {self.dir}\ncat b >> seen\n{body}\n")
        path.chmod(0o755)
        return path

    def seen(self, body, *files):
        done = run(*(files or (self.dir / "a", self.dir / "b")), "--", self.command(body), "x y")
        return done, (self.dir / "seen").read_text().split()

    def test_what_changes_while_it_runs_is_taken_too(self):
        done, seen = self.seen('[ "$(cat b)" -ge 2 ] || echo $(($(cat b) + 1)) > b')
        self.assertEqual((done.returncode, seen), (0, ["0", "1", "2"]), done.stderr)

    def test_unchanged_files_mean_one_run_with_its_arguments(self):
        done, seen = self.seen('[ "$1" = "x y" ] || exit 9')
        self.assertEqual((done.returncode, seen), (0, ["0"]))

    def test_its_failure_is_the_services(self):
        done, seen = self.seen("echo 1 > b; exit 3")
        self.assertEqual((done.returncode, seen), (3, ["0"]))

    def test_a_file_that_is_not_there_ends_too(self):
        done, seen = self.seen(":", self.dir / "none")
        self.assertEqual((done.returncode, seen), (0, ["0"]))


class PathUnits(unittest.TestCase):
    def test_every_role_with_a_path_unit_runs_its_service_so(self):
        roles = {
            path.relative_to(ROOT / "roles").parts[0]
            for path in tracked("roles")
            if path.is_file()
            and any(
                line.strip().startswith(("PathChanged=", "PathModified="))
                for line in path.read_text(errors="replace").splitlines()
            )
        }
        self.assertLessEqual({"docker", "ldap_server", "warewulf"}, roles, "the scan finds them")
        for role in sorted(roles):
            text = "".join(p.read_text(errors="replace") for p in tracked(f"roles/{role}") if p.is_file())
            with self.subTest(role=role):
                self.assertIn("ExecStart={{ (deepops_until_unchanged + ", text)
                self.assertIn("{{ deepops_path_service_unit }}\n", text)


if __name__ == "__main__":
    unittest.main()
