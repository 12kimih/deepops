"""roles/egress_policy, roles/ingress_policy and roles/dns_resolver: their filters and
what they render.

The rulesets are checked by `nft -c` and the resolver configuration by
`unbound-checkconf` when the roles write them (validate); here the rendering is
checked without a kernel: the internal networks split by address family, users' DNS
kept to the local resolver, the node-wide SSH bucket by host role, inbound filtering
only in the ingress table (one table per direction, each replacing only itself), SSH
multiplexing only where ~/.ssh is writable, and the resolver's blocked names. Container publishes in the roles must bind an address, or
Docker forwards them past the input filter.
"""

import base64
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import jinja2
import jinja2.nativetypes
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from platform_images import PLATFORMS  # noqa: E402
from repo_scan import tracked  # noqa: E402

ROLE = ROOT / "roles" / "egress_policy"
INGRESS = ROOT / "roles" / "ingress_policy"
NAT = ROOT / "roles" / "nat_gateway"
RESOLVER = ROOT / "roles" / "dns_resolver"
spec = importlib.util.spec_from_file_location("networks", ROOT / "plugins" / "filter" / "networks.py")
networks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(networks)
spec = importlib.util.spec_from_file_location("nft_table", ROOT / "plugins" / "filter" / "nft_table.py")
nft_table = importlib.util.module_from_spec(spec)
spec.loader.exec_module(nft_table)
spec = importlib.util.spec_from_file_location("bmc", ROOT / "plugins" / "filter" / "bmc.py")
bmc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bmc)
spec = importlib.util.spec_from_file_location("machines", ROOT / "plugins" / "filter" / "machines.py")
machines = importlib.util.module_from_spec(spec)
spec.loader.exec_module(machines)
spec = importlib.util.spec_from_file_location("people", ROOT / "plugins" / "filter" / "people.py")
people = importlib.util.module_from_spec(spec)
spec.loader.exec_module(people)
spec = importlib.util.spec_from_file_location("platforms", ROOT / "plugins" / "filter" / "platforms.py")
platforms = importlib.util.module_from_spec(spec)
spec.loader.exec_module(platforms)


NETWORK = ROOT / "roles" / "network_defaults"


def load(role):
    """The role's defaults and vars over the shared network defaults it depends on."""
    return {
        **yaml.safe_load((NETWORK / "defaults" / "main.yml").read_text()),
        **{  # the range of a person's UIDs, which egress_policy_restricted_uids reads
            key: value
            for key, value in yaml.safe_load(
                (NETWORK.parent / "people_defaults" / "defaults" / "main.yml").read_text()
            ).items()
            if key in ("people_uid_min", "people_uid_max")
        },
        # deepops' service accounts' UIDs (roles/system_accounts system_account_uids)
        "system_account_uids": sorted(
            {
                int(account["uid"])
                for account in yaml.safe_load(
                    (NETWORK.parent / "system_accounts" / "defaults" / "main.yml").read_text()
                )["system_accounts_declared"].values()
            }
        ),
        **yaml.safe_load((role / "defaults" / "main.yml").read_text()),
        **yaml.safe_load((role / "vars" / "main.yml").read_text()),
    }


def render(role, name, host="n1", groups=None, **overrides):
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(role / "templates"), trim_blocks=True)
    env.filters.update(networks.FilterModule().filters())
    env.filters.update(nft_table.FilterModule().filters())
    env.filters.update(bmc.FilterModule().filters())
    env.filters.update(machines.FilterModule().filters())
    env.filters.update(people.FilterModule().filters())
    env.filters.update(platforms.FilterModule().filters())
    env.filters["to_json"] = json.dumps
    env.filters["comment"] = lambda text: "# " + text
    env.filters["regex_escape"] = re.escape
    env.filters["regex_replace"] = lambda text, pattern, repl="": re.sub(pattern, repl, text)
    env.filters["regex_findall"] = lambda text, pattern: re.findall(pattern, text)
    env.filters["combine"] = lambda *dicts: {k: v for d in dicts for k, v in d.items()}
    env.filters["zip"] = lambda *seqs: list(zip(*seqs))
    env.filters["bool"] = lambda value: str(value).lower() in ("true", "yes", "1", "on")
    env.tests["search"] = lambda value, pattern: re.search(pattern, str(value)) is not None
    env.filters["extract"] = lambda key, container: container[key]
    values = {
        **load(role),
        "ansible_managed": "managed",
        "node_exporter_prom_dir": "/run/prometheus",
        "people": {},
        "egress_policy_accounts": {"ansible_facts": {"getent_passwd": {}}},
    }
    values["ansible_facts"] = {"os_family": "Debian"}
    values["deepops_platforms"] = PLATFORMS
    values.update(inventory_hostname=host, groups=groups or {"slurm-login": ["login1"]})
    nets = ["192.0.2.0/24", "198.51.100.7", "2001:db8::/32"]
    values.update(cluster_networks=nets)
    values.update(overrides)
    # Role defaults that refer to other values, typed as Ansible types them (a list stays
    # a list).
    native = jinja2.nativetypes.NativeEnvironment()
    native.filters, native.tests = env.filters, env.tests
    for key, value in values.items():
        if isinstance(value, str) and "{{" in value:
            values[key] = native.from_string(value).render(**values)
        elif isinstance(value, list):
            values[key] = [env.from_string(v).render(**values) if isinstance(v, str) else v for v in value]
    return env.get_template(name).render(**values)


class Filters(unittest.TestCase):
    def test_networks(self):
        nets = ["192.0.2.0/24", "198.51.100.7", "2001:db8::1/32", "not-a-net", "10.0.0.0/33"]
        self.assertEqual(networks.networks_invalid(nets), ["not-a-net", "10.0.0.0/33"])
        self.assertEqual(networks.networks_of_version(nets, 4), ["192.0.2.0/24", "198.51.100.7/32"])
        self.assertEqual(networks.networks_of_version(nets, 6), ["2001:db8::/32"])
        self.assertTrue(networks.ip_in_networks("192.0.2.9", nets))
        self.assertFalse(networks.ip_in_networks("203.0.113.1", nets))
        self.assertFalse(networks.ip_in_networks("garbage", nets))

    def test_securenets_and_addresses_in_networks(self):
        self.assertEqual(
            networks.networks_netmask(["10.0.0.0/16", "2001:db8::/32"]), ["255.255.0.0 10.0.0.0"]
        )
        self.assertEqual(networks.addresses_in_networks(["203.0.113.5", "10.0.1.2", "10.0.1.3"], ["10.0.0.0/16"]),
                         ["10.0.1.2", "10.0.1.3"])  # fmt: skip

    def test_a_host_on_two_networks_is_known_by_the_first_named(self):
        """Whatever order its facts list its addresses in: one host of 31 was reached over
        IPoIB, from where the bot's key was not allowed (2026-12-26)."""
        ethernet, ipoib = "10.0.1.7", "10.0.9.7"
        for listed in ([ethernet, ipoib], [ipoib, ethernet]):
            for default in ({}, {"address": ipoib}, {"address": "192.0.2.7"}):
                facts = {"all_ipv4_addresses": listed, "default_ipv4": default}
                with self.subTest(listed=listed, default=default):
                    for nets, want in (
                        (["10.0.1.0/24", "10.0.9.0/24"], ethernet),
                        (["10.0.9.0/24", "10.0.1.0/24"], ipoib),
                    ):
                        got = networks.cluster_addresses({"h": {"ansible_facts": facts}}, ["h"], nets)
                        self.assertEqual(got, {"h": want})

    def test_cluster_addresses(self):
        nets = ["10.0.0.0/16"]
        hostvars = {
            # The default route's address first when it is inside the networks...
            "a": {"ansible_facts": {"default_ipv4": {"address": "10.0.0.1"}, "all_ipv4_addresses": ["10.0.9.9"]}},
            # ...else the first inside them; a public default route is passed over.
            "b": {"ansible_facts": {"default_ipv4": {"address": "203.0.113.2"},
                                    "all_ipv4_addresses": ["203.0.113.2", "10.0.0.2"]}},
            # The inventory's cluster_address wins over the facts.
            "c": {"cluster_address": "10.0.5.5", "ansible_facts": {"all_ipv4_addresses": ["10.0.0.3"]}},
            "d": {"ansible_facts": {"all_ipv4_addresses": ["203.0.113.4"]}},
            "e": {},
        }  # fmt: skip
        self.assertEqual(
            networks.cluster_addresses(hostvars, ["a", "b", "c", "d", "e", "gone"], nets),
            {"a": "10.0.0.1", "b": "10.0.0.2", "c": "10.0.5.5", "d": "", "e": "", "gone": ""},
        )

    def test_inventory_addresses_never_come_from_facts(self):
        nets = ["10.0.0.0/16"]
        hostvars = {
            "a": {"ansible_host": "10.0.0.1", "cluster_mac": "AA:BB:CC:DD:EE:01"},
            # A pinned cluster_address wins over ansible_host; facts are never read.
            "b": {"ansible_host": "b.example", "cluster_address": "10.0.0.2",
                  "ansible_facts": {"all_ipv4_addresses": ["10.0.9.9"]}},
            # A public ansible_host and only facts inside the networks: no address.
            "c": {"ansible_host": "203.0.113.3", "ansible_facts": {"all_ipv4_addresses": ["10.0.0.3"]}},
            # A Warewulf node known by its name: the address Warewulf boots it with.
            "w": {"ansible_host": "w.example", "warewulf_node_ipaddr": "10.0.0.4"},
        }  # fmt: skip
        self.assertEqual(networks.inventory_cluster_addresses(hostvars, ["a", "b", "c", "w", "gone"], nets),
                         {"a": "10.0.0.1", "b": "10.0.0.2", "c": "", "w": "10.0.0.4", "gone": ""})  # fmt: skip
        self.assertEqual(networks.inventory_cluster_macs(hostvars, ["a", "b", "c"], nets),
                         {"10.0.0.1": "aa:bb:cc:dd:ee:01", "10.0.0.2": ""})  # fmt: skip

    def test_every_address_of_the_inventorys_hosts(self):
        """The inventory's addresses always, the facts' added (those read in this run over
        the host's own); never loopback or link-local, never a name."""
        nets = ["10.0.0.0/16"]
        hostvars = {
            "a": {"ansible_host": "10.0.0.1", "ansible_facts": {
                "all_ipv4_addresses": ["10.0.0.1", "203.0.113.1", "127.0.0.1", "169.254.0.1"],
                "all_ipv6_addresses": ["fe80::1", "2001:db8::1", "::1"]}},
            "b": {"ansible_host": "b.example", "cluster_address": "10.0.0.2",
                  "ansible_facts": {"all_ipv4_addresses": ["198.51.100.2"]}},
            "c": {"ansible_host": "203.0.113.3"},
        }  # fmt: skip
        self.assertEqual(networks.inventory_host_addresses(hostvars, ["a", "b", "c", "gone"], nets),
                         ["10.0.0.1", "10.0.0.2", "198.51.100.2", "203.0.113.1", "203.0.113.3", "2001:db8::1"])  # fmt: skip
        read = {"b": {"all_ipv4_addresses": ["198.51.100.9"]}, "a": "a command's output"}
        self.assertEqual(networks.inventory_host_addresses(hostvars, ["a", "b"], nets, read),
                         ["10.0.0.1", "10.0.0.2", "198.51.100.9", "203.0.113.1", "2001:db8::1"])  # fmt: skip

    def test_a_warewulf_nodes_boot_mac_is_its_declared_one_where_it_holds_the_address(self):
        nets = ["10.0.0.0/16"]
        hostvars = {
            # Booted by the interface holding its cluster address: Warewulf's MAC.
            "n1": {"ansible_host": "n1.example", "warewulf_node_ipaddr": "10.0.0.11",
                   "cluster_address": "10.0.0.11", "warewulf_hwaddr": "AA-BB-CC-DD-EE-11"},
            # Its own cluster_mac wins.
            "n2": {"ansible_host": "10.0.0.12", "warewulf_hwaddr": "aa:bb:cc:dd:ee:12",
                   "cluster_mac": "aa:bb:cc:dd:ee:99"},
            # Booted by another interface than the one holding the address: none declared.
            "n3": {"ansible_host": "10.0.0.13", "warewulf_node_ipaddr": "10.1.0.13",
                   "warewulf_hwaddr": "aa:bb:cc:dd:ee:13"},
        }  # fmt: skip
        self.assertEqual(networks.inventory_cluster_macs(hostvars, ["n1", "n2", "n3"], nets),
                         {"10.0.0.11": "aa:bb:cc:dd:ee:11", "10.0.0.12": "aa:bb:cc:dd:ee:99",
                          "10.0.0.13": ""})  # fmt: skip
        problems = networks.cluster_mac_problems(hostvars, ["n1", "n2", "n3"], nets, {})
        self.assertEqual([p.split(":")[0] for p in problems], ["n3"])

    def test_mac_binding_is_refused_where_it_would_cut_a_host_off(self):
        nets = ["10.0.0.0/16"]

        def host(address, declared, real, secondary=False):
            iface = {"device": "eth0", "macaddress": real}
            iface.update(
                {"ipv4_secondaries": [{"address": address}]} if secondary else {"ipv4": {"address": address}}
            )
            return {
                "ansible_host": address,
                "cluster_mac": declared,
                "ansible_facts": {"interfaces": ["eth0"], "eth0": iface},
            }

        good = {"a": host("10.0.0.1", "aa:bb:cc:dd:ee:01", "aa:bb:cc:dd:ee:01"),
                "b": host("10.0.0.2", "AA:BB:CC:DD:EE:02", "aa:bb:cc:dd:ee:02", secondary=True)}  # fmt: skip

        def read(hosts):
            """The facts of HOSTS as read in this run (roles/peer_read)."""
            return {h: hosts[h]["ansible_facts"] for h in hosts if "ansible_facts" in hosts[h]}

        self.assertEqual(networks.cluster_mac_problems(good, ["a", "b"], nets, read(good)), [])
        bad = {**good,
               "c": host("10.0.0.3", "aa:bb:cc:dd:ee:03", "aa:bb:cc:dd:ee:99"),
               "d": host("10.0.0.4", "", "aa:bb:cc:dd:ee:04"),
               "e": {"ansible_host": "10.0.0.5", "cluster_mac": "aa:bb:cc:dd:ee:05"},
               "f": {"ansible_host": "f.example", "cluster_mac": "aa:bb:cc:dd:ee:06"}}  # fmt: skip
        problems = networks.cluster_mac_problems(bad, ["a", "b", "c", "d", "e", "f"], nets, read(bad))
        # e could not be read: not compared (the caller warns and keeps its declared binding)
        self.assertEqual([p.split(":")[0] for p in problems], ["c", "d", "f"])
        self.assertIn("10.0.0.3 is on MAC aa:bb:cc:dd:ee:99, cluster_mac says aa:bb:cc:dd:ee:03", problems[0])
        # Only this run's facts count: a cached copy in hostvars that still shows the old
        # card is never compared.
        stale = {**good, "a": host("10.0.0.1", "aa:bb:cc:dd:ee:01", "aa:bb:cc:dd:ee:01")}
        now = read(good)
        now["a"] = host("10.0.0.1", "aa:bb:cc:dd:ee:01", "aa:bb:cc:dd:ee:77")["ansible_facts"]
        self.assertEqual(len(networks.cluster_mac_problems(stale, ["a", "b"], nets, now)), 1)

    def test_only_the_addresses_on_the_hosts_own_links_are_bound(self):
        """Two subnets of the cluster joined by a router: a packet from the other one
        carries the router's MAC, so binding its hosts' addresses dropped them all, and
        their sessions were not counted as cut."""
        nets = ["10.0.0.0/16"]
        hostvars = {"a1": {"ansible_host": "10.0.1.1", "cluster_mac": "aa:bb:cc:00:01:01"},
                    "a2": {"ansible_host": "10.0.1.2", "cluster_mac": "aa:bb:cc:00:01:02"},
                    "b1": {"ansible_host": "10.0.2.1", "cluster_mac": "aa:bb:cc:00:02:01"}}  # fmt: skip
        facts_a1 = {"interfaces": ["lo", "eth-0"],
                    "lo": {"ipv4": {"address": "127.0.0.1", "netmask": "255.0.0.0"}},
                    "eth_0": {"ipv4": {"address": "10.0.1.1", "netmask": "255.255.255.0"},
                              "ipv4_secondaries": [{"address": "10.0.3.1", "netmask": "255.255.255.128"}],
                              "ipv6": [{"address": "fe80::1", "prefix": "64"}]}}  # fmt: skip
        on_link = networks.host_networks(facts_a1)
        self.assertEqual(on_link, ["10.0.1.0/24", "10.0.3.0/25", "127.0.0.0/8", "fe80::/64"])
        bound = networks.inventory_cluster_macs(hostvars, ["a1", "a2", "b1"], nets, on_link)
        self.assertEqual(bound, {"10.0.1.1": "aa:bb:cc:00:01:01", "10.0.1.2": "aa:bb:cc:00:01:02"})
        # Without ON_LINK every address, as the neighbour metrics read them.
        self.assertEqual(len(networks.inventory_cluster_macs(hostvars, ["a1", "a2", "b1"], nets)), 3)
        # b1's session arrives through the router: trusted by its address, not cut.
        router = "session op 10.0.2.1 22 eth-0 aa:bb:cc:ff:ff:ff"
        self.assertEqual(networks.ssh_sessions_cut([router], nets, bound, [], []), [])
        self.assertEqual(networks.host_networks({}), [])

    def test_ports_outside_an_open_set(self):
        self.assertEqual(networks.ports_outside([22, 2222, 60005], [22, "60000-60010"]), [2222])
        self.assertEqual(networks.ports_outside([22], []), [22])

    def test_ssh_sessions_cut(self):
        nets, bound = ["10.0.0.0/16"], {"10.0.2.1": "aa:bb:cc:00:00:01"}
        lines = [
            "ansible - 10.0.1.1 22 lo -",  # the controller to itself: loopback
            "session - 10.0.2.1 22 eth0 aa:bb:cc:00:00:01",  # a cluster host with its card
            "session - 10.0.2.1 22 eth0 de:ad:be:ef:00:01",  # its address, another card: cut
            "session - 10.0.9.9 22 eth0 -",  # in the networks, not bound
            "session op 192.0.2.7 2222 eth0 -",  # outside, to an open port
            "session op,kim 192.0.2.7 22 eth0 -",  # outside, to a closed port: cut
            "session kim 192.0.2.8 22 tailscale0 -",  # a trusted interface
            "session kim 192.0.2.9 22 eth0 -",  # somebody else's: cut
            # A bound address whose MAC is not known: the drop takes every MAC but the
            # declared one, so it is cut (it passed before).
            "session - 10.0.2.1 22 eth0 -",
        ]
        cut = networks.ssh_sessions_cut(lines, nets, bound, [2222], ["tailscale0"])
        self.assertEqual(cut, [lines[2], lines[5], lines[7], lines[8]])
        self.assertEqual(networks.ssh_sessions_of(cut, ["op"]), [lines[5]])
        self.assertEqual(
            networks.ssh_sessions_of(["ansible - 192.0.2.7 22 eth0 -"], ["op"]),
            ["ansible - 192.0.2.7 22 eth0 -"],
        )

    def test_ports(self):
        self.assertTrue(networks.port_in_ports("22", [22]))
        self.assertTrue(networks.port_in_ports(60005, [22, "60000-60010"]))
        self.assertFalse(networks.port_in_ports(2222, [22, "60000-60010"]))


class Ruleset(unittest.TestCase):
    def nft(self, **overrides):
        return render(ROLE, "egress-policy.nft.j2", **overrides)

    def test_only_the_deployers_are_exempt_by_default(self):
        """The ladder user < admin < deployer; the egress limits leave
        out the deployers alone."""
        roster = {"ann": {"uid": 2001, "roles": ["admin"]}, "dee": {"uid": 2002, "roles": ["admin", "deployer"]},
                  "uma": {"uid": 2003}}  # fmt: skip
        self.assertIn("set exempt_uids { typeof meta skuid; elements = { 2002 }; }", self.nft(people=roster))

    def test_internal_networks_by_family_and_exempt_uids_sorted(self):
        text = self.nft(egress_policy_exempt_uids=[1003, "1001", 1003])
        self.assertIn("elements = { 192.0.2.0/24, 198.51.100.7/32 };", text)
        self.assertIn("elements = { 2001:db8::/32 };", text)
        self.assertIn("set exempt_uids { typeof meta skuid; elements = { 1001, 1003 }; }", text)
        self.assertIn("meta skuid { 1000-60000, 65536-4294967294 } jump user", text)

    def test_users_never_reach_the_bmc_networks_administrators_do(self):
        hostvars = {"m": {"bmc_mgmt_address": "198.51.100.1/24", "bmc_ipaddr": "198.51.100.10"},
                    "n": {"bmc_ipaddr": "203.0.113.7"}, "o": {}}  # fmt: skip
        self.assertEqual(
            bmc.bmc_networks(hostvars, ["m", "n", "o", "gone"]), ["198.51.100.0/24", "203.0.113.7/32"]
        )
        text = self.nft(hostvars=hostvars, groups={"all": ["m", "n", "o"], "slurm-login": []})
        self.assertIn(
            "set denied4 { type ipv4_addr; flags interval; auto-merge; elements = { 198.51.100.0/24, 203.0.113.7/32 }; }",
            text,
        )
        user = text[text.index("chain user") :]
        # After replies, before the cluster's networks and every allowed port.
        self.assertLess(
            user.index("ct state established,related accept"),
            user.index("ip daddr @denied4 jump denied_reject"),
        )
        self.assertLess(
            user.index("ip daddr @denied4 jump denied_reject"), user.index("ip daddr @internal4 accept")
        )
        self.assertIn("chain denied_reject", text)
        # Administrators are accepted in the output chain before the user chain.
        output = text[text.index("chain output") : text.index("chain user")]
        self.assertLess(output.index("meta skuid @exempt_uids accept"), output.index("jump user"))
        # deepops' service accounts too, whatever their number (2026-12-15: slurm's 22078
        # lies in a person's range).
        self.assertLess(output.index("meta skuid @service_uids accept"), output.index("jump user"))
        self.assertRegex(text, r"set service_uids \{ typeof meta skuid; elements = \{ [^}]*\b22078\b")
        # No BMC in the inventory: no rule and no reason.
        self.assertNotIn("denied", self.nft())

    def test_web_free_mail_never_every_other_tcp_port_limited(self):
        """Outbound TCP to any port; web with no limit, 25 never, every
        other port (SSH among them, on any port) through the new-connection buckets."""
        user = self.nft()[self.nft().index("chain user") :]
        self.assertLess(
            user.index("tcp dport { 25 } jump port_reject"), user.index("tcp dport { 80, 443 } accept")
        )
        self.assertLess(
            user.index("tcp dport { 80, 443 } accept"), user.index("meta l4proto tcp jump connection")
        )
        self.assertLess(user.index("meta l4proto tcp jump connection"), user.index("jump port_reject\n\t}"))
        self.assertNotIn("tcp dport { 22 }", user)
        self.assertIn("chain connection {", user)
        self.assertNotIn("dport { 25 }", self.nft(egress_policy_denied_tcp_ports=[]))

    def test_web_ntp_and_ping_but_not_quic(self):
        text = self.nft()
        self.assertIn("tcp dport { 80, 443 } accept", text)
        self.assertIn("udp dport { 123, 3478, 41641 } accept", text)
        self.assertIn("udp dport { 123 } accept", self.nft(egress_policy_allowed_udp_ports=[123]))
        self.assertIn("icmp type echo-request accept", text)
        self.assertNotIn("icmp type echo-request", self.nft(egress_policy_allow_ping=False))

    def test_dns_only_to_the_local_resolver_even_internal_ones(self):
        text = self.nft()
        dns = text.index("th dport { 53, 853 } jump dns_reject")
        self.assertLess(dns, text.index("ip daddr @internal4 accept"))
        self.assertNotIn("jump dns_reject", self.nft(egress_policy_dns_local_only=False))

    def test_public_resolvers_are_closed_on_every_port(self):
        """DNS over HTTPS is web traffic by its port: the addresses that answer it are refused."""
        text = self.nft(egress_policy_dns_addresses=["8.8.8.8", "2620:fe::fe"])
        self.assertIn(
            "set dns4 { type ipv4_addr; flags interval; auto-merge; elements = { 8.8.8.8/32 }; }", text
        )
        self.assertLess(
            text.index("ip daddr @dns4 jump dns_reject"), text.index("tcp dport { 80, 443 } accept")
        )
        self.assertNotIn("@dns4", self.nft(egress_policy_dns_local_only=False))

    def test_the_sinkhole_comes_before_every_exemption(self):
        text = self.nft()
        self.assertLess(
            text.index("ip daddr 192.0.2.53 jump tunnel_reject"), text.index("meta skuid @exempt_uids accept")
        )

    def test_the_node_connection_bucket_is_generous_on_login_nodes(self):
        self.assertIn("limit rate over 20/minute burst 30 packets", self.nft())
        self.assertIn(
            "limit rate over 60/minute burst 120 packets jump connection_node_reject", self.nft(host="n1")
        )
        self.assertIn(
            "limit rate over 600/minute burst 1200 packets jump connection_node_reject",
            self.nft(host="login1"),
        )

    def test_no_inbound_chain(self):
        self.assertNotIn("hook input", self.nft())

    def test_audit_counts_where_reject_rejects(self):
        """A week of what the limits would stop before they stop it. Every
        place reject mode rejects, audit mode counts per user, protocol and port, and lets
        the packet through; nothing else in the table differs."""
        reject, audit = self.nft(), self.nft(egress_policy_mode="audit")
        reasons = ["tunnel", "port", "connection_user", "connection_node", "dns"]
        for reason in reasons:
            self.assertIn(f'counter name "rejected_{reason}" reject with icmpx admin-prohibited', reject)
            self.assertIn(f"set audit_{reason} {{ typeof meta skuid . meta l4proto . th dport; size 65535;"
                          " flags dynamic,timeout; timeout 7d; }", audit)  # fmt: skip
            self.assertIn(
                f"update @audit_{reason} {{ meta skuid . meta l4proto . th dport counter }} accept", audit
            )
            self.assertIn(f"update @audit_{reason} {{ meta skuid . meta l4proto . 0 counter }} accept", audit)
        self.assertNotIn("reject with", audit)
        self.assertNotIn("audit_", reject)

    def test_a_refusal_is_logged_at_the_level_the_site_sets(self):
        """2026-12-06: nft logs at warn unless told, so each refused connection counted
        among the login node's warnings. The level is the role's setting (info), in
        nft's own order of a log statement's parts: prefix, level, flags."""
        for mode, word in (("reject", ""), ("audit", "audit ")):
            text = self.nft(egress_policy_mode=mode)
            for reason in ("tunnel", "port", "connection user", "connection node", "dns"):
                self.assertIn(f'log prefix "egress-policy {word}{reason}: " level info flags skuid\n', text)
        self.assertIn(" level notice flags skuid\n", self.nft(egress_policy_log_level="notice"))
        self.assertEqual(self.nft().count(" log prefix "), self.nft().count(" level info flags skuid"))

    def test_reject_mode_keeps_who_it_refuses(self):
        """The alert on rejected outbound SSH named no one. Before the
        reject, each reason's chain counts the packet's user in a set that lets go of them
        10 minutes after their last rejection: who is refused now, and no address kept."""
        reject, audit = self.nft(), self.nft(egress_policy_mode="audit")
        for reason in ("tunnel", "port", "connection_user", "connection_node", "dns"):
            self.assertIn(f"set rejected_by_{reason} {{ typeof meta skuid; size 65535;"
                          " flags dynamic,timeout; timeout 10m; }", reject)  # fmt: skip
            self.assertRegex(reject, rf"(?m)^\t\tupdate @rejected_by_{reason} {{ meta skuid counter }}\n"
                             rf'\t\tcounter name "rejected_{reason}" reject')  # fmt: skip
        self.assertNotIn("rejected_by_", audit)

        def rules(text):
            chains = text[text.index("chain output") : text.index("chain tunnel_reject")]
            return [line for line in chains.splitlines() if line.strip()]

        self.assertEqual(rules(reject), rules(audit), "only the refusing chains differ")
        self.assertNotIn(
            "dns_reject", self.nft(egress_policy_mode="audit", egress_policy_dns_local_only=False)
        )


class Ingress(unittest.TestCase):
    # The rendering host's own link: 192.0.2.0/24 (cluster_networks also holds
    # 198.51.100.7, reached through a router).
    FACTS = {"interfaces": ["eth0"], "eth0": {"ipv4": {"address": "192.0.2.9", "netmask": "255.255.255.0"}}}

    def nft(self, **overrides):
        return render(INGRESS, "ingress-policy.nft.j2", **overrides)

    def test_cluster_networks_ports_and_trusted_interfaces_get_in(self):
        text = self.nft(
            ingress_policy_tcp_ports=[22, "60000-60010"], ingress_policy_trusted_interfaces=["wg0"]
        )
        self.assertIn("type filter hook input priority filter; policy drop;", text)
        self.assertIn("elements = { 192.0.2.0/24, 198.51.100.7/32 };", text)
        self.assertIn("elements = { 2001:db8::/32 };", text)
        self.assertIn("elements = { 22, 60000-60010 };", text)
        self.assertIn('iifname { "wg0" } accept', text)
        self.assertNotIn("iifname", self.nft())
        self.assertNotIn("hook output", text)

    def test_a_port_may_be_open_to_named_sources_alone(self):
        text = self.nft(ingress_policy_tcp_ports=[22],
                        ingress_policy_tcp_ports_from={5901: ["203.0.113.7", "2001:db8:1::/64"]})  # fmt: skip
        self.assertIn("ip saddr { 203.0.113.7/32 } tcp dport 5901 accept", text)
        self.assertIn("ip6 saddr { 2001:db8:1::/64 } tcp dport 5901 accept", text)
        self.assertIn("elements = { 22 };", text, "and to nobody else")
        self.assertNotIn("5901", self.nft())

    def test_a_last_resort_door_is_opened_and_metered_from_its_one_setting(self):
        """sshd_door_port (roles/network_defaults) is the port sshd listens on and the
        port this table opens and meters: one setting, read by both roles."""
        text = self.nft(ingress_policy_tcp_ports=[], sshd_ports=[22], sshd_door_port=2222)
        self.assertIn(
            "set inbound_tcp { type inet_service; flags interval; auto-merge; elements = { 2222 }; }", text
        )
        self.assertIn("tcp dport { 22, 2222 } ct state new update @ssh_new4", text)
        off = self.nft(ingress_policy_tcp_ports=[], sshd_ports=[22], sshd_door_port=0)
        self.assertNotIn("2222", off)
        self.assertIn("tcp dport { 22 } ct state new update @ssh_new4", off)

    def test_the_trusted_sources_may_be_the_inventory_hosts_alone(self):
        text = self.nft(ingress_policy_internal_sources=["192.0.2.7", "192.0.2.8"])
        self.assertIn(
            "set internal4 { type ipv4_addr; flags interval; auto-merge; elements = { 192.0.2.7/32, 192.0.2.8/32 }; }",
            text,
        )
        self.assertIn("set internal6 { type ipv6_addr; flags interval; auto-merge; }", text)

    def test_without_mac_binding_none_is_bound_and_no_interface_guarded(self):
        text = self.nft(ingress_policy_mac_binding=False)
        for absent in ("bound4", "dropped_forward", "dropped_mac", "table arp ingress_policy {\n"):
            self.assertNotIn(absent, text)

    def test_a_published_port_is_judged_by_the_rules_of_the_ports_the_host_serves(self):
        """docker run -p opened a port to everyone, whatever this policy said (to 2026-12-28)."""
        text = self.nft(ingress_policy_tcp_ports=[22], ingress_policy_udp_ports=[443], ingress_policy_mac_binding=True,
                        ingress_policy_tcp_ports_from={5901: ["203.0.113.7", "2001:db8:1::/64"]},
                        ingress_policy_trusted_interfaces=["wg0"], ansible_facts=self.FACTS)  # fmt: skip

        def chain(name):
            body = text[text.index(f"\tchain {name} {{") :]
            return [line.strip() for line in body[: body.index("\n\t}\n")].splitlines()[1:]]

        def accepts(name):
            return [r for r in chain(name) if r.endswith(" accept") and "iifkind" not in r]

        self.assertIn("ct state new ct status dnat jump published", chain("forward"))
        both = [
            r for r in accepts("input") if re.search(r"dport|@internal|iifname", r) and "udp sport" not in r
        ]
        asked = [r.replace("tcp dport", "meta l4proto tcp ct original proto-dst")
                  .replace("udp dport", "meta l4proto udp ct original proto-dst") for r in both]  # fmt: skip
        self.assertEqual(len(both), 7)
        self.assertEqual(accepts("published"), asked)
        self.assertEqual(chain("published")[-1], 'counter name "dropped_published" drop')
        self.assertTrue(any('"dropped_mac" drop' in r for r in chain("published")))
        self.assertFalse(
            any(re.search(r"\b(tcp|udp) dport", r) for r in chain("published")), "the container's port"
        )

    def test_the_host_s_own_containers_reach_a_published_port_by_its_address(self):
        nic, veth = {"device": "eno1", "pciid": "0000:01:00.0", "type": "ether"}, {"type": "ether"}
        facts = {"interfaces": ["eno1", "veth0a", "docker0", "br-ab12", "br_lan", "br1.7"], "eno1": nic, "veth0a": veth,
                 "docker0": {"type": "bridge", "interfaces": ["veth0a"]}, "br_ab12": {"type": "bridge", "interfaces": []},
                 "br_lan": {"type": "bridge", "interfaces": ["eno1"]}, "br1_7": {"type": "bridge", "interfaces": []},
                 "default_ipv4": {"interface": "br1.7"}}  # fmt: skip
        self.assertEqual(networks.host_bridges(facts), {"known": True, "outside": ["br1.7", "br_lan"]})
        self.assertIn(
            'meta iifkind "bridge" iifname != { "br1.7", "br_lan" } accept', self.nft(ansible_facts=facts)
        )
        self.assertIn('meta iifkind "bridge" accept', self.nft(ansible_facts=self.FACTS))
        self.assertNotIn(
            "iifkind", self.nft(ansible_facts=facts, deepops_image_build=True), "not known there"
        )

    def test_the_published_ports_a_first_run_closes_are_named(self):
        lines = ["web 0.0.0.0:8080->80/tcp, [::]:8080->80/tcp", "own 127.0.0.1:5000->5000/tcp, [::1]:5000->5000/tcp",
                 "range 192.0.2.9:7000-7002->7000-7002/tcp, 0.0.0.0:53->53/udp", "none 80/tcp", "off "]  # fmt: skip
        closed = networks.published_ports_closed(lines, ["7001", "8000-8100"], [])
        self.assertEqual(closed, ["53/udp (range)", "7000/tcp (range)", "7002/tcp (range)"])
        self.assertEqual(networks.published_ports_closed(lines[:1], [], [8080]), ["8080/tcp (web)"])

    def test_mac_binding_drops_an_impostor_before_any_accept(self):
        hostvars = {"a": {"ansible_host": "192.0.2.1", "cluster_mac": "aa:bb:cc:dd:ee:01"},
                    "b": {"ansible_host": "192.0.2.2", "cluster_mac": "aa:bb:cc:dd:ee:02"}}  # fmt: skip
        text = self.nft(ingress_policy_mac_binding=True, hostvars=hostvars, cluster_hosts=["a", "b"],
                        ansible_facts=self.FACTS)  # fmt: skip
        self.assertIn("set bound4 { type ether_addr . ipv4_addr; elements = "
                      "{ aa:bb:cc:dd:ee:01 . 192.0.2.1, aa:bb:cc:dd:ee:02 . 192.0.2.2 }; }", text)  # fmt: skip
        drop = text.index(
            'ip saddr @bound_addresses4 ether saddr . ip saddr != @bound4 counter name "dropped_mac" drop'
        )
        self.assertLess(text.index('iif "lo" accept'), drop)
        self.assertLess(drop, text.index("ct state established,related accept"))
        arp = text[text.index("table arp ingress_policy {\n") :]
        self.assertIn("set bound4 { type ipv4_addr . ether_addr; elements = "
                      "{ 192.0.2.1 . aa:bb:cc:dd:ee:01, 192.0.2.2 . aa:bb:cc:dd:ee:02 }; }", arp)  # fmt: skip
        self.assertIn("arp saddr ip @bound_addresses4 arp saddr ip . arp saddr ether != @bound4", arp)

    def test_a_host_on_another_subnet_is_not_bound(self):
        """Its packets carry the router's MAC: bound, it was dropped before the
        established accept, its sessions too."""
        hostvars = {"a": {"ansible_host": "192.0.2.1", "cluster_mac": "aa:bb:cc:dd:ee:01"},
                    "r": {"ansible_host": "198.51.100.7", "cluster_mac": "aa:bb:cc:dd:ee:07"}}  # fmt: skip
        text = self.nft(ingress_policy_mac_binding=True, hostvars=hostvars, cluster_hosts=["a", "r"],
                        ansible_facts=self.FACTS)  # fmt: skip
        self.assertIn("set bound_addresses4 { type ipv4_addr; elements = { 192.0.2.1 }; }", text)
        self.assertNotIn("198.51.100.7 . ", text)
        self.assertNotIn(". 198.51.100.7", text)

    def test_a_persons_socket_is_reached_from_the_inventorys_hosts_alone(self):
        """Every address of the inventory's hosts; before every accept by source, interface
        or open port, after the ports given their sources by name."""
        hostvars = {"a": {"ansible_host": "192.0.2.1", "ansible_facts": {"all_ipv6_addresses": ["2001:db8::1"]}},
                    "b": {"ansible_host": "b.example", "cluster_address": "192.0.2.2"}}  # fmt: skip
        text = self.nft(hostvars=hostvars, cluster_hosts=["a", "b"], ingress_policy_tcp_ports=[22],
                        ingress_policy_trusted_interfaces=["wg0"], ingress_policy_tcp_ports_from={5901: ["203.0.113.7"]},
                        peer_read_output={"b": {"all_ipv4_addresses": ["192.0.2.2", "198.51.100.2"]}})  # fmt: skip
        self.assertIn("counter dropped_people_sockets {}", text)
        self.assertIn("set hosts4 { type ipv4_addr; flags interval; auto-merge; "
                      "elements = { 192.0.2.1/32, 192.0.2.2/32, 198.51.100.2/32 }; }", text)  # fmt: skip
        self.assertIn(
            "set hosts6 { type ipv6_addr; flags interval; auto-merge; elements = { 2001:db8::1/128 }; }", text
        )
        rules = [
            'meta l4proto { tcp, udp } socket cgroupv2 level 1 "user.slice" ip saddr != @hosts4 '
            'counter name "dropped_people_sockets" drop',
            'meta l4proto { tcp, udp } socket cgroupv2 level 1 "user.slice" ip6 saddr != @hosts6 '
            'counter name "dropped_people_sockets" drop',
        ]
        at = [text.index(rule) for rule in rules]
        self.assertLess(text.index("ct state invalid drop"), at[0])
        self.assertLess(text.index("ip saddr { 203.0.113.7/32 } tcp dport 5901 accept"), at[0])
        for later in ("ip saddr @internal4 accept", 'iifname { "wg0" } accept', "tcp dport @inbound_tcp accept",
                      "udp dport @inbound_udp accept"):  # fmt: skip
            self.assertLess(at[1], text.index(later), later)
        off = self.nft(ingress_policy_people_sockets_cluster_only=False)
        for absent in ("cgroupv2", "hosts4", "dropped_people_sockets"):
            self.assertNotIn(absent, off)

    def test_a_table_unit_starts_after_the_slices_its_rules_match(self):
        """nft resolves a socket cgroupv2 path as it loads: the cgroup must exist."""
        unit = render(ROOT / "roles" / "nft_table", "nft-table.service.j2", nft_table_name="ingress_policy",
                      nft_table_description="d", nft_table_ruleset=self.nft())  # fmt: skip
        self.assertIn("Wants=user.slice\nAfter=user.slice\n", unit)
        unit = render(ROOT / "roles" / "nft_table", "nft-table.service.j2", nft_table_name="ingress_policy",
                      nft_table_description="d", nft_table_ruleset=self.nft(ingress_policy_people_sockets_cluster_only=False))  # fmt: skip
        self.assertNotIn("slice", unit)

    def test_nothing_new_is_forwarded_into_a_protected_interface(self):
        text = self.nft(
            ingress_policy_forward_protected_interfaces=["bmc0"], ingress_policy_trusted_interfaces=["vpn0"]
        )
        forward = text[text.index("chain forward") :]
        self.assertIn("type filter hook forward priority filter; policy accept;", forward)
        self.assertLess(forward.index('oifname { "bmc0" } ct state established,related accept'),
                        forward.index('oifname { "bmc0" } iifname != { "bmc0", "vpn0" } counter name "dropped_forward" drop'))  # fmt: skip


class NatGateway(unittest.TestCase):
    def test_the_inside_goes_out_and_only_replies_and_published_ports_come_in(self):
        text = render(
            NAT,
            "nat-gateway.nft.j2",
            nat_gateway_external_interface="wan0",
            cluster_networks=["10.0.0.0/16", "10.1.0.0/24", "fd00::/64"],
        )
        self.assertIn("elements = { 10.0.0.0/16, 10.1.0.0/24 };", text)
        self.assertIn('ip saddr @inside4 oifname "wan0" masquerade', text)
        forward = text[text.index("chain forward") : text.index("chain postrouting")]
        rules = [line.strip() for line in forward.splitlines()[2:] if line.strip() not in ("}", "")]
        self.assertEqual(
            rules,
            [
                "ct state established,related accept",
                'iifname "wan0" ct status dnat accept',
                'iifname "wan0" counter name "dropped_routed" drop',
            ],
        )

    def test_the_ingress_policy_never_stops_a_firewalld_the_nodes_go_out_through(self):
        # It did: the nodes behind a controller lost the internet and their time sources.
        names = [t["name"] for t in yaml.safe_load((INGRESS / "tasks/present.yml").read_text())]
        self.assertLess(
            names.index("Refuse to stop a firewalld other hosts reach the outside through"),
            names.index("Hand inbound filtering over from firewalld"),
        )
        plays = yaml.safe_load((ROOT / "playbooks/slurm-cluster.yml").read_text())
        files = [p["import_playbook"] for p in plays if p.get("vars", {}).get("deepops_phase") == "install"]
        self.assertLess(files.index("generic/nat-gateway.yml"), files.index("generic/ingress-policy.yml"))


class OneTablePerRole(unittest.TestCase):
    def test_paths_are_named_after_the_table(self):
        self.assertEqual(
            nft_table.nft_table_paths("ingress_policy"),
            {
                "ruleset": "/etc/ingress-policy.nft",
                "unit": "ingress-policy.service",
                "loaded": "/run/ingress-policy.loaded",
            },
        )
        self.assertEqual(
            nft_table.nft_table_items("egress_policy"),
            [
                "unit:egress-policy.service",
                "file:/etc/systemd/system/egress-policy.service",
                "file:/etc/egress-policy.nft",
            ],
        )
        for name in ("../x", "egress_policy\n"):  # $ took a trailing newline into a unit's name
            with self.subTest(name=name), self.assertRaises(ValueError):
                nft_table.nft_table_paths(name)

    def test_each_ruleset_replaces_only_its_own_table(self):
        for role, template, table in (
            (ROLE, "egress-policy.nft.j2", "egress_policy"),
            (INGRESS, "ingress-policy.nft.j2", "ingress_policy"),
            (NAT, "nat-gateway.nft.j2", "nat_gateway"),
        ):
            with self.subTest(table=table):
                # Without MAC binding (on by default) the ingress table has no arp twin of its own.
                text = render(role, template, ingress_policy_mac_binding=False)
                self.assertNotRegex(text, r"(?m)^\s*flush ruleset")
                # The ingress table's arp twin is always created and deleted, so a load
                # without MAC binding removes an earlier one.
                twin = (
                    [f"table arp {table}", f"delete table arp {table}"] if table == "ingress_policy" else []
                )
                self.assertEqual(
                    re.findall(r"(?m)^(?:delete )?table \S+ \S+", text),
                    [f"table inet {table}", f"delete table inet {table}", *twin, f"table inet {table}"],
                )


class PortOwner(unittest.TestCase):
    def test_declarations_become_port_and_uid_pairs(self):
        self.assertEqual(
            nft_table.port_owner_elements([{"port": 9090, "uids": [65534, 0, 65534]}, {"port": 514, "proto": "udp", "uids": [0]}]),
            {"tcp": [{"port": 9090, "element": "9090 . 0"}, {"port": 9090, "element": "9090 . 65534"}],
             "udp": [{"port": 514, "element": "514 . 0"}]},
        )  # fmt: skip
        for bad in ([{"port": 0, "uids": [1]}], [{"port": 80, "uids": []}], [{"port": 80, "uids": ["nobody"]}],
                    [{"port": 80, "uids": [1], "proto": "sctp"}]):  # fmt: skip
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                nft_table.port_owner_elements(bad)

    def test_only_the_owners_socket_answers_from_the_port(self):
        text = render(ROOT / "roles" / "nft_table", "port-owner.nft.j2", nft_table_port_owner="prometheus",
                      nft_table_name="port_owner_prometheus", nft_table_port_owner_ports=[{"port": 9090, "uids": [65534]}])  # fmt: skip
        self.assertEqual(re.findall(r"(?m)^(?:delete )?table \S+ \S+", text),
                         ["table inet port_owner_prometheus", "delete table inet port_owner_prometheus",
                          "table inet port_owner_prometheus"])  # fmt: skip
        self.assertIn("set tcp_owners { typeof tcp sport . meta skuid; elements = { 9090 . 65534 }; }", text)
        self.assertIn(
            'tcp sport @tcp_owned tcp sport . meta skuid != @tcp_owners counter name "dropped_not_owner" drop',
            text,
        )
        self.assertIn("type filter hook output priority filter; policy accept;", text)
        self.assertNotIn("udp", text.split("chain output")[1])


class SshClient(unittest.TestCase):
    def test_multiplexing_only_where_the_socket_can_be_made(self):
        text = render(ROLE, "ssh_config.conf.j2")
        self.assertIn("    ConnectionAttempts 1\n", text)
        self.assertIn('Match exec "test -w %d/.ssh"\n    ControlMaster auto\n', text)
        self.assertNotIn("Match", render(ROLE, "ssh_config.conf.j2", egress_policy_ssh_multiplex_options={}))


class Resolver(unittest.TestCase):
    def test_loopback_only_blocked_names_and_upstreams(self):
        text = render(
            RESOLVER,
            "unbound.conf.j2",
            dns_resolver_upstreams=["192.0.2.53", "2001:db8::53"],
            dns_resolver_blocked_domains_site=["Tunnel.Example.NET", "ngrok.io"],
        )
        self.assertEqual(re.findall(r"(?m)^\s+interface: (\S+)", text), ["127.0.0.1"])
        zones = re.findall(r'local-zone: "(\S+)" always_nxdomain', text)
        self.assertIn("ngrok.io.", zones)
        self.assertIn("tunnel.example.net.", zones)
        self.assertEqual(len(zones), len(set(zones)))
        self.assertIn("forward-addr: 192.0.2.53\n    forward-addr: 2001:db8::53", text)
        self.assertNotIn("module-config", text)

    def test_the_time_servers_are_found_with_a_wrong_clock(self):
        """A host whose clock had gone back two months with its firmware's settings answered
        no name (every DNSSEC signature was from its future), so its chrony never found a
        time server and the clock stayed wrong."""
        text = render(
            RESOLVER,
            "unbound.conf.j2",
            chrony_upstream=[
                "pool Time.example.org iburst",
                "server 192.0.2.7 iburst",
                "server 2001:db8::7",
                "peer time2.example.org",
            ],
        )
        self.assertEqual(
            re.findall(r'(?m)^    domain-insecure: "(\S+)"$', text),
            ["time.example.org.", "time2.example.org."],
        )
        self.assertNotIn("domain-insecure", render(RESOLVER, "unbound.conf.j2", chrony_upstream=[]))
        self.assertIn('domain-insecure: "0.pool.ntp.org."', render(RESOLVER, "unbound.conf.j2"))

    def test_the_block_follows_the_egress_mode(self):
        """Audit blocks nothing for a week. While the egress policy audits,
        a blocked name resolves and is logged (inform); otherwise it is NXDOMAIN."""
        actions = {
            mode: set(re.findall(r'(?m)^\s+local-zone: "ngrok\.io\." (\S+)$', render(RESOLVER, "unbound.conf.j2", **mode_vars)))
            for mode, mode_vars in (("default", {}), ("reject", {"egress_policy_mode": "reject"}),
                                    ("with the egress policy", {"deepops_components": {"egress_policy": "present"}}),
                                    ("audit", {"egress_policy_mode": "audit", "deepops_components": {"egress_policy": "present"}}))
        }  # fmt: skip
        self.assertEqual(
            actions,
            {
                "default": {"always_nxdomain"},
                "reject": {"always_nxdomain"},
                "with the egress policy": {"redirect"},
                "audit": {"inform"},
            },
        )

    def test_a_tunnel_program_the_site_allows_is_marked(self):
        """Users may run their own tailscaled. The site's allowed list goes
        to the metrics, which mark it allowed="true": the alert leaves it out."""
        from ansible_yaml import load as load_tasks

        [task] = [t for t in load_tasks("roles/egress_policy/tasks/present.yml")
                  if t.get("name") == "Write the metrics configuration"] or [
            b for t in load_tasks("roles/egress_policy/tasks/present.yml") for b in t.get("block") or []
            if b.get("name") == "Write the metrics configuration"]  # fmt: skip
        content = task["copy"]["content"]
        self.assertIn(
            "'tunnel_programs_allowed': egress_policy_tunnel_programs_allowed",
            content,
        )
        programs = load(ROLE)["egress_policy_tunnel_programs"]
        self.assertIn("tailscaled", programs, "watched unless the site allows it")
        # The mesh VPN each user's own account controls, and no other tunnel; its direct
        # paths open.
        self.assertEqual(load(ROLE)["egress_policy_tunnel_programs_allowed"], ["tailscaled"])
        self.assertEqual(load(ROLE)["egress_policy_allowed_udp_ports"], [123, 3478, 41641])

    def test_tailscale_stays_reachable(self):
        # The administrators' tailscaled needs its control plane.
        domains = load(RESOLVER)["dns_resolver_blocked_domains"]
        self.assertFalse([d for d in domains if "tailscale" in d or d.endswith("ts.net")])

    def test_no_upstreams_means_unbound_recurses_itself(self):
        text = render(RESOLVER, "unbound.conf.j2", dns_resolver_dnssec=False)
        self.assertNotIn("forward-zone", text)
        self.assertIn('module-config: "iterator"', text)


class ResolverAddress(unittest.TestCase):
    """2026-12-02: the role turned systemd-resolved's stub off and linked resolv.conf to
    unbound; every container started before had copied 127.0.0.53 and lost DNS
    (Alertmanager could not reach Slack or its heartbeat). The address clients hold never
    changes: resolv.conf names the stub in both states, and resolved sends every name to
    unbound alone."""

    def test_both_states_link_the_stub_and_never_turn_it_off(self):
        from ansible_yaml import load as load_tasks

        for state in ("resolved", "absent"):
            tasks = load_tasks(f"roles/dns_resolver/tasks/{state}.yml")
            links = [
                t["file"]["src"] for t in tasks if (t.get("file") or {}).get("path") == "/etc/resolv.conf"
            ]
            self.assertEqual(links, ["/run/systemd/resolve/stub-resolv.conf"], state)
        [dropin] = [t["copy"]["content"] for t in load_tasks("roles/dns_resolver/tasks/resolved.yml")
                    if "copy" in t and "[Resolve]" in t["copy"]["content"]]  # fmt: skip
        self.assertEqual(dropin.splitlines()[1:], ["[Resolve]", "DNS=", "DNS=127.0.0.1", "Domains=~."])

    def test_absent_leaves_a_sites_own_resolv_conf(self):
        """Off, the role re-linked a resolv.conf naming resolved's upstream file on every
        deploy, also where this resolver was never set up and the site chose that file.
        Now only with the evidence the package removal uses: its configuration or drop-in."""
        import role_tasks

        upstream, stub = "/run/systemd/resolve/resolv.conf", "/run/systemd/resolve/stub-resolv.conf"
        for conf, dropin, linked in ((False, False, upstream), (True, False, stub), (False, True, stub)):
            with self.subTest(conf=conf, dropin=dropin), tempfile.TemporaryDirectory() as d:
                resolv = Path(d, "resolv.conf")
                resolv.symlink_to(upstream)
                code, out = role_tasks.run(
                    "roles/dns_resolver/tasks/absent.yml",
                    ["Note whether this resolver was set up here", "Name the systemd-resolved stub in /etc/resolv.conf"],
                    {"dns_resolver_conf_found": {"stat": {"exists": conf}}, "dns_resolver_dropin": {"changed": dropin},
                     "dns_resolver_networkmanager": {"changed": False},
                     "dns_resolver_resolv_conf": {"stat": {"lnk_source": upstream}},
                     "ansible_facts": {"os_family": "Debian"}},
                    replace={"path: /etc/resolv.conf": f"path: {resolv}"},
                )  # fmt: skip
                self.assertEqual(code, 0, out)
                self.assertEqual(str(resolv.readlink()), linked)

    def test_the_stub_is_checked_as_unbound_is(self):
        from ansible_yaml import load as load_tasks

        servers = [t["command"]["argv"][3] for name in ("present", "resolved")
                   for t in load_tasks(f"roles/dns_resolver/tasks/{name}.yml")
                   if "_dns_resolver_query" in str(t.get("command"))]  # fmt: skip
        self.assertEqual(servers, ["127.0.0.1", "127.0.0.53"])

    def test_who_names_the_resolver_is_read_from_the_host(self):
        """Ubuntu's link to systemd-resolved, the file NetworkManager writes on Rocky Linux,
        an image by its family; a static file is neither's, and the host is refused."""
        from ansible_yaml import load as load_tasks
        from ansible_yaml import render as render_vars

        [task] = [t for t in load_tasks("roles/dns_resolver/tasks/present.yml")
                  if str(t.get("name", "")).startswith("Settle who names the resolver")]  # fmt: skip
        both = {"systemd-resolved.service": {}, "NetworkManager.service": {}}
        written, hand = "# Generated by NetworkManager\nnameserver 192.0.2.53\n", "nameserver 192.0.2.53\n"
        stub = "/run/systemd/resolve/stub-resolv.conf"
        for family, services, link, text, image, expected in (
            ("Debian", both, stub, "nameserver 127.0.0.53\n", False, "resolved"),
            ("RedHat", {"NetworkManager.service": {}}, "", written, False, "networkmanager"),
            ("RedHat", {"NetworkManager.service": {}}, "/run/NetworkManager/resolv.conf", "", False, "networkmanager"),
            ("RedHat", {"NetworkManager.service": {}}, "", hand, False, ""),
            ("Debian", {}, stub, "", False, ""),
            ("RedHat", {}, "", hand, True, "networkmanager"),
        ):  # fmt: skip
            with self.subTest(family=family, link=link, text=text, image=image):
                values = {
                    "ansible_facts": {"os_family": family}, "dns_resolver_units": {"services": services}, "deepops_image_build": image,
                    "dns_resolver_resolv": {"stat": {"lnk_source": link} if link else {}},
                    "dns_resolver_resolv_text": {"content": base64.b64encode(text.encode()).decode()},
                }  # fmt: skip
                values.update({key: render_vars(value, values) for key, value in task["vars"].items()})
                got = render_vars(task["set_fact"]["dns_resolver_names"], values)
                self.assertEqual(got.strip(), expected)

    def test_networkmanager_names_unbound_alone_and_keeps_the_search_list(self):
        import configparser

        from ansible_yaml import load as load_tasks
        from ansible_yaml import render as render_vars

        [dropin] = [t["copy"]["content"] for t in load_tasks("roles/dns_resolver/tasks/networkmanager.yml")
                    if "copy" in t]  # fmt: skip
        conf = configparser.ConfigParser(delimiters="=")
        conf.read_string(
            render_vars(dropin, {"ansible_facts": {"dns": {"search": ["a.example", "b.example"]}}})
        )
        self.assertEqual(dict(conf["global-dns"]), {"searches": "a.example,b.example"})
        self.assertEqual(dict(conf["global-dns-domain-*"]), {"servers": "127.0.0.1"})

    def test_the_trust_anchor_is_current_by_what_unbound_anchor_says(self):
        """unbound-anchor(8) exits 0 on an error too, and 1 when it updated the anchor: the
        packaged key of 2017 no longer verifies the root zone (2026-10-11)."""
        from ansible_yaml import load as load_tasks
        from ansible_yaml import render as render_vars

        tasks = load_tasks("roles/dns_resolver/tasks/packaged_redhat.yml")
        [anchor] = [t for t in tasks if t.get("register") == "dns_resolver_anchor"]
        for said, changed, failed in (
            ("success: the anchor has been updated using the cert", True, False),
            ("error: could not resolve data.iana.org", True, True),
            ("", False, False),  # the probe found it current: nothing ran
        ):
            with self.subTest(said=said):
                values = {"dns_resolver_anchor": {"changed": changed, "stdout": said}, "ansible_check_mode": False,
                          "_updated": anchor["vars"]["_updated"]}  # fmt: skip
                for key, expected in (("failed_when", failed), ("until", not failed)):
                    self.assertEqual(
                        render_vars("{{ (" + anchor[key] + ") | string }}", values), str(expected), key
                    )
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "root.key").write_text("the key of 2017\n")
            for said, current in (("success: the anchor is ok", True), ("success: the anchor has been updated", False),
                                  ("error: no answer", False)):  # fmt: skip
                tool = Path(d) / "unbound-anchor"
                # It writes the file it is given, which must be a copy.
                tool.write_text(
                    f'#!/bin/sh\nfor file; do :; done\necho new > "$file"\necho "{said}"\nexit 1\n'
                )
                tool.chmod(0o755)
                argv = ["sh", "-c", anchor["vars"]["_current"], "sh", f"{d}/root.key", str(tool), "-v"]
                self.assertEqual(subprocess.run(argv).returncode == 0, current, said)
                self.assertEqual((Path(d) / "root.key").read_text(), "the key of 2017\n")
        [unit] = [t["systemd_dropin"]["content"] for t in tasks if "systemd_dropin" in t]
        self.assertEqual(unit.splitlines()[1:], ["[Service]", "Environment=DISABLE_UNBOUND_ANCHOR=yes"])

    def test_no_role_takes_the_stub_away(self):
        """The same mistake anywhere: a role or playbook turning the stub off, or pointing
        resolv.conf past it, changes the address running containers hold."""
        found = [
            str(path) for path in tracked("roles/**/*", "playbooks/**/*")
            if path.is_file() and re.search(r"DNSStubListener\s*=\s*no|src: /run/systemd/resolve/resolv\.conf",
                                            path.read_text(errors="replace"))
        ]  # fmt: skip
        self.assertEqual(found, [])


class ContainerPublishes(unittest.TestCase):
    # -p 9400 or published_ports: ["9400:9400"] binds every address, and Docker's DNAT
    # forwards it to the container before any input filter sees it.
    PUBLISH = re.compile(r"""(?:\s(?:-p|--publish)[ =]|published_ports:\s*\[?\s*-?\s*)["']?([^\s"',\]]+)""")
    BOUND = re.compile(r"^(\d{1,3}(\.\d{1,3}){3}|\[[0-9a-fA-F:]+\]|\{\{[^}]*\}\}):")

    def test_every_publish_binds_an_address(self):
        offenders = []
        for path in tracked("roles", "playbooks"):
            name = path.relative_to(ROOT).as_posix()
            if not name.endswith((".yml", ".yaml", ".j2", ".sh")):
                continue
            for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
                if "docker" not in line and "published_ports" not in line:
                    continue
                for value in self.PUBLISH.findall(line):
                    if not self.BOUND.match(value):
                        offenders.append(f"{name}:{n}: {value}")
        self.assertEqual(offenders, [], "publish on an internal address or 127.0.0.1, or use host networking")


if __name__ == "__main__":
    unittest.main()
