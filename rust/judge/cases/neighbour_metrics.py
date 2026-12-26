"""neighbour_metrics on made-up neighbour tables."""

import json
import random

from hosts import Host
from judge import Case

NAME = "neighbour_metrics"
# fmt: off
CFG = {"networks": ["10.9.0.0/16", "2001:db8:1::/64", "192.0.2.129/25"], "recent_seconds": 900,
       "hosts": {"10.9.1.1": "", "10.9.2.1": "AA:bb:cc:00:00:21", "10.9.2.2": None, "2001:DB8:1:0::5": "aa:bb:cc:00:00:55", "::ffff:10.9.3.3": "aa:bb:cc:00:00:33"}}
ADDR = [
    {"ifname": "lo", "addr_info": [{"family": "inet", "local": "127.0.0.1", "prefixlen": 8, "scope": "host"}]},
    {"ifname": "pub0", "addr_info": [
        {"local": "192.0.2.10", "prefixlen": 24, "scope": "global"}, {"local": "10.9.1.1", "prefixlen": 16, "scope": "global"},
        {"local": "fe80::1", "prefixlen": 64, "scope": "link"}, {"local": "169.254.3.4", "prefixlen": 16}, {"local": "203.0.113.9", "prefixlen": 32}]},
    {"ifname": "bmc0", "addr_info": [{"local": "198.51.100.1", "prefixlen": 24, "scope": "global"}, {"local": "2001:db8:1::1", "prefixlen": 64}]},
    {"ifname": "alt0", "addr_info": [{"local": "198.51.100.2", "prefixlen": 25, "scope": "global"}]}, {"ifname": "down0"}, {"ifname": "none0", "addr_info": None},
]


def neigh(dst, dev="pub0", mac="aa:bb:cc:00:00:99", state=("REACHABLE",), **ages):
    entry = {"dst": dst, "dev": dev, "state": list(state), **ages}
    return {**entry, "lladdr": mac} if mac else entry


ENTRIES = [
    neigh("10.9.2.1", mac="aa:bb:cc:00:00:21"), neigh("10.9.7.7"), neigh("10.9.7.7", mac="AA:BB:CC:00:00:99"), neigh("10.9.7.7", "bmc0"), neigh("10.9.2.1", mac="AA:BB:CC:00:00:66"),
    neigh("10.9.1.1"), neigh("10.9.2.2"), neigh("2001:db8:1::5"), neigh("2001:db8:1:0:0::6"), neigh("192.0.2.200", updated=5), neigh("192.0.2.100"),
    neigh("10.9.8.1", state=("STALE",), updated=76244, confirmed=76268, used=1), neigh("10.9.8.2", state=("STALE",), updated=76244, confirmed=900),
    neigh("10.9.8.3", state=("STALE", "PROXY"), updated=901), neigh("10.9.8.4", state=("STALE",)), neigh("10.9.8.5", state=("PERMANENT",), updated="60"),
    neigh("198.51.100.7", updated=10), neigh("198.51.100.8", updated=901), neigh("198.51.100.9", "bmc0", updated=5), neigh("203.0.113.5", updated=5), neigh("198.51.100.200", updated=900),
    neigh("10.9.7.1", mac=None, state=("INCOMPLETE",)), neigh("10.9.7.8", state=("FAILED",)), neigh("10.9.7.9", mac=None), neigh("nope"), {"dev": "x", "lladdr": "x"},
    neigh("10.9.7.10", state=()), {"dst": "10.9.7.11", "lladdr": "x\"y"}, neigh("::ffff:10.9.3.3", updated=1), neigh("fe80::5", updated=1), neigh("fe80::6", "bmc0", updated=1), neigh("169.254.3.5", "bmc0", updated=1), neigh("203.0.113.9", "bmc0", updated=1), neigh("127.0.0.5", updated=1), neigh("10.9.7.12", "한"),
]


class Cases(list):
    def add(self, name, args=("/etc/n.json", "/run/prom/n.prom"), cfg=CFG, entries=ENTRIES, links=ADDR, script=None):
        h = Host()
        h.put("etc/n.json", cfg)
        for file, answer in (("neigh", entries), ("addr", links)):
            h.put(f"etc/{file}", answer if isinstance(answer, str) else json.dumps(answer))
        h.program("ip", script or 'case "$*" in *neigh*) cat /etc/neigh;; *) cat /etc/addr;; esac\n')
        self.append(Case(name, NAME, args, **h.case()))


def cases():
    out = Cases()
    out.add("every kind of neighbour")
    for args in ((), ("a",), ("a", "-b"), ("-a", "b"), ("a", "b", "c"), ("/etc/none", "/run/x"), ("/etc/n.json", "/run/none/x"), ("/etc/n.json", "/usr/x")):
        out.add(f"called with {' '.join(args) or 'nothing'}", args)
    for name, change in {
        "a wrong network": {"networks": ["10.0.0.0/8", "it's"]}, "a network of a number": {"networks": [None]}, "a prefix too long": {"networks": ["10.0.0.0/33"]}, "a hostmask": {"networks": ["10.9.0.0/0.0.255.255"]},
        "a zero before": {"networks": ["010.0.0.0/8"]}, "no networks": {"networks": []}, "a wrong address": {"hosts": {"x\"'": ""}}, "no hosts": {"hosts": {}}, "a list of hosts": {"hosts": []},
        "a fraction": {"recent_seconds": 1.5}, "no time": {"recent_seconds": 0}, "one more key": {"x": 1}, "a comment": {"_comment": "x"},
    }.items():
        out.add(f"config: {name}", cfg={**CFG, **change})
    out.add("config: no JSON", cfg="{")
    # An IPv6 address may name its zone: the same address, and shown with it.
    out.add("addresses with a zone", cfg={**CFG, "networks": ["2001:db8:1::%pub0/64", "fe80::/10"], "hosts": {"2001:db8:1::5%pub0": "aa:bb:cc:00:00:55", "fe80::7": ""}},
            entries=[neigh(dst, updated=5) for dst in ("2001:db8:1::5%pub0", "2001:DB8:1:0::6%pub0", "2001:db8:1::5", "fe80::7%pub0", "fe80::7", "fe80::8%", "fe80::8%a%b", "10.9.2.1%pub0")],
            links=[{"ifname": "bmc0", "addr_info": [{"local": "2001:db8:1::1%bmc0", "prefixlen": 64}]}])
    out.add("no neighbours", entries=[])
    out.add("nothing said", entries="", links="")
    out.add("nulls", entries="null", links="null")
    out.add("no addresses", links=[])
    for seed in range(40):
        r = random.Random(seed)
        entries = [neigh(r.choice((f"10.9.{r.randint(0, 3)}.{r.randint(1, 3)}", f"198.51.100.{r.randint(0, 255)}", f"2001:db8:1::{r.randint(1, 9)}")), r.choice(("pub0", "bmc0", "alt0", "x")),
                         r.choice(("aa:bb:cc:00:00:21", "AA:BB:CC:00:00:22", "aa:bb:cc:00:00:55")), r.choice((("STALE",), ("REACHABLE",), ("DELAY",))),
                         **{k: r.choice((1, 899, 900, 901, 9999)) for k in ("used", "confirmed", "updated") if r.random() < 0.7}) for _ in range(30)]
        out.add(f"made up {seed}", entries=entries)
    return out


BREAKS = [
    ("neighbour_metrics", "if \"STALE\" not in (entry.get(\"state\") or []):", "if True:"),
    ("neighbour_metrics", "min(ages) <= seconds", "min(ages) < seconds"),
    ("neighbour_metrics", "min(ages)", "max(ages)"),
    ("neighbour_metrics", "SKIPPED_STATES = {\"FAILED\", \"INCOMPLETE\"}", "SKIPPED_STATES = {\"INCOMPLETE\"}"),
    ("neighbour_metrics", "elif hosts[text] and hosts[text] != mac:", "elif hosts[text] != mac:"),
    ("neighbour_metrics", "(m or \"\").lower()", "(m or \"\")"),
    ("neighbour_metrics", "if net.is_link_local or net.num_addresses == 1:", "if net.num_addresses == 1:"),
    ("neighbour_metrics", "if net.is_link_local or net.num_addresses == 1:", "if net.is_link_local:"),
    ("neighbour_metrics", "\"network_interface\": owners[0]", "\"network_interface\": owners[-1]"),
    ("neighbour_metrics", "address.version == net.version and address in net", "address in net or address.version != net.version"),
    ("neighbour_metrics", "if key not in seen:", "if True:"),
    ("neighbour_metrics", "if info.get(\"scope\") == \"host\":", "if False:"),
]
# fmt: on
