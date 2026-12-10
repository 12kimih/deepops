"""Warewulf 4 (roles/warewulf): its node registry from the inventory, and its images.

ref | warewulf_image_name     -> "rockylinux-9.9" (the name an image is imported under)
ref | warewulf_image_source   -> "docker://ghcr.io/warewulf/warewulf-rockylinux@sha256:..."
ipaddr | warewulf_network(netmask) -> "10.0.0.0"
hostvars | warewulf_nodes(hosts, profile) -> the `nodes` of nodes.conf
nodes | warewulf_hosts        -> ["10.0.2.1 n1", ...], the nodes' hosts-file lines
settings | warewulf_profile_fields -> the deepops profile of nodes.conf

nodes.conf is Warewulf's node registry, "edited directly or managed with configuration
management" (Node Configuration). Each node is a host of [warewulf-node]: its name is
the inventory name, its address on the provisioning network warewulf_ipaddr (default
ansible_host) and its boot interface's hardware address warewulf_hwaddr, both from its
host_vars; the profile holds what every node shares. Field names are nodes.conf's own
(internal/pkg/node/datastructure.go, v4.7.2): "network devices", "image name",
"system overlay", "runtime overlay".
"""

import ipaddress
import re

# A MAC address as Warewulf takes it (--hwaddr, lower case, colons).
MAC = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")
# What Warewulf accepts as an image name (internal/pkg/image/util.go ValidName): word
# characters, -, . and :, never . or .. alone.
IMAGE_NAME = re.compile(r"^[\w.:-]+$")
# The network device every node boots on, as the quickstarts and OpenHPC name it.
NETNAME = "default"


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


def warewulf_profile_fields(settings):
    """The deepops profile, as OpenHPC 4.2.1's "nodes" profile (sections 5.2, 5.5,
    5.6): the image, the site overlays (system: the node configuration, the server's
    time zone, not the SSH host keys; runtime: the users, the secrets, the SSH host
    keys), the boot network's shared settings, the Slurm controller's tag, then the
    site's own fields (settings["extra"]) over it. SETTINGS: image, system_overlay,
    runtime_overlay, netdev, netmask, gateway, dns_servers, slurmctld, extra."""
    profile = {
        "comment": "deepops: every node of [warewulf-node] (roles/warewulf)",
        "image name": str(settings["image"]),
        "system overlay": [str(settings["system_overlay"]), "localtime", "~ssh.host_keys"],
        "runtime overlay": ["syncuser", str(settings["runtime_overlay"]), "ssh.host_keys"],
    }
    netdev = _profile_netdev(settings)
    if netdev:
        profile["network devices"] = {NETNAME: netdev}
    if settings.get("slurmctld"):
        profile["tags"] = {"slurmctld": str(settings["slurmctld"])}
    for key, value in (settings.get("extra") or {}).items():
        profile[str(key)] = value
    return profile


def warewulf_nodes(hostvars, hosts, profile):
    """{name: node} for nodes.conf: each host of HOSTS with the default profile and
    PROFILE, and its boot device's address and hardware address from its HOSTVARS
    (warewulf_ipaddr, else ansible_host; warewulf_hwaddr; warewulf_netdev where it
    differs from the profile's). A host without a hardware address, or two hosts with
    one address, are refused: a node nobody can tell apart never boots its own image."""
    nodes, seen = {}, {}
    for host in hosts or []:
        hv = hostvars[host]
        hwaddr = str(hv.get("warewulf_hwaddr") or "").strip().lower().replace("-", ":")
        if not MAC.fullmatch(hwaddr):
            raise ValueError(f"{host}: warewulf_hwaddr is the boot interface's MAC address, not {hwaddr!r}")
        ipaddr = str(hv.get("warewulf_ipaddr") or hv.get("ansible_host") or "").strip()
        try:
            ipaddress.IPv4Address(ipaddr)
        except ValueError:
            raise ValueError(
                f"{host}: warewulf_ipaddr (or ansible_host) is its IPv4 address, not {ipaddr!r}"
            ) from None
        for key, value in (("hardware address", hwaddr), ("address", ipaddr)):
            if (key, value) in seen:
                raise ValueError(f"{host} and {seen[(key, value)]} have the same {key} {value}")
            seen[(key, value)] = host
        netdev = {"hwaddr": hwaddr, "ipaddr": ipaddr}
        if hv.get("warewulf_netdev"):
            netdev["device"] = str(hv["warewulf_netdev"])
        nodes[str(host)] = {"profiles": ["default", str(profile)], "network devices": {NETNAME: netdev}}
    return nodes


def warewulf_hosts(nodes):
    """The hosts-file lines of NODES (warewulf_nodes): "address name", each node by its
    boot device, as the server's host overlay lists them (overlays/host etc/hosts.ww)."""
    return [f"{node['network devices'][NETNAME]['ipaddr']} {name}" for name, node in (nodes or {}).items()]


class FilterModule:
    def filters(self):
        return {
            "warewulf_hosts": warewulf_hosts,
            "warewulf_image_name": warewulf_image_name,
            "warewulf_image_source": warewulf_image_source,
            "warewulf_network": warewulf_network,
            "warewulf_nodes": warewulf_nodes,
            "warewulf_profile_fields": warewulf_profile_fields,
        }
