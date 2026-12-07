"""cluster_tools.neighbour_metrics: strangers in the cluster's range, a host's address at
another MAC, and neighbours answered across interfaces, from `ip -j` replies (documentation
addresses only)."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import config  # noqa: E402
from cluster_tools import neighbour_metrics as nm  # noqa: E402

CFG = {
    "networks": ["10.9.0.0/16"],
    "hosts": {"10.9.1.1": "", "10.9.2.1": "aa:bb:cc:00:00:21"},
    "recent_seconds": 900,
}
ADDR = [
    {"ifname": "lo", "addr_info": [{"family": "inet", "local": "127.0.0.1", "prefixlen": 8, "scope": "host"}]},
    {"ifname": "pub0", "addr_info": [
        {"family": "inet", "local": "192.0.2.10", "prefixlen": 24, "scope": "global"},
        {"family": "inet", "local": "10.9.1.1", "prefixlen": 16, "scope": "global"},
        {"family": "inet6", "local": "fe80::1", "prefixlen": 64, "scope": "link"}]},
    {"ifname": "bmc0", "addr_info": [{"family": "inet", "local": "198.51.100.1", "prefixlen": 24, "scope": "global"}]},
]  # fmt: skip


def neigh(dst, dev, mac="aa:bb:cc:00:00:99", state="REACHABLE", updated=10):
    entry = {"dst": dst, "dev": dev, "state": [state], "updated": updated}
    if mac:
        entry["lladdr"] = mac
    return entry


def values(text, name):
    return [line for line in text.splitlines() if line.startswith(name + "{")]


class Neighbours(unittest.TestCase):
    def test_a_stranger_in_the_range_is_reported_a_host_is_not(self):
        text = nm.textfile(
            CFG, [neigh("10.9.2.1", "pub0", "aa:bb:cc:00:00:21"), neigh("10.9.7.7", "pub0")], ADDR, now=5
        )
        self.assertEqual(values(text, "ingress_policy_neighbour_unknown"),
                         ['ingress_policy_neighbour_unknown{interface="pub0",address="10.9.7.7",mac="aa:bb:cc:00:00:99"} 1'])  # fmt: skip
        self.assertEqual(values(text, "ingress_policy_neighbour_mac_mismatch"), [])
        self.assertIn("ingress_policy_neighbours_last_success_timestamp_seconds{} 5", text)

    def test_a_host_address_at_another_mac_is_reported_only_when_one_is_declared(self):
        text = nm.textfile(
            CFG, [neigh("10.9.2.1", "pub0", "AA:BB:CC:00:00:66"), neigh("10.9.1.1", "pub0")], ADDR
        )
        self.assertEqual(values(text, "ingress_policy_neighbour_mac_mismatch"),
                         ['ingress_policy_neighbour_mac_mismatch{interface="pub0",address="10.9.2.1",'
                          'mac="aa:bb:cc:00:00:66",declared_mac="aa:bb:cc:00:00:21"} 1'])  # fmt: skip

    def test_a_stale_entry_counts_only_while_it_is_recent(self):
        """A machine seen once kept a critical alert firing 21 hours later."""
        old = neigh("10.9.2.1", "pub0", state="STALE", updated=76244) | {"used": 76268, "confirmed": 76268}
        name = "ingress_policy_neighbour_mac_mismatch"
        self.assertEqual(values(nm.textfile(CFG, [old], ADDR), name), [])
        for now in (old | {"confirmed": 60}, old | {"updated": 60}, old | {"state": ["REACHABLE"]}):
            self.assertEqual(len(values(nm.textfile(CFG, [now], ADDR), name)), 1, now)

    def test_a_recent_neighbour_of_another_interfaces_network_was_answered_across(self):
        entries = [neigh("198.51.100.7", "pub0"), neigh("198.51.100.8", "pub0", updated=5000),
                   neigh("198.51.100.9", "bmc0"), neigh("203.0.113.5", "pub0")]  # fmt: skip
        self.assertEqual(values(nm.textfile(CFG, entries, ADDR), "ingress_policy_neighbour_off_interface"),
                         ['ingress_policy_neighbour_off_interface{interface="pub0",address="198.51.100.7",'
                          'network_interface="bmc0"} 1'])  # fmt: skip

    def test_entries_without_a_mac_are_left_out(self):
        entries = [
            neigh("10.9.7.7", "pub0", mac=None, state="INCOMPLETE"),
            neigh("10.9.7.8", "pub0", state="FAILED"),
        ]
        self.assertEqual(values(nm.textfile(CFG, entries, ADDR), "ingress_policy_neighbour_unknown"), [])


class Config(unittest.TestCase):
    def write(self, cfg):
        f = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        json.dump(cfg, f)
        f.close()
        self.addCleanup(Path(f.name).unlink)
        return f.name

    def test_the_config_role_writes_is_read(self):
        self.assertEqual(nm.load_config(self.write(CFG))["recent_seconds"], 900)

    def test_a_bad_address_or_network_is_refused(self):
        for bad in (
            {**CFG, "networks": ["nope"]},
            {**CFG, "hosts": {"x": ""}},
            {k: v for k, v in CFG.items() if k != "hosts"},
        ):
            with self.subTest(bad=bad), self.assertRaises(config.ConfigError):
                nm.load_config(self.write(bad))


if __name__ == "__main__":
    unittest.main()
