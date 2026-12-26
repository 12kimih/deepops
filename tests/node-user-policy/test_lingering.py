"""roles/node_user_policy: whose lingering ends. A person's not allowed one; never root's or
a service account's (its user services are what the account is for); and a flag whose
account is gone goes as a file, since loginctl knows no such user and failed the run on
every host where someone purged had lingered. The role's own tasks, with stand-ins for
getent and loginctl."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import role_tasks  # noqa: E402

ACCOUNTS = {"root": 0, "vendor": 990, "slurm": 22078, "alice": 1001, "bob": 1002}
TASKS = [
    "Find the users who linger",
    "Read the accounts of who lingers",
    "Disable lingering for users not allowed to",
    "Remove the lingering flags of accounts that are gone",
]
GETENT = """#!/bin/sh
shift 2
status=0
for name; do grep "^$name:" {accounts} || status=2; done
exit $status
"""
LOGINCTL = """#!/bin/sh
grep -q "^$2:" {accounts} || {{ echo "Failed to look up user $2" >&2; exit 1; }}
rm {flags}/"$2"
"""


class Lingering(unittest.TestCase):
    def left(self, lingering, allowed):
        """Who still lingers after the role's tasks."""
        with tempfile.TemporaryDirectory() as tmp:
            flags, accounts = Path(tmp, "linger"), Path(tmp, "passwd")
            flags.mkdir()
            for name in lingering:
                Path(flags, name).touch()
            accounts.write_text("".join(f"{n}:x:{uid}:{uid}::/:/bin/sh\n" for n, uid in ACCOUNTS.items()))
            for name, text in (("getent", GETENT), ("loginctl", LOGINCTL)):
                Path(tmp, name).write_text(text.format(accounts=accounts, flags=flags))
                Path(tmp, name).chmod(0o755)
            with mock.patch.dict(os.environ, {"PATH": f"{tmp}:{os.environ['PATH']}"}):
                code, out = role_tasks.run(
                    "roles/node_user_policy/tasks/main.yml", TASKS,
                    {"node_user_policy_linger_users": allowed, "people_uid_min": 1000, "people_uid_max": 60000,
                     "system_account_uids": [22078]},
                    replace={"/var/lib/systemd/linger": str(flags)},
                )  # fmt: skip
            self.assertEqual(code, 0, out)
            return sorted(p.name for p in flags.iterdir())

    def test_a_person_not_allowed_lingers_no_more_and_a_service_does(self):
        self.assertEqual(self.left(ACCOUNTS, ["alice"]), ["alice", "root", "slurm", "vendor"])

    def test_the_flag_of_an_account_that_is_gone_goes(self):
        self.assertEqual(self.left(["alice", "gone-one"], ["alice"]), ["alice"])

    def test_nobody_lingers(self):
        self.assertEqual(self.left([], ["alice"]), [])


if __name__ == "__main__":
    unittest.main()
