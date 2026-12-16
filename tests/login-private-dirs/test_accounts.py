"""roles/login_private_dirs tasks/accounts.yml: the accounts that keep the shared /tmp are
the ones the host knows; in an image, built without the directory its hosts ask, the
administrators are named whether the build knows them or not."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

PLAY = """
- hosts: localhost
  connection: local
  gather_facts: false
  vars:
    login_private_dirs_admins: [directory-admin]
    login_private_dirs_excluded: [root, no-such-service, directory-admin]
  tasks:
    - ansible.builtin.include_tasks: %s
    - ansible.builtin.copy:
        dest: "{{ out }}"
        mode: "0600"
        content: "{{ login_private_dirs_kept | to_json }}"
""" % (ROOT / "roles" / "login_private_dirs" / "tasks" / "accounts.yml")


class Accounts(unittest.TestCase):
    def kept(self, image):
        with tempfile.TemporaryDirectory() as tmp:
            play, out = Path(tmp, "play.yml"), Path(tmp, "out")
            play.write_text(PLAY)
            run = subprocess.run(
                [str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,", "-e",
                 json.dumps({"deepops_image_build": image, "out": str(out)}), str(play)],
                env=unrecorded.env(ANSIBLE_CONFIG=str(ROOT / "ansible.cfg")),
                capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
            )  # fmt: skip
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            return json.loads(out.read_text())

    def test_a_host_names_the_accounts_it_knows(self):
        self.assertEqual(self.kept(False), ["root"])

    def test_an_image_names_the_administrators_it_does_not_know(self):
        self.assertEqual(self.kept(True), ["root", "directory-admin"])


if __name__ == "__main__":
    unittest.main()
