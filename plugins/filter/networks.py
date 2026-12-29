"""Networks, addresses and ports, on the standard library alone.

networks | networks_invalid             -> the entries that are not a CIDR or address
networks | networks_of_version(4)       -> the IPv4 ones, normalized (6: the IPv6 ones)
networks | networks_netmask             -> the IPv4 ones as "NETMASK NETWORK" (securenets)
'192.0.2.7' | ip_in_networks(networks)  -> whether any network holds the address
addresses | addresses_in_networks(networks) -> those a network holds, in order
22 | port_in_ports([22, '60000-60010'])  -> whether a port is listed or in a range
ports | ports_outside(open)             -> the PORTS no entry of OPEN covers
lines | ssh_sessions_cut(sources, bound, open, interfaces)
                                        -> the SSH sessions ("kind users client port
                                           interface mac" lines) a new connection from
                                           whose client the ingress policy would drop
lines | ssh_sessions_of(users)          -> the sessions of USERS: kind ansible, or one
                                           of USERS among the session's users
hostvars | cluster_addresses(hosts, networks[, facts])
                                        -> {host: its address inside networks, or ""};
                                           FACTS ({host: facts}, roles/peer_read) in place
                                           of the gathered ones
hostvars | cluster_address_lists(hosts, networks[, facts])
                                        -> {host: [its cluster address, then its other
                                           addresses inside networks, sorted]} (a second
                                           network, InfiniBand's IPoIB): its declared ones
                                           and those its facts list (FACTS[host], read in
                                           this run, else its own); [] for none
hostvars | inventory_cluster_addresses(hosts, networks)
                                        -> {host: its inventory address inside networks, or ""}
hostvars | inventory_host_addresses(hosts, networks[, facts])
                                        -> every address of HOSTS, sorted: each one's
                                           inventory address and ansible_host, and the
                                           addresses its facts list (FACTS[host], read in
                                           this run, else its own); no loopback or
                                           link-local one
hostvars | inventory_cluster_macs(hosts, networks[, on_link])
                                        -> {address: the MAC declared for it, or ""};
                                           with ON_LINK (host_networks) only the
                                           addresses inside one of those prefixes
lines | published_ports_closed(open)    -> the ports container engines publish on this host
                                           (docker ps, "NAME PORTS" a line) that OPEN does
                                           not open to everyone, "8080/tcp (NAME)"
facts | host_networks                   -> the prefixes of this host's own interfaces
facts | host_bridges                    -> {known: whether FACTS list the interfaces, outside: the
                                           bridges that are the host's own way out}
                                           (address and netmask in its facts, secondaries
                                           too), the links its neighbours are on
hostvars | cluster_mac_problems(hosts, networks, facts)
                                        -> why the declared MACs cannot be bound ([]: none),
                                           against FACTS read in this run ({host: facts},
                                           roles/peer_read); a host not in FACTS is not
                                           compared (its read failed: the caller says so)
text | hosts_file_blocks                -> {host: its block} of a hosts file roles/deepops_hosts
                                           wrote: its "# host" line and address lines

A host's cluster address (roles/network_defaults) is its inventory cluster_address when
set, else its gathered address inside the first of the networks that holds one (the
default route's address before the others there): the networks' order decides, so every
host of a cluster is known by the same one. Another host's role
defaults are not in hostvars, so a role reads its peers' addresses through this filter.

What a host trusts is decided from the inventory alone, never from facts (a peer whose
facts are missing would otherwise drop out of the trusted set and be cut off): a host's
inventory cluster_address, else its ansible_host when that is an address inside the
networks, else the address Warewulf boots it with (warewulf_node_ipaddr). Its
cluster_mac is the MAC of the interface holding that address, declared in the
inventory, never learned: the host's cluster_mac, else, on a Warewulf node whose boot
interface holds that address, the MAC Warewulf boots it by (warewulf_hwaddr).
inventory_host_addresses only adds a host's other addresses to that: a peer without
facts keeps its inventory ones.

A MAC is seen only from a host on the same link: a packet from a host behind a router
carries the router's MAC. So a host binds only the addresses on its own links (ON_LINK,
the prefixes of its own interfaces); a host on another subnet is trusted by address
alone, as without binding.
"""

import ipaddress
import re


def _network(value):
    try:
        return ipaddress.ip_network(str(value).strip(), strict=False)
    except ValueError:
        return None


def networks_invalid(networks):
    return [n for n in networks or [] if _network(n) is None]


def networks_of_version(networks, version):
    return [str(net) for net in map(_network, networks or []) if net and net.version == int(version)]


def ip_in_networks(address, networks):
    try:
        ip = ipaddress.ip_address(str(address).strip())
    except ValueError:
        return False
    return any(
        net is not None and ip.version == net.version and ip in net for net in map(_network, networks or [])
    )


def addresses_in_networks(addresses, networks):
    return [a for a in addresses or [] if ip_in_networks(a, networks)]


def time_source_names(sources):
    """The host names in chrony.conf source lines ("pool NAME iburst"), sorted; a source
    given by its address has none."""
    names = set()
    for line in sources or []:
        words = str(line).split()
        if len(words) > 1 and words[0] in ("pool", "server", "peer"):
            try:
                ipaddress.ip_address(words[1])
            except ValueError:
                names.add(words[1].lower().rstrip("."))
    return sorted(names)


def networks_netmask(networks):
    return [
        f"{net.netmask} {net.network_address}"
        for net in map(_network, networks or [])
        if net and net.version == 4
    ]


def _address(host_vars, networks, facts=None):
    """One host's cluster address from its variables (a hostvars entry), its facts from
    FACTS when given."""
    pinned = host_vars.get("cluster_address") if hasattr(host_vars, "get") else None
    if pinned:
        return str(pinned)
    if facts is None:
        facts = (host_vars.get("ansible_facts") if hasattr(host_vars, "get") else None) or {}
    candidates = [
        (facts.get("default_ipv4") or {}).get("address"),
        (facts.get("default_ipv6") or {}).get("address"),
        *(facts.get("all_ipv4_addresses") or []),
        *(facts.get("all_ipv6_addresses") or []),
    ]
    # The first network of the list that holds one: the facts list a host's addresses in no
    # order of its own, and one of 31 hosts was given its IPoIB address where every other
    # had its Ethernet one, which its peers' keys did not allow (2026-12-26).
    held = [
        a for net in networks or [] for a in addresses_in_networks([str(a) for a in candidates if a], [net])
    ]
    # A host this run has no facts of (-l) is at the address the inventory reaches it by.
    return next(iter(held), "") or _inventory_address(host_vars, networks)


def cluster_addresses(hostvars, hosts, networks, facts=None):
    return {
        host: (
            _address(hostvars[host], networks, None if facts is None else (facts.get(host) or {}))
            if host in hostvars
            else ""
        )
        for host in hosts or []
    }


def cluster_address_lists(hostvars, hosts, networks, facts=None):
    out = {}
    for host in hosts or []:
        host_vars = hostvars[host] if host in hostvars else {}
        host_vars = host_vars if hasattr(host_vars, "get") else {}
        own = (facts or {}).get(host)
        own = own if hasattr(own, "get") else host_vars.get("ansible_facts")
        own = own if hasattr(own, "get") else {}
        first = _address(host_vars, networks, own) if host in hostvars else ""
        declared = [host_vars.get(n) for n in ("cluster_address", "ansible_host", "warewulf_node_ipaddr")]
        listed = [*(own.get("all_ipv4_addresses") or []), *(own.get("all_ipv6_addresses") or [])]
        others = set()
        for candidate in addresses_in_networks([str(a).strip() for a in declared + listed if a], networks):
            others.add(ipaddress.ip_address(candidate))
        others.discard(ipaddress.ip_address(first) if first else None)
        rest = [str(ip) for ip in sorted(others, key=lambda ip: (ip.version, ip))]
        out[host] = ([first] if first else []) + rest
    return out


def _inventory_address(host_vars, networks):
    host_vars = host_vars if hasattr(host_vars, "get") else {}
    declared = ("cluster_address", "ansible_host", "warewulf_node_ipaddr")
    for candidate in (host_vars.get(name) for name in declared):
        if candidate and ip_in_networks(candidate, networks):
            return str(ipaddress.ip_address(str(candidate).strip()))
    return ""


def inventory_cluster_addresses(hostvars, hosts, networks):
    return {
        host: (_inventory_address(hostvars[host], networks) if host in hostvars else "")
        for host in hosts or []
    }


def inventory_host_addresses(hostvars, hosts, networks, facts=None):
    found = set()
    for host, address in inventory_cluster_addresses(hostvars, hosts, networks).items():
        host_vars = hostvars[host] if host in hostvars else {}
        host_vars = host_vars if hasattr(host_vars, "get") else {}
        own = (facts or {}).get(host)
        own = own if hasattr(own, "get") else host_vars.get("ansible_facts")
        own = own if hasattr(own, "get") else {}
        candidates = [address, host_vars.get("ansible_host")]
        candidates += [*(own.get("all_ipv4_addresses") or []), *(own.get("all_ipv6_addresses") or [])]
        for candidate in candidates:
            try:
                ip = ipaddress.ip_address(str(candidate).strip())
            except ValueError:
                continue
            if not (ip.is_loopback or ip.is_link_local or ip.is_unspecified):
                found.add(ip)
    return [str(ip) for ip in sorted(found, key=lambda ip: (ip.version, ip))]


def _declared_mac(host_vars, address):
    """The MAC HOST_VARS declare for ADDRESS (see the module's notes), lower case, or ""."""
    mac = str(host_vars.get("cluster_mac") or "").strip().lower()
    if mac:
        return mac
    boot = str(host_vars.get("warewulf_node_ipaddr") or host_vars.get("ansible_host") or "").strip()
    if host_vars.get("warewulf_hwaddr") and boot == address:
        return str(host_vars["warewulf_hwaddr"]).strip().lower().replace("-", ":")
    return ""


def inventory_cluster_macs(hostvars, hosts, networks, on_link=None):
    macs = {}
    for host, address in inventory_cluster_addresses(hostvars, hosts, networks).items():
        if address and (on_link is None or ip_in_networks(address, on_link)):
            macs[address] = _declared_mac(hostvars[host], address)
    return macs


def host_networks(facts):
    """The prefixes of the interfaces in FACTS (a host's own ansible_facts), sorted."""
    facts = facts if hasattr(facts, "get") else {}
    found = set()
    for name in facts.get("interfaces") or []:
        iface = facts.get(name) or facts.get(str(name).replace("-", "_")) or {}
        held = [iface.get("ipv4") or {}] + list(iface.get("ipv4_secondaries") or [])
        for entry in held:
            if entry.get("address") and entry.get("netmask"):
                try:
                    found.add(ipaddress.ip_interface(f"{entry['address']}/{entry['netmask']}").network)
                except ValueError:
                    continue
        for entry in iface.get("ipv6") or []:
            if entry.get("address") and entry.get("prefix") is not None:
                try:
                    found.add(ipaddress.ip_interface(f"{entry['address']}/{entry['prefix']}").network)
                except ValueError:
                    continue
    return [str(net) for net in sorted(found, key=lambda net: (net.version, net))]


def pci_interfaces(facts):
    """The network cards in FACTS (a host's own ansible_facts), by name, sorted: the interfaces on
    the PCI bus, no VLAN, bridge or alias."""
    facts = facts if hasattr(facts, "get") else {}
    names = [str(name) for name in facts.get("interfaces") or [] if not re.search(r"[./]", str(name))]
    cards = [facts.get(name) or facts.get(name.replace("-", "_")) or {} for name in names]
    return sorted(card["device"] for card in cards if "pciid" in card and card.get("device"))


PUBLISHED = re.compile(r"(\S+):(\d+)(?:-(\d+))?->\S+/(tcp|udp)")


def published_ports_closed(lines, tcp=(), udp=()):
    """Of the ports in LINES (docker ps or podman ps, a container's name and its ports a line),
    those open to nobody but the policy's own sources: not among TCP or UDP. One published on
    loopback alone is the host's own."""
    opened = {"tcp": list(tcp), "udp": list(udp)}
    closed = {}
    for line in lines or []:
        name, _, ports = str(line).partition(" ")
        for address, first, last, proto in PUBLISHED.findall(ports):
            try:
                if ipaddress.ip_address(address.strip("[]")).is_loopback:
                    continue
            except ValueError:
                pass  # an address of a form of its own: said rather than left out
            for port in ports_outside(range(int(first), int(last or first) + 1), opened[proto]):
                closed.setdefault((int(port), proto), name)
    return [f"{port}/{proto} ({name})" for (port, proto), name in sorted(closed.items())]


def host_bridges(facts):
    """Of the bridges in FACTS (a host's own ansible_facts), those that are its way out, not
    its containers' or virtual machines': the default route's, and any that has a device of the
    machine in it (a network card, a bond, a VLAN)."""
    facts = facts if hasattr(facts, "get") else {}
    by_name = {
        str(name): facts.get(str(name).replace("-", "_").replace(".", "_").replace(":", "_"))
        or facts.get(name)
        or {}
        for name in facts.get("interfaces") or []
    }
    ways = {(facts.get(f"default_{family}") or {}).get("interface") for family in ("ipv4", "ipv6")}

    def real(name):
        iface = by_name.get(str(name), {})
        return bool(iface.get("pciid")) or iface.get("type") in ("bonding", "team") or "." in str(name)

    outside = [
        name
        for name, iface in by_name.items()
        if iface.get("type") == "bridge" and (name in ways or any(map(real, iface.get("interfaces") or [])))
    ]
    return {"known": bool(by_name), "outside": sorted(outside)}


MAC = re.compile(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}")  # whole: fullmatch


def _fact_mac(facts, address):
    """The MAC of the interface whose addresses (primary or secondary) hold ADDRESS."""
    for name in facts.get("interfaces") or []:
        iface = facts.get(name) or facts.get(name.replace("-", "_")) or {}
        held = [(iface.get("ipv4") or {}).get("address")]
        held += [s.get("address") for s in iface.get("ipv4_secondaries") or []]
        if address in held:
            return str(iface.get("macaddress") or "").lower()
    return None


def cluster_mac_problems(hostvars, hosts, networks, facts):
    """Each host whose address cannot be bound to its declared MAC: no inventory address,
    no MAC declared or not one, or facts read in this run (FACTS, {host: facts}) that show
    another MAC on the interface holding the address (binding it would cut that host
    off). A host FACTS lacks is not compared: it could not be read, and the caller
    handles it; never the fact cache, which may hold a replaced card's MAC."""
    problems = []
    facts = facts or {}
    for host, address in inventory_cluster_addresses(hostvars, hosts, networks).items():
        host_vars = hostvars[host] if host in hostvars else {}
        mac = _declared_mac(host_vars, address)
        if not address:
            problems.append(f"{host}: no inventory address inside the cluster's networks")
        elif not MAC.fullmatch(mac):
            problems.append(f"{host}: cluster_mac {mac!r} is not a MAC like aa:bb:cc:dd:ee:ff")
        elif host in facts:
            seen = _fact_mac(facts[host] or {}, address)
            if seen is None:
                problems.append(f"{host}: no interface holds {address} in its facts")
            elif not seen:
                problems.append(f"{host}: the interface holding {address} has no MAC in its facts")
            elif seen != mac:
                problems.append(f"{host}: {address} is on MAC {seen}, cluster_mac says {mac}")
    return problems


def port_in_ports(port, ports):
    port = int(port)
    for entry in ports or []:
        low, _, high = str(entry).partition("-")
        if int(low) <= port <= int(high or low):
            return True
    return False


def ports_outside(ports, open_ports):
    return [port for port in ports or [] if not port_in_ports(port, open_ports)]


def ssh_sessions_cut(lines, sources, bound, open_ports, interfaces):
    """The sessions whose client could not open a new one under the ingress policy: not
    over loopback or a trusted interface (INTERFACES), not to an open port (OPEN_PORTS),
    and not from SOURCES, or from a bound address (BOUND, {address: mac}) with another
    MAC or one not known (the drop matches every MAC but the declared one). A line is
    "kind users client port interface mac", "-" for an unknown field."""
    cut = []
    for line in lines or []:
        fields = str(line).split()
        if len(fields) < 6:
            continue
        _kind, _users, client, port, dev, mac = fields[:6]
        if dev in list(interfaces or []) + ["lo"] or port_in_ports(port, open_ports):
            continue
        if ip_in_networks(client, sources):
            declared = (bound or {}).get(client)
            if not declared or mac.lower() == declared.lower():
                continue
        cut.append(str(line))
    return cut


def ssh_sessions_of(lines, users):
    wanted = {str(u) for u in users or [] if str(u)}
    return [
        line
        for line in lines or []
        if str(line).split()[:1] == ["ansible"] or wanted & set((str(line).split() + ["", ""])[1].split(","))
    ]


def hosts_file_blocks(text):
    """{host: its block} of TEXT, a hosts file part roles/deepops_hosts wrote: each block
    is a "# host" line and the address lines after it, as written ("# host (skipped ...)",
    a block without addresses, is none)."""
    out, host = {}, None
    for line in (text or "").splitlines():
        head = re.fullmatch(r"# (\S+)", line)
        if head:
            host = head.group(1)
            out[host] = [line]
        elif host and line.strip() and not line.startswith("#"):
            out[host].append(line)
        else:
            host = None
    return {h: "\n".join(lines) + "\n" for h, lines in out.items() if len(lines) > 1}


class FilterModule:
    def filters(self):
        return {
            "networks_invalid": networks_invalid,
            "networks_of_version": networks_of_version,
            "networks_netmask": networks_netmask,
            "time_source_names": time_source_names,
            "cluster_addresses": cluster_addresses,
            "cluster_address_lists": cluster_address_lists,
            "inventory_cluster_addresses": inventory_cluster_addresses,
            "inventory_host_addresses": inventory_host_addresses,
            "inventory_cluster_macs": inventory_cluster_macs,
            "host_bridges": host_bridges,
            "published_ports_closed": published_ports_closed,
            "host_networks": host_networks,
            "pci_interfaces": pci_interfaces,
            "cluster_mac_problems": cluster_mac_problems,
            "ip_in_networks": ip_in_networks,
            "addresses_in_networks": addresses_in_networks,
            "hosts_file_blocks": hosts_file_blocks,
            "port_in_ports": port_in_ports,
            "ports_outside": ports_outside,
            "ssh_sessions_cut": ssh_sessions_cut,
            "ssh_sessions_of": ssh_sessions_of,
        }
