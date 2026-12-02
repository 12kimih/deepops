"""roles/container_service refuses a bind of a single file (2026-12-02). A file bind pins
the file as it was at the container's start: dpkg and Ansible's copy and template replace
a file by a rename, so the container kept the old /etc/hosts and, after a Slurm upgrade,
the exporter's old commands. A directory bind shows what it holds now. Run on localhost
under --check: nothing is installed."""

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import local_scratch  # noqa: E402
import unrecorded  # noqa: E402
from ansible_yaml import load  # noqa: E402

PLAY = """
- hosts: localhost
  connection: local
  gather_facts: false
  tasks:
    - ansible.builtin.include_role:
        name: container_service
"""
GUARD = "Refuse a bind of a single file"


class FileBinds(unittest.TestCase):
    def run_play(self, mounts):
        base = local_scratch.directory("container-file-binds")
        self.addCleanup(local_scratch.remove, base)
        (base / "play.yml").write_text(PLAY)
        (base / "dir").mkdir()
        (base / "dir" / "file").write_text("x\n")
        service = {"unit": "docker.x.service", "image": "x@sha256:1", "state": "stopped", "enabled": False,
                   "mounts": [{**m, "src": str(base / m["src"])} for m in mounts]}  # fmt: skip
        return subprocess.run(
            ["ansible-playbook", "-i", "localhost,", str(base / "play.yml"), "--check",
             "-e", json.dumps({"container_service": service})],
            cwd=ROOT, capture_output=True, text=True, env=unrecorded.env(), timeout=unrecorded.TIMEOUT,
        )  # fmt: skip

    def test_a_file_is_refused_naming_it(self):
        done = self.run_play([{"src": "dir/file", "dst": "/etc/x", "readonly": True}])
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(GUARD, done.stdout)
        self.assertIn("is a file; bind the directory that holds it", done.stdout)

    def test_a_directory_passes_the_guard(self):
        done = self.run_play([{"src": "dir", "dst": "/etc/x", "readonly": True},
                              {"src": "volume-name", "dst": "/data", "type": "volume"}])  # fmt: skip
        self.assertIn(GUARD, done.stdout, "the guard ran: " + done.stdout[-3000:])
        self.assertNotIn("is a file; bind the directory", done.stdout, done.stdout[-3000:])

    def test_no_role_binds_a_file_it_or_a_package_replaces(self):
        """The binds the roles name: none is a file a later write replaces."""
        for path, src in (
            ("roles/prometheus-slurm-exporter/tasks/present.yml", "/etc/hosts"),
            ("roles/prometheus-slurm-exporter/tasks/present.yml", "/bin/sinfo"),
            ("roles/standalone-container-registry/tasks/present.yml", "/config.yml"),
        ):
            with self.subTest(path=path, src=src):
                mounts = [m for t in load(path) if "include_role" in t
                          for m in ((t.get("vars") or {}).get("container_service") or {}).get("mounts") or []]  # fmt: skip
                self.assertTrue(mounts, path)
                self.assertFalse([m for m in mounts if m["src"].endswith(src)], mounts)


if __name__ == "__main__":
    unittest.main()
