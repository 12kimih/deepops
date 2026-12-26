"""infiniband_ports: the InfiniBand ports each node's health check expects, and what is
wrong with them now.

    {{ hosts | infiniband_ports(conf, unused) }}

HOSTS is a list of {name, local} (roles/nhc _nhc_hosts: local the host's own facts, whose
infiniband.ports roles/facts read from sysfs), CONF the nhc.conf that is installed, UNUSED
{name: [port, ...]} the ports a site gave up. For each host:

    ports    [{port, rate}], sorted: every port once seen up (ACTIVE, LinkUp), at the
             highest rate in Gb/s it had, but those of UNUSED
    down     a line for each of them that is not so now
    unseen   a line for each other InfiniBand port the host has that is not up

sysfs does not say whether a port that is down has a cable, so what a port was once is the
only sign that it should be up. The deploy wrote the ports up at that moment and forgot
the others: a port down during a deploy, or trained at a lower rate, was no longer
missed, and the node it had drained went back to its jobs (2026-12-26). The installed
nhc.conf is the memory: its check_hw_ib lines name each port expected so far, for every
node of a node image too.
"""

import re

LINE = re.compile(r"^\s*(\S+)\s*\|\|\s*check_hw_ib\s+(\d+)\s+(\S+:\d+)\s*$", re.M)


def infiniband_ports(hosts, conf="", unused=None):
    written = {}
    for name, rate, port in LINE.findall(conf or ""):
        written.setdefault(name, {})[port] = int(rate)
    out = {}
    for host in hosts:
        given_up = set((unused or {}).get(host["name"]) or [])
        there = {
            p["port"]: p
            for p in ((host.get("local") or {}).get("infiniband") or {}).get("ports") or []
            if p.get("link_layer") == "InfiniBand" and p["port"] not in given_up
        }
        up = {
            n: int(float(p["rate"]))
            for n, p in there.items()
            if (p["state"], p["phys_state"]) == ("ACTIVE", "LinkUp")
        }
        before = {n: r for n, r in written.get(host["name"], {}).items() if n not in given_up}
        expected = {n: max(up.get(n, 0), before.get(n, 0)) for n in {*up, *before}}

        def now(port):
            if port not in there:
                return "the host has no such port"
            return f"{there[port]['state']}, {there[port]['phys_state']}, {there[port]['rate']} Gb/s"

        out[host["name"]] = {
            "ports": [{"port": n, "rate": expected[n]} for n in sorted(expected)],
            "down": [
                f"{n}: {now(n)} (expected up at {expected[n]} Gb/s)"
                for n in sorted(expected)
                if up.get(n) != expected[n]
            ],
            "unseen": [f"{n}: {now(n)}" for n in sorted(set(there) - set(expected))],
        }
    return out


class FilterModule:
    def filters(self):
        return {"infiniband_ports": infiniband_ports}
