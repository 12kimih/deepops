"""What a netplan change does to the link a session runs over (roles/netplan apply.yml).

before | netplan_connection_changes(after, ifname)
    -> the changes to the definitions that carry kernel interface IFNAME, one line each
       ([] when the change leaves them as they are)

BEFORE and AFTER are netplan's merged configuration (`netplan get all`, the mapping under
`network:`). The definitions that carry IFNAME are the one whose id or set-name is IFNAME
or whose match.name pattern takes it, and what it is built on: a VLAN's link, a bond's or
bridge's member interfaces, recursively. Nameservers do not carry the link and are left
out of the comparison. A change the play itself runs over can cut the run off; apply.yml
refuses it unless the operator names it (netplan_allow_connection_change).

network | netplan_renderer_services
    -> the systemd services that render NETWORK (the mapping under `network:` of
       `netplan get all`), sorted: the global renderer (networkd when none is named) and
       each device's own, systemd-networkd for networkd and NetworkManager for
       NetworkManager; nm-devices are NetworkManager's whatever is named. roles/netplan
       refuses to mask one of them (netplan_conflicting_manager).
"""

import fnmatch

# netplan(5) device types: the sections a device definition sits in.
SECTIONS = ("ethernets", "modems", "wifis", "bonds", "bridges", "vlans", "vrfs", "tunnels",
            "dummy-devices", "virtual-ethernets", "nm-devices")  # fmt: skip
IGNORED = {"nameservers"}


def _devices(network):
    """{(section, id): definition} of a merged configuration."""
    network = network or {}
    return {(s, i): d or {} for s in SECTIONS for i, d in (network.get(s) or {}).items()}


def _carriers(devices, ifname):
    """The (section, id) keys of the definitions that carry IFNAME, with what they rest on."""
    found = set()
    for key, d in devices.items():
        pattern = (d.get("match") or {}).get("name")
        if (
            key[1] == ifname
            or d.get("set-name") == ifname
            or (pattern and fnmatch.fnmatchcase(ifname, pattern))
        ):
            found.add(key)
    pending = list(found)
    while pending:
        d = devices[pending.pop()]
        for name in [d.get("link")] + list(d.get("interfaces") or []):
            for key in devices:
                if name and key[1] == name and key not in found:
                    found.add(key)
                    pending.append(key)
    return found


def netplan_connection_changes(before, after, ifname):
    old, new = _devices(before), _devices(after)
    keys = _carriers(old, ifname) | _carriers(new, ifname)
    changes = []
    if keys and (before or {}).get("renderer") != (after or {}).get("renderer"):
        changes.append(f"renderer {(before or {}).get('renderer')} -> {(after or {}).get('renderer')}")
    for section, name in sorted(keys):
        a, b = old.get((section, name)), new.get((section, name))
        if a is None or b is None:
            changes.append(f"{section}.{name} {'added' if a is None else 'removed'}")
            continue
        differ = sorted(k for k in set(a) | set(b) if k not in IGNORED and a.get(k) != b.get(k))
        if differ:
            changes.append(f"{section}.{name}: {', '.join(differ)}")
    return changes


# netplan(5) renderer names and the services that do the rendering.
RENDERER_SERVICES = {"networkd": "systemd-networkd", "NetworkManager": "NetworkManager"}


def netplan_renderer_services(network):
    network = network or {}
    default = network.get("renderer") or "networkd"
    names = {default}
    for section in SECTIONS:
        for definition in (network.get(section) or {}).values():
            renderer = (definition or {}).get("renderer") or default
            names.add("NetworkManager" if section == "nm-devices" else renderer)
    return sorted(RENDERER_SERVICES.get(name, name) for name in names)


class FilterModule:
    def filters(self):
        return {
            "netplan_connection_changes": netplan_connection_changes,
            "netplan_renderer_services": netplan_renderer_services,
        }
