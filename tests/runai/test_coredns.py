"""The CoreDNS entry of the Run:ai domain follows its address and name. It was written only
where the Corefile had none of this role's, so a new address (another load balancer, a
changed runai_platform_domain) left the pods resolving the old one (2026-12-26)."""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import condition, load, render  # noqa: E402

COREFILE = ".:53 {\n    errors\n    forward . /etc/resolv.conf {\n      prefer_udp\n    }\n}\n"


def play(corefile, address="192.0.2.7", domain="runai.example.com", present=True):
    """What the tasks leave of COREFILE, and whether they apply it."""
    v = {
        "runai_corefile_raw": {"stdout": json.dumps({"data": {"Corefile": corefile}})},
        "runai_exposure_address": address,
        "runai_platform_domain": domain,
        "runai_coredns_present": present,
    }
    for task in load("roles/runai/tasks/coredns.yml"):
        for name, value in task.get("set_fact", {}).items():
            v[name] = render(value, {**v, **task.get("vars", {})})
        if "change_shell" in task:
            applies = condition(task["when"], v)
            return (render(task["args"]["stdin"], v) if applies else corefile), applies
    raise AssertionError("no task applies the Corefile")


class CoreDns(unittest.TestCase):
    def test_the_entry_is_added_once(self):
        first, applied = play(COREFILE)
        self.assertTrue(applied)
        self.assertTrue(first.startswith(".:53 {\n    hosts {\n      192.0.2.7 runai.example.com\n"), first)
        self.assertTrue(first.endswith(COREFILE.removeprefix(".:53 {\n")), first)
        self.assertEqual(play(first), (first, False), "a second run changes nothing")

    def test_a_new_address_or_domain_takes_the_old_one_s_place(self):
        first, _ = play(COREFILE)
        for change in ({"address": "192.0.2.8"}, {"domain": "gpu.example.com"}):
            with self.subTest(change):
                self.assertEqual(play(first, **change), (play(COREFILE, **change)[0], True))

    def test_removing_it_leaves_the_file_as_it_was(self):
        self.assertEqual(play(play(COREFILE)[0], present=False), (COREFILE, True))
        self.assertEqual(play(COREFILE, present=False), (COREFILE, False))


if __name__ == "__main__":
    unittest.main()
