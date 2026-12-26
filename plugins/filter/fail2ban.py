"""Whom roles/fail2ban never bans and whom it bans for good, from the site's declarations.

known_servers | server_labels           -> [{"label": "lab/cluster/host", "address": "192.0.2.7"}, ...]
text | blocklist(never)                 -> the lines of a declared ban list, "YYYY-MM-DD ADDRESS NOTE",
                                           oldest first; a ValueError names each line that is none

banned | bans_ruled_out(never, lines)    -> [{"jail": "sshd", "addresses": [...]}, ...]: of the bans
                                           `fail2ban-client banned` prints, those of NEVER in
                                           any jail, and the blocklist jail's whose line is
                                           not among LINES any more

known_servers (roles/network_defaults) is {lab: {cluster: {host: address, or a list of
them}}}, the order kept. A ban list's line holds one address, never a network: fail2ban's
jail reads it as one failure. NEVER are the addresses and networks no ban may name (the
servers themselves): fail2ban would ignore such a line without a word, so the list says
something that is not so.
"""

import ast
import ipaddress
import re
from datetime import date

ENTRY = re.compile(r"(\d{4}-\d\d-\d\d)\s+(\S+)(?:\s+(.*))?")
# The jail of the declared list (roles/fail2ban/templates/deepops.local.j2).
BLOCKLIST = "blocklist"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def server_labels(servers):
    out, seen = [], {}
    for lab, clusters in (servers or {}).items():
        for cluster, hosts in clusters.items():
            for host, addresses in hosts.items():
                label = "/".join(str(x) for x in (lab, cluster, host))
                if not all(NAME.fullmatch(part) for part in label.split("/")) or label.count("/") != 2:
                    raise ValueError(f"known_servers: {label!r} is no lab/cluster/host")
                for value in [addresses] if isinstance(addresses, str) else addresses:
                    try:
                        address = str(ipaddress.ip_address(str(value).strip()))
                    except ValueError:
                        raise ValueError(f"known_servers: {label}: {value!r} is no address") from None
                    if address in seen:
                        raise ValueError(f"known_servers: {address} is both {seen[address]} and {label}")
                    seen[address] = label
                    out.append({"label": label, "address": address})
    return out


def blocklist(text, never=()):
    networks = [ipaddress.ip_network(str(n), strict=False) for n in never]
    entries, problems = {}, []
    for number, line in enumerate(str(text).splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        found = ENTRY.fullmatch(line)
        try:
            if not found:
                raise ValueError("not 'YYYY-MM-DD ADDRESS NOTE'")
            day, address = date.fromisoformat(found[1]), ipaddress.ip_address(found[2])
            if address in entries:
                raise ValueError(f"{address} is listed twice")
            if any(address in n for n in networks):
                raise ValueError(f"{address} is one of the servers, never banned")
        except ValueError as e:
            problems.append(f"line {number}: {e}")
            continue
        entries[address] = (day, (found[3] or "").strip())
    if problems:
        raise ValueError("ban list: " + "; ".join(problems))
    order = sorted(entries.items(), key=lambda e: (e[1][0], e[0].version, int(e[0])))
    return [" ".join(x for x in (day.isoformat(), str(address), note) if x) for address, (day, note) in order]


def bans_ruled_out(banned, never, lines):
    networks = [ipaddress.ip_network(str(n), strict=False) for n in never]
    declared = {ipaddress.ip_network(line.split()[1]) for line in lines}

    def ruled_out(jail, entry):
        # A ban given by hand may be a network's: it takes in each address of ours inside.
        ban = ipaddress.ip_network(entry, strict=False)
        ours = any(ban.version == n.version and ban.overlaps(n) for n in networks)
        return ours or (jail == BLOCKLIST and ban not in declared)

    out = []
    # A Python list of one {jail: [address, ...]} a jail, as fail2ban-client prints it.
    for jails in ast.literal_eval(str(banned).strip() or "[]"):
        for jail, addresses in jails.items():
            gone = [a for a in map(str, addresses) if ruled_out(jail, a)]
            if gone:
                out.append({"jail": jail, "addresses": gone})
    return out


class FilterModule:
    def filters(self):
        return {"server_labels": server_labels, "blocklist": blocklist, "bans_ruled_out": bans_ruled_out}
