"""cluster_tools.accounts: who is a person. deepops' service accounts hold fixed numbers
that may lie in a person's range (slurm's 22078); 2026-12-15 a rule that read the range
alone dropped what slurmctld sent, and no client reached the controller."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "tests/lib"))
from ansible_yaml import render, role_variables  # noqa: E402
from cluster_tools import accounts  # noqa: E402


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

    def test_no_site_facts_no_services(self):
        self.assertEqual(accounts.service_uids(str(self.d / "absent.json")), frozenset())

    def test_login_defs(self):
        self.assertEqual(accounts.uid_min(str(self.d / "login.defs")), 1000)
        self.assertEqual(accounts.uid_max(str(self.d / "absent")), 60000)

    def test_the_role_publishes_every_service_account_s_uid(self):
        """roles/cluster_tools_lib publishes roles/system_accounts' UIDs in the site facts."""
        v = role_variables("cluster_tools_lib")
        published = render("{{ cluster_tools_lib_derived_info.service_uids }}", {**v, "groups": {"all": []}})
        declared = render("{{ system_accounts }}", v)
        self.assertEqual(sorted(published), sorted({int(a["uid"]) for a in declared.values()}))


if __name__ == "__main__":
    unittest.main()
