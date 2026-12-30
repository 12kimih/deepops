"""The people roster filters and their single validation (plugins/filter/people.py)."""

import copy
import importlib.util
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402

spec = importlib.util.spec_from_file_location("people_filter", ROOT / "plugins" / "filter" / "people.py")
people = importlib.util.module_from_spec(spec)
spec.loader.exec_module(people)
EXAMPLE = yaml.safe_load((ROOT / "config.example" / "people.yml").read_text())


class Derive(unittest.TestCase):
    def setUp(self):
        self.p = EXAMPLE["people"]

    def test_only_active_people_hold_roles(self):
        self.assertEqual(people.people_with_role(self.p, "admin"), ["alice"])
        self.assertEqual(people.people_with_role(self.p, "missing"), [])

    def test_uids_of_a_role_are_its_active_holders(self):
        self.assertEqual(people.people_uids(self.p, "admin"), [1001])
        self.assertEqual(people.people_uids(self.p, "missing"), [])

    def test_left_people_are_listed_apart(self):
        self.assertEqual(people.people_left(self.p), ["carol"])
        self.assertNotIn("carol", people.people_active(self.p))

    def test_former_people_are_those_left_or_past_their_end(self):
        roster = {
            "a": {"uid": 1001},
            "b": {"uid": 1002, "ends": "2026-01-31"},
            "c": {"uid": 1003, "status": "left"},
        }
        self.assertEqual(people.people_former(roster, today="2026-01-31"), ["c"])
        self.assertEqual(people.people_former(roster, today="2026-02-01"), ["b", "c"])

    def test_files_fall_due_keep_days_after_the_end(self):
        roster = {
            "a": {"uid": 1001, "ends": "2026-01-01"},
            "b": {"uid": 1002, "status": "left"},
            "c": {"uid": 1003},
        }
        self.assertEqual(people.people_purge_due(roster, 90, today="2026-04-01"), {})
        self.assertEqual(
            people.people_purge_due(roster, 90, today="2026-04-02"),
            {"a": {"uid": 1001, "ends": "2026-01-01", "due": "2026-04-01"}},
        )
        self.assertEqual(people.people_purge_undated(roster), ["b"])
        self.assertEqual(
            people.people_purge_targets(
                roster, 90, ["/home/{login}", "/scratch/{login}"], today="2026-04-02"
            ),
            [
                {"login": "a", "uid": 1001, "ends": "2026-01-01", "due": "2026-04-01", "path": "/home/a"},
                {"login": "a", "uid": 1001, "ends": "2026-01-01", "due": "2026-04-01", "path": "/scratch/a"},
            ],
        )
        # dated: everyone with an end, due or not (what the alert's metric reads)
        dated = people.people_purge_targets(roster, 90, ["/home/{login}"], today="2026-01-02", dated=True)
        self.assertEqual([t["login"] for t in dated], ["a"])

    def test_a_run_about_one_person_leaves_the_others_files(self):
        roster = {"a": {"uid": 1001, "ends": "2026-01-01"}, "b": {"uid": 1002, "ends": "2026-01-01"}}
        self.assertEqual(sorted(people.people_only(roster, "")), ["a", "b"])
        self.assertEqual(
            list(people.people_purge_due(people.people_only(roster, "b"), 0, "2026-02-01")), ["b"]
        )
        with self.assertRaisesRegex(ValueError, "not in the roster: c"):
            people.people_only(roster, "a, c")

    def test_only_a_persons_own_directory_may_go(self):
        t = {"login": "a", "uid": 1001, "path": "/home/a"}

        def result(**st):
            return {
                "item": t,
                "stat": {"exists": True, "isdir": True, "islnk": False, "uid": 1001, **st},
            }

        self.assertEqual(people.people_purge_owned([result()]), [t])
        for st in ({"uid": 1002}, {"isdir": False}, {"islnk": True}, {"exists": False}):
            self.assertEqual(people.people_purge_owned([result(**st)]), [], st)
        self.assertEqual(people.people_purge_owned([{"item": t, "skipped": True}]), [])

    def test_a_purge_path_names_one_persons_directory_only(self):
        for bad in [
            "/{login}",
            "home/{login}",
            "/home/{login}/..",
            "/home/x{login}",
            "/{login}/home/{login}",
        ]:
            with self.assertRaises(ValueError, msg=bad):
                people.people_purge_targets({}, 90, [bad])
        for login in ["", ".", ".."]:
            with self.assertRaises(ValueError, msg=login):
                people.people_purge_targets({login: {"uid": 1, "ends": "2020-01-01"}}, 90, ["/home/{login}"])

    def test_attribute_map(self):
        self.assertEqual(
            people.people_attr(self.p, "slack"),
            {"alice": "U0ALICE01", "bob": "U0BOB0002", "dave": "U0DAVE004"},
        )

    def test_members_with_their_group_and_end(self):
        roster = {
            "a": {"lab": "L1", "ends": "2027-02-28"},
            "b": {"lab": "L2"},
            "c": {"lab": "L1", "status": "left"},
            "d": {},
        }
        self.assertEqual(
            people.people_members(roster, "lab"),
            {"a": {"group": "L1", "ends": "2027-02-28"}, "b": {"group": "L2", "ends": ""}},
        )

    def test_accounting_users(self):
        self.assertEqual(
            people.people_accounting({"people": self.p}),
            {
                "alice": {
                    "accounts": {"admin": {"qos": ["low", "high", "urgent"]}, "team-a": {}},
                    "default_account": "team-a",
                },
                "bob": {"accounts": {"team-a": {}}},
                "dave": {"accounts": {"team-b": {}}},
            },
        )

    def test_subids_follow_the_uid_alone(self):
        ranges = people.people_subids(self.p)
        self.assertEqual([r["name"] for r in ranges], ["alice", "bob", "dave"])
        self.assertEqual(
            ranges[0], {"name": "alice", "uid": 1001, "gid": 1001, "start": 165536, "count": 65536}
        )
        # dave keeps his range when carol (1003, left) is gone from the active list
        self.assertEqual(ranges[2]["start"], 100000 + 4 * 65536)

    def test_subids_refuse_overlap_and_overflow(self):
        from ansible.errors import AnsibleFilterError

        with self.assertRaises(AnsibleFilterError):
            people.people_subids(self.p, base=1004)
        with self.assertRaises(AnsibleFilterError):
            people.people_subids({"zed": {"uid": 70000}})

    def test_left_entry_with_access_would_still_grant_nothing(self):
        p = copy.deepcopy(self.p)
        p["carol"].update(roles=["admin"], accounts={"team-a": {}})
        self.assertNotIn("carol", people.people_with_role(p, "admin"))
        self.assertNotIn("carol", people.people_accounting({"people": p}))

    def test_who_does_not_log_in_here(self):
        roster = {"ann": {"uid": 1001}, "guest": {"uid": 1002, "hosts": ["srv5"]},
                  "gone": {"uid": 1003, "hosts": ["srv5"], "status": "left"}}  # fmt: skip
        hosts = ["srv4", "srv5"]
        self.assertEqual(people.people_elsewhere(roster, "srv4", hosts), ["guest"])
        self.assertEqual(people.people_elsewhere(roster, "srv5", hosts), [])
        self.assertEqual(people.people_of_some_hosts(roster), ["guest"])
        with self.assertRaisesRegex(ValueError, "guest: hosts names srv5, no host of the inventory"):
            people.people_elsewhere(roster, "srv4", ["srv4"])

    def test_a_last_resort_account_is_every_hosts(self):
        roster = {
            "roles": {"break_glass": None},
            "people": {"spare": {"uid": 1001, "roles": ["break_glass"]}},
        }
        self.assertEqual(people.check(roster), [])
        roster["people"]["spare"]["hosts"] = ["srv5"]
        self.assertEqual(
            people.check(roster),
            ["people.spare.hosts: a last-resort account (role break_glass) is every host's: no hosts"],
        )

    def test_a_person_of_some_hosts_works_on_them_alone(self):
        roster = {"member_accounts": {"lab": {}},
                  "people": {"erin": {"uid": 1010}, "finn": {"uid": 1011, "hosts": ["srv5"]}}}  # fmt: skip
        for hosts, users in ((["srv1"], ["erin"]), (["srv5"], ["erin", "finn"]), (None, ["erin", "finn"])):
            with self.subTest(hosts=hosts):
                self.assertEqual(sorted(people.people_accounting(roster, hosts=hosts)), users)
                former = people.people_former(roster["people"], hosts=hosts)
                self.assertEqual(former, sorted({"erin", "finn"} - set(users)))

    def test_member_accounts_are_every_members_under_their_own(self):
        roster = {
            "member_accounts": {"cpu": {}, "gpu": {"qos": ["low"]}},
            "member_default_account": "cpu",
            "people": {
                "erin": {"uid": 1010},
                "finn": {"uid": 1011, "accounts": {"gpu": {"qos": ["low", "lab"]}, "admin": {}}},
                "gail": {"uid": 1012, "status": "left"},
            },
        }
        self.assertEqual(
            people.people_accounting(roster),
            {
                "erin": {"accounts": {"cpu": {}, "gpu": {"qos": ["low"]}}, "default_account": "cpu"},
                "finn": {
                    "accounts": {"cpu": {}, "gpu": {"qos": ["low", "lab"]}, "admin": {}},
                    "default_account": "cpu",
                },
            },
        )

    def test_member_accounts_are_checked(self):
        base = {"roles": {"admin": {}}, "several_accounts": ["admin"], "people": {"erin": {"uid": 1010}}}
        ok = {**base, "member_accounts": {"cpu": {}, "gpu": {}}, "member_default_account": "cpu"}
        self.assertEqual(people.check(ok), [])
        self.assertIn(
            "member_default_account: required with several member_accounts",
            people.check({**base, "member_accounts": {"cpu": {}, "gpu": {}}}),
        )
        self.assertIn(
            "member_default_account: lab is not one of member_accounts",
            people.check({**ok, "member_default_account": "lab"}),
        )
        # An account of their own beyond everyone's is a second share, for admins alone.
        extra = copy.deepcopy(ok)
        extra["people"]["erin"]["accounts"] = {"team": {}}
        self.assertTrue([x for x in people.check(extra) if "several accounts are for admin" in x])
        extra["people"]["erin"]["roles"] = ["admin"]
        self.assertEqual(people.check(extra), [])

    def test_disk_quotas_are_the_default_under_each_persons_own(self):
        default = {"block_hard": "20G"}
        got = people.people_disk_quotas(self.p, {"/": default, "/scratch": {"block_hard": "5T"}})
        self.assertEqual(got["/"]["alice"], {"block_hard": "128G"})
        self.assertEqual(got["/"]["bob"], default)
        self.assertNotIn("carol", got["/"], "someone who left is limited no longer")
        self.assertEqual(got["/scratch"]["alice"], {"block_hard": "5T"}, "her own is for / alone")
        # No default: only who has their own, so quotas only count for the rest.
        self.assertEqual(
            people.people_disk_quotas(self.p, {"/": {}}),
            {"/": {"alice": {"block_hard": "128G"}}},
        )

    def test_a_roles_limits_lie_between_the_sites_and_a_persons_own(self):
        """A login node's own disk limits everyone, administrators with
        more room (the admin role), a person's own disk_quota over both; the filesystem's
        other keys (roles, report) never reach the tool."""
        p = copy.deepcopy(self.p)
        p["dave"]["roles"] = ["admin"]
        fs = {"/": {"block_hard": "20G", "from": "2026-12-09", "report": False,
                    "roles": {"admin": {"block_hard": "100G"}, "docker": {"inode_hard": "1m"}}}}  # fmt: skip
        got = people.people_disk_quotas(p, fs)["/"]
        day = got["bob"]["from"]
        self.assertEqual(got["bob"], {"block_hard": "20G", "from": day}, "the site's")
        self.assertEqual(got["dave"], {"block_hard": "100G", "from": day}, "the role's")
        self.assertEqual(got["alice"], {"block_hard": "128G", "inode_hard": "1m", "from": day},
                         "her own block_hard, the docker role's inode_hard")  # fmt: skip
        self.assertEqual(people.people_disk_unreported(fs), ["/"])
        self.assertEqual(people.people_disk_unreported({"/home": {}, "/": {"report": True}}), [])

    def test_a_larger_space_never_keeps_the_file_count_of_a_smaller_one(self):
        """An inode_hard given with a block_hard goes with that space: a role or a person
        setting a larger block_hard sets its own inode_hard too (2026-12-09)."""
        from ansible.errors import AnsibleFilterError

        p = copy.deepcopy(self.p)
        p["dave"]["roles"] = ["admin"]
        p = {"dave": p["dave"], "bob": p["bob"]}
        paired = {"block_hard": "50G", "inode_hard": "250k"}
        with self.assertRaisesRegex(AnsibleFilterError, "dave's block_hard is set over"):
            people.people_disk_quotas(p, {"/": {**paired, "roles": {"admin": {"block_hard": "100G"}}}})
        got = people.people_disk_quotas(
            p, {"/": {**paired, "roles": {"admin": {"block_hard": "100G", "inode_hard": "500k"}}}}
        )["/"]
        self.assertEqual(got["dave"], {"block_hard": "100G", "inode_hard": "500k"})
        self.assertEqual(got["bob"], paired)

    def test_a_filesystems_entry_takes_its_own_keys_alone(self):
        from ansible.errors import AnsibleFilterError

        p = copy.deepcopy(self.p)
        p["dave"]["roles"] = ["admin", "docker"]
        for bad in ({"quota": "1G"}, {"report": "no"}, {"roles": {"admin": {"size": "1G"}}},
                    {"roles": {"admin": {"block_hard": "1G"}, "docker": {"block_hard": "2G"}}}):  # fmt: skip
            with self.subTest(bad=bad), self.assertRaises(AnsibleFilterError):
                people.people_disk_quotas(p, {"/": bad})

    def test_login_limits_of_a_role_are_its_members(self):
        from ansible.errors import AnsibleFilterError

        p = copy.deepcopy(self.p)
        p["dave"]["roles"] = ["admin"]
        limits = {"admin": {"CPUQuota": "1600%"}, "docker": {"TasksMax": 9}}
        got = people.people_slice_limits(p, limits)
        self.assertEqual(got["dave"], {"uid": p["dave"]["uid"], "limits": {"CPUQuota": "1600%"}})
        self.assertEqual(got["alice"]["limits"].get("TasksMax"), 9)
        self.assertNotIn("bob", got)
        self.assertEqual(people.people_slice_limits(p, {}), {})
        p["dave"]["ends"] = "2020-01-01"
        self.assertNotIn("dave", people.people_slice_limits(p, limits), "a role ends with the membership")
        p["dave"].update(roles=["admin", "docker"], ends=None)
        for bad in ({"admin": {"CPUQuota": "1%"}, "docker": {"CPUQuota": "2%"}}, {"admin": {"CPUWeight": 500}},
                    {"admin": "1600%"}, ["admin"]):  # fmt: skip
            with self.subTest(bad=bad), self.assertRaises(AnsibleFilterError):
                people.people_slice_limits(p, bad)

    def test_limited_when_someone_is_on_some_hosts_filesystem(self):
        self.assertTrue(people.people_disk_limited(self.p, [{}, {"/": {}}]), "alice's own on /")
        self.assertFalse(people.people_disk_limited({}, [{"/data": {"block_hard": "2T"}}]), "no one")
        nobody = {k: v for k, v in self.p.items() if k != "alice"}
        self.assertFalse(people.people_disk_limited(nobody, [{"/": {}}, {}]), "counted only")
        self.assertTrue(people.people_disk_limited(nobody, [{}, {"/data": {"block_hard": "2T"}}]))
        templated = {"/data": {"block_hard": "2T", "from": "{{ disk_limits_from }}"}}
        self.assertTrue(people.people_disk_limited(nobody, [templated]), "a day not rendered yet is not read")


class FilterArguments(unittest.TestCase):
    """A roster and its people are both mappings: every filter refuses the other one,
    which it used to read as nobody (people_accounting given the people returned no
    users, and an accounting run with prune removed every association)."""

    ROSTER = {"people": {"alice": {"uid": 2001, "accounts": {"a": {}}}}}

    def setUp(self):
        self.f = people.FilterModule().filters()

    def test_a_roster_filter_refuses_the_people(self):
        self.assertEqual(self.f["people_accounting"](self.ROSTER), {"alice": {"accounts": {"a": {}}}})
        for wrong in (self.ROSTER["people"], {}, None, []):
            with self.assertRaisesRegex(Exception, "people_accounting takes the roster"):
                self.f["people_accounting"](wrong)

    def test_a_people_filter_refuses_the_roster(self):
        self.assertEqual(self.f["people_active"](self.ROSTER["people"]), self.ROSTER["people"])
        self.assertEqual(self.f["people_active"](None), {})
        with self.assertRaisesRegex(Exception, "not the whole roster"):
            self.f["people_active"](self.ROSTER)
        with self.assertRaisesRegex(Exception, "a mapping of mappings"):
            self.f["people_active"](["alice"])

    def test_every_filter_of_either_kind_is_checked(self):
        import inspect

        raw = people.FilterModule._filters()
        for name, fn in self.f.items():
            first = next(iter(inspect.signature(raw[name]).parameters))
            self.assertEqual(fn is raw[name], first not in ("roster", "people"), name)


class Check(unittest.TestCase):
    def problems(self, mutate):
        r = copy.deepcopy(EXAMPLE)
        mutate(r)
        return people.check(r)

    def test_example_is_valid(self):
        self.assertEqual(people.check(EXAMPLE), [])

    def test_disk_quota_takes_only_its_limits(self):
        self.assertIn(
            "people.bob.disk_quota: filesystem -> a mapping of block_hard, inode_hard, from (/home: {block_hard: 16T}; from a day, YYYY-MM-DD)",
            self.problems(lambda r: r["people"]["bob"].update(disk_quota={"/": {"size": "1G"}})),
        )
        self.assertIn(
            "people.bob.disk_quota: filesystem -> a mapping of block_hard, inode_hard, from (/home: {block_hard: 16T}; from a day, YYYY-MM-DD)",
            self.problems(lambda r: r["people"]["bob"].update(disk_quota="20G")),
        )
        self.assertIn(
            "people.bob.disk_quota: filesystem -> a mapping of block_hard, inode_hard, from (/home: {block_hard: 16T}; from a day, YYYY-MM-DD)",
            self.problems(lambda r: r["people"]["bob"].update(disk_quota={"block_hard": "20G"})),
        )

    def test_disk_quota_may_name_the_day_it_is_enforced_from(self):
        def with_day(day):
            return lambda r: r["people"]["bob"].update(
                disk_quota={"/home": {"block_hard": "20T", "from": day}}
            )

        self.assertEqual(self.problems(with_day("2027-01-04")), [])
        self.assertTrue(any("disk_quota" in x for x in self.problems(with_day("soon"))))

    def test_duplicate_uid(self):
        self.assertIn(
            "people.bob.uid: 1001 is also alice's",
            self.problems(lambda r: r["people"]["bob"].update(uid=1001)),
        )

    def test_uid_below_minimum_and_not_integer(self):
        self.assertTrue(self.problems(lambda r: r["people"]["bob"].update(uid=999)))
        self.assertTrue(self.problems(lambda r: r["people"]["bob"].update(uid="1002")))

    def test_bad_login_name(self):
        self.assertIn(
            "people.Bad Name: not a valid login name: only letters, digits, '.', '_' and '-'"
            " (POSIX's portable user name; useradd refuses others)",
            self.problems(lambda r: r["people"].update({"Bad Name": {"uid": 1009}})),
        )

    def test_logins_a_moving_cluster_has_are_taken(self):
        """Dots, upper case and a leading digit: what useradd creates on every supported
        platform, kept rather than renamed (docs/deepops/accounts.md, Login names)."""
        for i, name in enumerate(["a.b", "Ab", "1ab", "x_y-z.w", "_svc", "a" * 32]):
            with self.subTest(name=name):
                self.assertEqual(
                    self.problems(lambda r, n=name, u=1100 + i: r["people"].update({n: {"uid": u}})), []
                )

    def test_logins_that_break_something_are_refused_with_the_reason(self):
        for name, why in [
            ("1234", "all digits"),
            ("1_000", "a number"),
            ("0x1f", "a number"),
            (".ab", "starts with '.'"),
            ("-ab", "starts with '-'"),
            ("a" * 33, "longer than 32"),
            ("ab$", "only letters"),
            ("a/b", "only letters"),
            ("a:b", "only letters"),
        ]:
            with self.subTest(name=name):
                got = self.problems(lambda r, n=name: r["people"].update({n: {"uid": 1100}}))
                self.assertTrue(
                    any(p.startswith(f"people.{name}: not a valid login name: {why}") for p in got), got
                )

    def test_logins_equal_but_for_case_are_one_person_to_slurm_and_the_directory(self):
        got = self.problems(lambda r: r["people"].update({"Alice": {"uid": 1100}}))
        self.assertIn(
            "people.Alice: alice differs only in case; Slurm's accounting and the directory"
            " compare logins without case, so the two would be one person there",
            got,
        )

    def test_a_key_yaml_did_not_read_as_text_says_to_quote_it(self):
        roster = yaml.safe_load("people:\n  no: {uid: 1001}\n  0x1f: {uid: 1002}\n  'on': {uid: 1003}\n")
        got = people.check(roster)
        self.assertIn(
            "people.False: not a valid login name: YAML read it as true or false (False), not a name:"
            " write the login in quotes",
            got,
        )
        self.assertIn(
            "people.31: not a valid login name: YAML read it as a number (31), not a name:"
            " write the login in quotes",
            got,
        )
        self.assertFalse([p for p in got if p.startswith("people.on")], got)

    def test_unknown_key_and_role(self):
        got = self.problems(lambda r: r["people"]["bob"].update(rol=["admin"], roles=["root"]))
        self.assertIn("people.bob.rol: unknown key", got)
        self.assertIn("people.bob.roles: unknown role root", got)

    def test_role_requirement(self):
        self.assertIn(
            "people.bob.roles: docker requires admin",
            self.problems(lambda r: r["people"]["bob"].update(roles=["docker"])),
        )

    def test_left_person_keeps_no_access(self):
        got = self.problems(lambda r: r["people"]["carol"].update(roles=["admin"], accounts={"team-a": {}}))
        self.assertIn("people.carol.roles: must be empty for someone who has left", got)
        self.assertIn("people.carol.accounts: must be empty for someone who has left", got)

    def test_default_account(self):
        self.assertIn(
            "people.alice.default_account: required with several accounts",
            self.problems(lambda r: r["people"]["alice"].pop("default_account")),
        )
        self.assertTrue(self.problems(lambda r: r["people"]["bob"].update(default_account="admin")))

    def test_a_members_association_options_are_the_accounting_files(self):
        # The keys and kinds of slurm_accounting_spec.FIELDS, so a typo or a wrong value
        # fails the check, not the deploy (or, worse, passes as no limit).
        self.assertEqual(self.problems(lambda r: r["people"]["bob"].update(
            accounts={"team-a": {"max_jobs": 4, "grp_tres": {"gres/gpu": 2}, "max_wall": "1-00:00:00"}})), [])  # fmt: skip
        self.assertIn(
            "people.bob.accounts.team-a: unknown key max_job (the keys: docs/slurm-cluster/accounting.md)",
            self.problems(lambda r: r["people"]["bob"].update(accounts={"team-a": {"max_job": 4}})),
        )
        self.assertTrue(any(
            x.startswith("people.bob.accounts.team-a.max_jobs: 'four' is not a whole number")
            for x in self.problems(lambda r: r["people"]["bob"].update(accounts={"team-a": {"max_jobs": "four"}}))
        ))  # fmt: skip
        self.assertIn(
            "people.bob.accounts.team-a: a mapping of association options (docs/slurm-cluster/accounting.md)",
            self.problems(lambda r: r["people"]["bob"].update(accounts={"team-a": ["low"]})),
        )

    def test_several_accounts_only_for_the_named_roles(self):
        # alice (admin) is in two accounts; bob gets a second one.
        def two_for_bob(r):
            r["several_accounts"] = ["admin"]
            r["people"]["bob"].update(accounts={"team-a": {}, "admin": {}}, default_account="team-a")

        got = self.problems(two_for_bob)
        self.assertIn(
            "people.bob.accounts: several accounts are for admin (several_accounts): "
            "each association is its own fair share",
            got,
        )
        self.assertFalse([p for p in got if p.startswith("people.alice")], "an admin may")
        self.assertIn(
            "several_accounts: unknown role root",
            self.problems(lambda r: r.update(several_accounts=["root"])),
        )
        self.assertFalse(self.problems(lambda r: None), "absent: no limit")

    def test_a_projects_account_beside_ones_own(self):
        """A team's quota became its account's, and a project of people from several teams an
        account too: its members are in two, with no second share of their own (2026-12-30)."""

        def in_project(r, default="team-a", accounts=("team-a", "vision")):
            r.update(several_accounts=["admin"], project_accounts=["vision"])
            r["people"]["bob"].update(accounts={a: {} for a in accounts}, default_account=default)

        self.assertEqual(self.problems(in_project), [])
        self.assertIn(
            "people.bob.default_account: vision is a project's (project_accounts): its jobs name it",
            self.problems(lambda r: in_project(r, "vision")),
        )
        self.assertEqual(self.problems(lambda r: in_project(r, "vision", ("vision",))), [], "their only one")
        self.assertTrue(self.problems(lambda r: in_project(r, accounts=("team-a", "admin", "vision"))))
        self.assertIn(
            "project_accounts: must be a list of Slurm accounts",
            self.problems(lambda r: r.update(project_accounts="vision")),
        )

    def test_member_keys_required_for_slurm_users_only(self):
        self.assertIn(
            "people.bob.slack: required for an active Slurm user",
            self.problems(lambda r: r["people"]["bob"].pop("slack")),
        )
        self.assertEqual(self.problems(lambda r: r["people"]["carol"].pop("slack", None)), [])

    def test_undeclared_attribute_and_requirement(self):
        self.assertIn(
            "people.bob.slack: unknown key",
            self.problems(lambda r: (r.pop("attributes"), r.pop("member_keys"))),
        )
        self.assertIn(
            "roles.docker.requires: unknown role root",
            self.problems(lambda r: r["roles"]["docker"].update(requires="root")),
        )

    def test_not_a_roster(self):
        self.assertTrue(people.check({"alice": {"uid": 1001}}))

    def test_a_malformed_roster_is_reported_never_raised_on(self):
        """A person or a list of names YAML read as something else: each is a problem
        with where it is, not a crash of the deploy's check or the commit hook's."""
        for mutate, problem in (
            (lambda r: r["people"].update(eve="eve"), "people.eve: must be a mapping"),
            (lambda r: r["people"].update(eve=[1002]), "people.eve: must be a mapping"),
            (lambda r: r["people"]["bob"].update(roles=[{"a": 1}]), "people.bob.roles: must be a list of roles"),
            (lambda r: r["people"]["bob"].update(roles="admin"), "people.bob.roles: must be a list of roles"),
            (lambda r: r.update(several_accounts="admin"), "several_accounts: must be a list of roles"),
            (lambda r: r.update(several_accounts=[{"a": 1}]), "several_accounts: must be a list of roles"),
            (lambda r: r.update(attributes="slack"), "attributes: must be a list of person keys"),
            (lambda r: r.update(member_keys=[["slack"]]), "member_keys: must be a list of person keys"),
            (lambda r: r.update(reserved_logins=[True]), "reserved_logins: must be a list of names"),
            (lambda r: r["roles"].update(admin="sudo"), "roles.admin: must be a mapping of description, requires"),
            (lambda r: r["roles"]["docker"].update(requires=["admin"]), "roles.docker.requires: unknown role ['admin']"),
            (lambda r: r["people"]["alice"].update(default_account=["admin"]),
             "people.alice.default_account: ['admin'] is not one of its accounts"),
            (lambda r: r["people"]["bob"].update({1: "x"}), "people.bob.1: unknown key"),
            (lambda r: r.setdefault("projects", {}).update(
                vision={"gid": 50001, "read_gid": 50002, "owners": ["alice", {"a": 1}]}),
             "projects.vision.owners: YAML read it as a dict ({'a': 1}), not a name: write the login in quotes"),
        ):  # fmt: skip
            with self.subTest(problem=problem):
                self.assertIn(problem, self.problems(mutate))


def exception(factor=1.5, start="2026-12-15", until="2027-02-13", reason="paper deadline"):
    return {"factor": factor, "from": start, "until": until, "reason": reason}


class QuotaExceptions(unittest.TestCase):
    """people.<login>.disk_quota_exceptions: {filesystem: {factor, from, until, reason}},
    checked for its shape always and, with the site's bounds, for its caps: the largest
    factor, the longest span, the most people at once and the most of one team at once."""

    BOUNDS = people.EXCEPTION_CAPS

    def roster(self, **exceptions):
        r = copy.deepcopy(EXAMPLE)
        for login, exc in exceptions.items():
            r["people"][login]["disk_quota_exceptions"] = exc
        return r

    def test_the_bounds_are_the_roles_defaults(self):
        defaults = yaml.safe_load((ROOT / "roles/disk_quota/defaults/main.yml").read_text())
        self.assertEqual(defaults["disk_quota_exception_bounds"], people.EXCEPTION_CAPS)

    def test_a_valid_exception_passes_with_its_bounds(self):
        self.assertEqual(
            people.check(self.roster(bob={"/scratch": exception()}), exception_caps=self.BOUNDS), []
        )
        self.assertEqual(
            people.check(self.roster(bob={"/scratch": exception(start="2026-12-15", until="2027-02-13")})),
            [],
            "60 days: from + 60 is until",
        )

    def test_its_shape(self):
        cases = {
            "[/scratch].reason: required": {"/scratch": {**exception(), "reason": ""}},
            "[/scratch].until: required": {
                "/scratch": {k: v for k, v in exception().items() if k != "until"}
            },
            "[/scratch].factor: a number above 1": {"/scratch": exception(factor=1)},
            "[/scratch].factor: a number above 1 ": {"/scratch": exception(factor=True)},
            "[/scratch].from: a day": {"/scratch": exception(start="soon")},
            "[/scratch].until: after from": {"/scratch": exception(until="2026-12-15")},
            "[/scratch].size: unknown key": {"/scratch": {**exception(), "size": "1T"}},
            "disk_quota_exceptions: filesystem ->": [exception()],
        }
        for said, exc in cases.items():
            with self.subTest(said=said):
                found = people.check(self.roster(bob=exc))
                self.assertTrue(any(said.strip() in x for x in found), found)

    def test_someone_who_left_has_none(self):
        r = self.roster(carol={"/scratch": exception()})
        self.assertIn(
            "people.carol.disk_quota_exceptions: must be empty for someone who has left", people.check(r)
        )

    def test_factor_and_days_within_the_bounds(self):
        found = people.check(self.roster(bob={"/scratch": exception(factor=2, until="2027-02-14")}),
                             exception_caps=self.BOUNDS)  # fmt: skip
        self.assertEqual(found, [
            "people.bob.disk_quota_exceptions[/scratch].factor: at most 1.5 (disk_quota_exception_bounds)",
            "people.bob.disk_quota_exceptions[/scratch]: 61 days from from to until, at most 60"
            " (disk_quota_exception_bounds)",
        ])  # fmt: skip
        self.assertEqual(
            people.check(self.roster(bob={"/scratch": exception(factor=2)})), [], "no bounds: shape only"
        )

    def test_at_most_so_many_people_on_any_day(self):
        r = copy.deepcopy(EXAMPLE)
        for i in range(6):
            r["people"][f"user{i}"] = {
                "uid": 2000 + i,
                "slack": f"U{i}",
                "accounts": {f"lab{i}": {}},
                "disk_quota_exceptions": {"/data": exception(start=f"2027-01-0{i + 1}")},
            }
        found = people.check(r, exception_caps=self.BOUNDS)
        self.assertEqual(found, [
            "disk_quota_exceptions: 6 people hold one on 2027-01-06 (user0, user1, user2, user3, user4, user5),"
            " at most 5 at once (disk_quota_exception_bounds)"])  # fmt: skip
        r["people"]["user0"]["disk_quota_exceptions"]["/data"] = exception(
            start="2026-11-07", until="2027-01-06"
        )
        self.assertEqual(people.check(r, exception_caps=self.BOUNDS), [], "one ends the day the sixth starts")

    def test_one_person_on_two_filesystems_is_one_person(self):
        two = {"/data": exception(), "/scratch": exception(start="2026-12-20", until="2027-01-20")}
        r = self.roster(bob=two)
        self.assertEqual(people.check(r, exception_caps={**self.BOUNDS, "people": 1}), [])

    def test_at_most_so_many_of_one_team_at_once(self):
        r = self.roster(alice={"/": exception()}, bob={"/scratch": exception(start="2027-01-01")})
        self.assertEqual(people.check(r, exception_caps=self.BOUNDS), [
            "disk_quota_exceptions: 2 people of team team-a hold one on 2027-01-01 (alice, bob),"
            " at most 1 of a team at once (disk_quota_exception_bounds)"])  # fmt: skip
        r = self.roster(
            alice={"/": exception(until="2027-01-01")}, bob={"/scratch": exception(start="2027-01-01")}
        )
        self.assertEqual(people.check(r, exception_caps=self.BOUNDS), [], "one after the other")
        r = self.roster(bob={"/scratch": exception()}, dave={"/scratch": exception()})
        self.assertEqual(people.check(r, exception_caps=self.BOUNDS), [], "two teams")

    def test_the_accounts_every_member_holds_make_no_team(self):
        r = copy.deepcopy(EXAMPLE)
        r["member_accounts"], r["member_default_account"] = {"cpu": {}, "gpu": {}}, "cpu"
        r["people"]["bob"]["accounts"] = {"gpu": {"qos": ["high"]}}
        r["people"]["dave"]["accounts"] = {"gpu": {"qos": ["high"]}}
        for login in ("bob", "dave"):
            r["people"][login]["disk_quota_exceptions"] = {"/scratch": exception()}
        self.assertEqual(people.person_teams(r, r["people"]["bob"]), [])
        self.assertEqual(people.check(r, exception_caps=self.BOUNDS), [])

    def test_an_exception_past_its_end_is_reported_never_refused(self):
        r = self.roster(bob={"/scratch": exception(start="2026-01-01", until="2026-02-01")})
        self.assertEqual(people.check(r, exception_caps=self.BOUNDS), [])
        self.assertEqual(people.people_quota_exceptions_expired(r["people"], "2026-02-01"),
                         [{"login": "bob", "filesystem": "/scratch", "until": "2026-02-01"}])  # fmt: skip
        self.assertEqual(people.people_quota_exceptions_expired(r["people"], "2026-01-31"), [])

    def test_the_limits_carry_it_as_unix_times(self):
        import datetime
        import time

        p = self.roster(bob={"/scratch": exception(), "/elsewhere": exception()})["people"]
        got = people.people_disk_quotas(p, {"/scratch": {"block_hard": "5T"}})["/scratch"]
        midnight = int(time.mktime(datetime.date(2026, 12, 15).timetuple()))
        end = int(time.mktime(datetime.date(2027, 2, 13).timetuple()))
        self.assertEqual(
            got["bob"], {"block_hard": "5T", "exception": {"factor": 1.5, "from": midnight, "until": end}}
        )
        self.assertNotIn("exception", got["dave"])
        with self.assertRaisesRegex(Exception, "bob has no limit on /scratch to raise"):
            people.people_disk_quotas(p, {"/scratch": {}})

    def test_leaving_drops_it(self):
        text = yaml.safe_dump(self.roster(bob={"/scratch": exception()}))
        bob = yaml.safe_load(people.roster_leave(text, "bob"))["people"]["bob"]
        self.assertNotIn("disk_quota_exceptions", bob)

    def test_the_cli_holds_the_configs_bounds_and_names_an_ended_one(self):
        script = ROOT / "scripts" / "deepops" / "people.py"
        with tempfile.TemporaryDirectory() as tmp:
            roster = Path(tmp, "people.yml")
            roster.write_text(yaml.safe_dump(self.roster(bob={"/scratch": exception(factor=1.6)})))
            done = subprocess.run(
                [sys.executable, str(script), "check", str(roster)], capture_output=True, text=True
            )
            self.assertEqual(done.returncode, 1)
            self.assertIn("factor: at most 1.5", done.stderr)
            Path(tmp, "group_vars").mkdir()
            Path(tmp, "group_vars", "all.yml").write_text(
                "disk_quota_exception_bounds: {factor: 2, days: 60, people: 5, per_team: 1}\n"
            )
            done = subprocess.run(
                [sys.executable, str(script), "check", str(roster)], capture_output=True, text=True
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            roster.write_text(
                yaml.safe_dump(
                    self.roster(bob={"/scratch": exception(start="2026-01-01", until="2026-02-01")})
                )
            )
            done = subprocess.run(
                [sys.executable, str(script), "check", str(roster)], capture_output=True, text=True
            )
            self.assertEqual(done.returncode, 0)
            self.assertIn(
                "note: people.bob.disk_quota_exceptions[/scratch] ended on 2026-02-01: remove it", done.stderr
            )


class PeopleHere(unittest.TestCase):
    """A host whose accounts predate the roster (made by hand, not moved yet) numbers each
    person its own way: what the system keys on a number there takes the host's
    (people_here), and never a roster number another account here holds."""

    ROSTER = {
        "alice": {"uid": 2001, "shell": "/bin/bash"},
        "bob": {"uid": 2002, "gid": 2003},
        "carol": {"uid": 2005},
    }

    def test_a_host_that_follows_the_roster_changes_nothing(self):
        passwd = {"alice": ["x", "2001", "2001"], "bob": ["x", "2002", "2003"], "root": ["x", "0", "0"]}
        self.assertEqual(people.people_here(self.ROSTER, passwd), self.ROSTER)

    def test_a_hand_made_account_gives_its_own_numbers(self):
        # alice is 1001 here; 2002 is dave's here, so bob (no account here) has no number.
        passwd = {"alice": ["x", "1001", "1001"], "dave": ["x", "2002", "2002"]}
        self.assertEqual(
            people.people_here(self.ROSTER, passwd),
            {"alice": {"uid": 1001, "shell": "/bin/bash"}, "carol": {"uid": 2005}},
        )

    def test_the_roster_is_not_changed(self):
        roster = copy.deepcopy(self.ROSTER)
        people.people_here(roster, {"alice": ["x", "1001", "1001"]})
        self.assertEqual(roster, self.ROSTER)


class OwnGroup(unittest.TestCase):
    """A person's own group has a GID of its own (people_gid): their `gid`, else their
    UID. A migrated site numbers groups apart from users, often one apart, so one
    person's UID is another's group: the roster says each exactly, and check() keeps
    every own group one person's."""

    # alice's group is 2002, bob's UID; bob's is 2003, carol's UID; carol's is 2004.
    MIGRATED = {
        "alice": {"uid": 2001, "gid": 2002},
        "bob": {"uid": 2002, "gid": 2003},
        "carol": {"uid": 2003, "gid": 2004},
        "dave": {"uid": 2010},
    }

    def problems(self, roster_people, **kw):
        return people.check({"people": roster_people}, **kw)

    def test_the_gid_or_else_the_uid(self):
        self.assertEqual(people.people_gid({"uid": 2001, "gid": 2002}), 2002)
        self.assertEqual(people.people_gid({"uid": 2010}), 2010)
        self.assertEqual(people.people_gid(None), None)

    def test_a_migrated_sites_offsets_are_valid(self):
        self.assertEqual(self.problems(self.MIGRATED), [])

    def test_a_gid_is_an_integer_of_a_persons_range(self):
        for gid in ("2002", True, 999, 60001, 2.5):
            with self.subTest(gid=gid):
                self.assertEqual(
                    self.problems({"alice": {"uid": 2001, "gid": gid}}),
                    ["people.alice.gid: must be an integer from 1000 to 60000"],
                )
        self.assertEqual(
            self.problems({"alice": {"uid": 2001, "gid": 5000}}, uid_min=2000, uid_max=4000),
            ["people.alice.gid: must be an integer from 2000 to 4000"],
        )

    def test_a_uid_is_one_of_a_persons_range_too(self):
        # Above it every rule by the range (egress, lingering, the homes) missed the person.
        for uid in (999, 60001, True, "2001"):
            with self.subTest(uid=uid):
                self.assertIn(
                    "people.alice.uid: must be an integer from 1000 to 60000",
                    self.problems({"alice": {"uid": uid}}),
                )
        self.assertEqual(self.problems({"alice": {"uid": 60001}}, uid_max=70000), [])

    def test_two_people_never_share_a_group(self):
        roster = {"alice": {"uid": 2001, "gid": 2005}, "bob": {"uid": 2002, "gid": 2005}}
        self.assertEqual(self.problems(roster), ["people.bob.gid: GID 2005 is also alice's own group's"])

    def test_a_gid_is_another_persons_uid_only_where_their_group_is_elsewhere(self):
        """alice's gid 2002 is bob's UID: fine while bob's own group has a GID of its own,
        refused once bob has none (then bob's group is 2002 too)."""
        roster = copy.deepcopy(self.MIGRATED)
        del roster["bob"]["gid"]
        self.assertEqual(
            self.problems(roster),
            ["people.bob.uid: GID 2002 is also alice's own group's"
             " (without a gid of its own, a person's group has their UID)"],
        )  # fmt: skip

    def test_a_left_persons_group_stays_taken(self):
        roster = {"alice": {"uid": 2001, "gid": 2002, "status": "left"}, "bob": {"uid": 2003, "gid": 2002}}
        self.assertEqual(self.problems(roster), ["people.bob.gid: GID 2002 is also alice's own group's"])

    def test_no_own_group_takes_a_reserved_id(self):
        self.assertEqual(
            self.problems(self.MIGRATED, reserved_ids=[2004, 2010]),
            [
                "people.carol.gid: GID 2004 of their own group is a system account's or group's (roles/system_accounts) or a cluster group's (directory_groups)",
                "people.dave.uid: GID 2010 of their own group is a system account's or group's (roles/system_accounts) or a cluster group's (directory_groups)",
            ],
        )

    def test_a_project_group_is_no_persons_own_group(self):
        roster = {"people": copy.deepcopy(self.MIGRATED)}
        roster["projects"] = {"vision": {"gid": 2004, "read_gid": 2001, "owners": ["alice"]}}
        self.assertEqual(
            people.check(roster),
            ["projects.vision.gid: 2004 is the GID of carol's own group"],
            "2001 is alice's UID, but her group is 2002",
        )

    def test_new_ids_avoid_every_own_group(self):
        roster = "people:\n  alice: {uid: 2001, gid: 2002}\n  bob: {uid: 2003, gid: 2004}\n"
        self.assertEqual(people.taken_ids(yaml.safe_load(roster)), {2001, 2002, 2003, 2004})
        added = people.roster_add(roster, "carol", "team-a")
        self.assertEqual(added.uid, 2005, "2004 is free as a UID but bob's group")
        carol = yaml.safe_load(added.text)["people"]["carol"]
        self.assertNotIn("gid", carol, "a new person's group has their UID")
        self.assertEqual(people.people_gid(carol), 2005)
        made = people.roster_project_new(added.text, "vision", ["alice"], gid_min=2002)
        self.assertEqual((made.gid, made.read_gid), (2006, 2007))

    def test_a_new_member_needs_no_account_where_every_member_has_theirs(self):
        roster = ("member_accounts: {cpu: {}, gpu: {}}\nmember_default_account: cpu\n"
                  "people:\n  alice: {uid: 2001}\n")  # fmt: skip
        for account in (None, "gpu"):
            added = yaml.safe_load(people.roster_add(roster, "bob", account).text)["people"]["bob"]
            self.assertNotIn("accounts", added, "everyone's accounts are not written again")
        added = yaml.safe_load(people.roster_add(roster, "bob", "admin").text)["people"]["bob"]
        self.assertEqual(added["accounts"], {"admin": {}})
        with self.assertRaises(people.EditError):
            people.roster_add("people:\n  alice: {uid: 2001}\n", "bob")

    def test_the_accounts_carry_the_own_group(self):
        accounts = people.people_local_accounts(self.MIGRATED)
        self.assertEqual({n: (a["uid"], a["gid"]) for n, a in accounts.items()},
                         {"alice": (2001, 2002), "bob": (2002, 2003), "carol": (2003, 2004),
                          "dave": (2010, 2010)})  # fmt: skip
        self.assertEqual([(r["uid"], r["gid"]) for r in people.people_subids(self.MIGRATED)][:2],
                         [(2001, 2002), (2002, 2003)])  # fmt: skip

    def test_the_reserved_ids_are_every_service_accounts_and_groups(self):
        self.assertEqual(
            people.people_reserved_ids(
                {"svc": {"uid": 22078}, "other": {"uid": 22079, "gid": 22090}},
                {"metrics": {"gid": 22083}},
                [{"name": "lab", "gid": 2005, "members": []}],
            ),  # fmt: skip
            [2005, 22078, 22079, 22083, 22090],
        )


# getent passwd and group of a migrated host, generic: own groups one above the UID
# (alice, bob), whose UIDs are each other's groups; a shared primary group (carol,
# dave); a home outside the root; a group someone else is in; and lines no import reads.
PASSWD = """\
root:x:0:0:root:/root:/bin/bash
alice:x:2001:2002:Alice Example,,,:/home/alice:/bin/bash
bob:x:2002:2003:Bob:/home/bob:/bin/zsh
carol:x:2003:100::/home/carol:/bin/bash
dave:x:2004:100::/data/dave:/bin/bash
erin:x:2005:2005::/home/erin:/bin/bash
nobody:x:65534:65534::/nonexistent:/usr/sbin/nologin
frank:$6$secret$hash:19000:0:99999:7:::
"""
GROUP = """\
root:x:0:
users:x:100:
alice:x:2002:
bob:x:2003:bob,erin
erin:x:2005:
lab:x:3000:alice,bob
"""


class Import(unittest.TestCase):
    """people.py import: a roster draft from a host's getent passwd and group, each
    person exactly as the host has them, and what the roster cannot say, as notes."""

    def test_each_person_as_the_host_has_them(self):
        made = people.draft_people(PASSWD, GROUP)
        self.assertEqual(made.people, {
            "alice": {"uid": 2001, "gid": 2002, "name": "Alice Example"},
            "bob": {"uid": 2002, "gid": 2003, "name": "Bob", "shell": "/bin/zsh"},
            "carol": {"uid": 2003},
            "dave": {"uid": 2004},
            "erin": {"uid": 2005},
        })  # fmt: skip

    def test_what_the_roster_cannot_say_is_noted(self):
        notes = people.draft_people(PASSWD, GROUP).notes
        expected = (
            "passwd: 1 line(s) without the 7 fields",
            "carol: primary group GID 100 is also the primary group of dave",
            "dave: home /data/dave is not /home/dave",
            "group bob (GID 2003): bob's own group, with other members (erin)",
            # carol's group would default to 2003, bob's: the draft says it fails.
            "the draft fails the roster check: people.carol.uid: GID 2003 is also bob's own group's",
        )
        for text in expected:
            with self.subTest(text=text):
                self.assertTrue(any(n.startswith(text) for n in notes), notes)

    def test_the_groups_people_share_are_drafted_as_the_directory_publishes_them(self):
        group = GROUP + "wheel:x:10:alice\nclash:x:2004:alice,bob\nwide:x:3001:alice,ghost\n"
        made = people.draft_people(PASSWD, group)
        self.assertEqual(made.groups, [
            {"name": "lab", "gid": 3000, "members": ["alice", "bob"]},
            {"name": "wide", "gid": 3001, "members": ["alice"]},
        ])  # fmt: skip
        for text in ("group wheel (GID 10): the OS's own group", "group clash (GID 2004): shared by alice, bob on"
                     " dave's own group's GID", "group wide (GID 3001): ghost left out of its members"):  # fmt: skip
            with self.subTest(text=text):
                self.assertTrue(any(n.startswith(text) for n in made.notes), made.notes)
        self.assertFalse(any(n.startswith("group lab") for n in made.notes), "drafted, so not a note")
        drafted = yaml.safe_load(people.directory_groups_text(made))["directory_groups"]
        self.assertEqual(drafted, made.groups)

    def test_a_group_not_named_like_the_login_is_not_their_own(self):
        made = people.draft_people("kim:x:2001:2500::/home/kim:/bin/bash\n", "staff:x:2500:\n")
        self.assertEqual(made.people, {"kim": {"uid": 2001}})
        self.assertIn("primary group staff (GID 2500) is not named like the login", made.about["kim"][0])

    def test_a_service_account_in_the_person_range_is_no_person(self):
        made = people.draft_people(
            "kim:x:2001:2001::/home/kim:/bin/bash\nbuilder:x:22079:22079::/var/cache/b:/usr/sbin/nologin\n",
            "kim:x:2001:\nbuilder:x:22079:\n",
            uid_max=60000,
            reserved={22079},
        )
        self.assertEqual(list(made.people), ["kim"])
        self.assertIn("builder (uid 22079): a service account (roles/system_accounts), left out", made.notes)

    def test_without_a_group_file_an_unshared_primary_group_is_their_own(self):
        self.assertEqual(
            people.draft_people(PASSWD).people["alice"], {"uid": 2001, "gid": 2002, "name": "Alice Example"}
        )

    def test_no_hash_is_ever_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            passwd, group = Path(tmp, "passwd"), Path(tmp, "group")
            passwd.write_text(PASSWD)
            group.write_text(GROUP + "wheel:$6$grouphash:10:alice\n")
            done = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "deepops" / "people.py"), "import", "--passwd", str(passwd),
                 "--group", str(group), "--groups", str(Path(tmp, "groups.yml"))], capture_output=True, text=True,
            )  # fmt: skip
            groups = Path(tmp, "groups.yml").read_text()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("$6$", done.stdout + done.stderr)
        self.assertNotIn("frank", done.stdout)
        draft = yaml.safe_load(done.stdout)
        self.assertEqual(
            draft["people"]["bob"], {"uid": 2002, "gid": 2003, "name": "Bob", "shell": "/bin/zsh"}
        )
        self.assertIn("# Not expressed", done.stdout)
        self.assertIn("drafted 5 people and 1 shared group(s)", done.stderr)
        self.assertNotIn("$6$", groups)
        self.assertEqual(
            yaml.safe_load(groups),
            {"directory_groups": [{"name": "lab", "gid": 3000, "members": ["alice", "bob"]}]},
        )


class ExampleConfig(unittest.TestCase):
    """config.example's roster and accounting file make one consistent spec."""

    def test_roster_fills_the_accounting_spec(self):
        acct = in_tree.load("roles/slurm/library/slurm_accounting.py")
        spec = yaml.safe_load((ROOT / "config.example" / "files" / "slurm" / "accounting.yml").read_text())
        spec["users"] = {**(spec.get("users") or {}), **people.people_accounting(EXAMPLE)}
        users = acct.desired_users(spec, acct.desired_accounts(spec), {})
        self.assertEqual(sorted(users), ["alice", "bob", "dave"])
        self.assertEqual(users["alice"]["default_account"], "team-a")
        self.assertEqual(users["alice"]["associations"]["admin"]["qos"], ["high", "low", "urgent"])

    def test_a_members_limit_flows_from_the_roster(self):
        acct = in_tree.load("roles/slurm/library/slurm_accounting.py")
        spec = yaml.safe_load((ROOT / "config.example" / "files" / "slurm" / "accounting.yml").read_text())
        roster = copy.deepcopy(EXAMPLE)
        roster["people"]["bob"]["accounts"] = {"team-a": {"max_jobs": 4}}
        spec["users"] = people.people_accounting(roster)
        users = acct.desired_users(spec, acct.desired_accounts(spec), {})
        self.assertEqual(users["bob"]["associations"]["team-a"]["max_jobs"], 4)
        self.assertIsNone(users["dave"]["associations"]["team-b"]["max_jobs"])


class Edit(unittest.TestCase):
    """people.py add and leave: the one way the roster is edited, by a person or the bot.
    The file keeps its comments and order; nothing is written unless check passes."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.roster = self.dir / "people.yml"
        shutil.copy(ROOT / "config.example" / "people.yml", self.roster)
        (self.dir / "files" / "slurm").mkdir(parents=True)
        shutil.copy(
            ROOT / "config.example" / "files" / "slurm" / "accounting.yml", self.dir / "files" / "slurm"
        )
        (self.dir / "group_vars").mkdir()
        self.point("{{ inventory_dir }}/files/slurm/accounting.yml")
        self.before = self.roster.read_text()

    def point(self, value):
        """The site's slurm_accounting_file, as config/group_vars sets it."""
        (self.dir / "group_vars" / "slurm-cluster.yml").write_text(f'slurm_accounting_file: "{value}"\n')

    def run_people(self, *args):
        """people.py ARGS on this roster."""
        script = ROOT / "scripts" / "deepops" / "people.py"
        return subprocess.run([sys.executable, str(script), *args, "--file", str(self.roster)],
                              capture_output=True, text=True)  # fmt: skip

    def test_a_new_person_is_never_numbered_as_a_cluster_group(self):
        """directory_groups' GIDs are taken: a UID equal to a lab's group stopped the
        directory's deploy, the person's own group having the same GID."""
        uids = [p["uid"] for p in yaml.safe_load(self.before)["people"].values()]
        lab = max(uids) + 1
        groups = self.dir / "group_vars" / "all.yml"
        groups.write_text(f"directory_groups:\n  - {{name: lab, gid: {lab}, members: []}}\n")
        done = self.run_people("add", "carl", "--account", "team-a", "--slack", "U0CARL001")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(yaml.safe_load(self.roster.read_text())["people"]["carl"]["uid"], lab + 1)
        groups.write_text(f"directory_groups:\n  - {{name: lab, gid: {lab + 1}, members: []}}\n")
        script = ROOT / "scripts" / "deepops" / "people.py"
        refused = subprocess.run([sys.executable, str(script), "check", str(self.roster)],
                                 capture_output=True, text=True)  # fmt: skip
        self.assertEqual(refused.returncode, 1)
        self.assertIn("people.carl.uid", refused.stderr)
        # A GID that names another setting, as a site writes it, is read as that one.
        groups.write_text(
            f"lab_gid: {lab + 1}\ndirectory_groups:\n  - {{name: lab, gid: '{{{{ lab_gid }}}}', members: []}}\n"
        )
        named = subprocess.run([sys.executable, str(script), "check", str(self.roster)],
                               capture_output=True, text=True)  # fmt: skip
        self.assertEqual(named.returncode, 1, named.stderr)
        self.assertIn("people.carl.uid", named.stderr)
        groups.write_text("directory_groups:\n  - {name: lab, gid: '{{ 4000 + 1 }}', members: []}\n")
        unread = subprocess.run([sys.executable, str(script), "check", str(self.roster)],
                                capture_output=True, text=True)  # fmt: skip
        self.assertIn("directory_groups lab gid", unread.stderr, "named, not a traceback")
        self.assertNotIn("Traceback", unread.stderr)

    def test_add_gives_the_next_uid_in_order_and_only_adds_lines(self):
        done = self.run_people("add", "carl", "--account", "team-a", "--slack", "U0CARL001")
        self.assertEqual(done.returncode, 0, done.stderr)
        after = yaml.safe_load(self.roster.read_text())["people"]
        uids = [p["uid"] for n, p in after.items() if n != "carl"]
        self.assertEqual(
            after["carl"], {"uid": max(uids) + 1, "slack": "U0CARL001", "accounts": {"team-a": {}}}
        )
        names = list(after)
        i = names.index("carl")
        self.assertTrue(names[i - 1] < "carl" < names[i + 1], names)  # beside its neighbours
        removed = [
            line for line in self.before.splitlines() if line not in self.roster.read_text().splitlines()
        ]
        self.assertEqual(removed, [], "comments and every other line stay")

    def test_add_refuses_a_duplicate_an_undeclared_account_and_a_failing_check(self):
        for args in (["bob", "--account", "team-a", "--slack", "U0X"], ["eve", "--account", "nosuch", "--slack", "U0X"],
                     ["eve", "--account", "team-a"]):  # fmt: skip
            self.assertEqual(self.run_people("add", *args).returncode, 1, args)
        self.assertEqual(self.roster.read_text(), self.before)

    def test_the_accounting_file_is_where_the_site_points(self):
        """It was taken from files/slurm/accounting.yml whatever slurm_accounting_file said."""
        (self.dir / "slurm").mkdir()
        (self.dir / "files" / "slurm" / "accounting.yml").rename(self.dir / "slurm" / "teams.yml")
        self.point("{{ inventory_dir }}/slurm/teams.yml")
        self.assertEqual(
            self.run_people("add", "eve", "--account", "nosuch", "--slack", "U0X").returncode,
            1,
        )
        done = self.run_people("add", "eve", "--account", "team-a", "--slack", "U0X")
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_an_accounting_file_the_site_names_and_does_not_have_is_refused(self):
        """2026-12-26: read as no accounting at all, any account and QoS was taken."""
        self.point("{{ inventory_dir }}/slurm/moved.yml")
        done = self.run_people("add", "eve", "--account", "nosuch", "--slack", "U0X")
        self.assertEqual((done.returncode, self.roster.read_text()), (1, self.before), done.stderr)
        self.assertIn("slurm/moved.yml, which is no file", done.stderr)

    def test_a_vaulted_setting_beside_the_accounting_file_is_read_over(self):
        """2026-12-08: the first inline !vault value in group_vars/all.yml stopped every add."""
        (self.dir / "group_vars" / "all.yml").write_text(
            "secret: !vault |\n  $ANSIBLE_VAULT;1.1;AES256\n  6162\n"
        )
        done = self.run_people("add", "eve", "--account", "team-a", "--slack", "U0X")
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_an_edit_leaves_a_long_line_elsewhere_as_it_was(self):
        long = "description: sudo on every node and SSH to compute nodes without a job" + ", and more" * 10
        text = self.before.replace(
            "description: sudo on every node and SSH to compute nodes without a job", long
        )
        self.assertNotEqual(text, self.before)
        self.roster.write_text(text)
        self.assertEqual(self.run_people("leave", "alice").returncode, 0)
        self.assertIn("    " + long + "\n", self.roster.read_text())

    def test_add_writes_a_login_yaml_would_misread_quoted(self):
        """ruamel quotes only what its YAML 1.2 misreads; Ansible reads 1.1, where a bare
        no or on is a boolean; 1e3 is a number to the editor's 1.2."""
        text = self.before
        for login in ("no", "on", "yes", "1e3", "1.5", "2024-01-01", "a.b", "Ab", "1ab"):
            text = people.roster_add(text, login, "team-a", slack="U0X").text
        read = yaml.safe_load(text)
        for login in ("no", "on", "yes", "1e3", "1.5", "2024-01-01", "a.b", "Ab", "1ab"):
            with self.subTest(login=login):
                self.assertIn(login, read["people"])
        self.assertIn("  'no':\n", text)
        self.assertIn("  a.b:\n", text, "only what needs it is quoted")
        text = people.roster_project_new(text, "vision", ["on"], gid_min=50001).text
        self.assertEqual(yaml.safe_load(text)["projects"]["vision"]["owners"], ["on"])

    def test_a_new_uid_or_gid_is_no_id_the_roster_holds(self):
        """A person's UID is also their own group's GID, so it never lands on a project's
        group: the next UID after 49999 was 50000, the project's, and every add was refused."""
        roster = (
            "people:\n  alice: {uid: 49999}\nprojects:\n"
            "  vision: {gid: 50000, read_gid: 50001, owners: [alice]}\n"
        )
        self.assertEqual(people.taken_ids(yaml.safe_load(roster), [7]), {49999, 50000, 50001, 7})
        added = people.roster_add(roster, "bob", "team-a", reserved=[50002])
        self.assertEqual(added.uid, 50003)
        self.assertEqual(yaml.safe_load(added.text)["people"]["bob"]["uid"], 50003)
        made = people.roster_project_new(added.text, "audio", ["bob"], gid_min=49998)
        self.assertEqual((made.gid, made.read_gid), (49998, 50002), "around every UID and GID")

    def test_add_refuses_a_login_equal_to_another_but_for_case(self):
        with self.assertRaisesRegex(people.EditError, "people.alice: Alice differs only in case"):
            people.roster_add(self.before, "Alice", "team-a", slack="U0X")

    def test_leave_keeps_the_uid_and_drops_access(self):
        self.assertEqual(self.run_people("leave", "alice").returncode, 0)
        alice = yaml.safe_load(self.roster.read_text())["people"]["alice"]
        self.assertEqual(alice["status"], "left")
        self.assertFalse({"roles", "accounts", "default_account", "disk_quota"} & set(alice))
        self.assertEqual(alice["uid"], 1001)


class Leaving(unittest.TestCase):
    """Past `ends` a person keeps the account (login until ends + grace) but no Slurm
    association and no role; people_login_expires is the one date the directory and the
    local accounts apply."""

    ROSTER = {
        "now": {"uid": 1001, "roles": ["admin"], "accounts": {"a": {}}},
        "soon": {"uid": 1002, "roles": ["admin"], "accounts": {"a": {}}, "ends": "2027-02-28"},
        "past": {"uid": 1003, "roles": ["admin"], "accounts": {"a": {}}, "ends": "2026-10-31"},
        "gone": {"uid": 1004, "status": "left"},
    }

    def test_the_login_expiry_of_each_kind_of_person(self):
        expires = {n: people.people_login_expires(p, 30) for n, p in self.ROSTER.items()}
        self.assertEqual(
            expires, {"now": "", "soon": "2027-03-30", "past": "2026-11-30", "gone": "1970-01-02"}
        )

    def test_who_is_leaving_with_the_dates_the_accounts_apply(self):
        self.assertEqual(
            people.people_leaving(self.ROSTER, 30),
            {"past": {"ends": "2026-10-31", "login_expires": "2026-11-30"},
             "soon": {"ends": "2027-02-28", "login_expires": "2027-03-30"}},
        )  # fmt: skip

    def test_a_person_past_their_end_has_no_association_and_no_role(self):
        today = "2026-11-22"
        self.assertEqual(sorted(people.people_accounting({"people": self.ROSTER}, today)), ["now", "soon"])
        self.assertEqual(people.people_with_role(self.ROSTER, "admin", today), ["now", "soon"])
        self.assertEqual(people.people_uids(self.ROSTER, "admin", today), [1001, 1002])
        self.assertIn("past", people.people_active(self.ROSTER), "the account itself stays")

    def test_a_date_yaml_reads_or_a_string_and_nothing_else(self):
        import datetime

        self.assertEqual(people.people_login_expires({"ends": datetime.date(2027, 1, 1)}, 30), "2027-01-31")
        problems = people.check({"people": {"x": {"uid": 1001, "ends": "next spring"}}})
        self.assertIn("people.x.ends: a date, YYYY-MM-DD", problems)

    PROJECTS = """\
people:
  alice: {uid: 1001}
  bob: {uid: 1002}
  carol: {uid: 1003}
  dave: {uid: 1004, status: left}
"""

    def test_a_project_is_two_groups_of_active_people_with_an_owner(self):
        def problems(proj, name="vision"):
            roster = yaml.safe_load(self.PROJECTS)
            roster["projects"] = {name: proj}
            return people.project_problems(roster)

        ok = {"gid": 50001, "read_gid": 50002, "owners": ["alice"], "members": ["bob"], "viewers": ["carol"]}
        self.assertEqual(problems(ok), [])
        self.assertEqual(people.people_project_groups({"vision": ok}), [
            {"name": "vision", "gid": 50001, "members": ["alice", "bob"]},
            {"name": "vision-read", "gid": 50002, "members": ["carol"]},
        ])  # fmt: skip
        for change, word in (({"gid": 1002}, "bob's own group"), ({"read_gid": 50001}, "also vision.gid"),
                             ({"owners": []}, "at least one owner"), ({"members": ["dave"]}, "dave is not an active"),
                             ({"viewers": ["bob"]}, "one role each"), ({"lead": "alice"}, "unknown key")):  # fmt: skip
            with self.subTest(word=word):
                self.assertTrue(
                    any(word in p for p in problems({**ok, **change})), problems({**ok, **change})
                )
        self.assertTrue(any("no login has" in p for p in problems(ok, name="bob")))
        self.assertTrue(any("lowercase" in p for p in problems(ok, name="Bad_Name")))
        self.assertTrue(any("lowercase" in p for p in problems(ok, name="vision\n")), "$ takes a newline")

    def test_a_project_lives_on_home_scratch_or_its_own_disk(self):
        roster = yaml.safe_load(self.PROJECTS)
        roster["projects"] = {
            "vision": {"gid": 50001, "read_gid": 50002, "owners": ["alice"], "place": "scratch"}
        }
        self.assertEqual(people.project_problems(roster), [])
        self.assertEqual(list(people.people_projects_at(roster["projects"], "scratch")), ["vision"])
        self.assertEqual(people.people_projects_at(roster["projects"], "home"), {})
        roster["projects"]["vision"]["place"] = "disk"
        self.assertEqual(people.project_problems(roster), [])
        self.assertEqual(list(people.people_projects_at(roster["projects"], "disk")), ["vision"])
        roster["projects"]["vision"]["place"] = "nfs"
        self.assertIn("projects.vision.place: one of home, scratch, disk", people.project_problems(roster))
        with self.assertRaises(ValueError):
            people.people_projects_at(roster["projects"], "tape")
        text = people.roster_project_new(
            self.PROJECTS, "fast", ["alice"], gid_min=50000, place="scratch"
        ).text
        self.assertEqual(yaml.safe_load(text)["projects"]["fast"]["place"], "scratch")

    def test_project_editors_keep_the_roster_valid(self):
        made = people.roster_project_new(
            self.PROJECTS, "vision", ["alice"], "eval set", members=["bob"], reserved=[50000], gid_min=50000
        )
        self.assertEqual((made.gid, made.read_gid), (50001, 50002), "the lowest free GIDs above the reserved")
        text = made.text
        proj = yaml.safe_load(text)["projects"]["vision"]
        self.assertEqual((proj["owners"], proj["members"], proj["purpose"]), (["alice"], ["bob"], "eval set"))
        text = people.roster_project_set(text, "vision", "carol", "viewers")
        text = people.roster_project_set(text, "vision", "bob", "owners")
        proj = yaml.safe_load(text)["projects"]["vision"]
        self.assertEqual(
            (proj["owners"], proj.get("members"), proj["viewers"]), (["alice", "bob"], None, ["carol"])
        )
        self.assertEqual(
            list(proj), ["gid", "read_gid", "owners", "viewers", "purpose"], "roles keep their order"
        )
        text = people.roster_project_set(text, "vision", "alice", None)
        with self.assertRaisesRegex(people.EditError, "only owner"):
            people.roster_project_set(text, "vision", "bob", "members")
        with self.assertRaisesRegex(people.EditError, "only owner"):
            people.roster_leave(text, "bob")
        with self.assertRaisesRegex(people.EditError, "already viewers"):
            people.roster_project_set(text, "vision", "carol", "viewers")
        with self.assertRaisesRegex(people.EditError, "not an active person"):
            people.roster_project_set(text, "vision", "dave", "members")
        left = yaml.safe_load(people.roster_leave(text, "carol"))
        self.assertNotIn("viewers", left["projects"]["vision"], "someone who leaves leaves its projects")
        text = people.roster_project_purpose(text, "vision", "")
        self.assertNotIn("purpose", yaml.safe_load(text)["projects"]["vision"])
        self.assertNotIn("vision", yaml.safe_load(people.roster_project_close(text, "vision"))["projects"])

    def test_a_reserved_name_is_no_ones_login(self):
        problems = people.check({"reserved_logins": ["shared"], "people": {"shared": {"uid": 1001}}})
        self.assertIn("people.shared: a reserved name (reserved_logins), no one's login", problems)
        self.assertIn(
            "reserved_logins: must be a list of names",
            people.check({"reserved_logins": "shared", "people": {}}),
        )
        self.assertEqual(
            people.check({"reserved_logins": ["shared"], "people": {"alice": {"uid": 1001}}}), []
        )
        self.assertIn(
            "people.Shared: the reserved name shared but for case (reserved_logins),"
            " which the directory and Slurm's accounting do not tell apart",
            people.check({"reserved_logins": ["shared"], "people": {"Shared": {"uid": 1001}}}),
        )

    def test_a_project_group_and_a_login_equal_but_for_case_are_one_group(self):
        """The directory's group names (cn) compare without case: the project's group and
        the own group of a login Vision would be one."""
        roster = {
            "people": {"Vision": {"uid": 1001}, "alice": {"uid": 1002}},
            "projects": {"vision": {"gid": 50001, "read_gid": 50002, "owners": ["alice"]}},
        }
        self.assertIn(
            "projects.vision: its groups (vision, vision-read) need names no login has",
            people.check(roster),
        )

    def test_leave_with_an_end_date_keeps_the_person_active(self):
        text = (ROOT / "config.example" / "people.yml").read_text()
        out = yaml.safe_load(people.roster_leave(text, "alice", ends="2027-02-28"))["people"]["alice"]
        self.assertEqual((out.get("status", "active"), str(out["ends"])), ("active", "2027-02-28"))
        self.assertIn("accounts", out)
        with self.assertRaises(people.EditError):
            people.roster_leave(text, "alice", ends="soon")


class Cli(unittest.TestCase):
    def test_exit_status(self):
        script = ROOT / "scripts" / "deepops" / "people.py"
        with tempfile.TemporaryDirectory() as tmp:
            good, bad = Path(tmp, "good.yml"), Path(tmp, "bad.yml")
            good.write_text(yaml.safe_dump(EXAMPLE))
            broken = copy.deepcopy(EXAMPLE)
            broken["people"]["bob"]["uid"] = 1001
            bad.write_text(yaml.safe_dump(broken))

            def run(f):
                return subprocess.run(
                    [sys.executable, str(script), "check", str(f)], capture_output=True, text=True
                )

            self.assertEqual(run(good).returncode, 0)
            result = run(bad)
            self.assertEqual(result.returncode, 1)
            self.assertIn("1001 is also alice's", result.stderr)

    def test_nothing_to_check_is_a_failure(self):
        from unittest import mock

        spec = importlib.util.spec_from_file_location(
            "people_cli", ROOT / "scripts" / "deepops" / "people.py"
        )
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        with mock.patch.object(cli, "default_files", return_value=[]):
            self.assertEqual(cli.main(["check"]), 1)


class ShadowDay(unittest.TestCase):
    """people_shadow_day counts days in UTC: day 1 is the lock marker the people role
    reads back, and the user module's expires is the day times 86400 seconds."""

    def test_days_since_the_epoch(self):
        self.assertEqual(people.people_shadow_day("1970-01-02"), 1)
        self.assertEqual(people.people_shadow_day("2027-01-31"), 20849)
        self.assertEqual(people.people_shadow_day(""), "")

    def test_left_is_day_one(self):
        self.assertEqual(people.people_shadow_day(people.people_login_expires({"status": "left"}, 30)), 1)


class Groups(unittest.TestCase):
    """A lab's group comes from the roster's lab alone (2026-12-17)."""

    PEOPLE = {
        "ann": {"uid": 2001, "lab": "a"},
        "bob": {"uid": 2002, "lab": "a", "status": "left"},
        "cat": {"uid": 2003, "lab": "a"},
        "dan": {"uid": 2004, "lab": "b"},
    }

    def members(self, attributes=None, **group):
        [got] = people.people_groups([{"name": "g", "gid": 4000, **group}], self.PEOPLE, attributes)
        self.assertEqual(set(got), {"name", "gid", "members"})
        return got["members"]

    def test_a_rule_gives_the_group_its_people(self):
        self.assertEqual(self.members(where={"lab": "a"}), ["ann", "cat"])
        self.assertEqual(self.members(where={"lab": "a"}, **{"except": ["cat", "bob"]}), ["ann"])
        self.assertEqual(self.members(where={"lab": "a"}, members=["dan"]), ["dan", "ann", "cat"])

    def test_who_left_is_in_none(self):
        self.assertEqual(self.members(members=["bob", "dan"]), ["dan"])
        self.assertEqual(
            self.members(members=["ghost"]), ["ghost"], "the directory refuses one the roster lacks"
        )

    def test_a_misspelt_rule_is_refused(self):
        from ansible.errors import AnsibleFilterError

        for group, attributes in (
            ({"where": {"lab": "x"}}, {"lab": ["a", "b"]}),
            ({"where": {"lab": "a"}, "except": ["ghost"]}, None),
            ({"except": ["ann"]}, None),
            ({"where": "a"}, None),
        ):
            with self.subTest(group), self.assertRaises(AnsibleFilterError):
                self.members(attributes, **group)

    def test_the_roster_holds_a_key_to_its_values(self):
        roster = {
            "attributes": {"lab": ["a"], "slack": None},
            "people": {"ann": {"uid": 2001, "lab": "a", "slack": "U1"}},
        }
        self.assertEqual(people.check(roster), [])
        roster["people"]["ann"]["lab"] = "b"
        self.assertIn("people.ann.lab: b is not one of attributes.lab: a", people.check(roster))
        roster["attributes"] = {"lab": "a"}
        self.assertIn("attributes.lab: a list", people.check(roster)[0])

    def test_a_new_person_is_given_their_lab(self):
        text = "attributes: {lab: [a, b]}\nmember_accounts: {cpu: {}}\npeople:\n  ann: {uid: 2001, lab: a}\n"
        added = yaml.safe_load(people.roster_add(text, "bea", own={"lab": "b"}).text)["people"]["bea"]
        self.assertEqual(added, {"uid": 2002, "lab": "b"})
        for own, why in (
            (None, "lab is needed, one of: a, b"),
            ({"lab": "c"}, "not one of"),
            ({"lab": "a", "x": "y"}, "no key"),
        ):
            with self.subTest(own), self.assertRaisesRegex(people.EditError, why):
                people.roster_add(text, "bea", own=own)


if __name__ == "__main__":
    unittest.main()
