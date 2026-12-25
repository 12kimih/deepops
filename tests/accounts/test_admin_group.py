"""The administrators' local group has one name, deepops_admin_group (roles/
deepops_paths), per OS family: sudo on Debian and Ubuntu, wheel on the RHEL family.

The move to LDAP (playbooks/utilities/retire-local-accounts.yml) kept the members of
a group it named sudo: on the RHEL family no such group exists, so it kept nobody and
deleted the administrators' local accounts, their way in while the directory is down.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import condition, load, render, role_defaults, same_name  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
PLAYBOOK = "playbooks/utilities/retire-local-accounts.yml"
# The one check of the group, which the playbook, roles/deploy_lock and roles/textfile_keep
# include.
CHECK = "roles/deepops_paths/tasks/admin_group.yml"
# getent group as the getent module returns it: name -> [password, gid, members].
ROCKY_GROUPS = {"wheel": ["x", "10", "admin1,admin2"], "people": ["x", "2000", ""]}


def group(family):
    values = {**role_defaults("deepops_paths"), "ansible_facts": {"os_family": family}}
    return render("{{ deepops_admin_group }}", values)


def task(name):
    play = load(PLAYBOOK)[0]
    return next(t for t in play["tasks"] if same_name(t.get("name"), name))


class AdminGroup(unittest.TestCase):
    def test_one_name_per_os_family(self):
        self.assertEqual(group("RedHat"), "wheel")
        self.assertEqual(group("Debian"), "sudo")

    def test_the_move_to_ldap_keeps_the_administrators_on_the_rhel_family(self):
        work = task("Work out what to retire")
        values = {
            **role_defaults("deepops_paths"),
            "ansible_facts": {"os_family": "RedHat"},
            "retire_local_files": {"results": [{}, {"ansible_facts": {"getent_group": ROCKY_GROUPS}}]},
            "retire_local_last_resort": [],
        }
        kept = render(work["vars"]["retire_local_accounts_keep"], values)
        self.assertEqual(kept, ["admin1", "admin2"])

    def test_with_a_last_resort_account_the_administrators_have_the_directorys_password_alone(self):
        # An administrator kept in the files had a second password there: passwd changed that
        # one and no other host's.
        play = load(PLAYBOOK)[0]
        for password, want in (("set", ["rescue"]), ("", [])):
            values = {"people_break_glass": ["rescue"], "break_glass_password": password}
            self.assertEqual(render(play["vars"]["retire_local_last_resort"], values), want)
        kept = task("Work out what to retire")["vars"]["retire_local_accounts_keep"]
        self.assertEqual(render(kept, {"retire_local_last_resort": ["rescue"]}), ["rescue"])
        proof, remove = (
            next(i for i, t in enumerate(play["tasks"]) if same_name(t.get("name"), name))
            for name in (
                "Require the last-resort logins, where the site has them, to work here",
                "Remove the local accounts",
            )
        )
        self.assertEqual(play["tasks"][proof]["include_role"]["tasks_from"], "last_resort")
        self.assertLess(proof, remove)

    def test_a_group_the_host_lacks_or_an_empty_name_is_refused(self):
        refuse = next(
            t
            for t in load(CHECK)
            if same_name(t.get("name"), "Refuse an administrators' group this host does not have")
        )

        def looked_up(values):  # getent's answer for the one key, None where the host has none
            name = render("{{ deepops_admin_group }}", values)
            return {"ansible_facts": {"getent_group": {name: ROCKY_GROUPS.get(name)}}}

        base = role_defaults("deepops_paths")
        for family, want in (("RedHat", True), ("Debian", False)):
            values = {**base, "ansible_facts": {"os_family": family}}
            values["deepops_admin_group_entry"] = looked_up(values)
            self.assertEqual(condition(refuse["assert"]["that"], values), want, family)
        self.assertFalse(condition(refuse["assert"]["that"], {**base, "deepops_admin_group": ""}))

    def test_a_group_without_members_is_refused(self):
        refuse = task("Refuse a host whose administrators' group is empty")
        self.assertFalse(condition(refuse["assert"]["that"], {"retire_local_kept": []}))
        self.assertTrue(condition(refuse["assert"]["that"], {"retire_local_kept": ["admin1"]}))

    def test_a_membership_only_the_files_have_is_put_back(self):
        # userdel emptied every lab's group on the account source (2026-12-16): the people
        # kept their accounts and lost the folders of their groups.
        note = task("Note the memberships the directory does not have")

        def lost(directory, given_up=()):
            local = {
                "lab": ["x", "3000", "ann,bob,admin1"],
                "docker": ["x", "970", "ann"],
                "ann": ["x", "2001", ""],
            }
            values = {
                "retire_local": {"users": ["ann", "bob"]},
                "retire_local_files": {"results": [{}, {"ansible_facts": {"getent_group": local}}]},
                "retire_local_directory": {"results": [{}, {"stdout_lines": directory}]},
                "retire_local_groups_given_up": list(given_up),
            }
            kept = render(note["set_fact"]["retire_local_memberships"], values)
            return {g["key"]: sorted(g["value"]) for g in kept}

        self.assertEqual(lost([], ["docker"]), {"lab": ["ann", "bob"]}, "a group the directory does not have")
        self.assertEqual(lost(["lab:*:3000:ann"], ["docker"]), {"lab": ["bob"]}, "a member it does not have")
        self.assertEqual(lost(["lab:*:3000:ann,bob"], ["docker"]), {})
        self.assertEqual(lost(["lab:*:3000:ann,bob"]), {"docker": ["ann"]}, "the OS's own group counts too")

    def test_the_memberships_come_back_after_the_accounts_go(self):
        names = [t.get("name") for t in load(PLAYBOOK)[0]["tasks"]]
        order = [
            names.index(n)
            for n in (
                "Note the memberships the directory does not have",
                "Remove the local accounts",
                "Put back the memberships userdel ended",
                "Remove the local groups",
            )
        ]
        self.assertEqual(order, sorted(order))
        # A group with such a member stays in the files: its going would end the membership.
        self.assertIn("retire_local_memberships", task("Remove the local groups")["loop"])

    def test_people_logged_in_are_retired_and_no_home_is_taken(self):
        # Those with a tmux of months never logged out, and their passwd kept failing.
        argv = task("Remove the local accounts")["change_command"]["argv"]
        self.assertEqual(argv, ["userdel", "-f", "{{ item }}"])

    def test_the_refusals_come_before_anything_is_removed(self):
        names = [t.get("name") for t in load(PLAYBOOK)[0]["tasks"]]
        first_change = names.index("Keep a copy of the account files")
        for refusal in (
            "Check the administrators' group",
            "Refuse a host whose administrators' group is empty",
        ):
            self.assertLess(names.index(refusal), first_change, refusal)

    def test_no_role_or_playbook_names_the_group_itself(self):
        for path in (PLAYBOOK, "roles/deploy_lock/defaults/main.yml", "roles/deploy_lock/tasks/main.yml"):
            text = (ROOT / path).read_text()
            self.assertNotRegex(text, r"(?m)^[^#]*\b(keep_group|deploy_lock_group)\b", path)
            self.assertNotRegex(text, r"(?m)^[^#]*['\"]?\b(sudo|wheel)\b['\"]?\s*$", path)
        self.assertIn("deepops_admin_group", (ROOT / "roles/deploy_lock/tasks/main.yml").read_text())
        self.assertIn("deepops_paths", (ROOT / "roles/deploy_lock/meta/main.yml").read_text())


if __name__ == "__main__":
    unittest.main()
