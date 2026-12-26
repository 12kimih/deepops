"""plugins/action/installed.py: what of the packages and services asked for a host has,
as package_facts and service_facts say it, and as no fact."""

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests" / "lib"), str(ROOT / "scripts" / "deepops")]
import local_scratch  # noqa: E402
import unrecorded  # noqa: E402

PLAY = """
- hosts: all
  gather_facts: false
  tasks:
    - installed:
        packages: [bash, "coreutils*", no-such-package]
        services: ["systemd-journald.service", no-such.service]
      register: here
    - ansible.builtin.assert:
        that: "'packages' not in ansible_facts and 'services' not in ansible_facts"
    - ansible.builtin.package_facts:
    - ansible.builtin.service_facts:
    - ansible.builtin.copy:
        dest: "{out}"
        content: "{{{{ {{'here': here, 'packages': ansible_facts.packages, 'services': ansible_facts.services}} | to_json }}}}"
      check_mode: false
    - installed: {{packages: bash}}
      register: refused
      ignore_errors: true
    - ansible.builtin.assert:
        that: refused is failed and 'lists of names' in refused.msg
"""


class Installed(unittest.TestCase):
    def test_what_was_asked_as_the_facts_modules_say_it(self):
        base = local_scratch.directory("installed")
        self.addCleanup(local_scratch.remove, base)
        (base / "play.yml").write_text(PLAY.format(out=base / "out.json"))
        done = subprocess.run(
            ["ansible-playbook", "-i", "h,", "-c", "local", "--check", str(base / "play.yml")],
            cwd=ROOT, env=unrecorded.env(), capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stdout[-3000:] + done.stderr[-2000:])
        out = json.loads((base / "out.json").read_text())
        here = out["here"]
        self.assertFalse(here["changed"])
        self.assertIn("bash", here["packages"])
        self.assertEqual(
            here["packages"],
            {n: e for n, e in out["packages"].items() if n == "bash" or n.startswith("coreutils")},
        )
        self.assertEqual(
            here["services"], {n: e for n, e in out["services"].items() if n == "systemd-journald.service"}
        )


if __name__ == "__main__":
    unittest.main()
