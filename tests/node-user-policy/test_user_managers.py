"""roles/node_user_policy: user managers (user@UID.service) only for the allowed users
(off by default: null keeps everyone's, a list restricts them). user@.service's ExecCondition runs the check as the user: exit 0
starts the manager, exit 1 skips it without failing the unit (systemd.service(5)), and
it must never exit 255, which fails the unit. Root, the system accounts and, with no
list, everyone get one, so a broken deploy never takes an administrator's away."""

import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[2]
ROLE = ROOT / "roles/node_user_policy"
DEFAULTS = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
ACCESS = yaml.safe_load((ROOT / "roles/node_access_defaults/defaults/main.yml").read_text())
# The range of a person's UIDs (roles/people_defaults), which the role reads.
PEOPLE = yaml.safe_load((ROOT / "roles/people_defaults/defaults/main.yml").read_text())
VARS = yaml.safe_load((ROLE / "vars/main.yml").read_text())

FAKE_GETENT = """#!/bin/sh
case "$2" in
1001) echo "admin1:x:1001:1001::/home/admin1:/bin/bash" ;;
1037) echo "user1:x:1037:1037::/home/user1:/bin/bash" ;;
*) exit 2 ;;
esac
"""


class Check(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.dir)])
        self.allow = self.dir / "user-managers.allow"
        text = (ROLE / "templates/user-manager-allowed.j2").read_text()
        env = jinja2.Environment()
        env.filters["quote"] = shlex.quote
        script = env.from_string(text).render(
            ansible_managed="test",
            _node_user_policy_manager_allow=str(self.allow),
            people_uid_min=PEOPLE["people_uid_min"],
        )
        self.script = self.dir / "check"
        self.script.write_text(script)
        self.script.chmod(0o755)
        bin_dir = self.dir / "bin"
        bin_dir.mkdir()
        (bin_dir / "getent").write_text(FAKE_GETENT)
        (bin_dir / "getent").chmod(0o755)
        self.env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}

    def check(self, uid):
        return subprocess.run(
            [str(self.script), uid], env=self.env, capture_output=True, text=True
        ).returncode

    def test_the_allowed_root_and_system_accounts_get_one(self):
        self.allow.write_text("# Managed by roles/node_user_policy\nadmin1\n")
        self.assertEqual(self.check("1001"), 0)
        self.assertEqual(self.check("0"), 0)
        self.assertEqual(self.check("120"), 0)

    def test_anyone_else_is_skipped_never_failed(self):
        self.allow.write_text("admin1\n")
        self.assertEqual(self.check("1037"), 1)
        self.assertEqual(self.check("4242"), 1, "an unknown UID")
        self.assertEqual(self.check("abc"), 1)
        self.assertEqual(self.check(""), 1)

    def test_one_without_a_name_is_told_so(self):
        """While the directory does not answer, an allowed person is not one of "the users in"."""
        self.allow.write_text("admin1\n")
        for uid, said in (
            ("4242", "the directory gives it no name now"),
            ("1037", "for user1: only the users in"),
        ):
            done = subprocess.run([str(self.script), uid], env=self.env, capture_output=True, text=True)
            self.assertEqual(done.returncode, 1)
            self.assertIn(said, done.stderr)

    def test_a_name_is_matched_whole(self):
        self.allow.write_text("user\nadmin1x\n# user1\n")
        self.assertEqual(self.check("1037"), 1)
        self.assertEqual(self.check("1001"), 1)

    def test_without_the_list_everyone_gets_one(self):
        self.assertEqual(self.check("1037"), 0)

    def test_the_script_quotes_its_path_and_never_exits_255(self):
        text = (ROLE / "templates/user-manager-allowed.j2").read_text()
        self.assertIn("_node_user_policy_manager_allow | quote", text)
        self.assertNotRegex(text, r"exit\s+255")


class Wiring(unittest.TestCase):
    def test_the_drop_in_runs_the_check_on_the_instance(self):
        tasks = (ROLE / "tasks/main.yml").read_text()
        self.assertIn("ExecCondition={{ _node_user_policy_manager_check }} %i", tasks)
        self.assertNotIn("ExecCondition=+", tasks, "the check runs as the user, needing no privilege")
        self.assertTrue(
            VARS["_node_user_policy_manager_dropin"].startswith("/etc/systemd/system/user@.service.d/")
        )

    def test_the_alert_counts_system_accounts_as_the_role_does(self):
        rule = (ROOT / "roles/prometheus/files/rules/node-user-policy.yml").read_text()
        digits = len(str(PEOPLE["people_uid_min"])) - 1
        self.assertEqual(PEOPLE["people_uid_min"], 10**digits)
        self.assertIn(f'name!~"user@[0-9]{{1,{digits}}}[.]service"', rule)
        self.assertIn(f"UID {PEOPLE['people_uid_min']}", rule)

    def test_everyone_keeps_one_by_default_and_only_compute_nodes_are_watched(self):
        # None but on a jobs-only host (test_jobs_only evaluates it).
        self.assertIn("else none", DEFAULTS["node_user_policy_user_manager_users"])
        watch = DEFAULTS["node_user_policy_watch_user_managers"]
        # Where pam_systemd is off: a compute node that is no login node (jobs-only).
        self.assertIn("node_user_policy_jobs_only", watch)
        self.assertIn("node_user_policy_manage_linger", watch)
        self.assertIn("slurm_node_jobs_only", ACCESS["node_user_policy_jobs_only"])


if __name__ == "__main__":
    unittest.main()
