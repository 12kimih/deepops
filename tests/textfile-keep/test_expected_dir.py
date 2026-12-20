"""roles/textfile_keep, tasks_from: expected: the directory of the expected component
state is root's and the administrators' group's (deepops_admin_group), whoever runs the
play, so every administrator who deploys or moves the checkouts writes it; a group the
host has not, or none, is refused. A directory writable only by the group of the account
that deployed Prometheus last kept another administrator's deploy from writing it, and
ComponentNotDeployed fired for a deploy that was done (2026-12-18). Run on localhost
under --check: nothing is changed."""

import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import local_scratch  # noqa: E402
import unrecorded  # noqa: E402

PLAY = """
- hosts: localhost
  connection: local
  gather_facts: false
  tasks:
    - ansible.builtin.include_role:
        name: textfile_keep
        tasks_from: expected
"""


class ExpectedDir(unittest.TestCase):
    def run_play(self, group):
        base = local_scratch.directory("expected-dir")
        self.addCleanup(local_scratch.remove, base)
        (base / "play.yml").write_text(PLAY)
        (base / "expected").mkdir(mode=0o700)  # the account's own, as a run of it would leave it
        extra = {"component_expected_dir": str(base / "expected"), "deepops_admin_group": group}
        done = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", str(base / "play.yml"), "--check", "--diff",
             "-e", json.dumps(extra)],
            cwd=ROOT, capture_output=True, text=True, env=unrecorded.env(), timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
        self.assertEqual((base / "expected").stat().st_mode & 0o7777, 0o700, "--check changes nothing")
        return done

    def test_the_administrators_group_writes_it(self):
        done = self.run_play("root")  # a local group of every host
        self.assertEqual(done.returncode, 0, done.stdout[-3000:] + done.stderr[-2000:])
        # The diff's new lines: root's, the administrators' group (root, GID 0), setgid.
        after = set(re.findall(r"^\+ +(\w+: .+)$", done.stdout, re.M))
        self.assertLessEqual({"owner: 0", "group: 0", "mode: '02775'"}, after, done.stdout[-2000:])

    def test_a_group_the_host_has_not_or_none_is_refused(self):
        for group in ("deepops-no-such-group", ""):
            with self.subTest(group=group):
                done = self.run_play(group)
                self.assertNotEqual(done.returncode, 0)
                self.assertTrue(re.search(r"is no local group of", done.stdout), done.stdout[-2000:])


if __name__ == "__main__":
    unittest.main()
