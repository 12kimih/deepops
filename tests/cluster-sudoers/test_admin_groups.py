"""roles/cluster_sudoers: the administrators' local groups (owner 2026-12-02: sudo, and
adm, which reads every log). Each run puts the administrators with a local account in
each group and takes out everyone else the roster names; a member the roster does not
name (syslog in adm, an account a package added) stays. Before, the one group was set
to exactly the administrators, which would have dropped syslog from adm."""

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402
from ansible_yaml import load  # noqa: E402

spec = importlib.util.spec_from_file_location("accounts", ROOT / "plugins/filter/accounts.py")
accounts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(accounts)
plan = accounts.cluster_sudoers_group_plan

PASSWD = {"root": [], "syslog": [], "alice": [], "bob": [], "carol": [], "user": []}
PEOPLE = ["alice", "bob", "carol", "dave", "user"]  # dave left: no local account


def group(*members):
    return ["x", "4", ",".join(members)]


class Plan(unittest.TestCase):
    def test_admins_in_other_people_out_system_accounts_stay(self):
        got = plan(["sudo", "adm"], {"sudo": group("bob", "alice"), "adm": group("syslog", "user", "bob")},
                   PASSWD, ["alice", "user", "dave"], PEOPLE)  # fmt: skip
        self.assertEqual(got, [
            {"group": "sudo", "have": ["alice", "bob"], "want": ["alice", "user"]},
            {"group": "adm", "have": ["bob", "syslog", "user"], "want": ["alice", "syslog", "user"]},
        ])  # fmt: skip

    def test_an_account_outside_the_roster_stays(self):
        got = plan(["adm"], {"adm": group("syslog", "pkgsvc")}, {**PASSWD, "pkgsvc": []}, ["alice"], PEOPLE)
        self.assertEqual(got[0]["want"], ["alice", "pkgsvc", "syslog"])

    def test_converged_is_no_change(self):
        self.assertEqual(plan(["adm"], {"adm": group("alice", "syslog")}, PASSWD, ["alice"], PEOPLE), [])

    def test_an_admin_without_a_local_account_is_not_added(self):
        self.assertEqual(plan(["sudo"], {"sudo": group()}, PASSWD, ["dave"], PEOPLE), [])


class Role(unittest.TestCase):
    def test_the_role_sets_each_planned_group_and_reads_one_list(self):
        tasks = load("roles/cluster_sudoers/tasks/main.yml")
        text = str(tasks)
        self.assertIn("cluster_sudoers_group_plan", text)
        self.assertNotIn("_cluster_sudoers_local_groups", text)
        self.assertIn("cluster_sudoers_local_groups", text)
        defaults = (ROOT / "roles/cluster_sudoers/defaults/main.yml").read_text()
        for name in ("cluster_sudoers_local_groups: []", "cluster_sudoers_local_people: []"):
            self.assertIn(name, defaults)

    def test_the_plan_runs_in_ansible(self):
        """The task's expression, evaluated by Ansible itself on getent-shaped facts."""
        play = """
- hosts: localhost
  gather_facts: false
  tasks:
    - ansible.builtin.debug:
        msg: "{{ ['sudo', 'adm'] | cluster_sudoers_group_plan(groups_, passwd_, ['alice'], people_) | to_json }}"
      vars:
        groups_: {sudo: [x, '27', 'bob'], adm: [x, '4', 'syslog,bob']}
        passwd_: {alice: [], bob: [], syslog: []}
        people_: [alice, bob]
"""
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "play.yml").write_text(play)
            env = unrecorded.env(ANSIBLE_FILTER_PLUGINS=str(ROOT / "plugins/filter"), ANSIBLE_STDOUT_CALLBACK="default",
                                 ANSIBLE_LOCALHOST_WARNING="false", ANSIBLE_INVENTORY_UNPARSED_WARNING="false")  # fmt: skip
            done = subprocess.run([str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,", "-c",
                                   "local", str(Path(d) / "play.yml")], env=env, capture_output=True, text=True,
                                  timeout=unrecorded.TIMEOUT)  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(
            '[{\\"group\\": \\"sudo\\", \\"have\\": [\\"bob\\"], \\"want\\": [\\"alice\\"]}', done.stdout
        )
        self.assertIn('\\"want\\": [\\"alice\\", \\"syslog\\"]', done.stdout)


if __name__ == "__main__":
    unittest.main()
