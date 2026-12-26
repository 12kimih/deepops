"""roles/break_glass tasks/accounts.yml: a host whose files lack the last-resort account (a
reinstalled one) gets it as the roster declares it; one the host has keeps its IDs.

Run for real with a stand-in roles/local_accounts that prints what it was asked for and
whether the directory would have answered in its place.
"""

import json
import pwd
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

BIN = Path(sys.executable).parent
STAND_IN = """
- ansible.builtin.command: printenv SSS_NSS_USE_MEMCACHE _SSS_LOOPS
  register: local_accounts_env
- ansible.builtin.copy:
    dest: "{{ out }}"
    mode: "0600"
    content: "{{ {'accounts': local_accounts, 'env': local_accounts_env.stdout_lines} | to_json }}"
"""
PLAY = """
- hosts: localhost
  connection: local
  gather_facts: false
  vars:
    _root: "{{ break_glass_home_root or '/home' }}"
    people_default_shell: /bin/bash
  tasks:
    - ansible.builtin.getent: {database: passwd, service: files}
    - ansible.builtin.include_tasks: %s
""" % (ROOT / "roles" / "break_glass" / "tasks" / "accounts.yml")
IN_FILES = yaml.safe_load((ROOT / "roles/break_glass/vars/main.yml").read_text())["_break_glass_in_files"]
PEOPLE = {
    "daemon": {"uid": 4001, "name": "Here Already", "roles": ["admin", "break_glass"]},
    "lastresort": {"uid": 4002, "name": "Last Resort", "roles": ["admin", "break_glass"]},
    "alice": {"uid": 4003, "name": "Alice", "roles": ["admin"]},
}


class Accounts(unittest.TestCase):
    def accounts(self, home_root="", door=0, password=""):
        with tempfile.TemporaryDirectory() as tmp:
            role = Path(tmp, "roles", "local_accounts", "tasks")
            role.mkdir(parents=True)
            (role / "main.yml").write_text(STAND_IN)
            play, out = Path(tmp, "play.yml"), Path(tmp, "out")
            play.write_text(PLAY)
            extra = {"people": PEOPLE, "break_glass_users": ["daemon", "lastresort"], "out": str(out),
                     "break_glass_home_root": home_root, "sshd_door_port": door,
                     "break_glass_password": password, "_break_glass_in_files": IN_FILES}  # fmt: skip
            run = subprocess.run(
                [str(BIN / "ansible-playbook"), "-i", "localhost,", "-e", json.dumps(extra), str(play)],
                env=unrecorded.env(ANSIBLE_CONFIG=str(ROOT / "ansible.cfg"), ANSIBLE_ROLES_PATH=f"{tmp}/roles"),
                capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
            )  # fmt: skip
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            got = json.loads(out.read_text())
        self.assertEqual(got["env"], ["NO", "NO"], "the directory's accounts count as none")
        # daemon is 1 on Debian, 2 on the RHEL family: whatever this host gives it.
        own = pwd.getpwnam("daemon").pw_uid
        self.assertEqual(got["accounts"]["daemon"]["uid"], own, "the host's own ID, not the roster's")
        return got["accounts"]

    def test_a_host_without_the_account_gets_it_where_the_login_must_need_no_directory(self):
        made = self.accounts("/var/lib/break-glass")
        self.assertEqual(sorted(made), ["daemon", "lastresort"])
        self.assertEqual(made["lastresort"], {
            "uid": 4002, "gid": 4002, "shell": "/bin/bash", "home": "/var/lib/break-glass/lastresort", "system": False,
            "comment": "Last Resort", "create_home": True,
        })  # fmt: skip
        self.assertIn("lastresort", self.accounts(door=2200))

    def test_the_recovery_password_is_set_on_the_rosters_account(self):
        # The user module sets it, and would make an account that is not there: with a UID of
        # its own choosing, in front of the directory's.
        made = self.accounts(password="AbcdEfgh12345678")
        self.assertEqual((made["lastresort"]["uid"], made["lastresort"]["home"]), (4002, "/home/lastresort"))
        self.assertFalse(made["lastresort"]["create_home"], "on the shared home root, roles/people makes it")

    def test_elsewhere_the_account_is_the_directorys(self):
        self.assertEqual(sorted(self.accounts()), ["daemon"])


if __name__ == "__main__":
    unittest.main()
