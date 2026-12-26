"""roles/disk_quota writes cluster_tools.disk_quota's configuration from the roster: every
active person limited on each filesystem (the site's limits there under their own), the
whole roster named for release where it is not limited, nobody outside it named."""

import json
import re
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import condition, load, render, role_defaults  # noqa: E402

sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import disk_quota  # noqa: E402

VARS = yaml.safe_load((ROOT / "roles/disk_quota/vars/main.yml").read_text())
PEOPLE = yaml.safe_load((ROOT / "config.example/people.yml").read_text())["people"]


def config(**overrides):
    values = {
        **role_defaults("disk_quota"),
        **VARS,
        "people": PEOPLE,
        "ansible_facts": {"mount_points": {"/": {"mount": "/"}}},
        **overrides,
    }
    return json.loads(render("{{ _disk_quota_cfg | to_json }}", values))


class Config(unittest.TestCase):
    def test_counting_only_limits_who_has_their_own(self):
        cfg = config()
        self.assertEqual(list(cfg["filesystems"]), ["/"])
        self.assertEqual(list(cfg["filesystems"]["/"]), ["alice"])
        self.assertEqual(cfg["release"], ["alice", "bob", "carol", "dave"])
        self.assertNotIn("grace_days", cfg, "a warn level only notifies: no grace period to set")
        self.assertEqual(cfg["projects"], {})
        self.assertTrue(cfg["textfile"].endswith("/disk-quota.prom"))
        self.assertEqual(
            (cfg["warn_fraction"], cfg["inodes_per_tib"]), (0.9, 0), "the cluster's one fraction"
        )

    def test_accounts_that_are_not_people_are_neither_limited_nor_released(self):
        """A login the site leaves alone, and one holding a role left alone (break_glass by
        default), reach the tool in neither limits nor release: what the file system holds
        for them stays."""
        people = {**PEOPLE, "vendor": {"uid": 1900, "roles": ["break_glass"]}, "svc": {"uid": 1901}}
        cfg = config(people=people, disk_quota_filesystems={"/": {"block_hard": "20G"}},
                     disk_quota_left_alone=["svc"])  # fmt: skip
        self.assertEqual(sorted(cfg["filesystems"]["/"]), ["alice", "bob", "dave"])
        self.assertEqual(cfg["release"], ["alice", "bob", "carol", "dave"])
        cfg = config(people=people, disk_quota_filesystems={"/": {"block_hard": "20G"}},
                     disk_quota_left_alone_roles=[])  # fmt: skip
        self.assertEqual(sorted(cfg["filesystems"]["/"]), ["alice", "bob", "dave", "svc", "vendor"])

    def test_an_exception_for_an_account_left_alone_is_refused(self):
        exc = {"factor": 1.5, "from": "2026-12-15", "until": "2027-01-10", "reason": "a deadline"}
        people = {**PEOPLE, "svc": {"uid": 1901, "disk_quota_exceptions": {"/": exc}}}
        with self.assertRaisesRegex(Exception, "svc is left as the file system holds them"):
            config(
                people=people,
                disk_quota_filesystems={"/": {"block_hard": "20G"}},
                disk_quota_left_alone=["svc"],
            )

    def test_site_limits_reach_every_active_person(self):
        cfg = config(disk_quota_filesystems={"/": {"block_hard": "20G"}})
        self.assertEqual(sorted(cfg["filesystems"]["/"]), ["alice", "bob", "dave"])
        self.assertEqual(cfg["filesystems"]["/"]["alice"]["block_hard"], "128G")

    def test_each_filesystem_has_its_own_limits(self):
        cfg = config(disk_quota_filesystems={"/": {}, "/scratch": {"block_hard": "5T"}})
        self.assertEqual(list(cfg["filesystems"]["/"]), ["alice"], "alice's own limit is for / alone")
        self.assertEqual(sorted(cfg["filesystems"]["/scratch"]), ["alice", "bob", "dave"])
        self.assertEqual(cfg["filesystems"]["/scratch"]["alice"], {"block_hard": "5T"})

    def test_an_announced_limit_carries_its_day_as_unix_time(self):
        """{block_hard, from}: the day reaches the tool as its local midnight, quoted or not."""
        import datetime
        import time

        midnight = int(time.mktime(datetime.date(2026, 12, 9).timetuple()))
        for day in ("2026-12-09", datetime.date(2026, 12, 9)):
            with self.subTest(day=day):
                cfg = config(disk_quota_filesystems={"/": {"block_hard": "10T", "from": day}})
                self.assertEqual(cfg["filesystems"]["/"]["bob"], {"block_hard": "10T", "from": midnight})
        with self.assertRaisesRegex(Exception, "from is a day"):
            config(disk_quota_filesystems={"/": {"block_hard": "10T", "from": "next week"}})

    def test_the_old_list_is_refused_by_name(self):
        with self.assertRaisesRegex(Exception, "disk_quota_filesystems is filesystem"):
            config(disk_quota_filesystems=["/"])

    def test_each_project_carries_the_filesystem_it_lives_on(self):
        mounts = {m: {"mount": m} for m in ("/", "/home")}
        cfg = config(
            disk_quota_projects={"/home/shared/datasets": {"id": 101, "block_hard": "20T"}},
            ansible_facts={"mount_points": mounts},
        )
        self.assertEqual(
            cfg["projects"],
            {"/home/shared/datasets": {"id": 101, "block_hard": "20T", "filesystem": "/home"}},
        )

    def test_an_exception_reaches_the_tool_and_its_bounds_are_checked(self):
        """people.yml disk_quota_exceptions: the tool gets the factor and the days (it
        applies them itself); the deploy holds them to disk_quota_exception_bounds."""
        exc = {"factor": 1.5, "from": "2026-12-15", "until": "2027-02-13", "reason": "paper deadline"}
        roster = {**PEOPLE, "bob": {**PEOPLE["bob"], "disk_quota_exceptions": {"/": exc}}}
        cfg = config(people=roster, disk_quota_filesystems={"/": {"block_hard": "20G"}})
        self.assertEqual(cfg["filesystems"]["/"]["bob"]["exception"]["factor"], 1.5)
        problems = render("{{ _disk_quota_exception_problems | to_json }}",
                          {**role_defaults("disk_quota"), **VARS, "people": roster})  # fmt: skip
        self.assertEqual(json.loads(problems), [])
        wide = {**roster, "bob": {**roster["bob"], "disk_quota_exceptions": {"/": {**exc, "factor": 3}}}}
        problems = render("{{ _disk_quota_exception_problems | to_json }}",
                          {**role_defaults("disk_quota"), **VARS, "people": wide})  # fmt: skip
        self.assertEqual(json.loads(problems), [
            "people.bob.disk_quota_exceptions[/].factor: at most 1.5 (disk_quota_exception_bounds)"])  # fmt: skip

    def test_no_roster_names_nobody(self):
        cfg = config(people={}, disk_quota_filesystems={"/": {"block_hard": "20G"}})
        self.assertEqual((cfg["filesystems"], cfg["release"]), ({"/": {}}, []))


class Steps(unittest.TestCase):
    """2026-12-26: a run with nothing to set said a change on every deploy, as the tool also
    names the accounts it leaves alone."""

    NOTES = (
        disk_quota.left_as_is_line("/home", ["svc", "1234"]),
        "/gpfs: 2 without an account here yet, set on a later run",
    )
    STEP = "setquota -u alice 0 1048576 0 0 /home"

    def applied(self, *lines):
        """Whether the role takes the steps LINES are the preview of, and calls it a change."""
        block = next(
            t for t in load("roles/disk_quota/tasks/present.yml") if "Apply the quota steps" in str(t)
        )
        task = next(t for t in block["block"] if t["name"] == "Apply the quota steps")
        said = {"stdout": "\n".join(lines), "stdout_lines": list(lines)}
        names = {**VARS, "ansible_check_mode": False, "disk_quota_plan": said, "disk_quota_apply": said}
        return condition(task["when"], names), condition(task["changed_when"], names)

    def test_a_note_alone_is_no_step(self):
        self.assertEqual(self.applied(), (False, False))
        self.assertEqual(self.applied(*self.NOTES), (False, False))

    def test_a_step_is_taken_with_a_note_beside_it(self):
        self.assertEqual(self.applied(self.STEP), (True, True))
        self.assertEqual(self.applied(*self.NOTES, self.STEP), (True, True))

    def test_each_line_without_an_action_is_known_as_a_note(self):
        source = (ROOT / "roles/cluster_tools_lib/files/cluster_tools/disk_quota.py").read_text()
        idle = re.findall(r'f"([^"]*)", lambda: None', source)
        self.assertEqual(len(idle), source.count("lambda: None"))
        for text in idle:
            self.assertRegex(text, VARS["_disk_quota_notes"])


if __name__ == "__main__":
    unittest.main()
