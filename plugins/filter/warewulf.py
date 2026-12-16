"""Warewulf 4 (roles/warewulf): its node registry from the inventory, and its images.

ref | warewulf_image_name     -> "rockylinux-9.9" (the name an image is imported under)
ref | warewulf_image_source   -> "docker://ghcr.io/warewulf/warewulf-rockylinux@sha256:..."
ipaddr | warewulf_network(netmask) -> "10.0.0.0"
hostvars | warewulf_nodes(hosts, profile, devices, netdev) -> the `nodes` of nodes.conf
hostvars | warewulf_sets(hosts, profile, image) -> {set: {image, hosts}}, the node sets
nodes | warewulf_hosts        -> ["10.0.2.1 n1", ...], the nodes' hosts-file lines
settings | warewulf_profile_fields -> the deepops profile of nodes.conf
server_file | warewulf_id_squatters(image_file) -> names only the image has, on a server id
server_file | warewulf_id_moves(image_file, low, high) -> {name: [from, to]} for those
server_file | warewulf_id_renumbered(image_file) -> names both have, numbered apart

nodes.conf is Warewulf's node registry, "edited directly or managed with configuration
management" (Node Configuration). Each node is a host of [warewulf-node]: its name is
the inventory name, its address on the provisioning network warewulf_node_ipaddr
(default ansible_host; warewulf_ipaddr is the server's) and its boot interface's hardware address warewulf_hwaddr, both from its
host_vars; the profile holds what every node shares. Further network devices (IPoIB, a
second network) are warewulf_network_devices, {network name: nodes.conf's fields}: the
server's value is the profile's, what every node shares (device, type, netmask), and a
node's own the fields where it differs (its address), as `wwctl node set --netname`
sets them (Node Configuration, Network). Field names are nodes.conf's own
(internal/pkg/node/datastructure.go, v4.7.2): "network devices", "image name",
"system overlay", "runtime overlay".

A node set is the nodes that boot one image with one profile (login hosts, compute
nodes): a node's set is its warewulf_node_set, else the role's profile (warewulf_profile).
Each set is a profile of its name, and boots its own image: the role's image for the
role's profile, <image>-<set> for any other, so a set's roles never reach another's.
"""

import ipaddress
import re

# A MAC address as Warewulf takes it (--hwaddr, lower case, colons).
MAC = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")
# What Warewulf accepts as an image name (internal/pkg/image/util.go ValidName): word
# characters, -, . and :, never . or .. alone.
IMAGE_NAME = re.compile(r"^[\w.:-]+$")
# A node set's name, which names its profile and its image: what a Warewulf profile and
# image may be named, without the separators either gives a meaning.
SET_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
# The network device every node boots on, as the quickstarts and OpenHPC name it.
NETNAME = "default"
# A network device's fields in nodes.conf (internal/pkg/node/datastructure.go NetDev,
# v4.7.2): a name outside them is a typo Warewulf would drop without a word.
NETDEV_FIELDS = (
    "type",
    "onboot",
    "device",
    "hwaddr",
    "ipaddr",
    "netmask",
    "gateway",
    "ipaddr6",
    "prefixlen6",
    "gateway6",
    "mtu",
    "tags",
)


def _split(ref):
    """(repository, tag, digest) of REPO:TAG@sha256:...; a ref without both is refused:
    the role imports only what was reviewed, by digest."""
    m = re.fullmatch(r"([^@\s]+):([\w][\w.-]*)@(sha256:[0-9a-f]{64})", str(ref))
    if not m:
        raise ValueError(f"{ref!r} is not REPOSITORY:TAG@sha256:<digest>")
    return m.group(1), m.group(2), m.group(3)


def warewulf_image_name(ref):
    """The name an image is imported under: the repository's last part without the
    project's warewulf- prefix, and the tag (warewulf-rockylinux:9.9 -> rockylinux-9.9),
    as the quickstarts name theirs (rockylinux-9). A new tag is a new name."""
    repo, tag, _ = _split(ref)
    name = f"{repo.rsplit('/', 1)[-1].removeprefix('warewulf-')}-{tag}"
    if name in (".", "..") or not IMAGE_NAME.fullmatch(name):
        raise ValueError(f"{ref!r} gives no valid image name ({name!r})")
    return name


def warewulf_image_source(ref):
    """The docker:// source `wwctl image import` takes for REF, by digest alone: the
    image library it uses refuses a reference with both a tag and a digest."""
    repo, _, digest = _split(ref)
    return f"docker://{repo}@{digest}"


def warewulf_network(ipaddr, netmask):
    """The network address of IPADDR with NETMASK (warewulf.conf network)."""
    return str(ipaddress.IPv4Network(f"{ipaddr}/{netmask}", strict=False).network_address)


def _profile_netdev(settings):
    netdev = {}
    if settings.get("netdev"):
        netdev["device"] = str(settings["netdev"])
    if settings.get("netmask"):
        netdev["netmask"] = str(settings["netmask"])
    if settings.get("gateway"):
        netdev["gateway"] = str(settings["gateway"])
    tags = {f"DNS{i}": str(s) for i, s in enumerate(settings.get("dns_servers") or [], 1)}
    if tags:
        netdev["tags"] = tags
    return netdev


def _devices(devices, where):
    """{network name: {field: str}} of DEVICES (warewulf_network_devices), checked: the
    boot device is the role's own settings, and only nodes.conf's fields are taken."""
    out = {}
    for name, fields in (devices or {}).items():
        if name == NETNAME:
            raise ValueError(
                f"{where}: {NETNAME!r} is the boot device: warewulf_netdev, warewulf_hwaddr, warewulf_node_ipaddr set it"
            )
        if not isinstance(fields, dict):
            raise ValueError(f"{where}: network device {name!r} is a mapping of nodes.conf's fields")
        unknown = sorted(set(fields) - set(NETDEV_FIELDS))
        if unknown:
            raise ValueError(
                f"{where}: network device {name!r}: {', '.join(unknown)} not one of {', '.join(NETDEV_FIELDS)}"
            )
        out[str(name)] = {str(key): _field(key, value) for key, value in fields.items()}
    return out


def _field(key, value):
    """A field as nodes.conf holds it: text, tags a mapping of text, a hardware address
    in lower case as --hwaddr takes it."""
    if key == "tags":
        return {str(k): str(v) for k, v in value.items()}
    return str(value).lower() if key == "hwaddr" else str(value)


def warewulf_profile_fields(settings):
    """The deepops profile, as OpenHPC 4.2.1's "nodes" profile (sections 5.2, 5.5,
    5.6): the image, the site overlays (system: the node configuration, the server's
    time zone, not the SSH host keys; runtime: the users, the secrets, the SSH host
    keys), the boot network's shared settings, then the site's own fields (settings["extra"]) over it. SETTINGS: image, system_overlay,
    runtime_overlay, netdev, netmask, gateway, dns_servers, network_devices,
    ipxe_menu_entry (the IPXEMenuEntry tag), kernel_args (the image's own, which
    Warewulf appends to the default profile's), extra, and set (the node set it is the
    profile of, for its comment)."""
    who = f"the node set {settings['set']}" if settings.get("set") else "every node of [warewulf-node]"
    profile = {
        "comment": f"deepops: {who} (roles/warewulf)",
        "image name": str(settings["image"]),
        "system overlay": [str(settings["system_overlay"]), "localtime", "~ssh.host_keys"],
        "runtime overlay": ["syncuser", str(settings["runtime_overlay"]), "ssh.host_keys"],
    }
    devices = {NETNAME: _profile_netdev(settings)} | _devices(settings.get("network_devices"), "the profile")
    devices = {name: fields for name, fields in devices.items() if fields}
    if devices:
        profile["network devices"] = devices
    tags = {}
    if settings.get("ipxe_menu_entry"):
        tags["IPXEMenuEntry"] = str(settings["ipxe_menu_entry"])
    if tags:
        profile["tags"] = tags
    if settings.get("kernel_args"):
        profile["kernel"] = {"args": [str(arg) for arg in settings["kernel_args"]]}
    for key, value in (settings.get("extra") or {}).items():
        profile[str(key)] = value
    return profile


def warewulf_profile_overlays(profiles):
    """The overlays a node of PROFILES (registry entries, the later over the earlier) gets,
    system and runtime, each once: "~name" in a later profile takes an earlier one's out
    (Warewulf, Profiles, Negation)."""
    found = []
    for kind in ("system overlay", "runtime overlay"):
        names = [str(name) for profile in profiles for name in (profile or {}).get(kind) or []]
        kept = []
        for name in names:
            if name.startswith("~"):
                kept = [k for k in kept if k != name[1:]]
            elif name not in kept:
                kept.append(name)
        found += [name for name in kept if name not in found]
    return found


def _node_set(host, hostvars, profile):
    """HOST's node set: its warewulf_node_set, else PROFILE (the role's own)."""
    name = str(hostvars[host].get("warewulf_node_set") or profile)
    if not SET_NAME.fullmatch(name):
        raise ValueError(f"{host}: warewulf_node_set is a name of letters, digits, _ and -, not {name!r}")
    return name


def warewulf_sets(hostvars, hosts, profile, image):
    """{set: {"image": its image's name, "hosts": [its hosts]}} of HOSTS by their node
    set (warewulf_node_set, else PROFILE), PROFILE's set first and always there: it
    boots IMAGE, every other set <IMAGE>-<set>."""
    sets = {str(profile): {"image": str(image), "hosts": []}}
    for host in hosts or []:
        name = _node_set(host, hostvars, profile)
        entry = sets.setdefault(name, {"image": f"{image}-{name}", "hosts": []})
        entry["hosts"].append(str(host))
    for name, entry in sets.items():
        if not IMAGE_NAME.fullmatch(entry["image"]):
            raise ValueError(f"node set {name}: {entry['image']!r} is no valid image name")
    return sets


def warewulf_nodes(
    hostvars, hosts, profile, devices=None, netdev=None, sets=None, fstab=None, own_fstab=None
):
    """{name: node} for nodes.conf: each host of HOSTS with the default profile and its
    node set's (warewulf_node_set, else PROFILE), and its boot device's address and hardware address from its HOSTVARS
    (warewulf_node_ipaddr, else ansible_host; warewulf_hwaddr; warewulf_node_netdev where it
    differs from NETDEV, the profile's), and the fields of its further network devices
    (warewulf_network_devices) that differ from DEVICES, the profile's: a node carries
    only what is its own. A node of another set compares with its set's profile: SETS
    (warewulf_node_sets) replaces network_devices and netdev there. A node with mounts of
    its own (OWN_FSTAB, {host: [fstab entries]}: its local disks) gets the profile's
    FSTAB (warewulf_fstab) and then its own as its resources: Warewulf's fstab overlay
    writes a node's /etc/fstab at every boot from that, and a node's resources key
    stands for the profile's whole. A host without
    a hardware address, or two hosts with one address, are refused: a node nobody can
    tell apart never boots its own image."""
    nodes, seen = {}, {}
    for host in hosts or []:
        hv = hostvars[host]
        node_set = _node_set(host, hostvars, profile)
        own_set = (sets or {}).get(node_set) or {}
        shared = _devices(own_set.get("network_devices", devices), f"node set {node_set}")
        set_netdev = own_set.get("netdev", netdev)
        hwaddr = str(hv.get("warewulf_hwaddr") or "").strip().lower().replace("-", ":")
        if not MAC.fullmatch(hwaddr):
            raise ValueError(f"{host}: warewulf_hwaddr is the boot interface's MAC address, not {hwaddr!r}")
        ipaddr = str(hv.get("warewulf_node_ipaddr") or hv.get("ansible_host") or "").strip()
        try:
            ipaddress.IPv4Address(ipaddr)
        except ValueError:
            raise ValueError(
                f"{host}: warewulf_node_ipaddr (or ansible_host) is its IPv4 address, not {ipaddr!r}"
            ) from None
        own = {
            name: {k: v for k, v in fields.items() if shared.get(name, {}).get(k) != v}
            for name, fields in _devices(hv.get("warewulf_network_devices"), host).items()
        }
        own = {name: fields for name, fields in own.items() if fields}
        claims = [("hardware address", hwaddr), ("address", ipaddr)] + [
            (key, fields[field])
            for fields in own.values()
            for key, field in (("hardware address", "hwaddr"), ("address", "ipaddr"))
            if fields.get(field)
        ]
        for key, value in claims:
            if (key, value) in seen:
                raise ValueError(f"{host} and {seen[(key, value)]} have the same {key} {value}")
            seen[(key, value)] = host
        node_netdev = {"hwaddr": hwaddr, "ipaddr": ipaddr}
        if hv.get("warewulf_node_netdev") and str(hv["warewulf_node_netdev"]) != str(set_netdev or ""):
            node_netdev["device"] = str(hv["warewulf_node_netdev"])
        nodes[str(host)] = {
            "profiles": ["default", node_set],
            "network devices": {NETNAME: node_netdev} | own,
        }
        mounts = (own_fstab or {}).get(str(host)) or []
        if mounts:
            taken = [str(entry["file"]) for entry in fstab or []]
            for entry in mounts:
                if str(entry["file"]) in taken:
                    raise ValueError(
                        f"{host}: {entry['file']} is mounted twice (warewulf_fstab and its own disks)"
                    )
                taken.append(str(entry["file"]))
            nodes[str(host)]["resources"] = {
                "fstab": [dict(e) for e in fstab or []] + [dict(e) for e in mounts]
            }
    return nodes


def warewulf_hosts(nodes):
    """The hosts-file lines of NODES (warewulf_nodes): "address name", each node by its
    boot device, as the server's host overlay lists them (overlays/host etc/hosts.ww)."""
    return [f"{node['network devices'][NETNAME]['ipaddr']} {name}" for name, node in (nodes or {}).items()]


def _ids(text):
    """{name: id} of a passwd or group file's text."""
    out = {}
    for line in (text or "").splitlines():
        fields = line.split(":")
        if len(fields) > 2 and fields[2].isdigit():
            out.setdefault(fields[0], int(fields[2]))
    return out


def warewulf_id_squatters(server_text, image_text):
    """The names of an image's passwd or group file (IMAGE_TEXT) that the server's
    (SERVER_TEXT) lacks and whose number is one of the server's names', sorted.

    `wwctl image syncuser` gives an image the server's number for each name both have,
    renumbering the image's files, and keeps the names only the image has; it stops where
    such a name holds a number the server gives another ("id(985) collision:
    host(unbound) image(cockpit-wsinstance)"), and Warewulf's resolution is to "add
    'cockpit-wsinstance' to the local host and re-run syncuser" (its warning). The nodes'
    files merge the same way (the syncuser overlay), so the name would share the number
    there. These are the names to add to the server first."""
    server, image = _ids(server_text), _ids(image_text)
    taken = set(server.values())
    return sorted(name for name, number in image.items() if name not in server and number in taken)


def warewulf_id_moves(server_text, image_text, low=201, high=999):
    """{name: [number, new number]} for each of warewulf_id_squatters: the lowest system
    numbers (LOW to HIGH, login.defs' SYS_UID_MIN to SYS_UID_MAX) that neither file uses,
    in name order, so a run makes the same choice again."""
    used = set(_ids(server_text).values()) | set(_ids(image_text).values())
    image, moves = _ids(image_text), {}
    free = (n for n in range(int(low), int(high) + 1) if n not in used)
    for name in warewulf_id_squatters(server_text, image_text):
        to = next(free, None)
        if to is None:
            raise ValueError(f"no free system number from {low} to {high} for {name}")
        moves[name] = [image[name], to]
    return moves


def warewulf_id_renumbered(server_text, image_text):
    """The names both files have under different numbers, sorted: what `wwctl image
    syncuser --write` renumbers in the image (its files' owners with them)."""
    server, image = _ids(server_text), _ids(image_text)
    return sorted(name for name, number in image.items() if name in server and server[name] != number)


def warewulf_image_without_people(files, low, high, services=()):
    """FILES ({passwd, group, shadow, gshadow: text}, an image's account files) without
    the entries in the people range, LOW to HIGH: each passwd line whose UID and each
    group line whose GID is in it, and the shadow (gshadow) line of each name so
    dropped; every other line as it was. Where the image's nodes read the directory,
    that range is the directory's, and what the image holds there are the copies
    `wwctl image syncuser` gave it of the server's accounts: the nodes' merge (the
    server's files, then the names only the image has) would give them back once the
    server's own were retired. SERVICES (numbers) stay: deepops' service accounts and
    groups, whose fixed numbers may lie in the range."""
    low, high = int(low), int(high)
    services = {int(n) for n in services or ()}

    def keep(text):
        kept, dropped = [], []
        for line in (text or "").splitlines():
            parts = line.split(":")
            number = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else None
            if number is not None and low <= number <= high and number not in services:
                dropped.append(parts[0])
            else:
                kept.append(line)
        return kept, dropped

    def without(text, names):
        return [line for line in (text or "").splitlines() if line.split(":", 1)[0] not in names]

    users_kept, users = keep(files.get("passwd"))
    groups_kept, groups = keep(files.get("group"))
    out = {
        "passwd": users_kept,
        "group": groups_kept,
        "shadow": without(files.get("shadow"), set(users)),
        "gshadow": without(files.get("gshadow"), set(groups)),
    }
    return {
        "files": {
            name: "".join(line + "\n" for line in lines) for name, lines in out.items() if name in files
        },
        "users": users,
        "groups": groups,
    }


def warewulf_parents(paths, top="/etc"):
    """The directories below TOP that hold PATHS, each once, parents first: what an
    overlay must make, as the image has them, for a file it takes from the image
    (/etc/sssd and /etc/sssd/conf.d for /etc/sssd/conf.d/x.conf)."""
    out = []
    for path in paths or ():
        parts = str(path).rstrip("/").split("/")[:-1]
        for i in range(len(top.rstrip("/").split("/")) + 1, len(parts) + 1):
            parent = "/".join(parts[:i])
            if parent.startswith(top.rstrip("/") + "/") and parent not in out:
                out.append(parent)
    return out


class FilterModule:
    def filters(self):
        return {
            "warewulf_hosts": warewulf_hosts,
            "warewulf_id_moves": warewulf_id_moves,
            "warewulf_id_renumbered": warewulf_id_renumbered,
            "warewulf_id_squatters": warewulf_id_squatters,
            "warewulf_image_name": warewulf_image_name,
            "warewulf_image_without_people": warewulf_image_without_people,
            "warewulf_image_source": warewulf_image_source,
            "warewulf_network": warewulf_network,
            "warewulf_nodes": warewulf_nodes,
            "warewulf_parents": warewulf_parents,
            "warewulf_profile_fields": warewulf_profile_fields,
            "warewulf_profile_overlays": warewulf_profile_overlays,
            "warewulf_sets": warewulf_sets,
        }
