"""plugins/vars/localhost_python.py: a localhost an inventory names runs the Python
running Ansible, so a discovered interpreter the fact cache kept from a checkout since
removed ("The module interpreter ... was not found") no longer fails its plays."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

BIN = Path(sys.executable).parent
PLAY = """
- hosts: all
  connection: local
  gather_facts: false
  tasks:
    - ansible.builtin.ping:
"""
STALE = '{"__payload__": "{\\"discovered_interpreter_python\\": \\"/nonexistent/bin/python3.15\\"}"}'


class Interpreter(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "cache").mkdir()
        (self.dir / "play.yml").write_text(PLAY)
        self.env = {**unrecorded.env(), "ANSIBLE_CONFIG": str(ROOT / "ansible.cfg"),
                    "ANSIBLE_CACHE_PLUGIN": "jsonfile", "ANSIBLE_CACHE_PLUGIN_CONNECTION": str(self.dir / "cache"),
                    "ANSIBLE_LOCALHOST_WARNING": "false"}  # fmt: skip

    def run_play(self, inventory):
        return subprocess.run(
            [str(BIN / "ansible-playbook"), "-i", f"{inventory},", str(self.dir / "play.yml")],
            env=self.env, capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
        )  # fmt: skip

    def test_a_cached_interpreter_that_is_gone_is_not_used_and_none_is_cached(self):
        for name in ("localhost", "127.0.0.1"):
            with self.subTest(name=name):
                cached = self.dir / "cache" / f"s1_{name}"
                cached.write_text(STALE)
                run = self.run_play(name)
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                cached.unlink()
                self.assertEqual(self.run_play(name).returncode, 0)
                self.assertFalse(cached.exists() and "discovered_interpreter" in cached.read_text())


if __name__ == "__main__":
    unittest.main()
