"""roles/break_glass tasks/password.yml: the recovery password for each last-resort account
and root, the same hash at every run, another on every host, one libcrypt takes; a short
one is refused. Run for real with a stand-in user module, which needs no root."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

BIN = Path(sys.executable).parent
TASKS = (ROOT / "roles/break_glass/tasks/password.yml").read_text()
SECRET = "AbcdEfgh12345678"


class Password(unittest.TestCase):
    def hashes(self, password=SECRET):
        with tempfile.TemporaryDirectory() as tmp:
            tasks = TASKS.replace("ansible.builtin.user:", "ansible.builtin.lineinfile:").replace(
                '    name: "{{ item }}"\n',
                '    path: "{{ out }}/{{ inventory_hostname }}"\n    create: true\n    mode: "0600"\n',
            )
            tasks = tasks.replace('    password: "{{ ', '    line: "{{ item }} {{ ').replace(
                "    update_password: always\n", ""
            )
            Path(tmp, "tasks.yml").write_text(tasks)
            Path(tmp, "play.yml").write_text(
                "- hosts: all\n  connection: local\n  gather_facts: false\n  tasks: [{ansible.builtin.include_tasks: tasks.yml}]\n"
            )
            extra = {"break_glass_password": password, "break_glass_users": ["lastresort"], "out": tmp}
            run = subprocess.run(
                [str(BIN / "ansible-playbook"), "-i", "n1,n2,", "-e", json.dumps(extra), f"{tmp}/play.yml"],
                env=unrecorded.env(ANSIBLE_CONFIG=str(ROOT / "ansible.cfg")),
                capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
            )  # fmt: skip
            self.assertNotIn(password, run.stdout + run.stderr, "never in the output")
            if run.returncode:
                return None
            return {h: dict(x.split() for x in Path(tmp, h).read_text().splitlines()) for h in ("n1", "n2")}

    def test_the_same_at_every_run_and_another_for_each_host_and_account(self):
        first = self.hashes()
        self.assertEqual(first, self.hashes())
        self.assertEqual(sorted(first["n1"]), ["lastresort", "root"])
        every = [h for host in first.values() for h in host.values()]
        self.assertEqual(len(set(every)), 4)
        from passlib.hash import sha512_crypt

        self.assertTrue(
            all(sha512_crypt.verify(SECRET, h) and h.startswith("$6$rounds=500000$") for h in every)
        )

    def test_a_short_one_or_one_with_a_space_is_refused(self):
        for bad in ("Short1234567890", "has a space in it 123"):
            self.assertIsNone(self.hashes(bad))


if __name__ == "__main__":
    unittest.main()
