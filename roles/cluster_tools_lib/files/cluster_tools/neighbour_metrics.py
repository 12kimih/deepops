"""neighbour_metrics: this host's neighbour table as Prometheus metrics, for node_exporter.

On a segment the cluster shares with others, a machine can take an address of the
cluster's range, or a cluster host's address. roles/ingress_policy trusts the
inventory's hosts (and binds each to its declared MAC); this reports what it sees
(`ip -j -s neigh`, `ip -j addr`, readable by any user):

  ingress_policy_neighbour_unknown{interface,address,mac} 1
      a neighbour inside the cluster's networks that is no inventory host's address
  ingress_policy_neighbour_mac_mismatch{interface,address,mac,declared_mac} 1
      an inventory host's address seen with another MAC than its declared cluster_mac
  ingress_policy_neighbour_off_interface{interface,address,network_interface} 1
      a neighbour learned on one interface whose address belongs to a network of
      another of this host's interfaces, recently (the host answered ARP across
      interfaces: net.ipv4.conf arp_ignore is not 1)
  ingress_policy_neighbours_last_success_timestamp_seconds

Only what the kernel knows now: an entry it reaches, or one confirmed or updated within
recent_seconds. A STALE one stays in the table for as long as nothing needs its place, a
machine seen once yesterday too. Entries in state FAILED or INCOMPLETE hold no MAC and are
left out. Python 3.9 or newer,
standard library only.

`neighbour-metrics CONFIG PATH` writes PATH atomically.
"""

import ipaddress
import json
import sys
import time

from . import config, proc
from .cli import run_main
from .exits import CANNOT_RUN
from .files import write_atomic
from .prom import series

CONFIG_KEYS = {"networks": list, "hosts": dict, "recent_seconds": int}
SKIPPED_STATES = {"FAILED", "INCOMPLETE"}


def current(entry, seconds):
    """Whether ENTRY says what is there now, by its state or its youngest time."""
    if "STALE" not in (entry.get("state") or []):
        return True
    ages = [int(entry[k]) for k in ("confirmed", "updated") if entry.get(k) is not None]
    return bool(ages) and min(ages) <= seconds


def load_config(path):
    """The config roles/ingress_policy writes: the cluster's networks, {address: declared
    MAC or ""} of the inventory's hosts, and how young an entry counts as recent."""
    cfg = config.require(path, CONFIG_KEYS)
    for net in cfg["networks"]:
        try:
            ipaddress.ip_network(net, strict=False)
        except ValueError:
            raise config.ConfigError(f"{path}: networks: {net!r} is not a network") from None
    for address in cfg["hosts"]:
        try:
            ipaddress.ip_address(address)
        except ValueError:
            raise config.ConfigError(f"{path}: hosts: {address!r} is not an address") from None
    return cfg


def local_networks(addr_json):
    """{interface: [network, ...]} of this host's IPv4 and IPv6 addresses, link-local and
    host routes (/32, /128) aside."""
    out = {}
    for link in addr_json or []:
        for info in link.get("addr_info") or []:
            if info.get("scope") == "host":
                continue
            net = ipaddress.ip_network(f"{info['local']}/{info['prefixlen']}", strict=False)
            if net.is_link_local or net.num_addresses == 1:
                continue
            out.setdefault(link["ifname"], []).append(net)
    return out


def _within(address, networks):
    return any(address.version == net.version and address in net for net in networks)


def textfile(cfg, neigh_json, addr_json, now=None):
    """The metrics for an `ip -j -s neigh` and an `ip -j addr` reply."""
    networks = [ipaddress.ip_network(n, strict=False) for n in cfg["networks"]]
    hosts = {str(ipaddress.ip_address(a)): (m or "").lower() for a, m in cfg["hosts"].items()}
    local = local_networks(addr_json)
    unknown, mismatch, off = [], [], []
    for entry in neigh_json or []:
        if SKIPPED_STATES & set(entry.get("state") or []) or "lladdr" not in entry:
            continue
        try:
            address = ipaddress.ip_address(entry["dst"])
        except (KeyError, ValueError):
            continue
        dev, mac = entry.get("dev", ""), str(entry["lladdr"]).lower()
        text = str(address)
        if _within(address, networks) and current(entry, cfg["recent_seconds"]):
            if text not in hosts:
                unknown.append({"interface": dev, "address": text, "mac": mac})
            elif hosts[text] and hosts[text] != mac:
                mismatch.append({"interface": dev, "address": text, "mac": mac, "declared_mac": hosts[text]})
        recent = entry.get("updated") is not None and int(entry["updated"]) <= cfg["recent_seconds"]
        if recent and not _within(address, local.get(dev, [])):
            owners = sorted(i for i, nets in local.items() if i != dev and _within(address, nets))
            if owners:
                off.append({"interface": dev, "address": text, "network_interface": owners[0]})
    lines = []
    for name, rows, text_help in (
        (
            "ingress_policy_neighbour_unknown",
            unknown,
            "A neighbour inside the cluster's networks that is no inventory host.",
        ),
        (
            "ingress_policy_neighbour_mac_mismatch",
            mismatch,
            "An inventory host's address seen with another MAC than declared.",
        ),
        (
            "ingress_policy_neighbour_off_interface",
            off,
            "A recent neighbour whose network is another interface's.",
        ),
    ):
        lines += [f"# HELP {name} {text_help}", f"# TYPE {name} gauge"]
        seen = set()
        for labels in sorted(rows, key=lambda r: tuple(r.values())):
            key = tuple(labels.items())
            if key not in seen:
                seen.add(key)
                lines.append(series(name, labels, 1))
    lines += [
        "# HELP ingress_policy_neighbours_last_success_timestamp_seconds When the neighbour table was read.",
        "# TYPE ingress_policy_neighbours_last_success_timestamp_seconds gauge",
        series(
            "ingress_policy_neighbours_last_success_timestamp_seconds",
            {},
            int(time.time() if now is None else now),
        ),
    ]
    return "\n".join(lines) + "\n"


def _ip_json(*args):
    result = proc.run(["ip", "-j", *args], timeout=10, capture_output=True, text=True)
    return json.loads(result.stdout or "[]")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2 or any(a.startswith("-") for a in argv):
        print("usage: neighbour-metrics CONFIG.json PATH  (a node_exporter textfile)", file=sys.stderr)
        return CANNOT_RUN

    def body():
        cfg = load_config(argv[0])
        write_atomic(argv[1], textfile(cfg, _ip_json("-s", "neigh", "show"), _ip_json("addr", "show")))

    return run_main("neighbour-metrics", body)


if __name__ == "__main__":
    sys.exit(main())
