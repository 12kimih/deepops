"""roles/break_glass tasks/sudo.yml: a last-resort account of the host's own files joins the
local group sudoers grants, once. Run in check mode on this host's own accounts."""

import grp
import json
import pwd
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
- hosts: localhost
  connection: local
  gather_facts: false
  tasks:
    - ansible.builtin.include_tasks: %s
""" % (ROOT / "roles" / "break_glass" / "tasks" / "sudo.yml")


class Sudo(unittest.TestCase):
    def added(self, users, group):
        with tempfile.TemporaryDirectory() as tmp:
            play = Path(tmp, "play.yml")
            play.write_text(PLAY)
            extra = {"break_glass_users": users, "deepops_admin_group": group}
            run = subprocess.run(
                [str(BIN / "ansible-playbook"), "--check", "-i", "localhost,", "-e", json.dumps(extra), str(play)],
                env=unrecorded.env(ANSIBLE_CONFIG=str(ROOT / "ansible.cfg")),
                capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
            )  # fmt: skip
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return [u for u in users if f"(item={u})" in run.stdout and "changed: [localhost]" in run.stdout]

    def test_the_hosts_own_account_joins_and_one_it_lacks_does_not(self):
        group = grp.getgrgid(pwd.getpwnam("daemon").pw_gid).gr_name
        self.assertNotIn("nobody", grp.getgrnam(group).gr_mem)
        self.assertEqual(self.added(["nobody", "no-such-account"], group), ["nobody"])

    def test_a_member_is_left_as_it_is(self):
        held = next(((g.gr_name, g.gr_mem[0]) for g in local_groups() if g.gr_mem), None)
        if held is None:
            self.skipTest("no local group of this host has a member")
        self.assertEqual(self.added([held[1]], held[0]), [])


def local_groups():
    """The groups of this host's own file whose members are in its own passwd too."""
    own = {line.split(":")[0] for line in Path("/etc/passwd").read_text().splitlines()}
    for line in Path("/etc/group").read_text().splitlines():
        name, _, gid, members = line.split(":")
        members = [m for m in members.split(",") if m in own]
        if members:
            yield grp.struct_group((name, "x", int(gid), members))


if __name__ == "__main__":
    unittest.main()
