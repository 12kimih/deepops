"""Ansible runs every executable below a directory it is given as an inventory. The
repository's own directories are never read so (ansible.cfg inventory_ignore_patterns),
and a test environment refuses the host list that means the current directory: a vendored
collection's CI script, run that way, removed every container of the head node."""

import configparser
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import repo_files  # noqa: E402
import unrecorded  # noqa: E402


class DirectoryInventory(unittest.TestCase):
    def test_every_directory_of_the_repository_is_ignored(self):
        cfg = configparser.ConfigParser(interpolation=None)
        cfg.read(ROOT / "ansible.cfg")
        pattern = re.compile(cfg["defaults"]["inventory_ignore_patterns"])
        tracked = {p.relative_to(ROOT).parts for p in repo_files.tracked(root=ROOT)}
        tops = {parts[0] for parts in tracked if len(parts) > 1} | {"collections", "submodules"}
        self.assertEqual(sorted(d for d in tops if not d.startswith(".") and not pattern.search(d)), [])

    def test_no_program_below_one_runs(self):
        with tempfile.TemporaryDirectory() as d:
            for name in ("collections", "elsewhere"):
                script = Path(d) / name / "run.sh"
                script.parent.mkdir()
                script.write_text(f"#!/bin/sh\ntouch {d}/ran-{name}\necho '{{}}'\n")
                script.chmod(0o755)
            subprocess.run([str(Path(sys.executable).parent / "ansible-inventory"), "-i", d, "--list"], cwd=ROOT,
                           env=unrecorded.env(), capture_output=True, timeout=unrecorded.TIMEOUT)  # fmt: skip
            ran = sorted(n for n in os.listdir(d) if n.startswith("ran-"))
            self.assertEqual(ran, ["ran-elsewhere"], "only the directory that may be an inventory")

    def test_a_host_list_in_the_environment_is_refused(self):
        for bad in ("localhost,", ",", "a,,b", ""):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "current directory"):
                unrecorded.env(ANSIBLE_INVENTORY=bad)
        self.assertEqual(unrecorded.env(ANSIBLE_INVENTORY="/a,/b")["ANSIBLE_INVENTORY"], "/a,/b")


if __name__ == "__main__":
    unittest.main()
