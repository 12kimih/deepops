"""Local accounts with fixed IDs: the validation (plugins/filter/accounts.py), the
service-account registry (roles/system_accounts), and the people roster's share."""

import importlib.util
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import Scan, ansible_files, module, tasks  # noqa: E402


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "plugins" / "filter" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


accounts, people = load("accounts"), load("people")
_SYSTEM = yaml.safe_load((ROOT / "roles/system_accounts/defaults/main.yml").read_text())
SYSTEM, GROUPS = _SYSTEM["system_accounts_declared"], _SYSTEM["system_groups_declared"]
EXAMPLE = yaml.safe_load((ROOT / "config.example" / "people.yml").read_text())["people"]
# Tasks that use the user or group module outside roles/local_accounts, each with why:
# none creates an account of its own (left to the OS, its number differs per host).
OTHER_ACCOUNT_TASKS = {
    ("roles/move-home-dirs/tasks/move_user.yml", "Move home directory for {{ user }}"): "moves an existing home",
    ("roles/move-home-dirs/tasks/move_users.yml", "Create temporary user"): "a probe account, removed in the same run",
    ("roles/move-home-dirs/tasks/move_users.yml", "Delete temporary user"): "removes the probe account",
    ("roles/people/tasks/main.yml", "Lock the accounts of people who have left"): "locks existing accounts",
    ("roles/people/tasks/main.yml", "Set when each active person's login ends"): "expiry of existing accounts, from people_login_ends",
    ("roles/break_glass/tasks/password.yml", "Set it for each last-resort account and root"): "a password, existing accounts",
    # The NIS master's copy of the cluster groups, from directory_groups.
    ("roles/nis_server/tasks/present.yml", "Create the NIS-exported cluster groups"): "IDs from directory_groups",
    ("roles/nis_server/tasks/present.yml", "Add members to the NIS-exported cluster groups"): "membership only",
}  # fmt: skip


class QosOrder(unittest.TestCase):
    def test_the_first_served_first_and_ties_as_the_file_lists_them(self):
        qos = {"low": {"priority": 10}, "high_b": {"priority": 90}, "none": None, "high_a": {"priority": 90}}
        self.assertEqual(accounts.qos_in_order(qos), ["high_b", "high_a", "low", "none"])

    def test_by_partition_each_stands_by_the_first_that_takes_it(self):
        from ansible.errors import AnsibleFilterError

        qos = {name: {"priority": n} for name, n in (("low", 10), ("high", 20), ("lab", 30), ("long", 10), ("medium", 20),
                                                     ("short", 30), ("urgent", 40), ("unused", 90))}  # fmt: skip
        partitions = [
            {"PartitionName": "cpu", "AllowQos": "short,medium,long,urgent"},
            {"PartitionName": "gpu", "AllowQos": ["high", "low", "urgent"]},
            {"PartitionName": "new", "allowqos": "lab, high,low,urgent"},
        ]
        self.assertEqual(
            accounts.qos_in_order(qos, partitions, "partitions"),
            ["urgent", "short", "medium", "long", "high", "low", "lab", "unused"],
        )
        self.assertEqual(accounts.qos_in_order(qos, partitions)[:2], ["unused", "urgent"], "by priority")
        # Without AllowQos, or with ALL, a partition takes every one: priority alone then.
        for all_of_them in ({}, {"AllowQos": "ALL"}):
            self.assertEqual(
                accounts.qos_in_order(qos, [all_of_them], "partitions"), accounts.qos_in_order(qos)
            )
        with self.assertRaisesRegex(AnsibleFilterError, "slurm_qos_order"):
            accounts.qos_in_order(qos, [], "name")


class SiteNumbers(unittest.TestCase):
    def test_the_site_gives_numbers_to_what_is_declared_and_nothing_else(self):
        from ansible.errors import AnsibleFilterError

        declared = {"svc": {"uid": 900, "home": "/x"}, "other": {"uid": 901}}
        got = accounts.with_site_numbers(declared, {"svc": {"uid": 800, "gid": 801}}, "ids", ["uid", "gid"])
        self.assertEqual(got, {"svc": {"uid": 800, "gid": 801, "home": "/x"}, "other": {"uid": 901}})
        self.assertEqual(accounts.with_site_numbers(declared, {}, "ids", ["uid"]), declared)
        for numbers, said in (
            ({"svcc": {"uid": 1}}, "undeclared svcc"),
            ({"svc": {"home": "/y"}}, "keys home"),
        ):
            with self.subTest(numbers=numbers), self.assertRaisesRegex(AnsibleFilterError, f"^ids .*{said}"):
                accounts.with_site_numbers(declared, numbers, "ids", ["uid", "gid"])


class Check(unittest.TestCase):
    def test_defaults_are_filled_in(self):
        got = accounts.local_accounts_check({"svc": {"uid": 900}}, "/bin/false")
        self.assertEqual(
            got,
            {
                "svc": {
                    "uid": 900,
                    "gid": 900,
                    "shell": "/bin/false",
                    "system": True,
                    "create_home": True,
                    "groups": [],
                }
            },  # fmt: skip
        )

    def test_an_account_joins_only_a_declared_group_and_no_person_takes_its_id(self):
        groups = {"cluster-metrics": {"gid": 900}}
        self.assertEqual(accounts.check({"svc": {"uid": 901, "groups": ["cluster-metrics"]}}, groups), [])
        self.assertEqual(accounts.check({"svc": {"uid": 901, "groups": ["wheel"]}}, groups),
                         ["svc.groups: wheel is not a declared group"])  # fmt: skip
        self.assertEqual(accounts.check({"svc": {"uid": 901, "groups": "cluster-metrics"}}, groups),
                         ["svc.groups: must be a list of group names"])  # fmt: skip
        self.assertEqual(accounts.overlap({"kim": {"uid": 900}}, {}), [])
        with self.assertRaises(Exception):
            accounts.accounts_disjoint({"kim": {"uid": 1000, "gid": 900}}, {}, groups)


class Registry(unittest.TestCase):
    def test_the_service_accounts_are_valid(self):
        self.assertEqual(accounts.check(SYSTEM, GROUPS), [])
        taken = {a["uid"] for a in SYSTEM.values()} | {a.get("gid", a["uid"]) for a in SYSTEM.values()}
        self.assertFalse(taken & {g["gid"] for g in GROUPS.values()}, "a shared group's GID is its own")

    def test_no_example_person_takes_a_service_name_or_id(self):
        self.assertEqual(accounts.overlap(people.people_local_accounts(EXAMPLE), SYSTEM), [])
        accounts.accounts_disjoint(people.people_local_accounts(EXAMPLE), SYSTEM, GROUPS)

    def test_only_local_accounts_creates_accounts(self):
        # The IDs live in roles/system_accounts (and the roster) alone; a role creates its
        # account through roles/local_accounts, blocks included.
        scan, offenders = Scan(OTHER_ACCOUNT_TASKS, minimum=200), []
        for path in map(scan.seen, ansible_files()):
            rel = path.relative_to(ROOT).as_posix()
            if rel.startswith("roles/local_accounts/"):
                continue
            for task in tasks(path):
                if module(task)[0] in ("user", "group") and not scan.excuse((rel, task.get("name"))):
                    offenders.append(f"{rel}: {task.get('name')}")
        scan.check(self)
        self.assertEqual(offenders, [], "create the account through roles/local_accounts")


class People(unittest.TestCase):
    def test_active_people_become_accounts(self):
        got = people.people_local_accounts(EXAMPLE, "/home", "/bin/zsh")
        self.assertEqual(sorted(got), ["alice", "bob", "dave"])
        self.assertEqual(
            got["alice"],
            {
                "uid": 1001,
                "gid": 1001,
                "shell": "/bin/bash",
                "home": "/home/alice",
                "system": False,
                "comment": "Alice Example",
            },
        )
        self.assertEqual(
            got["bob"], {"uid": 1002, "gid": 1002, "shell": "/bin/zsh", "home": "/home/bob", "system": False}
        )
        self.assertEqual(accounts.check(got), [])

    def test_a_migrated_persons_own_group_keeps_its_gid(self):
        """alice's group is 2002, bob's UID; bob's is 2003. local_accounts makes and
        checks each group with that GID, never with the UID (which would be another's)."""
        roster = {"alice": {"uid": 2001, "gid": 2002}, "bob": {"uid": 2002, "gid": 2003}}
        got = accounts.local_accounts_check(people.people_local_accounts(roster), "/bin/bash")
        self.assertEqual({n: (a["uid"], a["gid"]) for n, a in got.items()},
                         {"alice": (2001, 2002), "bob": (2002, 2003)})  # fmt: skip
        with self.assertRaisesRegex(Exception, "both use ID 22083"):
            accounts.accounts_disjoint(
                people.people_local_accounts({"alice": {"uid": 2001, "gid": 22083}}), SYSTEM, GROUPS
            )

    def test_shells_are_the_rosters_and_the_default(self):
        roster = {
            **EXAMPLE,
            "erin": {"uid": 1005, "shell": "/usr/bin/zsh"},
            "gone": {"uid": 1006, "shell": "/bin/ksh", "status": "left"},
        }
        self.assertEqual(people.people_shells(roster), ["/bin/bash", "/usr/bin/zsh"])


if __name__ == "__main__":
    unittest.main()
