"""The one list host-based trust is written from (roles/sshd tasks/hostbased.yml): every
member's addresses inside cluster_networks, the second network's (IPoIB) too
(plugins/filter/networks.py cluster_address_lists), and the names each is reached by
(plugins/filter/ssh_trust.py hostbased_names)."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402

networks = in_tree.load("plugins/filter/networks.py")
ssh_trust = in_tree.load("plugins/filter/ssh_trust.py")

NETS = ["10.0.0.0/24", "10.0.1.0/24"]


def facts(*addresses, default=None, hostname=None):
    out = {"all_ipv4_addresses": list(addresses)}
    if default:
        out["default_ipv4"] = {"address": default}
    if hostname:
        out.update(hostname=hostname, fqdn=f"{hostname}.example.org")
    return out


class Addresses(unittest.TestCase):
    def test_the_cluster_address_first_then_every_other_inside_the_networks(self):
        hostvars = {"n1": {"ansible_host": "10.0.0.1"}}
        read = {"n1": facts("192.0.2.7", "10.0.0.1", "127.0.0.1", "10.0.1.1", default="192.0.2.7")}
        self.assertEqual(
            networks.cluster_address_lists(hostvars, ["n1"], NETS, read), {"n1": ["10.0.0.1", "10.0.1.1"]}
        )

    def test_a_pinned_address_leads_and_an_unread_host_keeps_its_last_facts(self):
        hostvars = {
            "n1": {"cluster_address": "10.0.1.1", "ansible_host": "10.0.0.1"},
            "n2": {"ansible_host": "10.0.0.2", "ansible_facts": facts("10.0.0.2", "10.0.1.2")},
            "n3": {"ansible_host": "192.0.2.3"},
        }
        got = networks.cluster_address_lists(hostvars, ["n1", "n2", "n3", "gone"], NETS, {"n1": facts()})
        self.assertEqual(
            got, {"n1": ["10.0.1.1", "10.0.0.1"], "n2": ["10.0.0.2", "10.0.1.2"], "n3": [], "gone": []}
        )
        # The cluster address is the one cluster_addresses gives.
        self.assertEqual(
            networks.cluster_addresses(hostvars, ["n1"], NETS, {"n1": facts()}), {"n1": "10.0.1.1"}
        )


class Names(unittest.TestCase):
    def test_every_name_once_inventory_name_first(self):
        addresses = {"n1": ["10.0.0.1", "10.0.1.1"], "n2": ["10.0.0.2"]}
        resolved = ["10.0.0.1        n1", "10.0.1.1      n1-ib0 n1-ib", "10.0.0.2 n2.example.org n2"]
        got = ssh_trust.hostbased_names(addresses, {"n1": facts(hostname="n1")}, resolved)
        self.assertEqual(
            got,
            {
                "n1": ["n1", "n1.example.org", "10.0.0.1", "10.0.1.1", "n1-ib0", "n1-ib"],
                "n2": ["n2", "10.0.0.2", "n2.example.org"],
            },
        )

    def test_no_address_no_name_but_its_own(self):
        self.assertEqual(ssh_trust.hostbased_names({"n1": []}, None, None), {"n1": ["n1"]})

    def test_kept_lines_of_an_unread_member_by_any_of_its_names(self):
        text = "n2-ib0 -root\nn2-ib0\n10.0.1.2\nn9\n"
        names = ssh_trust.hostbased_names({"n2": ["10.0.1.2"]}, {}, ["10.0.1.2 n2-ib0"])["n2"]
        self.assertEqual(ssh_trust.ssh_lines_naming(text, names), ["n2-ib0 -root", "n2-ib0", "10.0.1.2"])


if __name__ == "__main__":
    unittest.main()
