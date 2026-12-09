"""Where a role's own nftables table lives on a host (roles/nft_table), named once.

    {{ 'egress_policy' | nft_table_paths }} -> {"ruleset": "/etc/egress-policy.nft",
                                               "unit": "egress-policy.service",
                                               "loaded": "/run/egress-policy.loaded"}
    {{ 'egress_policy' | nft_table_items }} -> the unit and files, as component_record items
    {{ [{'port': 9090, 'uids': [65534]}] | port_owner_elements }}
        -> {"tcp": [{"port": 9090, "element": "9090 . 65534"}], "udp": []}

The table is `inet <name>`; its files and unit take the name with dashes. Fixed paths,
so a role's absent path finds what its present path wrote.
"""

import re

NAME = re.compile(r"[a-z][a-z0-9_]*")  # whole: fullmatch, as $ takes a newline


def nft_table_paths(name):
    if not NAME.fullmatch(str(name)):
        raise ValueError(f"an nftables table of deepops' is named like a variable, not {name!r}")
    stem = str(name).replace("_", "-")
    return {"ruleset": f"/etc/{stem}.nft", "unit": f"{stem}.service", "loaded": f"/run/{stem}.loaded"}


def nft_table_items(name):
    paths = nft_table_paths(name)
    return [f"unit:{paths['unit']}", f"file:/etc/systemd/system/{paths['unit']}", f"file:{paths['ruleset']}"]


def port_owner_elements(ports):
    """The (port, uid) pairs of port owner declarations (roles/nft_table tasks_from:
    port_owner), by protocol: each {port, uids, proto (tcp by default)}; a uid is a number
    (a name would be resolved by nft at load time, before the users exist at boot)."""
    out = {"tcp": [], "udp": []}
    for entry in ports or []:
        proto = str(entry.get("proto", "tcp"))
        port, uids = entry.get("port"), entry.get("uids")
        if proto not in out:
            raise ValueError(f"a port owner's proto is tcp or udp, not {proto!r}")
        if not isinstance(port, int) or isinstance(port, bool) or not 0 < port < 65536:
            raise ValueError(f"a port owner's port is a number from 1 to 65535, not {port!r}")
        if not uids or not all(isinstance(u, int) and not isinstance(u, bool) and u >= 0 for u in uids):
            raise ValueError(f"port {port}: uids is a list of numeric uids, not {uids!r}")
        out[proto] += [{"port": port, "element": f"{port} . {uid}"} for uid in sorted(set(uids))]
    return out


class FilterModule:
    def filters(self):
        return {
            "nft_table_paths": nft_table_paths,
            "nft_table_items": nft_table_items,
            "port_owner_elements": port_owner_elements,
        }
