"""roles/cluster_sudoers: the administrators' local groups (sudo, and
adm, which reads every log). Each run puts the administrators with an account here in
each group and takes out everyone else the roster names; a member the roster does not
name (syslog in adm, an account a package added) stays. Before, the one group was set
to exactly the administrators, which would have dropped syslog from adm."""

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import role_tasks  # noqa: E402
import unrecorded  # noqa: E402
from ansible_yaml import load  # noqa: E402

spec = importlib.util.spec_from_file_location("accounts", ROOT / "plugins/filter/accounts.py")
accounts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(accounts)
plan = accounts.cluster_sudoers_group_plan

PASSWD = {"root": [], "syslog": [], "alice": [], "bob": [], "carol": [], "user": []}
PEOPLE = ["alice", "bob", "carol", "dave", "user"]  # dave has no account here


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

    def test_an_admin_without_an_account_here_is_not_added(self):
        self.assertEqual(plan(["sudo"], {"sudo": group()}, PASSWD, ["dave"], PEOPLE), [])

    def test_an_admin_stays_while_the_directory_is_silent(self):
        self.assertEqual(
            plan(["sudo"], {"sudo": group("alice", "dave")}, PASSWD, ["alice", "dave"], PEOPLE), []
        )

    def test_an_admin_of_the_directory_alone_is_added(self):
        """A roster administrator whose account is the directory's got no sudo, no hub
        login and no administrators' partition: the group took local accounts only."""
        tasks = load("roles/cluster_sudoers/tasks/main.yml")
        ask = next(t for t in tasks if t["name"] == "Ask which administrators have an account here")
        self.assertIn("'id', '-un'", ask["command"]["argv"])  # NSS: files and directory
        keep = next(t for t in tasks if t["name"] == "Keep the administrators' local groups")
        self.assertIn("_admins_here", keep["vars"]["cluster_sudoers_local_plan"])
        self.assertNotIn(
            "getent_group, ansible_facts.getent_passwd", keep["vars"]["cluster_sudoers_local_plan"]
        )


class ExclusiveGroups(unittest.TestCase):
    """cluster_sudoers_local_exclusive_groups: without a roster, every account with a
    person's UID is one the plan takes out (docker: the administrators' alone)."""

    GETENT = {
        "root": ["x", "0"],
        "dockerd-svc": ["x", "990"],
        "alice": ["x", "1001"],
        "bob": ["x", "1002"],
        "nobody": ["x", "65534"],
        "broken": ["x", "?"],
    }

    def test_local_people_are_the_person_uids(self):
        self.assertEqual(accounts.local_people(self.GETENT, 1000, 60000), ["alice", "bob"])

    def test_a_service_account_in_the_range_stays(self):
        """deepops' service accounts may hold numbers in the range (slurm's 22078,
        2026-12-15): never a person to take out of a group."""
        getent = {**self.GETENT, "cluster-bot": ["x", "22081"]}
        self.assertEqual(accounts.local_people(getent, 1000, 60000, [22081]), ["alice", "bob"])

    def test_the_admins_stay_and_every_other_person_goes(self):
        people = accounts.local_people(self.GETENT, 1000, 60000)
        got = plan(["docker"], {"docker": group("bob", "dockerd-svc")}, self.GETENT, ["alice"], people)
        self.assertEqual(
            got, [{"group": "docker", "have": ["bob", "dockerd-svc"], "want": ["alice", "dockerd-svc"]}]
        )

    def planned(self, members, roster, resolves="root:x:0:0::/root:/bin/sh"):
        """The role's own run over a docker group of MEMBERS, the roster ROSTER and one
        local person bob; getent answers RESOLVES. (return code, output)"""
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "getent").write_text(f"#!/bin/sh\nprintf '%s\\n' '{resolves}'\nexit 2\n")
            Path(tmp, "getent").chmod(0o755)
            path = {"PATH": f"{tmp}:{os.environ['PATH']}"}
            with mock.patch.dict(os.environ, path):
                return role_tasks.run(
                    "roles/cluster_sudoers/tasks/main.yml",
                    [
                        "Read the accounts of who is in the administrators' own groups",
                        "Report the local groups' changes",
                    ],
                    {
                        "cluster_sudoers_local_groups": [],
                        "cluster_sudoers_local_members": ["alice"],
                        "cluster_sudoers_members_here": {"stdout_lines": ["alice"]},
                        "cluster_sudoers_local_people": roster,
                        "cluster_sudoers_local_exclusive_groups": ["docker"],
                        "people_uid_min": 1000,
                        "people_uid_max": 60000,
                        "system_account_uids": [22078],
                        "fake_group": {"docker": ["x", "990", members]},
                        "fake_passwd": {
                            "root": ["x", "0"],
                            "bob": ["x", "1002"],
                            "dockerd-svc": ["x", "990"],
                        },
                    },
                    replace={
                        "ansible_facts.getent_group": "fake_group",
                        "ansible_facts.getent_passwd": "fake_passwd",
                    },
                )

    def test_a_person_of_the_directory_alone_goes_too(self):
        # In no file of the host's, so by the local accounts they stayed: root for good.
        code, out = self.planned("alice,bob,carol,dockerd-svc", ["alice", "bob", "carol"])
        self.assertEqual(code, 0, out)
        self.assertIn("alice,bob,carol,dockerd-svc -> alice,dockerd-svc", out)

    def test_a_directory_person_no_roster_names_goes_by_their_uid(self):
        code, out = self.planned(
            "dave,slurm", [], "dave:x:1004:1004::/home/dave:/bin/sh\nslurm:x:22078:22078::/:/bin/sh"
        )
        self.assertEqual(code, 0, out)
        self.assertIn("dave,slurm -> alice,slurm", out)


class Role(unittest.TestCase):
    def test_the_role_sets_each_planned_group_and_reads_one_list(self):
        tasks = load("roles/cluster_sudoers/tasks/main.yml")
        text = str(tasks)
        self.assertIn("cluster_sudoers_group_plan", text)
        self.assertNotIn("_cluster_sudoers_local_groups", text)
        self.assertIn("cluster_sudoers_local_groups", text)
        defaults = (ROOT / "roles/cluster_sudoers/defaults/main.yml").read_text()
        for name in (
            "cluster_sudoers_local_groups: []",
            'cluster_sudoers_local_members: "{{ people_admins }}"',
            'cluster_sudoers_local_people: "{{ people | list }}"',
        ):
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
                                 ANSIBLE_CALLBACK_RESULT_FORMAT="json",  # ansible.cfg's yaml wraps lines
                                 ANSIBLE_LOCALHOST_WARNING="false", ANSIBLE_INVENTORY_UNPARSED_WARNING="false")  # fmt: skip
            done = subprocess.run([str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,", "-c",
                                   "local", str(Path(d) / "play.yml")], env=env, capture_output=True, text=True,
                                  timeout=unrecorded.TIMEOUT)  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(
            '[{\\"group\\": \\"sudo\\", \\"have\\": [\\"bob\\"], \\"want\\": [\\"alice\\"]}', done.stdout
        )
        self.assertIn('\\"want\\": [\\"alice\\", \\"syslog\\"]', done.stdout)


class EmptyMembers(unittest.TestCase):
    """An empty cluster_sudoers_local_members took every roster person out of sudo and
    adm. Refused, changing nothing, unless cluster_sudoers_local_members_allow_empty says
    it is meant; with no one to take out it passes. The role's own task and plan."""

    def run_guard(
        self,
        members,
        allow=False,
        sudo="alice,syslog",
        exclusive=(),
        task="Refuse to take every administrator out",
    ):
        variables = {
            "cluster_sudoers_local_groups": ["sudo"],
            "cluster_sudoers_local_members": members,
            "cluster_sudoers_local_members_allow_empty": allow,
            "cluster_sudoers_local_people": ["alice", "bob"],
            "cluster_sudoers_local_exclusive_groups": list(exclusive),
            "people_uid_min": 1000,
            "people_uid_max": 60000,
            "system_account_uids": [22078],
            "fake_group": {"sudo": ["x", "27", sudo]},
            "fake_passwd": {"alice": [], "bob": [], "syslog": []},
        }
        return role_tasks.run("roles/cluster_sudoers/tasks/main.yml", [task],
                              variables, replace={"ansible_facts.getent_group": "fake_group",
                                                  "ansible_facts.getent_passwd": "fake_passwd"})  # fmt: skip

    def test_an_empty_list_that_would_remove_someone_is_refused(self):
        code, out = self.run_guard([])
        self.assertNotEqual(code, 0, out)
        self.assertIn("cluster_sudoers_local_members_allow_empty: true", out)

    def test_a_meant_empty_list_passes(self):
        self.assertEqual(self.run_guard([], allow=True)[0], 0)

    def test_an_empty_list_with_no_one_to_remove_passes(self):
        code, out = self.run_guard([], sudo="syslog")
        self.assertEqual(code, 0, out)

    def test_a_declared_list_passes(self):
        self.assertEqual(self.run_guard(["alice"])[0], 0)

    def test_an_exclusive_group_the_host_lacks_is_left_out(self):
        """A host without Docker has no docker group: nothing to keep there, and the
        plan must not try to make one (gpasswd would fail, an image build with it)."""
        code, out = self.run_guard(
            ["alice"], sudo="bob", exclusive=["docker"], task="Report the local groups' changes"
        )
        self.assertEqual(code, 0, out)
        self.assertIn("sudo on", out)
        self.assertNotIn("docker on", out)


if __name__ == "__main__":
    unittest.main()
