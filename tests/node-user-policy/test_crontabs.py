"""roles/node_user_policy: whose crontab goes aside on a host that names who may have one. A
person's not on the list; never a service account's (a vendor's nightly job, one of
system_account_uids), which was moved out of the spool with them. The role's own tasks,
with a stand-in for getent."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import role_tasks  # noqa: E402

ACCOUNTS = {"root": 0, "vendor": 990, "slurm": 22078, "alice": 1001, "bob": 1002, "nobody": 65534}
TASKS = [
    "Find the crontabs in cron's spool",
    "Read the accounts of who has a crontab",
    "Move the crontabs of users not allowed one out of the spool",
]
GETENT = """#!/bin/sh
shift 2
status=0
for name; do grep "^$name:" {accounts} || status=2; done
exit $status
"""


class Crontabs(unittest.TestCase):
    def left(self, owners, allowed):
        """Whose crontab is still in the spool after the role's tasks."""
        with tempfile.TemporaryDirectory() as tmp:
            spool, accounts = Path(tmp, "spool"), Path(tmp, "passwd")
            spool.mkdir()
            for name in owners:
                Path(spool, name).touch()
            accounts.write_text("".join(f"{n}:x:{uid}:{uid}::/:/bin/sh\n" for n, uid in ACCOUNTS.items()))
            Path(tmp, "getent").write_text(GETENT.format(accounts=accounts))
            Path(tmp, "getent").chmod(0o755)
            with mock.patch.dict(os.environ, {"PATH": f"{tmp}:{os.environ['PATH']}"}):
                code, out = role_tasks.run(
                    "roles/node_user_policy/tasks/main.yml", TASKS,
                    {"node_user_policy_cron_users": allowed, "node_user_policy_cron_remove_unlisted": True,
                     "deepops_set_aside_dir": f"{tmp}/aside", "deepops_set_aside_tmpfiles": f"{tmp}/aside.conf",
                     "_node_user_policy_cron_spool": str(spool),
                     "people_uid_min": 1000, "people_uid_max": 60000, "system_account_uids": [22078]},
                    # Where they go is roles/host_baseline's (tests/host-baseline/test_set_aside.py).
                    replace={"include_role": "include_tasks", "name: host_baseline": f"file: {ROOT}/tests/lib/moved_aside.yml",
                             "tasks_from: set_aside": "apply: {}"},
                )  # fmt: skip
            self.assertEqual(code, 0, out)
            return sorted(p.name for p in spool.iterdir())

    def test_a_persons_not_listed_goes_and_a_services_stays(self):
        self.assertEqual(self.left(ACCOUNTS, ["alice"]), ["alice", "nobody", "root", "slurm", "vendor"])

    def test_one_of_an_account_that_is_gone_goes(self):
        self.assertEqual(self.left(["alice", "gone-one"], ["alice"]), ["alice"])

    def test_no_crontab_at_all(self):
        self.assertEqual(self.left([], ["alice"]), [])


if __name__ == "__main__":
    unittest.main()
