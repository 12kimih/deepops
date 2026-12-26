"""cluster_tools.accounts: who is a person. deepops' service accounts hold fixed numbers
that may lie in a person's range (slurm's 22078); 2026-12-15 a rule that read the range
alone dropped what slurmctld sent, and no client reached the controller."""

import json
import pwd
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "tests/lib"))
from ansible_yaml import render, role_variables  # noqa: E402
from cluster_tools import accounts, docker_containers  # noqa: E402
from cluster_tools.config import ConfigError  # noqa: E402
from repo_scan import tracked  # noqa: E402


class Accounts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        (self.d / "login.defs").write_text("UID_MIN 1000\nUID_MAX 60000\n")
        self.site = self.d / "cluster.json"
        self.site.write_text(json.dumps({"service_uids": [22078, 472]}))

    def test_a_service_in_the_range_is_no_person(self):
        services = accounts.service_uids(str(self.site))
        self.assertEqual(services, frozenset({22078, 472}))
        self.assertFalse(accounts.is_person(22078, 1000, 60000, services))
        self.assertTrue(accounts.is_person(22079, 1000, 60000, services))
        self.assertFalse(accounts.is_person(999, 1000, 60000, services))
        self.assertFalse(accounts.is_person(65534, 1000, 60000, services))

    def test_facts_that_do_not_say_are_no_answer(self):
        """2026-12-26: without the file, or with a broken one, no account was a service, so
        each was a person to the rules that end and remove."""
        for i, text in enumerate((None, "{", "[]", "{}", '{"service_uids": 472}', '{"service_uids": ["x"]}')):
            path = self.d / f"facts{i}.json"
            if text is not None:
                path.write_text(text)
            with self.subTest(text), self.assertRaises(ConfigError):
                accounts.service_uids(str(path))
        none = self.d / "none.json"
        none.write_text('{"service_uids": []}')
        self.assertEqual(accounts.service_uids(str(none)), frozenset())

    def test_everyone_is_nobody_s_person(self):
        self.assertFalse(accounts.is_person(2001, 1000, 60000, accounts.EVERYONE))
        self.assertTrue(accounts.is_service(2001, accounts.EVERYONE))

    def test_login_defs(self):
        self.assertEqual(accounts.uid_min(str(self.d / "login.defs")), 1000)
        self.assertEqual(accounts.uid_max(str(self.d / "absent")), 60000)

    def test_the_role_publishes_every_service_account_s_uid(self):
        """roles/cluster_tools_lib publishes roles/system_accounts' UIDs in the site facts."""
        v = role_variables("cluster_tools_lib")
        published = render("{{ cluster_tools_lib_derived_info.service_uids }}", {**v, "groups": {"all": []}})
        declared = render("{{ system_accounts }}", v)
        self.assertEqual(sorted(published), sorted({int(a["uid"]) for a in declared.values()}))


class DirectoryPeople(unittest.TestCase):
    """SSSD answers for a login asked for and lists none (enumerate = false): a list of the
    accounts held no person of the directory (2026-12-25), so no container had an owner and
    no cache left the system disk."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

        def entry(name, uid, home):
            return pwd.struct_passwd((name, "x", uid, uid, "", str(home), "/bin/bash"))

        local = [entry("root", 0, "/root"), entry("admin1", 1001, self.home / "admin1")]
        directory = [
            entry("alice", 2001, self.home / "alice"),
            entry("moved", 2002, "/elsewhere/moved"),
            entry("svc", 22078, self.home / "svc"),
        ]
        by_name = {e.pw_name: e for e in local + directory}
        for name in ("admin1", "alice", "moved", "svc", "nobodys"):
            (self.home / name).mkdir()
        for patch in (
            mock.patch.object(accounts.pwd, "getpwall", lambda: list(local)),
            mock.patch.object(accounts.pwd, "getpwnam", by_name.__getitem__),
            mock.patch.object(accounts, "HOME_ROOT", str(self.home / "none")),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def people(self):
        return [e.pw_name for e in accounts.people(1000, 60000, {22078})]

    def test_the_directorys_people_are_found_by_their_homes(self):
        self.assertEqual(self.people(), ["admin1", "alice"], "no service, no home elsewhere, no leftover")

    def test_a_host_without_a_local_person_looks_where_homes_are(self):
        with (
            mock.patch.object(accounts.pwd, "getpwall", list),
            mock.patch.object(accounts, "HOME_ROOT", str(self.home)),
        ):
            self.assertEqual(self.people(), ["admin1", "alice"])

    def test_a_containers_owner_is_a_person_of_the_directory(self):
        def container(*sources):
            return {"Mounts": [{"Type": "bind", "Source": str(s)} for s in sources]}

        mine, system = container(self.home / "alice/run/data"), container("/etc/localtime", self.home)
        homes = docker_containers.homes([mine, system, {}], 1000, 60000, {22078})
        self.assertEqual(homes, {str(self.home / "alice"): "alice"})
        self.assertEqual(docker_containers.owner(mine, homes), "alice")
        self.assertEqual(docker_containers.owner(system, homes), "")

    def test_no_tool_reads_people_from_the_whole_list(self):
        tools = [p for p in tracked("roles") if "/files/" in str(p) and p.suffix == ".py"]
        self.assertGreater(len(tools), 50)
        users = {p.name for p in tools if "getpwall(" in p.read_text()}
        self.assertEqual(users, {"accounts.py"}, "cluster_tools.accounts.people() finds the directory's too")


if __name__ == "__main__":
    unittest.main()
