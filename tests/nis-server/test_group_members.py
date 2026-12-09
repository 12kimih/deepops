"""roles/nis_server: a cluster group's member is added with ansible.builtin.user, which
creates an account it does not find. A member without an account (a typo, someone not
yet created) must be named and left out, never made into a local account."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import role_tasks  # noqa: E402
from ansible_yaml import condition, load, same_name  # noqa: E402

FILE = "roles/nis_server/tasks/present.yml"
TASKS = load(FILE)
GROUPS = [{"name": "gpu", "gid": 3001, "members": ["root", "nosuchaccount"]}, {"name": "empty", "gid": 3002}]


def task(name):
    return next(t for t in TASKS if same_name(t.get("name"), name))


class Members(unittest.TestCase):
    def test_only_existing_accounts_are_added(self):
        add = task("Add members to the NIS-exported cluster groups")
        facts = {"ansible_facts": {"getent_passwd": {"root": ["x", "0", "0", "", "/root", "/bin/bash"]}}}
        added = [
            member
            for member in ("root", "nosuchaccount")
            if condition(add["when"], {**facts, "item": [GROUPS[0], member]})
        ]
        self.assertEqual(added, ["root"])

    def test_the_missing_member_is_named_by_ansible(self):
        code, out = role_tasks.run(
            FILE,
            ["Read the accounts the cluster groups may name", "Name the members without an account here"],
            {"directory_groups_all": GROUPS},
        )
        self.assertEqual(code, 0, out)
        self.assertIn("No account on localhost for nosuchaccount", out)
        self.assertNotIn("for root", out)


if __name__ == "__main__":
    unittest.main()
