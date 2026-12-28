"""roles/container_service copies a service's state (backup) while it is stopped, before
the unit runs another image on it: Grafana's upgrade guide asks for a database backup
before an upgrade, with Grafana shut down, and v13 migrates its dashboards at its first
start. Under --check on localhost the request is checked; a unit not installed has no
state to copy. The copies' rotation is read from the task as Ansible renders it."""

import json
import subprocess
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import local_scratch  # noqa: E402
import unrecorded  # noqa: E402
from ansible_yaml import render  # noqa: E402

PLAY = """
- hosts: localhost
  connection: local
  gather_facts: false
  tasks:
    - ansible.builtin.include_role:
        name: container_service
"""
TASKS = [t for name in ("backup", "copy_state")
         for t in yaml.safe_load((ROOT / f"roles/container_service/tasks/{name}.yml").read_text())]  # fmt: skip


def task(name):
    for t in TASKS:
        if t.get("name") == name:
            return t
        for inner in t.get("block", []):
            if inner.get("name") == name:
                return inner
    raise KeyError(name)


class Request(unittest.TestCase):
    def run_play(self, backup):
        base = local_scratch.directory("container-backup")
        self.addCleanup(local_scratch.remove, base)
        (base / "play.yml").write_text(PLAY)
        service = {"unit": "docker.x.service", "image": "x:2@sha256:" + "2" * 64, "state": "stopped",
                   "enabled": False, "backup": backup}  # fmt: skip
        return subprocess.run(
            ["ansible-playbook", "-i", "localhost,", str(base / "play.yml"), "--check",
             "-e", json.dumps({"container_service": service})],
            cwd=ROOT, capture_output=True, text=True, env=unrecorded.env(), timeout=unrecorded.TIMEOUT,
        )  # fmt: skip

    def test_a_copy_needs_an_absolute_dir_and_a_count(self):
        done = self.run_play({"paths": ["/var/lib/x"], "dir": "backups", "keep": 0})
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("backup needs dir (an absolute path) and keep (1 or more)", done.stdout)

    def test_a_good_request_passes_and_copies_nothing_under_check(self):
        done = self.run_play({"paths": ["/var/lib/x"], "dir": "/var/backups/x"})
        self.assertIn("Require where the copies go and how many to keep", done.stdout, done.stdout[-3000:])
        self.assertNotIn("backup needs dir", done.stdout)
        self.assertNotIn(
            "Stop for the copy docker.x.service", done.stdout.split("PLAY RECAP")[0].replace("skipping", "")
        )


class Rotation(unittest.TestCase):
    def test_the_installed_image_is_the_pinned_reference_in_the_unit(self):
        text = (
            "ExecStart=/usr/bin/docker run --rm \\\n  --mount type=bind,src=/a,dst=/b \\\n  grafana/grafana:13.3.1@sha256:"
            + "a" * 64
            + " \\\n  --x\n"
        )
        expr = task("Note the image the installed unit runs")["ansible.builtin.set_fact"][
            "_container_service_old_image"
        ]
        import base64

        got = render(
            expr, {"container_service_installed": {"content": base64.b64encode(text.encode()).decode()}}
        )
        self.assertEqual(got.strip(), "grafana/grafana:13.3.1@sha256:" + "a" * 64)
        self.assertEqual(render(expr, {"container_service_installed": {}}).strip(), "")

    def test_the_oldest_copies_beyond_keep_go(self):
        """The two tasks run on a directory others use too: only this service's copies
        go, never another's, nor a directory that only looks like one."""
        base = local_scratch.directory("container-rotation")
        self.addCleanup(local_scratch.remove, base)
        copies = base / "backups"
        for d in (3, 1, 4, 2):
            (copies / f"2026120{d}T000000-13.3.{d}/grafana").mkdir(parents=True)
        others = ["20250101T000000-1.0/other", "20250101T000000-2.0", "etc/grafana", "dpkg"]
        for name in others:
            (copies / name).mkdir(parents=True)
        play = [{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": [
            task("List the copies kept"), task("Remove the oldest copies beyond keep")]}]  # fmt: skip
        (base / "play.yml").write_text(yaml.safe_dump(play))
        backup = {"dir": f"{copies}/", "keep": 3, "paths": ["/var/lib/grafana"]}
        for changed in (1, 0):
            done = subprocess.run(
                [str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,", str(base / "play.yml"),
                 "-e", json.dumps({"container_service_copy": backup})],
                cwd=ROOT, capture_output=True, text=True, env=unrecorded.env(), timeout=unrecorded.TIMEOUT,
            )  # fmt: skip
            self.assertEqual(done.returncode, 0, done.stdout[-3000:])
            self.assertIn(f"changed={changed} ", done.stdout)
        self.assertEqual(sorted(p.name for p in copies.glob("202612*")),
                         [f"2026120{d}T000000-13.3.{d}" for d in (2, 3, 4)])  # fmt: skip
        for name in others:
            self.assertTrue((copies / name).is_dir(), name)


if __name__ == "__main__":
    unittest.main()
