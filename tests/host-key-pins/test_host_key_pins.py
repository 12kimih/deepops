"""roles/host_key_pins, run for real on localhost with one host that cannot be reached: a
power cut took three nodes, and the bot could not be deployed until they were back (one
task read every host's key and ended the run at the first that was off)."""

import getpass
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

sys.path.insert(0, str(ROOT / "tests" / "lib"))
import host_guard  # noqa: E402

PY = shutil.which("python3") or sys.executable
SSH = host_guard.real("ssh") or "ssh"  # past the guard: with ProxyCommand=false nothing is reached
INVENTORY = f"""
[all]
up ansible_connection=local ansible_python_interpreter={PY}
off ansible_connection=ssh ansible_host=127.0.0.3 ansible_ssh_common_args='-o ProxyCommand=false' ansible_ssh_executable={SSH} ansible_python_interpreter={PY}
"""
PLAY = """
- hosts: up
  gather_facts: false
  tasks:
    - ansible.builtin.include_role:
        name: host_key_pins
    - ansible.builtin.debug:
        msg: "UNREAD={{ host_key_pins_unread | to_json }}"
"""


class Pins(unittest.TestCase):
    def pinned(self, before=None):
        """(the file written, the run's output) with the hosts up and off, the file holding
        BEFORE at first."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "inventory").write_text(INVENTORY)
            (tmp / "play.yml").write_text(PLAY)
            (tmp / "key.pub").write_text("ssh-ed25519 NEWKEY root@up\n")
            if before is not None:
                (tmp / "known_hosts").write_text(before)
            extra = {
                "host_key_pins_file": str(tmp / "known_hosts"), "host_key_pins_key": str(tmp / "key.pub"),
                "host_key_pins_owner": getpass.getuser(), "host_key_pins_header": "whose it is",
                "host_key_pins_addresses": {"off": "192.0.2.3", "up": "192.0.2.1"},
            }  # fmt: skip
            done = subprocess.run(
                ["ansible-playbook", "-i", str(tmp / "inventory"), str(tmp / "play.yml"), "-e", json.dumps(extra)],
                cwd=ROOT, capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
                env=unrecorded.env(ANSIBLE_ROLES_PATH=str(ROOT / "roles")),
            )  # fmt: skip
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            return (tmp / "known_hosts").read_text(), done.stdout + done.stderr

    def test_a_host_that_is_off_keeps_its_pin_and_stops_nothing(self):
        text, out = self.pinned(
            "# old\n192.0.2.3 ssh-ed25519 KEPT\n192.0.2.1 ssh-ed25519 OLD\n192.0.2.9 ssh-ed25519 GONE\n"
        )
        self.assertEqual(text, "# whose it is\n192.0.2.3 ssh-ed25519 KEPT\n192.0.2.1 ssh-ed25519 NEWKEY\n")
        self.assertIn("off could not be reached", " ".join(out.split()))
        self.assertRegex(out, r'UNREAD=\[\\*"off\\*"\]')

    def test_one_never_pinned_gets_no_line(self):
        text, _ = self.pinned()
        self.assertEqual(text, "# whose it is\n192.0.2.1 ssh-ed25519 NEWKEY\n")


if __name__ == "__main__":
    unittest.main()
