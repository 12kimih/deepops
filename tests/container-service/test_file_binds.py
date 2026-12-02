"""roles/container_service refuses a bind of a single file (2026-12-02). A file bind pins
the file as it was at the container's start: dpkg and Ansible's copy and template replace
a file by a rename, so the container kept the old /etc/hosts and, after a Slurm upgrade,
the exporter's old commands. A directory bind shows what it holds now. Run on localhost
under --check: nothing is installed."""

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
from repo_scan import tracked  # noqa: E402

import yaml  # noqa: E402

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


def _container_services(node):
    """Every container_service mapping under NODE (a task file's YAML, any depth: blocks,
    loops, include_role vars)."""
    if isinstance(node, dict):
        if isinstance(node.get("container_service"), dict):
            yield node["container_service"]
        for value in node.values():
            yield from _container_services(value)
    elif isinstance(node, list):
        for value in node:
            yield from _container_services(value)


def _role_values():
    """{name: value} of every role's defaults and vars (strings only), to read a bind's
    source as the deploy renders it."""
    out = {}
    for path in tracked("roles/*/defaults/main.yml", "roles/*/vars/main.yml"):
        for name, value in (yaml.safe_load(path.read_text()) or {}).items():
            if isinstance(value, str):
                out[name] = value
    return out


def _rendered(text, values, depth=5):
    """TEXT with each {{ name }} replaced by its role value, as far as they resolve."""
    for _ in range(depth):
        new = re.sub(r"{{\s*(\w+)\s*}}", lambda m: values.get(m[1], m[0]), text)
        if new == text:
            break
        text = new
    return text


class EveryRole(unittest.TestCase):
    """2026-12-03: the guard refused dcgm-exporter's bind of its counters file at deploy,
    after the sweep that added it had checked three named binds only. Every role's binds
    are read here, so a file-shaped source fails before any deploy."""

    FILE = re.compile(r"[.][A-Za-z0-9]{1,5}$")

    def test_no_role_binds_a_file(self):
        values, found, binds = _role_values(), [], 0
        for path in tracked("roles/*/tasks/*.yml"):
            for service in _container_services(yaml.safe_load(path.read_text())):
                for mount in service.get("mounts") or []:
                    if not isinstance(mount, dict) or mount.get("type", "bind") != "bind":
                        continue
                    binds += 1
                    src = _rendered(str(mount["src"]), values).rstrip("/")
                    if self.FILE.search(src.rsplit("/", 1)[-1]):
                        found.append(f"{path.relative_to(ROOT)}: {mount['src']} -> {src}")
        self.assertGreater(binds, 10, "the scan found the roles' binds")
        self.assertEqual(found, [], "bind the directory that holds the file (roles/container_service)")


if __name__ == "__main__":
    unittest.main()
