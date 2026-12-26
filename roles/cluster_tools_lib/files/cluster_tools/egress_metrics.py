"""egress_metrics: what the egress policy cannot block: tunnel programs ended, the rest as
node_exporter metrics.

    egress-policy-metrics CONFIG.json PATH

roles/egress_policy limits where users' connections may go. It cannot stop a user from
serving on every address, nor a tunnel over a port it allows (ngrok on 443). So this ends
each tunnel program a person runs (CONFIG's tunnel_mode, cluster_tools.forbidden; not one
the site allows; nobody is exempt) and reports the rest, read from
/proc and the policy's nftables table. A tailscaled that lets a Tailscale Funnel through
is the tunnel program "tailscale funnel" (FUNNEL), and one that advertises routes or an
exit node "tailscale routes" (ROUTES), whether or not the site allows tailscaled:

  egress_policy_rejected_packets_total{reason}  the table's reject counters
  egress_policy_user_rejected_packets{reason,user}
                                                whom it refuses now: a user's rejected
                                                attempts since their first, gone 10
                                                minutes after their last
  egress_policy_connection_destinations{user}   the addresses a user opened new outbound
                                                connections to on a limited port in the
                                                last 10 minutes (a count: no address is
                                                a label)
  egress_policy_connection_user_limit{per}, egress_policy_connection_user_burst
                                                the limit on them, of one user to one
                                                address (CONFIG's connection_rate and
                                                connection_burst)
  egress_policy_audit_packets_total{reason,user,proto,port}
                                                in audit mode, what would be rejected,
                                                let through and counted per user,
                                                protocol and destination port
  egress_policy_user_listener{proto,address,port,user,process,exposed}
                                                1 per non-loopback listening socket of a user
  egress_policy_tunnel_processes{user,process,allowed}
                                                running tunnel programs, ssh -R to a host
                                                outside the cluster among them; allowed:
                                                the site lets people run it, or the user is
                                                an administrator
  egress_policy_tailscaled_silent{user}
                                                tailscaleds whose socket is on a filesystem
                                                that does not answer (waiting()): each is held
                                                to share, as any that does not say
  rule_ended_timestamp_seconds{rule="tunnel",user,process}
                                                when a tunnel program of the user was ended
                                                (for an hour after)
  egress_policy_metrics_timestamp_seconds       when this was measured

A user is a uid in user_uids (the policy's restricted ranges: system accounts and
root are not). exposed is "false" when the host has no address outside the cluster's own
networks the socket answers on (cluster_networks: a node behind a gateway), or the
inbound filter (roles/ingress_policy's table) keeps the port from outside the cluster (it is not an open port, the socket is
bound to an internal address, or the table keeps the cgroup of the socket's process,
user.slice, to the cluster's hosts: ingress_policy_people_sockets_cluster_only), else
"true". A UDP socket on an ephemeral port is a client's, not a server's, and is left
out. CONFIG holds table (the egress policy's), inbound_table (the ingress policy's),
user_uids ("A-B" or "N") and tunnel_programs (a name, or "program subcommand" such as
"code tunnel"). The file is written atomically.
Python 3.9 or newer, standard library only.
"""

import getopt
import ipaddress
import json
import os
import pwd
import re
import sys
import time
from collections import Counter
from pathlib import Path

from . import config, enforcement, forbidden, proc, procfs, prom, unix_http
from .cli import run_main
from .exits import CANNOT_RUN
from .files import read_textfile, write_atomic
from .prom import series

# Programs whose script names the tool (node lt, python3 pagekite.py).
INTERPRETERS = {"node", "nodejs", "python", "python3", "ruby", "perl", "bash", "sh", "deno", "bun"}
TCP_LISTEN = "0A"
UDP_UNCONNECTED = "07"


def uid_ranges(specs):
    out = []
    for spec in specs:
        low, _, high = str(spec).partition("-")
        out.append((int(low), int(high or low)))
    return out


def in_ranges(value, ranges):
    return any(low <= value <= high for low, high in ranges)


def decode_address(hexaddr):
    """An address as /proc/net/{tcp,udp}{,6} prints it: 32-bit words in host order."""
    raw = bytes.fromhex(hexaddr)
    words = (
        b"".join(raw[i : i + 4][::-1] for i in range(0, len(raw), 4)) if sys.byteorder == "little" else raw
    )
    return ipaddress.ip_address(words)


def is_loopback(addr):
    mapped = getattr(addr, "ipv4_mapped", None)
    return addr.is_loopback or bool(mapped and mapped.is_loopback)


def sockets(proc_root, proto, ephemeral):
    """(address, port, uid, inode) of each listening socket of PROTO."""
    found = []
    for suffix in ("", "6"):
        path = Path(proc_root, "net", proto + suffix)
        try:
            lines = path.read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            f = line.split()
            if len(f) < 10:
                continue
            local, remote, state, uid, inode = f[1], f[2], f[3], int(f[7]), f[9]
            addr_hex, port_hex = local.split(":")
            port = int(port_hex, 16)
            if proto == "tcp" and state != TCP_LISTEN:
                continue
            if proto == "udp":
                if (
                    state != UDP_UNCONNECTED
                    or int(remote.split(":")[1], 16)
                    or ephemeral[0] <= port <= ephemeral[1]
                ):
                    continue
            found.append((decode_address(addr_hex), port, uid, inode))
    return found


def ephemeral_ports(proc_root):
    try:
        low, high = Path(proc_root, "sys/net/ipv4/ip_local_port_range").read_text().split()
        return int(low), int(high)
    except (OSError, ValueError):
        return 32768, 60999


def process(proc_root, pid, ranges):
    """(uid, names, argv) of process PID of a user in RANGES, or None: gone, or another's."""
    entry = Path(proc_root, str(pid))
    uid = procfs.uid(procfs.read(entry / "status"))
    if uid is None or not in_ranges(uid, ranges):  # gone meanwhile, or another's
        return None
    argv = [a for a in (procfs.read(entry / "cmdline") or "").split("\0") if a]
    names = {procfs.comm(proc_root, pid)}
    try:
        names.add(os.path.basename(os.readlink(entry / "exe")).removesuffix(" (deleted)"))
    except OSError:
        pass
    if argv:
        names.add(os.path.basename(argv[0]))
        if os.path.basename(argv[0]) in INTERPRETERS and len(argv) > 1:
            names.add(os.path.basename(argv[1]))
    return uid, names, argv


def processes(proc_root, ranges):
    """{pid: (uid, names, argv)} of the processes of users in RANGES."""
    found = {
        int(e.name): process(proc_root, e.name, ranges) for e in Path(proc_root).iterdir() if e.name.isdigit()
    }
    return {pid: p for pid, p in found.items() if p}


def top_cgroup(proc_root, pid):
    """The first cgroup below the root of process PID (user.slice), "" if unknown."""
    for line in procfs.lines(procfs.read(Path(proc_root, str(pid), "cgroup"))):
        if line.startswith("0::/"):  # the unified hierarchy, cgroups(7)
            return line[4:].split("/")[0]
    return ""


def socket_owners(proc_root, pids, inodes):
    """{inode: (program name, top cgroup)} for the sockets in INODES, from the processes
    in PIDS."""
    owners = {}
    for pid in sorted(pids):
        fd_dir = Path(proc_root, str(pid), "fd")
        try:
            fds = list(fd_dir.iterdir())
        except OSError:
            continue
        comm = procfs.comm(proc_root, pid)
        cgroup = top_cgroup(proc_root, pid)
        for fd in fds:
            try:
                target = os.readlink(fd)
            except OSError:
                continue
            if target.startswith("socket:[") and target[8:-1] in inodes:
                owners.setdefault(target[8:-1], (comm, cgroup))
    return owners


SSH_OPTIONS = "1246ab:c:e:fgi:kl:m:no:p:qstvxAB:CD:E:F:GI:J:KL:MNO:P:Q:R:S:TVw:W:XYy"  # ssh(1)
SSH_REVERSE = "ssh -R"


def ssh_reverse(argv, hosts=()):
    """Whether ARGV is an ssh that publishes a port of this host (or a network device) on
    the one it logs in to: -R, -w, or -o RemoteForward/Tunnel. One to a host of the cluster
    (HOSTS) stays inside. A forward named in the user's own ssh_config, or asked for on the
    running connection (~C), does not show in the arguments."""
    try:
        options, rest = getopt.getopt(argv[1:], SSH_OPTIONS)
    except getopt.GetoptError:
        return False
    if not rest or rest[0].removeprefix("ssh://").rpartition("@")[2].partition(":")[0] in hosts:
        return False
    return any(
        name in ("-R", "-w")
        or (name == "-o" and re.match(r"\s*(remoteforward|tunnel)\b", value, re.IGNORECASE))
        for name, value in options
    )


def is_program(program, names):
    """Whether one of NAMES is PROGRAM, or a release's file of it (frpc_linux_amd64_v0.3)."""
    release = re.compile(re.escape(program) + r"[-_.](?:linux|v?[0-9])")
    return any(name == program or release.match(name) for name in names)


# Tailscale Funnel: a tailscaled serves a port of this host to the whole internet through
# Tailscale's relays (tailscale.com/kb/1223/funnel), past the egress policy as any tunnel.
# A site that allows tailscaled allows a mesh VPN its tailnet's members reach, never this,
# unless it lists FUNNEL among tunnel_programs_allowed too (or leaves it out of
# tunnel_programs: not watched). A tailscaled lets one through
# when its serve configuration does (shares()); the foreground `tailscale funnel` command
# is the same program by its first argument (tunnel_programs).
FUNNEL = "tailscale funnel"
# A tailscaled that offers its tailnet more than this host: routes to a network it
# reaches (a subnet router, tailscale.com/kb/1019/subnets) or every address (an exit
# node, which advertises the default routes). It opens the cluster's networks to devices
# outside, so it is FUNNEL's kind: never what allowing tailscaled allows. Its preferences
# say so (GET prefs, ipn.Prefs: AdvertiseRoutes).
ROUTES = "tailscale routes"
# tailscaled's LocalAPI (tailscale.com, read 2026-12-13): the socket it listens on, its
# -socket flag or Linux's default (paths.DefaultTailscaledSocket); the Host its clients send
# (apitype.LocalAPIHost), the only one it answers without a password (localapi validHost);
# and its serve configuration (GET serve-config, ipn.ServeConfig), which root may read
# (ipnserver actor: uid 0 is a local administrator). AllowFunnel maps each host:port it
# lets through to true, at the top and in each Foreground session's own configuration.
TAILSCALED_SOCKET = "/var/run/tailscale/tailscaled.sock"
LOCALAPI_HOST = "local-tailscaled.sock"
SERVE_CONFIG = "/localapi/v0/serve-config"
PREFS = "/localapi/v0/prefs"
LOCALAPI_TIMEOUT = 5


def tailscaled_socket(argv):
    """The socket the tailscaled of ARGV listens on: its socket flag (Go's flag package: one
    dash or two, the value after = or as the next argument), else the default."""
    args = argv[1:]
    for n, arg in enumerate(args):
        name, eq, value = arg.lstrip("-").partition("=")
        if arg.startswith("-") and name == "socket":
            return value if eq else (args[n + 1] if n + 1 < len(args) else TAILSCALED_SOCKET)
    return TAILSCALED_SOCKET


def funnel_open(serve):
    """Whether a serve configuration (ipn.ServeConfig) lets any Funnel through."""
    serve = serve or {}
    configs = [serve, *(serve.get("Foreground") or {}).values()]
    return any(any((c or {}).get("AllowFunnel", {}).values()) for c in configs)


def routes_offered(prefs):
    """Whether a tailscaled's preferences (ipn.Prefs) advertise any route."""
    return bool((prefs or {}).get("AdvertiseRoutes"))


# What a tailscaled may share past itself: the program it then is, where its LocalAPI says
# so, and what reads the answer.
SHARES = {FUNNEL: (SERVE_CONFIG, funnel_open), ROUTES: (PREFS, routes_offered)}


# Of each person's programs, the seconds of a run's asks and the children (unix_http.ask) that
# may still wait in the kernel: past either no more are asked, and each counts as silent. A
# person who runs many on a filesystem that never answers costs a run so much and no more, and
# others' programs nothing.
ASK_SECONDS = 10.0
MOST_WAITING = 4
SPENT = Counter()


def waiting(proc_root="/proc"):
    """["uid:pid:start"] of the tailscaleds that a child of ours still waits for in the kernel
    (unix_http.ask), of this run or an earlier one: their sockets are on a filesystem that does
    not answer. By /proc alone: a child is of this account and ends its words with whose it is."""
    out = []
    for pid in os.listdir(proc_root):
        if not pid.isdigit():
            continue
        words = (procfs.read(f"{proc_root}/{pid}/cmdline") or "").rstrip("\0").split("\0")
        ours = words[-2:-1] == [unix_http.FOR]
        if ours and procfs.uid(procfs.read(f"{proc_root}/{pid}/status")) == os.getuid():
            out.append(words[-1])
    return out


def ask_tailscaled(proc_root, pid, path, request):
    """(status, body) of the tailscaled PID at its socket PATH, OSError without an answer. One
    that a child still waits for is not asked again."""
    stat = procfs.read(f"{proc_root}/{pid}/stat")
    uid = procfs.uid(procfs.read(f"{proc_root}/{pid}/status"))
    if not stat or uid is None:
        raise ProcessLookupError(f"{path}: process {pid} is gone")
    whose = f"{uid}:{pid}:{forbidden.start_of(stat)}"
    left = waiting(proc_root)
    if whose in left or sum(one.startswith(f"{uid}:") for one in left) >= MOST_WAITING:
        raise TimeoutError(f"{path}: an earlier question still waits")
    if SPENT[uid] >= ASK_SECONDS:
        raise TimeoutError(f"{path}: the time for uid {uid}'s programs is over")
    began = time.monotonic()
    try:
        return unix_http.ask(path, "GET", request, LOCALAPI_TIMEOUT, LOCALAPI_HOST, whose)
    finally:
        SPENT[uid] += time.monotonic() - began


def shares(proc_root, pid, argv, program):
    """Whether the tailscaled PID (running ARGV) is PROGRAM (of SHARES), asked at its socket
    as the process sees it (its own mount namespace: a job's private /tmp). One whose
    configuration cannot be read is held to: a person can hide a socket (remove its file,
    run tailscaled where no one reads it, or put it on a filesystem that never answers), not
    make a share safe."""
    request, says = SHARES[program]
    path = tailscaled_socket(argv)
    try:
        if not path.startswith("/"):
            path = os.path.join(os.readlink(f"{proc_root}/{pid}/cwd"), path)
        status, body = ask_tailscaled(proc_root, pid, f"{proc_root}/{pid}/root{path}", request)
        return status != 200 or says(json.loads(body))
    except (OSError, ValueError):
        return True


def tunnel_matches(names, argv, programs, hosts=(), shared=None):
    """The tunnel programs a process is: by name, by program and first argument, an ssh
    that forwards a port back (ssh_reverse), or a tailscaled that SHARED (a callable: whether
    it is the given program of SHARES) says shares more than itself."""
    hits = [SSH_REVERSE] if "ssh" in names and ssh_reverse(argv, hosts) else []
    if shared and "tailscaled" in names:
        hits += [program for program in SHARES if program in programs and shared(program)]
    for program in programs:
        name, _, sub = program.partition(" ")
        if sub:
            if argv and os.path.basename(argv[0]) == name and sub in argv[1:2]:
                hits.append(program)
        elif is_program(name, names):
            hits.append(program)
    return hits


def tunnels(found, cfg, proc_root=None, pid=None):
    """[(uid, program, allowed)] of one process (process()), PID under PROC_ROOT: the tunnel
    programs it is (tunnel_matches; what a tailscaled shares asked where PID is given, for
    each of SHARES that tunnel_programs names), and whether the site lets this user run each: one it lets everyone run
    (tunnel_programs_allowed)."""
    uid, names, argv = found
    shared = (lambda program: shares(proc_root, pid, argv, program)) if pid is not None else None
    hits = tunnel_matches(names, argv, cfg["tunnel_programs"], cfg.get("cluster_hosts", ()), shared)
    return [(uid, hit, hit in cfg.get("tunnel_programs_allowed", ())) for hit in hits]


def end_tunnels(
    cfg, proc_root="/proc", log=lambda line: forbidden.say(f"egress-policy-metrics: {line}"), **how
):
    """End every tunnel program a person runs that the site does not allow them, on CFG's
    tunnel_mode (cluster_tools.forbidden): the labels of those it ended."""
    ranges = uid_ranges(cfg["user_uids"])

    def barred(pid):
        found = process(proc_root, pid, ranges)
        return (
            next((row for row in tunnels(found, cfg, proc_root, pid) if not row[2]), None) if found else None
        )

    def end_one(item):
        def judge():
            if not barred(item["pid"]):
                raise PermissionError(f"process {item['pid']} is no forbidden tunnel program any more")

        return forbidden.end(item["pid"], item["start"], judge, proc_root, **how)

    found = []
    for entry in Path(proc_root).iterdir():
        if not entry.name.isdigit():
            continue
        stat = procfs.read(entry / "stat")
        if not stat:  # gone meanwhile
            continue
        start = forbidden.start_of(stat)
        row = barred(entry.name)
        if row:
            found.append({"pid": int(entry.name), "start": start, "user": user_name(row[0]), "process": row[1],
                          "what": f"tunnel program {row[1]} (pid {entry.name})"})  # fmt: skip
    ended, _ = forbidden.act(cfg.get("tunnel_mode", enforcement.REPORT), "tunnel", found, end_one, log)
    return [{"user": i["user"], "process": i["process"]} for i in ended]


def _value(value):
    return value if isinstance(value, int) else ipaddress.ip_address(value)


def set_elements(elems):
    """An nft JSON set's elements, each as one (low, high) pair of ints (ports) or ip
    addresses: a single value, a prefix and a range alike. An interval set with
    auto-merge prints adjacent networks as one address range."""
    out = []
    for e in elems or []:
        if isinstance(e, dict) and "elem" in e:
            out += set_elements([e["elem"]["val"]])
        elif isinstance(e, dict) and "range" in e:
            low, high = e["range"]
            out.append((_value(low), _value(high)))
        elif isinstance(e, dict) and "prefix" in e:
            net = ipaddress.ip_network(f"{e['prefix']['addr']}/{e['prefix']['len']}", strict=False)
            out.append((net.network_address, net.broadcast_address))
        elif isinstance(e, int):
            out.append((e, e))
        else:
            net = ipaddress.ip_network(str(e), strict=False)
            out.append((net.network_address, net.broadcast_address))
    return out


def in_set(state, name, value):
    """Whether VALUE (a port or an address) is in the set NAME; an address only matches
    addresses of its own version."""
    return any(type(low) is type(value) and low <= value <= high for low, high in state["sets"].get(name, []))


AUDIT_SET = "audit_"
# The users the policy refuses now, a set per reason (an element a user with its count,
# gone 10 minutes after their last rejection), and the new-connection buckets (an element
# a user and a destination, for 10 minutes): roles/egress_policy's table.
REJECTED_SET = "rejected_by_"
CONNECTION_BUCKETS = ("connection_user4", "connection_user6")


def _elements(elems):
    """Each element of an nft JSON set as (value, the element's own fields)."""
    for e in elems or []:
        inner = e.get("elem") if isinstance(e, dict) and isinstance(e.get("elem"), dict) else None
        yield (inner.get("val"), inner) if inner else (e, {})


def rejected_users(elems):
    """[(uid, packets)] of a rejected_by set: each user refused within its timeout."""
    return [(uid, (fields.get("counter") or {}).get("packets", 0)) for uid, fields in _elements(elems)
            if isinstance(uid, (int, str))]  # fmt: skip


def destinations(elems):
    """Counter {uid: destinations} of a new-connection bucket set (uid . address)."""
    out = Counter()
    for value, _ in _elements(elems):
        parts = value.get("concat") if isinstance(value, dict) else None
        if parts:
            out[parts[0]] += 1
    return out


def audited(elems):
    """[(uid, proto, port, packets)] of an audit set (roles/egress_policy, audit mode):
    each element a user . protocol . port with its counter. The port of a protocol
    without ports is 0."""
    out = []
    for e in elems or []:
        elem = e.get("elem", {}) if isinstance(e, dict) else {}
        uid, proto, port = (elem.get("val") or {}).get("concat", [None, None, None])
        if uid is None:
            continue
        out.append((uid, str(proto), int(port), (elem.get("counter") or {}).get("packets", 0)))
    return out


def policy(table_json):
    """What the loaded table says: {counters, inbound, sets, audit}: SETS holds each
    set of single addresses or ports, as ranges (set_elements)."""
    state = {"counters": {}, "inbound": False, "sets": {}, "audit": {},
             "rejected": {}, "ssh_destinations": Counter(), "cluster_only": set()}  # fmt: skip
    for item in (table_json or {}).get("nftables", []):
        if "rule" in item:
            state["cluster_only"] |= cluster_only_cgroups(item["rule"])
        elif "counter" in item:
            state["counters"][item["counter"]["name"]] = item["counter"].get("packets", 0)
        elif "chain" in item and item["chain"].get("hook") == "input":
            state["inbound"] = True
        elif "set" in item and item["set"]["name"].startswith(AUDIT_SET):
            state["audit"][item["set"]["name"][len(AUDIT_SET) :]] = audited(item["set"].get("elem"))
        elif "set" in item and item["set"]["name"].startswith(REJECTED_SET):
            state["rejected"][item["set"]["name"][len(REJECTED_SET) :]] = rejected_users(
                item["set"].get("elem")
            )
        elif "set" in item and item["set"]["name"] in CONNECTION_BUCKETS:
            state["ssh_destinations"] += destinations(item["set"].get("elem"))
        elif "set" in item and not isinstance(item["set"].get("type"), list):
            state["sets"][item["set"]["name"]] = set_elements(item["set"].get("elem"))
        # Any other set keyed by a concatenation holds tuples, no address or port range:
        # none is read as one (2026-12-03: a new-connection bucket's element, uid . address,
        # failed every run while it lived; those are counted above, by name).
    return state


def cluster_only_cgroups(rule):
    """The cgroups whose sockets RULE keeps to the cluster's hosts: those a socket cgroupv2
    match names in a rule that drops the rest (roles/ingress_policy,
    ingress_policy_people_sockets_cluster_only). The path is the cgroup's from
    /sys/fs/cgroup, one name at level 1; nft -j (1.0.9) prints no level."""
    exprs = [e for e in rule.get("expr") or [] if isinstance(e, dict)]
    if not any("drop" in e for e in exprs):
        return set()
    found = set()
    for e in exprs:
        match = e.get("match") or {}
        left = match.get("left") if isinstance(match.get("left"), dict) else {}
        path = match.get("right")
        if (left.get("socket") or {}).get("key") == "cgroupv2" and match.get("op") == "==":
            if isinstance(path, str) and "/" not in path.strip("/"):
                found.add(path.strip("/"))
    return found


# The bridges of container engines: their addresses exist on the host alone.
CONTAINER_BRIDGES = re.compile(r"docker[0-9]+|br-[0-9a-f]{12}|podman[0-9]+|cni[0-9-]+|virbr[0-9]+")


def outside_addresses(links, networks):
    """The host's addresses outside NETWORKS (the cluster's own, CIDRs), from an
    `ip -j addr` reply LINKS; None where either is unknown: any address may be one."""
    if links is None or not networks:
        return None
    nets = [ipaddress.ip_network(n, strict=False) for n in networks]
    found = [
        ipaddress.ip_address(a["local"])
        for link in links if not CONTAINER_BRIDGES.fullmatch(link.get("ifname", ""))
        for a in link.get("addr_info", []) if a.get("scope") == "global" and a.get("local")
    ]  # fmt: skip
    return [a for a in found if not any(a.version == n.version and a in n for n in nets)]


def reached_from_outside(addr, outside):
    """Whether a socket on ADDR answers on one of OUTSIDE (outside_addresses). A socket on
    the IPv6 wildcard takes IPv4 as well."""
    if outside is None:
        return True
    if addr.is_unspecified:
        return any(addr.version == 6 or a.version == 4 for a in outside)
    return (getattr(addr, "ipv4_mapped", None) or addr) in outside


def exposed(state, proto, addr, port, cgroup="", outside=None):
    if not reached_from_outside(addr, outside):
        return False
    if not state["inbound"]:
        return True
    if cgroup and cgroup in state["cluster_only"]:
        return False
    if not addr.is_unspecified and in_set(state, f"internal{addr.version}", addr):
        return False
    return in_set(state, f"inbound_{proto}", port)


_NAMES = {}


def user_name(uid):
    """The name of UID (nft prints a uid as a number, or as the name it resolved)."""
    if not isinstance(uid, int):
        return str(uid)
    if uid not in _NAMES:
        try:
            _NAMES[uid] = pwd.getpwuid(uid).pw_name
        except KeyError:  # not in the directory (any more)
            _NAMES[uid] = str(uid)
    return _NAMES[uid]


def textfile(
    cfg, table_json, inbound_json=None, proc_root="/proc", now=None, ended=(), kept=None, links=None
):
    """The metrics of this moment; ENDED: the tunnel programs this run ended (end_tunnels),
    KEPT: the series of the last textfile, whose ends stay for a while (forbidden.KEEP);
    LINKS: the host's `ip -j addr` reply (outside_addresses)."""
    now = time.time() if now is None else now
    ranges = uid_ranges(cfg["user_uids"])
    state = policy(table_json)
    inbound = policy(inbound_json)
    outside = outside_addresses(links, cfg.get("cluster_networks"))
    ephemeral = ephemeral_ports(proc_root)
    procs = processes(proc_root, ranges)
    listening = [
        (proto, addr, port, uid, inode)
        for proto in ("tcp", "udp")
        for addr, port, uid, inode in sockets(proc_root, proto, ephemeral)
        if in_ranges(uid, ranges) and not is_loopback(addr)
    ]
    owners = socket_owners(proc_root, procs, {s[4] for s in listening})
    running = Counter((user_name(uid), hit, allowed)
                      for pid, found in procs.items() for uid, hit, allowed in tunnels(found, cfg, proc_root, pid))  # fmt: skip
    silent = waiting(proc_root)
    lines = [
        "# HELP egress_policy_rejected_packets_total Connection attempts the egress policy rejected, by rule.",
        "# TYPE egress_policy_rejected_packets_total counter",
    ]
    for name, packets in sorted(state["counters"].items()):
        if name.startswith("rejected_"):
            lines.append(series("egress_policy_rejected_packets_total", {"reason": name[9:]}, packets))
    lines += [
        "# HELP egress_policy_user_rejected_packets Connection attempts of a user the egress policy rejected,"
        " by rule, since their first; gone 10 minutes after their last.",
        "# TYPE egress_policy_user_rejected_packets gauge",
    ]
    for reason, rows in sorted(state["rejected"].items()):
        for user, packets in sorted((user_name(uid), packets) for uid, packets in rows):
            lines.append(
                series("egress_policy_user_rejected_packets", {"reason": reason, "user": user}, packets)
            )
    lines += [
        "# HELP egress_policy_connection_destinations Addresses a user opened new outbound connections to"
        " in the last 10 minutes.",
        "# TYPE egress_policy_connection_destinations gauge",
    ]
    for user, count in sorted((user_name(uid), n) for uid, n in state["ssh_destinations"].items()):
        lines.append(series("egress_policy_connection_destinations", {"user": user}, count))
    limit = connection_limit(cfg)
    if limit:
        lines += [
            "# HELP egress_policy_connection_user_limit New outbound connections of one user to one address the"
            " policy lets through in each PER, after the burst.",
            "# TYPE egress_policy_connection_user_limit gauge",
            series("egress_policy_connection_user_limit", {"per": limit[1]}, limit[0]),
            "# HELP egress_policy_connection_user_burst New outbound connections of one user to one address the"
            " policy lets through at once.",
            "# TYPE egress_policy_connection_user_burst gauge",
            series("egress_policy_connection_user_burst", {}, limit[2]),
        ]
    lines += [
        "# HELP egress_policy_audit_packets_total Packets the egress policy would have rejected"
        " (audit mode lets them through), by rule, user, protocol and port.",
        "# TYPE egress_policy_audit_packets_total counter",
    ]
    for reason, rows in sorted(state["audit"].items()):
        for uid, proto, port, packets in sorted(rows, key=lambda r: (str(r[0]), r[1], r[2])):
            labels = {"reason": reason, "user": user_name(uid), "proto": proto, "port": port}
            lines.append(series("egress_policy_audit_packets_total", labels, packets))
    lines += [
        "# HELP egress_policy_user_listener 1 per non-loopback listening socket of a user.",
        "# TYPE egress_policy_user_listener gauge",
    ]
    seen = set()
    for proto, addr, port, uid, inode in sorted(listening, key=lambda s: (s[0], str(s[1]), s[2], s[3])):
        labels = {
            "proto": proto, "address": str(addr), "port": port, "user": user_name(uid),
            "process": owners.get(inode, ("", ""))[0],
            "exposed": str(exposed(inbound, proto, addr, port, owners.get(inode, ("", ""))[1], outside)).lower(),
        }  # fmt: skip
        key = tuple(labels.items())
        if key not in seen:
            seen.add(key)
            lines.append(series("egress_policy_user_listener", labels, 1))
    lines += [
        "# HELP egress_policy_tunnel_processes Running tunnel programs of a user; allowed: the site lets"
        " them run it.",
        "# TYPE egress_policy_tunnel_processes gauge",
    ]
    for (user, program, allowed), count in sorted(running.items()):
        labels = {"user": user, "process": program, "allowed": str(allowed).lower()}
        lines.append(series("egress_policy_tunnel_processes", labels, count))
    lines += [
        "# HELP egress_policy_tailscaled_silent Tailscaleds of a user whose socket is on a filesystem that"
        " does not answer: a process of ours waits there in the kernel.",
        "# TYPE egress_policy_tailscaled_silent gauge",
    ]
    for user, count in sorted(Counter(user_name(int(one.split(":")[0])) for one in silent).items()):
        lines.append(series("egress_policy_tailscaled_silent", {"user": user}, count))
    lines += prom.render(forbidden.ended_series("tunnel", ended, kept or {}, now)).splitlines()
    lines += [
        "# HELP egress_policy_metrics_timestamp_seconds When these metrics were measured.",
        "# TYPE egress_policy_metrics_timestamp_seconds gauge",
        series("egress_policy_metrics_timestamp_seconds", {}, int(now)),
    ]
    return "\n".join(lines) + "\n"


def load_table(name):
    """The table as `nft -j` prints it, or None when it is not loaded."""
    result = proc.run(
        ["nft", "-j", "list", "table", "inet", name], timeout=10, check=False, capture_output=True, text=True
    )
    return json.loads(result.stdout) if result.returncode == 0 else None


def load_links():
    """The host's addresses as `ip -j addr` prints them, or None where it cannot say."""
    result = proc.run(["ip", "-j", "addr"], timeout=10, check=False, capture_output=True, text=True)
    return json.loads(result.stdout or "[]") if result.returncode == 0 else None


CONFIG_KEYS = {"table": str, "inbound_table": str, "user_uids": list, "tunnel_programs": list}
# The per-user limit of new outbound connections the table is loaded with (egress_policy_connection_rate, "N/unit",
# and egress_policy_connection_burst): published with the counts, so what tells a person they are
# refused states the figures (cluster_tools.person_alerts). Absent: none is published.
# tunnel_programs_allowed: of tunnel_programs, what the site lets people run. cluster_hosts:
# the cluster's host names, where an ssh -R stays inside. cluster_networks: its own networks
# (roles/network_defaults), where an address is not outside (outside_addresses). tunnel_mode: whether a person's
# are ended (cluster_tools.enforcement).
CONFIG_OPTIONAL = {"connection_rate": str, "connection_burst": int, "tunnel_programs_allowed": list, "cluster_hosts": list,
                   "cluster_networks": list, "tunnel_mode": str}  # fmt: skip
# Renamed 2026-12-14 (the limit covers every port but the web's), and the exempt
# administrators (no person is exempt from the tunnel rule): accepted until the role
# writes the config again, never read.
CONFIG_RETIRED = {"ssh_rate": "2026-12-14", "ssh_burst": "2026-12-14", "exempt_uids": "2026-12-14"}
RATE = re.compile(r"([0-9]+)/(second|minute|hour|day)")


def connection_limit(cfg):
    """(rate, per, burst) of CFG's per-user limit of new outbound connections, or None where it names none."""
    m = RATE.fullmatch(cfg.get("connection_rate") or "")
    return (
        (int(m.group(1)), m.group(2), int(cfg["connection_burst"]))
        if m and "connection_burst" in cfg
        else None
    )


def load_config(path):
    """The config roles/egress_policy writes (cluster_tools.config)."""
    cfg = config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL, CONFIG_RETIRED)
    if cfg.get("connection_rate") and not RATE.fullmatch(cfg["connection_rate"]):
        raise config.ConfigError(f"{path}: connection_rate is N/second, N/minute, N/hour or N/day")
    if "tunnel_mode" in cfg:
        cfg["tunnel_mode"] = enforcement.mode(cfg["tunnel_mode"], "tunnel_mode", path, enforcement.SETTINGS)
    return cfg


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2 or argv[0].startswith("-"):
        print("usage: egress-policy-metrics CONFIG.json PATH  (a node_exporter textfile)", file=sys.stderr)
        return CANNOT_RUN

    def body():
        cfg = load_config(argv[0])
        kept = prom.parse(read_textfile(argv[1]))
        ended = end_tunnels(cfg)
        tables = load_table(cfg["table"]), load_table(cfg["inbound_table"])
        write_atomic(argv[1], textfile(cfg, *tables, ended=ended, kept=kept, links=load_links()))

    return run_main("egress-policy-metrics", body)


if __name__ == "__main__":
    sys.exit(main())
