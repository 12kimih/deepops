"""The roster editors behind scripts/deepops/people.py (plugins/filter/people.py): each
routine account task is one edit that keeps the file's comments and order, writes nothing
unless check passes, and changes nothing when the person already is as asked."""

import datetime
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("people_filter", ROOT / "plugins" / "filter" / "people.py")
people = importlib.util.module_from_spec(spec)
spec.loader.exec_module(people)

ROSTER = """\
---
# A site's roster.
roles:
  admin:
    description: sudo
  docker:
    description: the Docker socket
    requires: admin
several_accounts: [admin]
member_accounts: {cpu: {}, gpu: {}}
member_default_account: cpu
people:
  alice:
    uid: 1001
    accounts:
      admin: {}
    default_account: cpu
    roles: [admin, docker]
  bob:
    uid: 1002
    accounts:
      gpu: {qos: [high, low, pi]}   # the PI's QoS
  carol:
    uid: 1003   # joined in spring
  dave:
    uid: 1004
    ends: 2026-11-01
  erin:
    uid: 1005
    status: left
"""
ACCOUNTING = {
    "qos": {"short": {}, "low": {}, "high": {}, "pi": {}},
    "accounts": {
        "root": {"qos": ["short", "low", "high"]},
        "admin": {"qos": ["high", "low"]},
        "cpu": {"qos": ["short", "low"]},
        "gpu": {"qos": ["high", "low"]},
        "lab": {"parent": "gpu"},
    },
}
QOS_OF = people.account_qos(ACCOUNTING)
TODAY = "2026-12-15"


def person(text, login):
    return yaml.safe_load(text)["people"][login]


def lines_gone(before, after):
    return [line for line in before.splitlines() if line not in after.splitlines()]


class Accounts(unittest.TestCase):
    def test_add_remove_and_default(self):
        text = people.roster_roles(ROSTER, "bob", grant=["admin"])
        text = people.roster_accounts(text, "bob", add=["admin"], default="cpu")
        self.assertEqual(
            person(text, "bob")["accounts"], {"gpu": {"qos": ["high", "low", "pi"]}, "admin": {}}
        )
        self.assertEqual(person(text, "bob")["default_account"], "cpu")
        self.assertIn("    accounts:\n      gpu: {qos: [high, low, pi]}   # the PI's QoS\n      admin: {}\n"
                      "    default_account: cpu\n    roles: [admin]\n", text)  # fmt: skip
        back = people.roster_accounts(text, "bob", remove=["admin"])
        self.assertEqual(person(back, "bob")["accounts"], {"gpu": {"qos": ["high", "low", "pi"]}})

    def test_a_members_account_is_everyones(self):
        self.assertEqual(people.roster_accounts(ROSTER, "carol", add=["gpu"]), ROSTER, "held already")
        with self.assertRaisesRegex(people.EditError, "gpu is every member's account"):
            people.roster_accounts(ROSTER, "carol", remove=["gpu"])

    def test_an_undeclared_account_or_one_rule_broken_is_refused(self):
        with self.assertRaisesRegex(people.EditError, "nosuch is not declared"):
            people.roster_accounts(ROSTER, "carol", add=["nosuch"], declared=ACCOUNTING["accounts"])
        with self.assertRaisesRegex(people.EditError, "several accounts are for admin"):
            people.roster_accounts(ROSTER, "carol", add=["lab"])

    def test_no_account_for_someone_who_has_left(self):
        with self.assertRaisesRegex(people.EditError, "erin has left"):
            people.roster_accounts(ROSTER, "erin", add=["lab"])


class Roles(unittest.TestCase):
    def test_grant_and_revoke(self):
        text = people.roster_roles(ROSTER, "carol", grant=["admin"])
        self.assertEqual(person(text, "carol")["roles"], ["admin"])
        self.assertIn("    uid: 1003   # joined in spring\n    roles: [admin]\n", text)
        self.assertEqual(people.roster_roles(text, "carol", grant=["admin"]), text, "no change")
        self.assertNotIn("roles", person(people.roster_roles(text, "carol", revoke=["admin"]), "carol"))

    def test_a_required_role_is_named_never_implied(self):
        with self.assertRaisesRegex(people.EditError, "docker requires admin"):
            people.roster_roles(ROSTER, "carol", grant=["docker"])
        with self.assertRaisesRegex(people.EditError, "docker requires admin"):
            people.roster_roles(ROSTER, "alice", revoke=["admin"])
        with self.assertRaisesRegex(people.EditError, "role root is not one of the roster's roles"):
            people.roster_roles(ROSTER, "carol", grant=["root"])


class Qos(unittest.TestCase):
    def test_the_account_qos_are_inherited_from_the_parent(self):
        self.assertEqual(QOS_OF["lab"], ["high", "low"])

    def test_grant_writes_the_accounts_list_with_it_and_revoke_takes_it_back(self):
        account = people.qos_account(ROSTER, "carol", "pi", True, QOS_OF)
        self.assertEqual(account, "gpu", "the account others hold it in")
        text = people.roster_qos(ROSTER, "carol", "pi", account, True, QOS_OF, list(ACCOUNTING["qos"]))
        self.assertEqual(
            person(text, "carol")["accounts"], {"gpu": {"qos": ["low", "high", "pi"]}}, "by priority"
        )
        self.assertEqual(people.roster_qos(text, "carol", "pi", "gpu", True, QOS_OF), text, "no change")
        self.assertEqual(people.roster_qos(text, "carol", "pi", "gpu", False, QOS_OF), ROSTER, "as it was")
        self.assertEqual(people.qos_account(text, "carol", "pi", False, QOS_OF), "gpu")

    def test_what_cannot_be_granted_is_refused(self):
        with self.assertRaisesRegex(people.EditError, "QoS nope is not declared"):
            people.roster_qos(ROSTER, "carol", "nope", "gpu", True, QOS_OF, list(ACCOUNTING["qos"]))
        with self.assertRaisesRegex(people.EditError, "carol does not hold account lab"):
            people.roster_qos(ROSTER, "carol", "pi", "lab", True, QOS_OF)
        with self.assertRaisesRegex(people.EditError, "are not known: no Slurm accounting file"):
            people.roster_qos(ROSTER, "carol", "pi", "gpu", True)
        with self.assertRaisesRegex(people.EditError, "name the account of QoS high"):
            people.qos_account(ROSTER, "carol", "high", True, QOS_OF)
        text = ROSTER.replace("gpu: {qos: [high, low, pi]}", "gpu: {qos: [high, low, pi], default_qos: pi}")
        with self.assertRaisesRegex(people.EditError, "pi is bob's default QoS in gpu"):
            people.roster_qos(text, "bob", "pi", "gpu", False, QOS_OF)


class QuotaExceptions(unittest.TestCase):
    """The roster shape is disk_quota_exceptions: {filesystem: {factor, from, until,
    reason}}, checked (caps included) by check(); here as a roster key wherever check
    does not know it yet."""

    def setUp(self):
        if people.QUOTA_EXCEPTIONS not in people.KEYS:
            patcher = mock.patch.object(people, "KEYS", people.KEYS | {people.QUOTA_EXCEPTIONS})
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_grant_renew_list_and_revoke(self):
        text = people.roster_quota_exception(
            ROSTER, "carol", "/home", 1.5, "2027-01-10", "thesis data", today=TODAY
        )
        self.assertIn("    disk_quota_exceptions:\n      /home: {factor: 1.5, from: 2026-12-15, until: 2027-01-10,"
                      " reason: thesis data}\n", text)  # fmt: skip
        text = people.roster_quota_exception(text, "carol", "/home", 1.2, "2027-01-20", "more", today=TODAY)
        rows = people.people_quota_exceptions(yaml.safe_load(text)["people"], TODAY)
        self.assertEqual([(r["login"], r["factor"], r["days_left"]) for r in rows], [("carol", 1.2, 36)])
        self.assertEqual(people.roster_quota_exception(text, "carol", revoke=True), ROSTER)

    def test_an_exception_needs_a_path_a_day_to_come_and_a_reason(self):
        for args, why in ((("home", 1.5, "2027-01-10", "r"), "an absolute path"),
                          (("/home", 1.5, "2026-12-01", "r"), "a day from today on"),
                          (("/home", 1.5, "2027-01-10", ""), "reason")):  # fmt: skip
            with self.subTest(why=why), self.assertRaisesRegex(people.EditError, why):
                people.roster_quota_exception(ROSTER, "carol", *args, today=TODAY)

    def test_a_grant_is_held_to_the_caps_check_and_the_deploy_hold_it_to(self):
        """caps: the site's disk_quota_exception_bounds; the roster as it would be written
        goes through check(), quota_exception_problems, the deploy's one rule."""
        caps = people.EXCEPTION_CAPS
        for args, why in ((("/home", 1.6, "2027-01-10", "r"), "factor: at most 1.5"),
                          (("/home", 1.5, "2027-03-01", "r"), "days")):  # fmt: skip
            with self.subTest(why=why), self.assertRaisesRegex(people.EditError, why):
                people.roster_quota_exception(ROSTER, "carol", *args, today=TODAY, caps=caps)
        text = people.roster_quota_exception(
            ROSTER, "carol", "/home", 1.5, "2027-01-10", "r", today=TODAY, caps=caps
        )
        self.assertEqual(person(text, "carol")["disk_quota_exceptions"]["/home"]["factor"], 1.5)
        wider = {**caps, "factor": 2}
        text = people.roster_quota_exception(
            ROSTER, "carol", "/home", 1.6, "2027-01-10", "r", today=TODAY, caps=wider
        )
        self.assertEqual(person(text, "carol")["disk_quota_exceptions"]["/home"]["factor"], 1.6)


class Leaving(unittest.TestCase):
    def test_a_last_day_is_written_as_a_day_and_taken_back(self):
        text = people.roster_leave(ROSTER, "carol", "2027-01-31")
        self.assertIn("    ends: 2027-01-31\n", text)
        self.assertEqual(people.roster_stay(text, "carol"), ROSTER)

    def test_purge_waits_for_the_login_to_stop(self):
        with self.assertRaisesRegex(people.EditError, "carol is a member: set their last day first"):
            people.roster_purge(ROSTER, "carol", 14, TODAY)
        with self.assertRaisesRegex(people.EditError, "login lasts until 2026-11-15"):
            people.roster_purge(ROSTER, "dave", 14, "2026-11-10")

    def test_purge_keeps_the_numbers_and_the_day_alone(self):
        text = people.roster_purge(ROSTER, "dave", 14, TODAY)
        self.assertEqual(
            person(text, "dave"), {"uid": 1004, "status": "purged", "ends": datetime.date(2026, 11, 1)}
        )
        text = people.roster_purge(text, "erin", 14, TODAY)
        self.assertEqual(
            person(text, "erin"), {"uid": 1005, "status": "purged", "ends": datetime.date(2026, 12, 15)}
        )
        self.assertEqual(people.roster_purge(text, "erin", 14, TODAY), text, "no change")
        with self.assertRaisesRegex(people.EditError, "erin has been purged"):
            people.roster_leave(text, "erin")

    def test_a_purged_entry_holds_nothing_else_and_its_files_are_due_at_once(self):
        roster = yaml.safe_load(people.roster_purge(ROSTER, "dave", 14, TODAY))
        self.assertEqual(people.check(roster), [])
        roster["people"]["dave"]["roles"] = []
        roster["people"]["erin"] = {"uid": 1005, "status": "purged"}
        self.assertEqual(people.check(roster), [
            "people.dave.roles: a purged entry holds uid, gid, status, ends alone",
            "people.erin.ends: a purged entry keeps the day they left (YYYY-MM-DD)",
        ])  # fmt: skip
        roster = yaml.safe_load(people.roster_purge(ROSTER, "dave", 14, TODAY))["people"]
        self.assertEqual(people.people_purge_due(roster, 60, "2026-11-02")["dave"]["due"], "2026-11-01")
        self.assertEqual(
            (people.people_purged(roster), people.people_left(roster)), (["dave"], ["dave", "erin"])
        )
        self.assertIn("dave", people.people_former(roster))
        self.assertEqual(
            [t["path"] for t in people.people_purge_trace_paths(roster)],
            [
                "/var/mail/dave",
                "/var/spool/cron/crontabs/dave",
                "/var/spool/cron/dave",
                "/var/lib/systemd/linger/dave",
            ],
        )
        self.assertEqual(people.people_purged_accounts(roster), {"dave": {"uid": 1004, "gid": 1004}})


class View(unittest.TestCase):
    def view(self, login, today=TODAY):
        return people.person_view(yaml.safe_load(ROSTER), login, today, 14, QOS_OF)

    def test_what_a_person_holds(self):
        v = self.view("bob")
        self.assertEqual((v["status"], v["default_account"], v["roles"]), ("active", "cpu", []))
        self.assertEqual(v["accounts"]["gpu"]["qos"], ["high", "low", "pi"])
        self.assertEqual(v["accounts"]["gpu"]["extra_qos"], ["pi"])
        self.assertEqual(v["accounts"]["cpu"]["qos"], ["short", "low"])

    def test_each_status(self):
        self.assertEqual(self.view("dave", "2026-10-01")["status"], "leaving")
        self.assertEqual(self.view("dave", "2026-11-10")["status"], "ended")
        self.assertEqual(self.view("dave")["status"], "stopped")
        self.assertEqual(self.view("dave")["accounts"], {}, "past the end no association")
        self.assertEqual(self.view("dave")["login_expires"], "2026-11-15")
        self.assertEqual(self.view("erin")["status"], "left")


class Cli(unittest.TestCase):
    """people.py on a site's config: the edit, the command that applies it, and nothing
    written when refused."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.roster = self.dir / "people.yml"
        self.roster.write_text(ROSTER)
        (self.dir / "files" / "slurm").mkdir(parents=True)
        (self.dir / "files" / "slurm" / "accounting.yml").write_text(yaml.safe_dump(ACCOUNTING))
        (self.dir / "group_vars").mkdir()
        (self.dir / "group_vars" / "slurm-cluster.yml").write_text(
            'slurm_accounting_file: "{{ inventory_dir }}/files/slurm/accounting.yml"\n'
        )

    def run_people(self, *args):
        env = {**os.environ, "DEEPOPS_CONFIG_DIR": str(self.dir)}
        return subprocess.run([sys.executable, str(ROOT / "scripts" / "deepops" / "people.py"), *args],
                              capture_output=True, text=True, env=env)  # fmt: skip

    def test_an_edit_says_how_to_apply_it_and_runs_nothing(self):
        done = self.run_people("qos", "carol", "--grant", "pi")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("carol holds QoS pi in account gpu", done.stdout)
        self.assertIn(
            "uv run scripts/deepops/deploy.py --list\n  uv run scripts/deepops/deploy.py\n", done.stdout
        )
        self.assertEqual(
            lines_gone(ROSTER, self.roster.read_text()), [], "comments and every other line stay"
        )
        again = self.run_people("qos", "carol", "--grant", "pi")
        self.assertIn("no change", again.stdout)
        done = self.run_people("role", "carol", "--grant", "admin")
        self.assertIn("uv run scripts/deepops/deploy.py", done.stdout)

    def test_someone_added_for_some_hosts_alone(self):
        done = self.run_people("add", "frank", "--hosts", "h1,h2")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(person(self.roster.read_text(), "frank")["hosts"], ["h1", "h2"])
        self.run_people("add", "grace")
        self.assertNotIn("hosts", person(self.roster.read_text(), "grace"))

    def test_a_refusal_writes_nothing(self):
        done = self.run_people("role", "carol", "--grant", "docker")
        self.assertEqual(done.returncode, 1)
        self.assertIn("docker requires admin", done.stderr)
        self.assertEqual(self.roster.read_text(), ROSTER)

    def test_a_quota_exception_grant_past_the_sites_caps_writes_nothing(self):
        done = self.run_people("quota-exception", "grant", "carol", "--path", "/home", "--factor", "1.6",
                               "--days", "30", "--reason", "a deadline", "--file", str(self.roster))  # fmt: skip
        self.assertEqual(done.returncode, 1)
        self.assertIn("factor: at most 1.5 (disk_quota_exception_bounds)", done.stderr)
        self.assertEqual(self.roster.read_text(), ROSTER)
        done = self.run_people("quota-exception", "grant", "carol", "--path", "/home", "--factor", "1.5",
                               "--days", "61", "--reason", "a deadline", "--file", str(self.roster))  # fmt: skip
        self.assertEqual(done.returncode, 1)
        self.assertEqual(self.roster.read_text(), ROSTER)
        (self.dir / "group_vars" / "all.yml").write_text(
            "disk_quota_exception_bounds: {factor: 2, days: 60, people: 5, per_team: 1}\n"
        )
        done = self.run_people("quota-exception", "grant", "carol", "--path", "/home", "--factor", "1.6",
                               "--days", "30", "--reason", "a deadline", "--file", str(self.roster))  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(
            person(self.roster.read_text(), "carol")["disk_quota_exceptions"]["/home"]["factor"], 1.6
        )

    def test_purge_names_the_files_run_with_everyone_due(self):
        done = self.run_people("purge", "dave")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("people-purge.yml -e people_purge_confirm=dave", done.stdout)

    def test_show_and_list(self):
        shown = self.run_people("show", "bob").stdout
        self.assertIn("gpu: QoS high, low, pi  (beyond the account's: pi)", shown)
        listed = self.run_people("list", "--qos", "pi").stdout.split("\n")
        self.assertEqual([line.split()[0] for line in listed if line], ["bob"])

    def test_leave_on_a_day_and_the_grace(self):
        done = self.run_people("leave", "carol", "--on", "2027-01-31")
        self.assertIn("login until 2027-02-14", done.stdout)
        self.assertEqual(self.run_people("leave", "carol", "--on", "soon").returncode, 2)


if __name__ == "__main__":
    unittest.main()
