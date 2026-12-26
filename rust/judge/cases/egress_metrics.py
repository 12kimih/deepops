"""egress_metrics on made-up hosts: the tunnel programs it ends and those it spares, what it
says of sockets, and the tables nft prints."""

import json
import random

from hosts import Host, login
from judge import NOW, Case

NAME = "egress_metrics"
PROM = "run/prom/egress.prom"
# fmt: off
PROGRAMS = ["cloudflared", "lt", "code tunnel", "tailscaled", "tailscale funnel", "tailscale routes", "frpc", "ngrok"]
CFG = {"table": "egress_policy", "inbound_table": "ingress_policy", "user_uids": ["1000-60000", "65536-4294967294", 500],
       "tunnel_programs": PROGRAMS, "tunnel_programs_allowed": ["tailscaled"], "cluster_hosts": ["n1", "n2"]}
HEADER = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"


def named(name, **more):
    return {"set": {"family": "inet", "name": name, "table": "x", **more}}


def elem(value, packets=None, **more):
    return {"elem": {"val": value, **({} if packets is None else {"counter": {"packets": packets, "bytes": 9}}), **more}}


def table(*items):
    return {"nftables": [{"metainfo": {"version": "1.0.9"}}, {"table": {"family": "inet", "name": "x"}}, *items]}


EGRESS = table(
    {"counter": {"name": "rejected_port", "packets": 4, "bytes": 240}}, {"counter": {"name": "rejected_a\"b", "packets": 2}}, {"counter": {"name": "rejected_none"}},
    {"counter": {"name": "dropped", "packets": 4}},
    named("rejected_by_connection_user", type="uid", elem=[elem(2001, 37), elem("carol", 2), elem(2001, 1), 2002, elem(4242)]),
    named("rejected_by_port", type="uid"),
    named("connection_user4", type=["uid", "ipv4_addr"], elem=[elem({"concat": [2001, "192.0.2.4"]}), elem({"concat": [2001, "192.0.2.5"]}), elem({"concat": [2002, "192.0.2.4"]}), elem(5)]),
    named("connection_user6", type=["uid", "ipv6_addr"], elem=[elem({"concat": [2001, "2001:db8::4"]}), {"concat": ["carol", "::1"]}]),
)
AUDIT = table(
    named("audit_port", type=["uid", "inet_proto", "inet_service"], elem=[elem({"concat": [2001, "tcp", 9]}, 1), elem({"concat": [2001, "udp", 5000]}, 3),
          elem({"concat": ["carol", "gre", 0]}, 3), elem({"concat": [2001, "tcp", 10]}), elem({"concat": [10, "tcp", 9]}, 2), elem({"concat": [2001, 47, 0]}, 2), 7]),
    named("audit_connection_user", elem=[elem({"concat": [2001, "tcp", 22]}, 4)]), named("audit_none"),
    named("internal4", type="ipv4_addr", elem=[{"prefix": {"addr": "10.0.0.0", "len": 16}}]),
)
INPUT = {"chain": {"name": "input", "type": "filter", "hook": "input"}}
PORTS = named("inbound_tcp", type="inet_service", elem=[22, {"range": [8000, 8888]}, elem(60020), {"range": [60030, 60040]}])
INTERNAL = [named("internal4", type="ipv4_addr", elem=[{"prefix": {"addr": "10.0.0.7", "len": 16}}, {"range": ["192.0.2.0", "192.0.2.9"]}, "198.51.100.7"]),
            named("internal6", type="ipv6_addr", elem=[{"prefix": {"addr": "2001:db8::", "len": 32}}, elem("fd00::1")])]
PEOPLE = {"rule": {"chain": "input", "expr": [
    {"match": {"op": "==", "left": {"meta": {"key": "l4proto"}}, "right": {"set": ["tcp", "udp"]}}},
    {"match": {"op": "==", "left": {"socket": {"key": "cgroupv2"}}, "right": "user.slice"}},
    {"match": {"op": "!=", "left": {"socket": {"key": "cgroupv2"}}, "right": "no.slice"}},
    {"match": {"op": "==", "left": {"socket": {"key": "cgroupv2"}}, "right": "deep/slice"}}, {"counter": "x"}, {"drop": None}, "odd"]}}
ACCEPTED = {"rule": {"expr": [{"match": {"op": "==", "left": {"socket": {"key": "cgroupv2"}}, "right": "system.slice"}}, {"accept": None}]}}


def link(name, *addrs):
    return {"ifname": name, "addr_info": [{"local": a, "scope": s} for a, s in addrs]}


INSIDE = [link("lo", ("127.0.0.1", "host")), link("eth0", ("10.0.0.5", "global"), ("fe80::1", "link")), link("docker0", ("172.17.0.1", "global")),
          link("br-0123456789ab", ("172.18.0.1", "global")), {"ifname": "eth9"}, {"addr_info": []}]
PUBLIC = [*INSIDE, link("eth1", ("192.0.2.9", "global")), link("br-x", ("2001:db8::9", "global"))]


def said(reply):
    """A stand-in's answer: JSON, a text as it is, or None for a failure."""
    if reply is None:
        return "echo 'Error: No such file' >&2; exit 1\n"
    return f"cat <<'E'\n{reply if isinstance(reply, str) else json.dumps(reply)}\nE\n"


def config(h, egress=EGRESS, inbound=None, links=PUBLIC, **more):
    h.put("etc/egress.json", {k: v for k, v in {**CFG, **more}.items() if v is not None})
    h.program("nft", f"case \"$*\" in *egress_policy) {said(egress)};; *ingress_policy) {said(inbound)};; esac\n")
    h.program("ip", "exit 0\n" if links == "" else said(links))
    return h


def sock(n, local, state, uid, inode, remote="00000000:0000"):
    return f"{n:4}: {local} {remote} {state} 00000000:00000000 00:00000000 00000000 {uid:5} 0 {inode} 1\n"


def sockets(h):
    """Listening sockets of every sort, and the processes that hold them."""
    h.put("proc/net/tcp", HEADER + "".join(sock(n, *row) for n, row in enumerate((
        ("00000000:22B8", "0A", 2001, 111), ("0100007F:2328", "0A", 2001, 112), ("00000000:0016", "0A", 0, 113), ("0500000A:E6D8", "01", 2001, 117, "0100000A:0016"),
        ("0500000A:1F90", "0A", 2002, 118), ("00000000:EA74", "0A", 2002, 119), ("090200C0:22B8", "0A", 2003, 121), ("076433C6:22B8", "0A", 2003, 122),
        ("00000000:22B8", "0A", 2001, 111), ("00000000:22B8", "0A", 2001, 130), ("00000000:22B8", "0A", 4242, 0)))) + "short\n")
    h.put("proc/net/tcp6", HEADER + "".join(sock(n, *row) for n, row in enumerate((
        ("00000000000000000000000000000000:7334", "0A", 2002, 114), ("00000000000000000000000001000000:1F91", "0A", 2002, 120),
        ("0000000000000000FFFF00000100007F:1F91", "0A", 2002, 123), ("0000000000000000FFFF0000090200C0:1F90", "0A", 2002, 124),
        ("B80D0120000000000000000009000000:1F90", "0A", 2002, 125), ("000080FE00000000000000000100FF00:1F90", "0A", 2002, 126),
        ("B80D0120000000000100000000000000:1F90", "0A", 2002, 127), ("0000000000000000FFFF00000500000A:1F90", "0A", 2002, 128),
        ("00000000000000000000000004030201:1F90", "0A", 2002, 129)))))
    h.put("proc/net/udp", HEADER + "".join(sock(n, *row) for n, row in enumerate((
        ("00000000:14E9", "07", 2001, 115), ("00000000:9C40", "07", 2001, 116), ("00000000:14EA", "01", 2001, 116), ("00000000:14EB", "07", 2001, 116, "0100000A:0016")))))
    h.put("proc/sys/net/ipv4/ip_local_port_range", "32768\t60999\n")
    h.process(900, uid=2001, comm="python3", argv=["python3", "-m", "http.server"], fds=("socket:[111]", "/dev/null", "socket:[115]", "socket:[999]", "pipe:[5]"))
    h.process(901, uid=2002, comm="torchrun", fds=[f"socket:[{n}]" for n in (114, 118, 119, 124, 125, 126, 127, 128, 129)],
              cgroup="0::/system.slice/slurmstepd.scope/job_7/step_0/user/task_0")
    h.process(902, uid=2003, comm="a b\"\\", fds=("socket:[121]", "socket:[122]"), cgroup="1:cpu:/x\n0::/user.slice/x")
    h.process(899, uid=2001, comm="first", fds=("socket:[130]", "socket:[115]"), cgroup="0::/")
    h.process(903, uid=0, comm="root", fds=("socket:[130]",))
    return h


def tailscaled(h, pid, serve=None, prefs=None, path="/tmp/t.sock", argv=(), answers=None, **more):
    """A tailscaled whose LocalAPI is at PATH in its own mounts."""
    h.process(pid, comm="tailscaled", exe="/home/user1/tailscaled", argv=["./tailscaled", *argv], **more)
    if serve is not None or prefs is not None or answers:
        h.spec["sockets"][f"proc/{pid}/root{path}"] = answers or [
            {"asked": "GET /localapi/v0/serve-config", "body": json.dumps(serve)}, {"asked": "GET /localapi/v0/prefs", "body": json.dumps(prefs)}]


FUNNEL = {"AllowFunnel": {"node.example.ts.net:443": True}}
ROUTES = {"AdvertiseRoutes": ["0.0.0.0/0"]}


def tunnels(h, real=False):
    """Every program that is a tunnel and some that are not, as real processes or not."""
    pids = iter(range(700, 800))
    def one(comm, argv, exe=None, uid=2001, **more):
        what = {"uid": uid, "comm": comm, "argv": argv, "exe": exe, "cgroup": login(uid), **more}
        return h.real(**what) if real else h.process(next(pids), **what)
    one("cloudflared", ["/home/user1/cloudflared", "tunnel"], "/home/user1/cloudflared")
    one("node", ["node", "/usr/local/bin/lt", "--port", "8000"], "/usr/bin/node", uid=2002)
    one("code", ["/home/user1/code", "tunnel"], "/home/user1/code")
    one("code", ["/home/user1/code", "serve-web", "tunnel"], "/home/user1/code")
    one("frpc_linux_amd6", ["/x/frpc_linux_amd64_v0.3", "http"], "/x/frpc_linux_amd64_v0.3")
    one("frpc.v1", ["x"], "/x/frpc-new")
    one("renamed", ["renamed"], "/x/ngrok (deleted)")
    one("ngrok", ["ngrok"], uid=0)
    one("ngrok", ["ngrok"], uid=500)
    one("ngrok", [], uid=65536)
    one("lt", ["lt", "lt"], uid=61000)
    one("python3", ["python3", "-m", "ngrok"], "/usr/bin/python3")
    one("bash", ["bash", "/x/cloudflared"], "/usr/bin/bash", uid=2002)
    one("vim", ["vim", "/x/ngrok"], "/usr/bin/vim")
    one("tailscale", ["/usr/bin/tailscale", "funnel", "443"], "/usr/bin/tailscale")
    one("ngrok\x0bUid:\t0", ["x"])
    for argv in (["-NfR", "80:localhost:8888", "me@vps.example.com"], ["-R", "9:localhost:9", "n2"], ["-L", "8888:localhost:8888", "vps"], ["vps", "ls", "-R"],
                 ["-o", "RemoteForward=1 h:2", "vps"], ["-o", " tunnel yes", "vps"], ["-oRemoteForwardx=1", "vps"], ["-w", "0:0", "vps"], ["-R", "1:h:2", "ssh://me@n1:22"],
                 ["-R"], ["-R", "x"], ["--", "-R"], ["-R", "1", "--", "vps"], ["-Z", "-R", "1", "vps"], ["-R", "1", "me@you@n1"], ["--bad", "vps"], ["-", "-R", "1"], ["-v", "-R1", "n1.x"]):
        one("ssh", ["ssh", *argv], "/usr/bin/ssh")
    return h


class Cases(list):
    def add(self, name, h, args=("/etc/egress.json", "/run/prom/egress.prom"), **more):
        self.append(Case(name, NAME, args, **h.case(**more)))


def cases():
    out = Cases()
    for args in ((), ("a",), ("--x", "b"), ("a", "b", "c"), ("-h",), ("/etc/none", "/run/x"), ("/etc/egress.json", "/run/none/x"), ("/etc/egress.json", "/tmp/x")):
        out.add(f"called with {' '.join(args) or 'nothing'}", config(Host()), args)
    for name, change in {
        "no table": {"table": None}, "a number": {"table": 1}, "an unknown key": {"zz": 1}, "retired keys": {"ssh_rate": 5, "ssh_burst": None, "exempt_uids": []},
        "a rate": {"connection_rate": "20/minute", "connection_burst": 30}, "a rate alone": {"connection_rate": "20/minute"}, "a burst alone": {"connection_burst": 30},
        "an empty rate": {"connection_rate": "", "connection_burst": 3}, "a wrong rate": {"connection_rate": "often"}, "a rate with more": {"connection_rate": "20/minute "},
        "a mode": {"tunnel_mode": "off"}, "a wrong mode": {"tunnel_mode": "no"}, "no programs": {"tunnel_programs": []}, "one uid": {"user_uids": ["2001"]}, "no networks": {"cluster_networks": []},
    }.items():
        out.add(f"config: {name}", config(sockets(tunnels(Host())), **change))
    # What the tables and the addresses say of each socket.
    nets = ["10.0.0.0/24", "fd00::/8", "192.0.2.128/255.255.255.128"]
    for name, inbound in {"none": None, "open ports": table(INPUT, PORTS, *INTERNAL), "people kept": table(INPUT, PORTS, *INTERNAL, PEOPLE, ACCEPTED), "no chain": table(PORTS),
                          "an output chain": table({"chain": {"hook": "output"}}, PORTS), "nothing": {}, "sets of nothing": table(INPUT, named("inbound_tcp"), named("internal4", elem=[]))}.items():
        for where, links, networks in (("anywhere", PUBLIC, None), ("public", PUBLIC, nets), ("inside", INSIDE, nets), ("unknown", None, nets), ("no address", "", nets)):
            out.add(f"sockets, {name}, {where}", config(sockets(Host()), inbound=inbound, links=links, cluster_networks=networks))
    for name, egress in {"none": None, "audit": AUDIT, "empty": {"nftables": []}, "null elements": table(named("a", elem=None), named("rejected_by_x", elem=None), named("audit_x", elem=None))}.items():
        out.add(f"egress table: {name}", config(sockets(Host()), egress=egress))
    h = config(sockets(Host()))
    h.files.pop("proc/sys/net/ipv4/ip_local_port_range")
    h.files.pop("proc/net/tcp6")
    out.add("no port range and no IPv6", h)
    h = config(Host())
    h.put(PROM, "".join(f'rule_ended_timestamp_seconds{{process="{p}",rule="{r}",user="user1"}} {at}\n' for p, r, at in (
        ("lt", "tunnel", NOW - 60), ("gost", "tunnel", NOW - 3601), ("x", "gpu-outside-job", NOW))))
    out.add("ends told for an hour", h)
    # Tunnels.
    out.add("tunnels told", config(tunnels(Host())))
    for mode in ("report", "enforce", "off", True):
        out.add(f"tunnels on {mode}", config(tunnels(Host(), real=mode == "enforce"), tunnel_mode=mode))
    h = Host()
    h.real("ignore", comm="ngrok")
    h.real(end="stay", comm="cloudflared")
    late, spared = h.real(comm="lt"), h.real(comm="ngrok")
    h.changes(f"proc/{late}/status", "Uid:\t2001\n", "Uid:\t2001\n", "Uid:\t2001\n", "Uid:\t0\n")
    h.changes(f"proc/{spared}/comm", "ngrok\n", "sleep\n")
    out.add("tunnels that do not go, and one that is none any more", config(h, tunnel_mode="enforce"))
    h = tunnels(Host(), real=True)
    h.put("etc/passwd", "root:x:0:0::/root:/bin/sh\n")
    out.add("tunnels of those the directory does not name", config(h, tunnel_mode="enforce"))
    for name, more in {
        "a tailnet alone": {"serve": {"TCP": {"443": {}}}, "prefs": {}}, "a funnel": {"serve": FUNNEL, "prefs": None}, "a funnel in the foreground": {"serve": {"Foreground": {"a": None, "b": FUNNEL}}, "prefs": None},
        "a funnel closed": {"serve": {"AllowFunnel": {"n:443": False}, "Foreground": None}, "prefs": {"AdvertiseRoutes": None}}, "routes": {"serve": {}, "prefs": ROUTES}, "both": {"serve": FUNNEL, "prefs": ROUTES},
        "no socket": {}, "no JSON": {"answers": [{"asked": "GET", "body": "x"}]}, "status 403": {"answers": [{"asked": "GET", "status": 403, "body": "{}"}]}, "no HTTP": {"answers": [{"asked": "GET", "raw": "\x00"}]},
        "one that hangs": {"answers": [{"asked": "GET", "hang": True}]}, "null": {"answers": [{"asked": "GET", "body": "null"}]},
    }.items():
        h = Host()
        tailscaled(h, 800, argv=("-socket", "/tmp/t.sock"), **more)
        out.add(f"a tailscaled with {name}", config(h))
        if name in ("a funnel", "no socket", "a tailnet alone"):
            h = Host()
            pid = h.real(comm="tailscaled", exe="/x/tailscaled", argv=["tailscaled", "--socket=/tmp/t.sock"])
            if more:
                h.spec["sockets"][f"proc/{pid}/root/tmp/t.sock"] = [{"asked": "GET /localapi/v0/serve-config", "body": json.dumps(more["serve"])}, {"asked": "GET", "body": "null"}]
            out.add(f"a tailscaled with {name}, on enforce", config(h, tunnel_mode="enforce"))
            out.add(f"a tailscaled with {name}, on enforce, said to nobody", h, unread=True)
    # On a filesystem that never answers a child of the run waits in the kernel, and is left.
    h = Host()
    h.dead("/proc/800/root/away")
    tailscaled(h, 800, argv=("--socket=/away/t.sock",))
    out.add("a tailscaled on a filesystem that does not answer", config(h, tunnel_mode="report"))

    def left(whose, *more, uid=0):
        """A tailscaled that shares nothing, and children an earlier run may have left."""
        h = Host()
        tailscaled(h, 800, {}, {}, argv=("-socket", "/tmp/t.sock"))
        for pid, one in enumerate((whose, *more), 900):
            h.process(pid, uid=uid, comm="python3", argv=["python3", "x", "GET", "/", "5", "--for", one], cgroup="0::/system.slice/x.service")
        return config(h)

    start = Host().key(800).split(":")[1]
    out.add("a child left for this tailscaled", left(f"2001:800:{start}"))
    out.add("a child left for one before it", left(f"2001:800:{int(start) - 1}"))
    out.add("words of somebody else's", left(f"2001:800:{start}", uid=2002))
    out.add("three children left for the user's", left(*(f"2001:{n}:1" for n in range(3))))
    out.add("four children left for the user's", left(*(f"2001:{n}:1" for n in range(4))))
    out.add("four children left for another's", left(*(f"2002:{n}:1" for n in range(4))))
    for argv, path in ((("--state=x",), "/var/run/tailscale/tailscaled.sock"), (("--socket=/a",), "/a"), (("--socketx=/d",), "/var/run/tailscale/tailscaled.sock"), (("--socket",), "/var/run/tailscale/tailscaled.sock"),
                       (("--socket=run/r.sock",), "/home/user1/run/r.sock"), (("socket=/a", "-socket", "/b"), "/b"), (("--socket=" + "/long" * 25,), "/long" * 25)):
        h = Host()
        tailscaled(h, 800, {}, {}, path, argv, cwd="/home/user1")
        out.add(f"a tailscaled's socket by {' '.join(argv)[:40]}", config(h))
    h = Host()
    tailscaled(h, 800, FUNNEL, ROUTES)
    h.process(801, comm="tailscaled", uid=0)
    out.add("a funnel the site allows and routes it does not watch", config(h, tunnel_programs=["tailscale funnel", "tailscaled"], tunnel_programs_allowed=["tailscale funnel"]))
    for seed in range(40):
        r = random.Random(seed)
        h = tunnels(sockets(Host())) if seed % 2 else sockets(Host())
        items = r.sample([INPUT, PORTS, *INTERNAL, PEOPLE, ACCEPTED], r.randint(0, 6))
        ports = [r.choice((r.randint(1, 70000), {"range": [r.randint(1, 9000), r.randint(1, 65535)]}, elem(8080))) for _ in range(r.randint(0, 5))]
        config(h, egress=r.choice((EGRESS, AUDIT, None)), inbound=table(*items, named("inbound_udp", elem=ports)), links=r.choice((INSIDE, PUBLIC)),
               cluster_networks=r.sample(["10.0.0.0/8", "192.0.2.0/24", "2001:db8::/32", "172.16.0.0/12", "0.0.0.0/0"], r.randint(0, 3)),
               cluster_hosts=r.sample(["n1", "n2", "vps", "vps.example.com"], 2), tunnel_programs=r.sample(PROGRAMS, r.randint(0, 8)), user_uids=r.choice((["2001"], ["2002-70000"], ["0-9"])))
        out.add(f"made up {seed}", h)
    return out


BREAKS = [
    ('forbidden', 'len(spared)} if spared', '1} if spared'),
    ("egress_metrics", "if whose in left or ", "if "),
    ("egress_metrics", ">= MOST_WAITING", "> MOST_WAITING"),
    ("egress_metrics", "one.startswith(f\"{uid}:\")", "True"),
    ("egress_metrics", "if ours and procfs.uid(procfs.read(f\"{proc_root}/{pid}/status\")) == os.getuid():", "if ours:"),
    ("egress_metrics", "if proto == \"tcp\" and state != TCP_LISTEN:", "if False:"),
    ("egress_metrics", "or ephemeral[0] <= port <= ephemeral[1]", ""),
    ("egress_metrics", "if name.startswith(\"rejected_\"):", "if True:"),
    ("egress_metrics", "if uid is None or not in_ranges(uid, ranges):", "if uid is None:"),
    ("egress_metrics", "removesuffix(\" (deleted)\")", "strip()"),
    ("egress_metrics", "if os.path.basename(argv[0]) in INTERPRETERS and len(argv) > 1:", "if len(argv) > 1:"),
    ("egress_metrics", "return status != 200 or says(json.loads(body))", "return status == 200 and says(json.loads(body))"),
    ("egress_metrics", "    except (OSError, ValueError):\n        return True\n\n\ndef tunnel_matches", "    except (OSError, ValueError):\n        return False\n\n\ndef tunnel_matches"),
    ("egress_metrics", "configs = [serve, *(serve.get(\"Foreground\") or {}).values()]", "configs = [serve]"),
    ("egress_metrics", "sub in argv[1:2]", "sub in argv[1:]"),
    ("egress_metrics", "if not any(\"drop\" in e for e in exprs):", "if False:"),
    ("egress_metrics", "if cgroup and cgroup in state[\"cluster_only\"]:", "if False:"),
    ("egress_metrics", "any(addr.version == 6 or a.version == 4 for a in outside)", "bool(outside)"),
    ("egress_metrics", "if not CONTAINER_BRIDGES.fullmatch(link.get(\"ifname\", \"\"))", ""),
    ("egress_metrics", "            if not barred(item[\"pid\"]):", "            if False:"),
    ("egress_metrics", "if not row[2]), None)", "), None)"),
    ("egress_metrics", "path = os.path.join(os.readlink(f\"{proc_root}/{pid}/cwd\"), path)", "path = \"/\" + path"),
    ("unix_http", "conn.request(method, url)", "conn.request(method, url + \"/\")"),
]
# fmt: on
