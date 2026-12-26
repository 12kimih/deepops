"""roles/container_service tasks/removed.yml, run by Ansible on localhost against a stand-in for
docker: a container there is removed, one that is not is no change, and a Docker that does
not answer fails the task instead of being taken for one without containers."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests" / "lib"), str(ROOT / "scripts" / "deepops")]
import local_scratch  # noqa: E402
import unrecorded  # noqa: E402

PLAY = """
- hosts: localhost
  connection: local
  gather_facts: false
  tasks:
    - ansible.builtin.include_role:
        name: container_service
        tasks_from: removed
      vars:
        container_service_removed: ours
"""
DOCKER = """#!/bin/sh
cd "${0%/*}"
[ ! -e silent ] || { echo "Cannot connect to the Docker daemon" >&2; exit 1; }
[ "$2" = ls ] && { cat names; exit; }
echo "$*" >> calls; grep -vx "$5" names > left; cat left > names
"""


class Removed(unittest.TestCase):
    def setUp(self):
        self.base = local_scratch.directory("container-removed")
        self.addCleanup(local_scratch.remove, self.base)
        (self.base / "play.yml").write_text(PLAY)
        (self.base / "docker").write_text(DOCKER)
        (self.base / "docker").chmod(0o755)

    def play(self, *args):
        env = unrecorded.env(ANSIBLE_STDOUT_CALLBACK="ansible.builtin.json")
        env["PATH"] = f"{self.base}:{env.get('PATH', os.environ['PATH'])}"
        done = subprocess.run(
            [str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,", str(self.base / "play.yml"), *args],
            cwd=ROOT, capture_output=True, text=True, env=env, timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
        return done.returncode, json.loads(done.stdout[done.stdout.index("{") :])["stats"]["localhost"][
            "changed"
        ]

    def test_only_the_named_one_goes_and_a_second_run_changes_nothing(self):
        (self.base / "names").write_text("ours2\nours\nx-ours\n")
        self.assertEqual(self.play("--check"), (0, 1))
        self.assertFalse((self.base / "calls").exists(), "a preview removes nothing")
        self.assertEqual(self.play(), (0, 1))
        self.assertEqual((self.base / "names").read_text(), "ours2\nx-ours\n")
        self.assertEqual(self.play(), (0, 0))
        self.assertEqual((self.base / "calls").read_text(), "container rm --force --volumes ours\n")

    def test_no_containers_at_all_and_a_silent_docker(self):
        (self.base / "names").write_text("")
        self.assertEqual(self.play(), (0, 0))
        (self.base / "silent").write_text("")
        self.assertNotEqual(self.play()[0], 0)


if __name__ == "__main__":
    unittest.main()
