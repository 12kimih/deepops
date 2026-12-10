"""plugins/filter/warewulf.py: Warewulf's node registry from the inventory, its images."""

import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402

_ww = in_tree.load("plugins/filter/warewulf.py")

REF = "ghcr.io/warewulf/warewulf-rockylinux:9.9@sha256:" + "a" * 64


class Images(unittest.TestCase):
    def test_the_name_is_the_repository_and_the_tag(self):
        self.assertEqual(_ww.warewulf_image_name(REF), "rockylinux-9.9")
        self.assertEqual(_ww.warewulf_image_name(REF.replace(":9.9@", ":10.3@")), "rockylinux-10.3")

    def test_the_source_is_by_digest_alone(self):
        self.assertEqual(
            _ww.warewulf_image_source(REF), "docker://ghcr.io/warewulf/warewulf-rockylinux@sha256:" + "a" * 64
        )

    def test_a_reference_without_tag_and_digest_is_refused(self):
        for bad in ("ghcr.io/warewulf/warewulf-rockylinux:9", "ghcr.io/x@sha256:" + "a" * 64, "", REF + " "):
            with self.subTest(ref=bad), self.assertRaises(ValueError):
                _ww.warewulf_image_source(bad)

    def test_every_pinned_image_gives_a_name_warewulf_takes(self):
        defaults = yaml.safe_load((ROOT / "roles/warewulf/defaults/main.yml").read_text())
        platforms = yaml.safe_load((ROOT / "roles/platforms/vars/main.yml").read_text())["deepops_platforms"]
        for key, ref in defaults["warewulf_images"].items():
            with self.subTest(platform=key):
                self.assertIn(key, platforms)
                self.assertRegex(_ww.warewulf_image_name(ref), r"^[\w.:-]+$")


class Network(unittest.TestCase):
    def test_the_network_of_an_address(self):
        self.assertEqual(_ww.warewulf_network("10.0.2.7", "255.255.252.0"), "10.0.0.0")
        self.assertEqual(_ww.warewulf_network("192.0.2.1", "255.255.255.0"), "192.0.2.0")


HOSTVARS = {
    "n1": {"warewulf_hwaddr": "02:00:00:00:00:01", "ansible_host": "192.0.2.11"},
    "n2": {
        "warewulf_hwaddr": "02-00-00-00-00-0A",
        "warewulf_ipaddr": "192.0.2.12",
        "warewulf_netdev": "eth1",
    },
}


class Nodes(unittest.TestCase):
    def test_each_node_from_its_host_vars(self):
        nodes = _ww.warewulf_nodes(HOSTVARS, ["n1", "n2"], "nodes")
        self.assertEqual(
            nodes["n1"],
            {
                "profiles": ["default", "nodes"],
                "network devices": {"default": {"hwaddr": "02:00:00:00:00:01", "ipaddr": "192.0.2.11"}},
            },
        )
        # Lower case and colons, as wwctl --hwaddr stores it; the device where it differs.
        self.assertEqual(
            nodes["n2"]["network devices"]["default"],
            {"hwaddr": "02:00:00:00:00:0a", "ipaddr": "192.0.2.12", "device": "eth1"},
        )
        self.assertEqual(_ww.warewulf_hosts(nodes), ["192.0.2.11 n1", "192.0.2.12 n2"])

    def test_no_nodes(self):
        self.assertEqual(_ww.warewulf_nodes(HOSTVARS, [], "nodes"), {})
        self.assertEqual(_ww.warewulf_hosts({}), [])

    def test_a_node_without_its_mac_or_address_is_refused(self):
        for hv in ({"ansible_host": "192.0.2.1"}, {"warewulf_hwaddr": "02:00:00:00:00:01"},
                   {"warewulf_hwaddr": "zz", "ansible_host": "192.0.2.1"}):  # fmt: skip
            with self.subTest(hostvars=hv), self.assertRaises(ValueError):
                _ww.warewulf_nodes({"n": hv}, ["n"], "nodes")

    def test_two_nodes_never_share_an_address(self):
        same_mac = {"a": dict(HOSTVARS["n1"]), "b": {**HOSTVARS["n1"], "ansible_host": "192.0.2.99"}}
        same_ip = {
            "a": dict(HOSTVARS["n1"]),
            "b": {"warewulf_hwaddr": "02:00:00:00:00:09", "ansible_host": "192.0.2.11"},
        }
        for hv in (same_mac, same_ip):
            with self.assertRaisesRegex(ValueError, "same"):
                _ww.warewulf_nodes(hv, ["a", "b"], "nodes")


class Profile(unittest.TestCase):
    BASE = {"image": "rockylinux-9.9", "system_overlay": "sys", "runtime_overlay": "run"}

    def test_openhpcs_nodes_profile(self):
        profile = _ww.warewulf_profile_fields(
            {
                **self.BASE,
                "netdev": "eth0",
                "netmask": "255.255.255.0",
                "gateway": "192.0.2.254",
                "dns_servers": ["192.0.2.53", "192.0.2.54"],
                "slurmctld": "192.0.2.1",
            }  # fmt: skip
        )
        self.assertEqual(profile["image name"], "rockylinux-9.9")
        self.assertEqual(profile["system overlay"], ["sys", "localtime", "~ssh.host_keys"])
        self.assertEqual(profile["runtime overlay"], ["syncuser", "run", "ssh.host_keys"])
        self.assertEqual(
            profile["network devices"],
            {
                "default": {
                    "device": "eth0",
                    "netmask": "255.255.255.0",
                    "gateway": "192.0.2.254",
                    "tags": {"DNS1": "192.0.2.53", "DNS2": "192.0.2.54"},
                }
            },  # fmt: skip
        )
        self.assertEqual(profile["tags"], {"slurmctld": "192.0.2.1"})

    def test_unset_fields_are_left_out_and_the_sites_win(self):
        profile = _ww.warewulf_profile_fields(
            {**self.BASE, "extra": {"comment": "site", "ipxe template": "x"}}
        )
        self.assertNotIn("network devices", profile)
        self.assertNotIn("tags", profile)
        self.assertEqual(profile["comment"], "site")
        self.assertEqual(profile["ipxe template"], "x")


if __name__ == "__main__":
    unittest.main()
