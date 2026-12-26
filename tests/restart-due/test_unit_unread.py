"""A role that restarts a unit in the middle of its tasks judges it by its files' times and
its own start, not only by what this run changed: a run that stopped after the write left
every file right, and no later one restarted anything. A Galera server went on with the
certificate it had, a DCGM host engine on TCP while every check asked its socket, and
nvidia-persistenced with its old unit (2026-12-26)."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
from ansible_yaml import load, render, role_variables  # noqa: E402

RESTARTS = {
    "roles/nvidia_dcgm/tasks/present.yml": ("Start the nvidia-dcgm service", "dcgm_unread", ("dcgm_socket",)),
    "roles/nvidia_driver/tasks/present.yml": (
        "Start the NVIDIA persistence daemon",
        "nvidia_driver_persistenced_unread",
        ("nvidia_driver_persistenced_unit", "nvidia_driver_old_dropin_removed"),
    ),
}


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


class Restarts(unittest.TestCase):
    def test_a_unit_older_than_its_file_restarts_whichever_run_wrote_it(self):
        for path, (name, probe, changes) in RESTARTS.items():
            with self.subTest(path):
                tasks = load(path)
                looks = [t for t in tasks if t.get("register") == probe]
                self.assertEqual(len(looks), 1)
                self.assertIn("deepops_unit_unread", looks[0]["command"]["argv"])
                state = next(t for t in tasks if t.get("name") == name)["systemd_unit"]["state"]
                same = {c: {"changed": False} for c in changes} | {probe: {"stdout": ""}}
                self.assertEqual(render(state, same).strip(), "started")
                self.assertEqual(render(state, {**same, probe: {"stdout": "/etc/x"}}).strip(), "restarted")


if __name__ == "__main__":
    unittest.main()
