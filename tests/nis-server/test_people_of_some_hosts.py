"""playbooks/generic/authentication.yml: a roster that keeps someone to some hosts is
refused where NIS holds the accounts, before anything is written. NIS serves one list to
every host: the guest logged in everywhere, and nothing said so."""

import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import condition, render  # noqa: E402

PLAY = next(
    p for p in yaml.safe_load((ROOT / "playbooks/generic/authentication.yml").read_text()) if "roles" in p
)
GUEST = {"ann": {"uid": 1001}, "guest": {"uid": 1002, "hosts": ["srv5"]}}


class Refusal(unittest.TestCase):
    def passes(self, service, people):
        [task] = PLAY["pre_tasks"]
        variables = {"directory_service": service, "people": people}
        variables["_limited"] = render(task["vars"]["_limited"], variables)
        said = render(task["ansible.builtin.assert"]["fail_msg"], variables)
        return condition(task["ansible.builtin.assert"]["that"], variables), said

    def test_nis_cannot_keep_anyone_to_some_hosts(self):
        ok, said = self.passes("nis", GUEST)
        self.assertFalse(ok)
        self.assertIn("keeps guest to some hosts", said)
        self.assertTrue(self.passes("nis", {"ann": {"uid": 1001}})[0])

    def test_the_others_can(self):
        for service in ("ldap", "none"):
            self.assertTrue(self.passes(service, GUEST)[0], service)


if __name__ == "__main__":
    unittest.main()
