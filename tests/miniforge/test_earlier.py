"""roles/miniforge, tasks/earlier.yml: a release people have used stays a while after a newer
one replaced it. A deploy deleted it at once, under running jobs and the shells `conda
init` had written its path into (seen in a preview, 2026-12-24)."""

import json
import os
import subprocess
import sys
import time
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
  vars_files: [ROOT/roles/miniforge/vars/main.yml]
  tasks:
    - ansible.builtin.include_tasks: ROOT/roles/miniforge/tasks/earlier.yml
"""


class Earlier(unittest.TestCase):
    def setUp(self):
        self.base = local_scratch.directory("miniforge")
        self.addCleanup(local_scratch.remove, self.base)
        self.root, self.mods = self.base / "software", self.base / "modules"
        self.mods.mkdir(parents=True)
        (self.base / "play.yml").write_text(PLAY.replace("ROOT", str(ROOT)))

    def release(self, version, finished=True, replaced_days=None):
        tree = self.root / version
        tree.mkdir(parents=True)
        (self.mods / f"{version}.lua").write_text("")
        if finished:
            (tree / ".deepops-installed").write_text(version)
        if replaced_days is not None:
            stamp = tree / ".deepops-replaced"
            stamp.write_text("")
            then = time.time() - replaced_days * 86400
            os.utime(stamp, (then, then))

    def run_tasks(self, version, *extra):
        given = {"miniforge_root": str(self.root), "miniforge_modroot": str(self.mods), "miniforge_version": version,
                 "miniforge_keep_days": 365, "deepops_cache_dir": str(self.base)}  # fmt: skip
        done = subprocess.run(
            [str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,", str(self.base / "play.yml"),
             "-e", json.dumps(given), *extra],
            cwd=ROOT, capture_output=True, text=True, env=unrecorded.env(), timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stdout[-3000:] + done.stderr[-2000:])
        return {p.name for p in self.root.iterdir()}, {p.stem for p in self.mods.iterdir()}

    def test_the_release_in_use_stays_and_one_long_replaced_goes(self):
        self.release("3.0")
        self.release("2.0")  # in use until this deploy
        self.release("1.1", replaced_days=364)
        self.release("1.0", replaced_days=366)
        self.release("0.9", finished=False)  # an install that stopped
        (self.mods / "0.1.lua").write_text("")  # its release is gone
        want = {"3.0", "2.0", "1.1"}
        self.assertEqual(
            self.run_tasks("3.0", "--check")[0], want | {"1.0", "0.9"}, "a preview removes nothing"
        )
        self.assertEqual(self.run_tasks("3.0"), (want, want))
        stamp = self.root / "2.0" / ".deepops-replaced"
        first = stamp.stat().st_mtime
        self.assertEqual(self.run_tasks("3.0"), (want, want))
        self.assertEqual(stamp.stat().st_mtime, first, "the day it was replaced is written once")

    def test_going_back_to_a_release_forgets_that_it_was_replaced(self):
        self.release("3.0")
        self.release("2.0", replaced_days=400)
        self.assertEqual(self.run_tasks("2.0"), ({"3.0", "2.0"}, {"3.0", "2.0"}))
        self.assertFalse((self.root / "2.0" / ".deepops-replaced").exists())


if __name__ == "__main__":
    unittest.main()
