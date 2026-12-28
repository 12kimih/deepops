"""roles/cluster_sudoers: the rest of the role runs with local groups alone, and the
passwordless rule. While cluster_sudoers_netgroup was empty the role ended at its netgroup
rule, so a site whose administrators come from a local group never heard of the drop-ins
nothing owns: two personal grants written by hand went unreported (2026-12). An
unattended deploy's login is now declared (cluster_sudoers_nopasswd_logins), only among the
administrators, in a file of the role's own that a prune leaves."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import role_tasks  # noqa: E402
import in_tree  # noqa: E402
from ansible_yaml import load  # noqa: E402

sudoers = in_tree.load("plugins/filter/sudoers.py")

TASKS = "roles/cluster_sudoers/tasks/main.yml"


class Passwordless(unittest.TestCase):
    def check(self, passwordless, members):
        variables = {
            "cluster_sudoers_nopasswd_logins": passwordless,
            "cluster_sudoers_local_members": members,
        }
        return role_tasks.run(TASKS, ["Check that only administrators go without a password"], variables)

    def test_only_an_administrator_may_go_without(self):
        self.assertEqual(self.check(["alice"], ["alice", "bob"])[0], 0)
        self.assertEqual(self.check([], [])[0], 0)
        code, out = self.check(["alice", "mallory"], ["alice"])
        self.assertNotEqual(code, 0, out)
        self.assertIn("mallory", out)

    def test_it_is_checked_before_anything_changes(self):
        self.assertEqual(load(TASKS)[0]["name"], "Check that only administrators go without a password")

    def test_its_file_is_read_after_the_netgroups(self):
        role_vars = load("roles/cluster_sudoers/vars/main.yml")
        defaults = load("roles/cluster_sudoers/defaults/main.yml")
        own = Path(role_vars["_cluster_sudoers_unattended_file"]).name
        self.assertGreater(own, defaults["cluster_sudoers_file"])
        self.assertNotIn(".", own)

    def test_the_rule_that_asks_comes_before_every_grant_that_does_not(self):
        """2026-12-28: a new host's run came in by a grant named 90-bootstrap; the
        netgroup's rule, read after it, asked for a password, and the next task had none."""
        rule = load("roles/cluster_sudoers/defaults/main.yml")["cluster_sudoers_file"]
        for login in ("alice", "Bob", "user", "0day", "first.last", "_svc"):
            self.assertLess(rule, sudoers.sudoers_dropin_name(login), login)
        for name in ("90-cloud-init-users", "90-bootstrap"):
            self.assertLess(rule, name)


class LocalGroupsAlone(unittest.TestCase):
    def test_nothing_ends_the_role_early(self):
        self.assertNotIn("end_role", str(load(TASKS)))

    def test_the_roles_own_files_are_not_unmanaged(self):
        variables = {
            "cluster_sudoers_file": "00-cluster-admins",
            "_cluster_sudoers_unattended_file": "/etc/sudoers.d/cluster-unattended",
            "_cluster_sudoers_mail_file": "/etc/sudoers.d/deepops-no-mail",
            "_cluster_sudoers_path_file": "/etc/sudoers.d/deepops-secure-path",
            "cluster_sudoers_keep": ["README"],
            "cluster_sudoers_records": {},
            "cluster_sudoers_dropins": {
                "stdout_lines": ["no 00-cluster-admins", "no cluster-unattended", "no deepops-no-mail",
                                 "no README", "yes packaged", "no zz-alice-nopasswd"]
            },
        }  # fmt: skip
        code, out = role_tasks.run(
            TASKS,
            ["Classify the sudoers drop-ins", "Report unmanaged sudoers drop-ins that actually grant sudo"],
            variables,
        )
        self.assertEqual(code, 0, out)
        self.assertIn("zz-alice-nopasswd", out)
        for own in ("cluster-unattended", "deepops-no-mail", "packaged"):
            self.assertNotIn(own, out)


if __name__ == "__main__":
    unittest.main()
