"""cluster_tools.egress_metrics against a fake /proc and nft table.

A user's listener on a non-loopback address is reported, with whether the inbound
filter keeps it from the outside; system accounts, loopback and UDP client sockets are
not. Tunnel programs are found by executable, script or subcommand name. The counters
come from the egress table, exposure from the ingress table (roles/ingress_policy), its
rule keeping people's sockets to the cluster's hosts as `nft -j` printed it (1.0.9, in a
container, 2026-12-14) and each socket's process cgroup. A
tailscaled's Funnel is read from a fake LocalAPI on its socket under the fake /proc. In
audit mode the audit sets' elements (as `nft -j` printed them in a container,
2026-12-01) are counted per rule, user, protocol and port.
"""

import http.server
import ipaddress
import json
import os
import socketserver
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import config  # noqa: E402
from cluster_tools import egress_metrics as em  # noqa: E402
from cluster_tools import prom  # noqa: E402

CFG = {"table": "egress_policy", "inbound_table": "ingress_policy", "user_uids": ["1000-60000", "65536-4294967294"],
       "tunnel_programs": ["cloudflared", "lt", "code tunnel", "tailscaled", "tailscale funnel", "tailscale routes",
                          "frpc"],
       "tunnel_programs_allowed": ["tailscaled"], "cluster_hosts": ["n1", "n2"]}  # fmt: skip
FUNNEL = {"AllowFunnel": {"node.example.ts.net:443": True}}
EXIT_NODE = {"AdvertiseRoutes": ["0.0.0.0/0", "::/0"]}


class LocalAPI(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    """A tailscaled's LocalAPI that answers serve-config with SERVE and prefs with PREFS,
    only to the Host its clients send."""

    daemon_threads = True

    def __init__(self, path, serve, prefs=None):
        self.answers = {em.SERVE_CONFIG: serve, em.PREFS: prefs}
        super().__init__(path, Handler)


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        ok = self.path in self.server.answers and self.headers["Host"] == em.LOCALAPI_HOST
        body = json.dumps(self.server.answers[self.path]).encode() if ok else b"denied"
        self.send_response(200 if ok else 403)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def address_string(self):
        return "local"

    def log_message(self, *_):
        pass


ROLE = Path(__file__).resolve().parents[2] / "roles/egress_policy"
HEADER = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
TABLE = {
    "nftables": [
        {"metainfo": {"version": "1.0.9"}},
        {"table": {"family": "inet", "name": "egress_policy"}},
        {"counter": {"family": "inet", "name": "rejected_port", "table": "egress_policy", "packets": 4, "bytes": 240}},
        {"counter": {"family": "inet", "name": "rejected_connection_node", "table": "egress_policy", "packets": 2, "bytes": 1}},
    ]
}  # fmt: skip
# roles/egress_policy in audit mode, as nft 1.0.9 printed it after a user (2001) tried
# TCP 9, UDP 5000, DNS elsewhere and new connections past the bucket.
AUDIT = {
    "nftables": [
        {"metainfo": {"version": "1.0.9"}},
        {"table": {"family": "inet", "name": "egress_policy"}},
        {"set": {"family": "inet", "name": "audit_port", "table": "egress_policy",
                 "type": ["uid", "inet_proto", "inet_service"], "size": 65535, "flags": ["timeout", "dynamic"],
                 "timeout": 604800, "elem": [
                     {"elem": {"val": {"concat": [2001, "tcp", 9]}, "timeout": 604800, "expires": 604779,
                               "counter": {"packets": 1, "bytes": 60}}},
                     {"elem": {"val": {"concat": [2001, "udp", 5000]}, "timeout": 604800, "expires": 604799,
                               "counter": {"packets": 1, "bytes": 29}}},
                     {"elem": {"val": {"concat": ["carol", "gre", 0]}, "counter": {"packets": 3, "bytes": 9}}}]}},
        {"set": {"family": "inet", "name": "audit_connection_user", "table": "egress_policy",
                 "type": ["uid", "inet_proto", "inet_service"], "elem": [
                     {"elem": {"val": {"concat": [2001, "tcp", 22]}, "counter": {"packets": 4, "bytes": 240}}}]}},
        {"set": {"family": "inet", "name": "audit_connection_node", "table": "egress_policy",
                 "type": ["uid", "inet_proto", "inet_service"]}},
        {"set": {"family": "inet", "name": "internal4", "table": "egress_policy", "type": "ipv4_addr",
                 "elem": [{"prefix": {"addr": "10.0.0.0", "len": 16}}]}},
    ]
}  # fmt: skip
INBOUND = {
    "nftables": [
        {"metainfo": {"version": "1.0.9"}},
        {"table": {"family": "inet", "name": "ingress_policy"}},
        {"counter": {"family": "inet", "name": "dropped_inbound", "table": "ingress_policy", "packets": 9, "bytes": 1}},
        {"set": {"family": "inet", "name": "internal4", "table": "ingress_policy", "type": "ipv4_addr",
                 "elem": [{"prefix": {"addr": "10.0.0.0", "len": 16}}]}},
        {"set": {"family": "inet", "name": "inbound_tcp", "table": "ingress_policy", "type": "inet_service",
                 "elem": [22, {"range": [60000, 60010]}]}},
        {"chain": {"family": "inet", "table": "ingress_policy", "name": "input", "type": "filter", "hook": "input"}},
    ]
}  # fmt: skip
# The rule of ingress_policy_people_sockets_cluster_only, IPv4 and IPv6, as nft -j prints it.
PEOPLE = [
    {"rule": {"family": "inet", "table": "ingress_policy", "chain": "input", "expr": [
        {"match": {"op": "==", "left": {"meta": {"key": "l4proto"}}, "right": {"set": ["tcp", "udp"]}}},
        {"match": {"op": "==", "left": {"socket": {"key": "cgroupv2"}}, "right": "user.slice"}},
        {"match": {"op": "!=", "left": {"payload": {"protocol": family, "field": "saddr"}}, "right": f"@hosts{v}"}},
        {"counter": "dropped_people_sockets"}, {"drop": None}]}}
    for family, v in (("ip", 4), ("ip6", 6))
]  # fmt: skip


def sock(n, local, state, uid, inode, remote="00000000:0000"):
    return f"{n:4}: {local} {remote} {state} 00000000:00000000 00:00000000 00000000 {uid:5} 0 {inode} 1\n"


class EgressMetricsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.proc = Path(self.tmp.name)
        net = self.proc / "net"
        net.mkdir()
        (self.proc / "sys/net/ipv4").mkdir(parents=True)
        (self.proc / "sys/net/ipv4/ip_local_port_range").write_text("32768\t60999\n")
        (net / "tcp").write_text(
            HEADER
            + sock(0, "00000000:22B8", "0A", 2000, 111)  # 0.0.0.0:8888, bob
            + sock(1, "0100007F:2328", "0A", 2000, 112)  # 127.0.0.1:9000, loopback
            + sock(2, "00000000:0016", "0A", 0, 113)  # 0.0.0.0:22, root
            + sock(3, "0500000A:E6D8", "01", 2000, 117, "0100000A:0016")  # established
            + sock(4, "0500000A:1F90", "0A", 2001, 118)  # 10.0.0.5:8080, internal address
            + sock(5, "00000000:EA74", "0A", 2001, 119)  # 0.0.0.0:60020, past the inbound range
        )
        (net / "tcp6").write_text(
            HEADER
            + sock(0, "00000000000000000000000000000000:7334", "0A", 2001, 114)  # [::]:29492
            + sock(1, "00000000000000000000000001000000:1F91", "0A", 2001, 120)  # [::1]:8081
        )
        (net / "udp").write_text(
            HEADER
            + sock(0, "00000000:14E9", "07", 2000, 115)  # 0.0.0.0:5353
            + sock(1, "00000000:9C40", "07", 2000, 116)  # 0.0.0.0:40000, ephemeral
        )
        self.process(
            100, 2000, "python3", ["python3", "-m", "http.server"], "/usr/bin/python3.12", ["111", "115"]
        )
        self.process(
            101,
            2001,
            "torchrun",
            ["torchrun", "train.py"],
            "/usr/bin/python3.12",
            ["114", "118", "119"],
            "/system.slice/slurmstepd.scope/job_7/step_0/user/task_0",  # a job's
        )
        self.process(
            200, 2000, "cloudflared", ["/home/bob/cloudflared", "tunnel", "run"], "/home/bob/cloudflared"
        )
        self.process(201, 2001, "node", ["node", "/usr/local/bin/lt", "--port", "8000"], "/usr/bin/node")
        self.process(202, 2001, "code", ["/home/dave/code", "tunnel"], "/home/dave/code")
        self.process(203, 2001, "code", ["/home/dave/code", "serve-web"], "/home/dave/code")
        # A release's own file name (Gradio's share), a program the site allows, and ssh -R to
        # a host outside; one to a host of the cluster, and other forwards, publish nothing.
        frpc = "/home/bob/.cache/frpc_linux_amd64_v0.3"
        self.process(204, 2000, "frpc_linux_amd6", [frpc, "http", "-n", "x"], frpc)
        # A tailscaled the site allows, serving its tailnet alone, on its socket in its own
        # mount namespace (a job's /tmp).
        self.process(205, 2001, "tailscaled", ["./tailscaled", "--tun=userspace-networking", "-socket", "/tmp/t.sock"],
                     "/home/dave/tailscaled")  # fmt: skip
        self.localapi(205, "/tmp/t.sock", {"TCP": {"443": {"HTTPS": True}}})
        for pid, argv in enumerate((["-NfR", "80:localhost:8888", "me@vps.example.com"], ["-R", "9:localhost:9", "n2"],
                                    ["-L", "8888:localhost:8888", "vps.example.com"], ["vps.example.com", "ls", "-R"]), 206):  # fmt: skip
            self.process(pid, 2000, "ssh", ["ssh", *argv], "/usr/bin/ssh")
        self.process(300, 0, "tailscaled", ["/usr/sbin/tailscaled"], "/usr/sbin/tailscaled")
        em._NAMES.update({2000: "bob", 2001: "dave"})

    def tearDown(self):
        for server in getattr(self, "servers", ()):
            server.shutdown()
            server.server_close()
        self.tmp.cleanup()

    def localapi(self, pid, path, serve, prefs=None):
        """A LocalAPI answering SERVE and PREFS at PATH as process PID sees it (its root)."""
        where = self.proc / str(pid) / "root" / path.lstrip("/")
        where.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(where.parent, os.O_PATH)  # a short name to bind, however deep the directory
        try:
            server = LocalAPI(f"/proc/self/fd/{fd}/{where.name}", serve, prefs)
        finally:
            os.close(fd)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.servers = [*getattr(self, "servers", ()), server]

    def process(
        self, pid, uid, comm, argv, exe, inodes=(), cgroup="/user.slice/user-1.slice/session-1.scope"
    ):
        d = self.proc / str(pid)
        (d / "fd").mkdir(parents=True)
        (d / "cgroup").write_text(f"0::{cgroup}\n")
        (d / "status").write_text(f"Name:\t{comm}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
        (d / "stat").write_text(f"{pid} ({comm}) S 1 {'0 ' * 17}500 0\n")
        (d / "comm").write_text(comm + "\n")
        (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
        os.symlink(exe, d / "exe")
        for n, inode in enumerate(inodes, 3):
            os.symlink(f"socket:[{inode}]", d / "fd" / str(n))

    def metrics(self, table, inbound=INBOUND):
        return prom.parse(em.textfile(CFG, table, inbound, proc_root=self.proc, now=1700000000))

    def test_every_tunnel_program_the_site_does_not_allow_is_ended(self):
        """What is forbidden is ended, not only told. Bob's and dave's
        tunnels go; tailscaled, which the site allows, root's own, an ssh inside the cluster
        and every other program stay, and so does everything of an administrator."""
        for entry in self.proc.iterdir():
            if entry.name.isdigit():
                (entry / "stat").write_text(f"{entry.name} (x) S 1 1 1 0 " + "0 " * 14 + "777 0\n")
        signalled = []

        def end(pid, start, judge, proc_root, **_):
            judge()
            signalled.append((pid, start))
            return pid != 204  # one that does not go

        with mock.patch.object(em.forbidden, "end", end):
            self.assertEqual(em.end_tunnels(CFG, self.proc, lambda line: None), [], "no mode: told only")
            cfg, said = dict(CFG, tunnel_mode="enforce"), []
            ended = em.end_tunnels(cfg, self.proc, said.append)
            self.assertEqual(sorted(signalled), [(pid, "777") for pid in (200, 201, 202, 204, 206)])
            self.assertEqual(sorted((e["user"], e["process"]) for e in ended),
                             [("bob", "cloudflared"), ("bob", "ssh -R"), ("dave", "code tunnel"), ("dave", "lt")])  # fmt: skip
            self.assertIn("tunnel: tunnel program frpc (pid 204) of bob: still there after SIGKILL", said)
            signalled.clear()
            em.end_tunnels(dict(cfg, exempt_uids=[2000]), self.proc, lambda line: None)
            self.assertEqual(sorted(pid for pid, _ in signalled), [200, 201, 202, 204, 206],
                             "no person is exempt: the old list changes nothing")  # fmt: skip

    def test_nothing_is_ended_of_one_the_directory_does_not_name(self):
        for entry in self.proc.iterdir():
            if entry.name.isdigit():
                (entry / "stat").write_text(f"{entry.name} (x) S 1 1 1 0 " + "0 " * 14 + "777 0\n")
        em._NAMES[2000] = "2000"
        with mock.patch.object(em.forbidden, "end", return_value=True) as end:
            ended = em.end_tunnels(dict(CFG, tunnel_mode="enforce"), self.proc, lambda line: None)
        self.assertEqual({e["user"] for e in ended}, {"dave"})
        self.assertNotIn(200, [call.args[0] for call in end.call_args_list])
        values = prom.parse(em.textfile(dict(CFG), TABLE, INBOUND, proc_root=self.proc, now=1700000000))
        self.assertEqual(values[prom.key("rule_unnamed_accounts", rule="tunnel")], "1")

    def test_an_end_is_published_for_a_while_and_no_account_is_allowed_by_exemption(self):
        key = prom.key("rule_ended_timestamp_seconds", rule="tunnel", user="bob", process="lt")
        old = prom.key("rule_ended_timestamp_seconds", rule="tunnel", user="bob", process="gost")
        other = prom.key("rule_ended_timestamp_seconds", rule="gpu-outside-job", user="bob", process="x")
        now = 1700000000
        values = prom.parse(em.textfile(
            dict(CFG), TABLE, INBOUND, proc_root=self.proc, now=now,
            ended=[{"user": "dave", "process": "lt"}], kept={key: str(now - 60), old: str(now - 3601), other: "1"}))  # fmt: skip
        ends = {k: v for k, v in values.items() if k[0] == "rule_ended_timestamp_seconds"}
        self.assertEqual(ends, {
            key: str(now - 60),
            prom.key("rule_ended_timestamp_seconds", rule="tunnel", user="dave", process="lt"): str(now)})  # fmt: skip
        allowed = {dict(labels)["allowed"] for (name, labels) in values
                   if name == "egress_policy_tunnel_processes" and dict(labels)["user"] == "bob"}  # fmt: skip
        self.assertEqual(allowed, {"false"}, "an administrator's too")

    def listeners(self, values):
        return {
            (lab["proto"], lab["address"], lab["port"], lab["user"], lab["process"], lab["exposed"])
            for (name, labels), _ in values.items()
            if name == "egress_policy_user_listener"
            for lab in [dict(labels)]
        }

    def test_listeners_with_the_inbound_filter(self):
        values = self.metrics(TABLE)
        self.assertEqual(
            self.listeners(values),
            {
                ("tcp", "0.0.0.0", "8888", "bob", "python3", "false"),
                ("tcp", "10.0.0.5", "8080", "dave", "torchrun", "false"),
                ("tcp", "0.0.0.0", "60020", "dave", "torchrun", "false"),
                ("tcp", "::", "29492", "dave", "torchrun", "false"),
                ("udp", "0.0.0.0", "5353", "bob", "python3", "false"),
            },
        )

    def test_an_allowed_inbound_port_is_exposed(self):
        OPEN = {"nftables": [*INBOUND["nftables"][:-2],
                {"set": {"name": "inbound_tcp", "elem": [{"range": [8000, 8888]}]}}, INBOUND["nftables"][-1]]}  # fmt: skip
        self.assertIn(
            ("tcp", "0.0.0.0", "8888", "bob", "python3", "true"), self.listeners(self.metrics(TABLE, OPEN))
        )

    def test_a_persons_socket_kept_to_the_cluster_is_not_exposed(self):
        """With the rule of ingress_policy_people_sockets_cluster_only a socket of a process
        in user.slice is reached from the cluster's hosts alone, on an open port too; a
        job's (system.slice) is judged by the ports as before, and without the rule so is
        everyone's."""
        nft = INBOUND["nftables"]
        ports = {"set": {"name": "inbound_tcp", "elem": [{"range": [8000, 8888]}, 60020]}}
        opened = {"nftables": [*nft[:-2], ports, nft[-1]]}
        kept = {"nftables": [*nft[:-2], ports, nft[-1], *PEOPLE]}
        self.assertEqual(em.policy(kept)["cluster_only"], {"user.slice"})
        self.assertEqual(em.policy(opened)["cluster_only"], set())
        rows = {(e[2], e[4]): e[5] for e in self.listeners(self.metrics(TABLE, kept)) if e[0] == "tcp"}
        self.assertEqual((rows[("8888", "python3")], rows[("60020", "torchrun")]), ("false", "true"))
        rows = {(e[2], e[4]): e[5] for e in self.listeners(self.metrics(TABLE, opened)) if e[0] == "tcp"}
        self.assertEqual((rows[("8888", "python3")], rows[("60020", "torchrun")]), ("true", "true"))
        self.assertEqual(em.top_cgroup(self.proc, 101), "system.slice")
        self.assertEqual(em.top_cgroup(self.proc, 999), "", "gone")

    def test_an_internal_address_range_is_internal(self):
        """auto-merge prints adjacent networks as one address range: still internal."""
        MERGED = {"nftables": [*INBOUND["nftables"][:3],
                  {"set": {"name": "internal4", "elem": [{"range": ["9.255.0.0", "10.0.255.255"]}, "192.0.2.7"]}},
                  {"set": {"name": "inbound_tcp", "elem": [{"range": [8000, 8888]}]}},
                  INBOUND["nftables"][-1]]}  # fmt: skip
        # 8080 is open from outside: only the internal address keeps it in.
        self.assertIn(
            ("tcp", "10.0.0.5", "8080", "dave", "torchrun", "false"),
            self.listeners(self.metrics(TABLE, MERGED)),
        )
        state = em.policy(MERGED)
        self.assertTrue(em.in_set(state, "internal4", ipaddress.ip_address("192.0.2.7")))
        self.assertFalse(em.in_set(state, "internal4", ipaddress.ip_address("10.1.0.0")))
        self.assertFalse(em.in_set(state, "internal4", 8080))

    def test_without_the_tables_every_listener_is_exposed(self):
        values = self.metrics(None, None)
        self.assertEqual({entry[5] for entry in self.listeners(values)}, {"true"})
        self.assertFalse([k for k in values if k[0] == "egress_policy_rejected_packets_total"])
        # The egress table alone filters nothing inbound.
        self.assertEqual({entry[5] for entry in self.listeners(self.metrics(TABLE, None))}, {"true"})

    def test_a_host_with_no_address_outside_exposes_nothing(self):
        """Compute nodes behind the cluster's gateway run no inbound filter, and every port a
        job opened (a training run's workers) was said to be open from outside: 276 alerts
        an hour after users came back."""
        link = lambda name, *addrs: {"ifname": name, "addr_info": [  # noqa: E731
            {"local": a, "scope": s} for a, s in addrs]}  # fmt: skip
        inside = [link("lo", ("127.0.0.1", "host")), link("eth0", ("10.0.0.5", "global"), ("fe80::1", "link")),
                  link("docker0", ("172.17.0.1", "global"))]  # fmt: skip
        public = [*inside, link("eth1", ("192.0.2.9", "global"))]
        nets = ["10.0.0.0/24"]
        self.assertEqual(em.outside_addresses(inside, nets), [])
        self.assertEqual([str(a) for a in em.outside_addresses(public, nets)], ["192.0.2.9"])
        self.assertIsNone(em.outside_addresses(inside, []), "networks unknown: as before")
        self.assertIsNone(em.outside_addresses(None, nets))
        open_ = {"inbound": False, "sets": {}, "cluster_only": set()}
        ip = ipaddress.ip_address
        for address, links, want in (
            ("0.0.0.0", inside, False), ("::", inside, False), ("10.0.0.5", inside, False),
            ("0.0.0.0", public, True), ("::", public, True), ("192.0.2.9", public, True), ("10.0.0.5", public, False),
        ):  # fmt: skip
            with self.subTest(address, public=links is public):
                got = em.exposed(open_, "tcp", ip(address), 8888, "", em.outside_addresses(links, nets))
                self.assertEqual(got, want)

    def test_a_new_connection_bucket_is_no_address_set(self):
        """While a user's outbound SSH bucket (now the new-connection bucket) lived (uid . address, roles/
        egress_policy connection_user4), every run failed reading its element as an address and
        the unit failed 16 times in a day. A set keyed by a concatenation is skipped; the
        address and port sets still read."""
        table = {"nftables": [*INBOUND["nftables"],
                              {"set": {"family": "inet", "name": "connection_user4", "table": "ingress_policy",
                                       "type": ["uid", "ipv4_addr"], "flags": ["timeout", "dynamic"],
                                       "elem": [{"elem": {"val": {"concat": [2001, "203.0.113.4"]},
                                                          "timeout": 600, "expires": 571}}]}}]}  # fmt: skip
        state = em.policy(table)
        self.assertNotIn("connection_user4", state["sets"])
        self.assertTrue(em.in_set(state, "inbound_tcp", 22))

    def test_who_is_refused_now_and_how_many_destinations_each_opened(self):
        """The alert on rejected outbound SSH named a host and a count; the
        administrator read the kernel log for the uid. The table keeps each refused user
        for 10 minutes (rejected_by_<reason>) and the new-connection buckets say how many addresses
        each connects to; no address becomes a label."""
        table = {"nftables": [*TABLE["nftables"],
                              {"set": {"family": "inet", "name": "rejected_by_connection_user", "table": "egress_policy",
                                       "type": "uid", "flags": ["timeout", "dynamic"], "timeout": 600, "elem": [
                                           {"elem": {"val": 2001, "timeout": 600, "expires": 540,
                                                     "counter": {"packets": 37, "bytes": 2220}}},
                                           {"elem": {"val": "carol", "counter": {"packets": 2, "bytes": 120}}}]}},
                              {"set": {"family": "inet", "name": "rejected_by_port", "table": "egress_policy",
                                       "type": "uid", "flags": ["timeout", "dynamic"]}},
                              {"set": {"family": "inet", "name": "connection_user4", "table": "egress_policy",
                                       "type": ["uid", "ipv4_addr"], "flags": ["timeout", "dynamic"], "elem": [
                                           {"elem": {"val": {"concat": [2001, "192.0.2.4"]}, "expires": 571,
                                                     "limit": {"rate": 20, "burst": 30, "per": "minute"}}},
                                           {"elem": {"val": {"concat": [2001, "192.0.2.5"]}, "expires": 10}},
                                           {"elem": {"val": {"concat": [2000, "192.0.2.4"]}, "expires": 10}}]}},
                              {"set": {"family": "inet", "name": "connection_user6", "table": "egress_policy",
                                       "type": ["uid", "ipv6_addr"], "flags": ["timeout", "dynamic"], "elem": [
                                           {"elem": {"val": {"concat": [2001, "2001:db8::4"]}, "expires": 10}}]}}]}  # fmt: skip
        values = self.metrics(table)
        k = prom.key
        self.assertEqual(
            values[k("egress_policy_user_rejected_packets", reason="connection_user", user="dave")], "37"
        )
        self.assertEqual(
            values[k("egress_policy_user_rejected_packets", reason="connection_user", user="carol")], "2"
        )
        self.assertFalse([key for key in values if key[0] == "egress_policy_user_rejected_packets"
                          and dict(key[1])["reason"] == "port"], "nobody refused: no series")  # fmt: skip
        self.assertEqual(
            values[k("egress_policy_connection_destinations", user="dave")], "3", "both address families"
        )
        self.assertEqual(values[k("egress_policy_connection_destinations", user="bob")], "1")
        self.assertFalse([key for key in values if any("192.0.2" in str(v) for _, v in key[1])])
        self.assertNotIn("connection_user4", em.policy(table)["sets"])
        self.assertFalse(
            [key for key in self.metrics(TABLE) if key[0] == "egress_policy_connection_destinations"]
        )

    def test_the_per_user_connection_limit_is_published_where_the_config_names_it(self):
        """A DM said "빈도 초과" with no figure. The host publishes the
        limit its table is loaded with, so what tells a person states it."""
        self.assertFalse(
            [key for key in self.metrics(TABLE) if key[0].startswith("egress_policy_connection_user_")]
        )
        cfg = {**CFG, "connection_rate": "20/minute", "connection_burst": 30}
        values = prom.parse(em.textfile(cfg, TABLE, None, proc_root=self.proc, now=1700000000))
        self.assertEqual(values[prom.key("egress_policy_connection_user_limit", per="minute")], "20")
        self.assertEqual(values[prom.key("egress_policy_connection_user_burst")], "30")
        self.assertIsNone(
            em.connection_limit({**CFG, "connection_rate": "20/minute"}), "half a limit is none"
        )
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "c.json")
            path.write_text(json.dumps({**CFG, "connection_rate": "often", "connection_burst": 30}))
            with self.assertRaises(config.ConfigError):
                em.load_config(str(path))
            path.write_text(json.dumps(cfg))
            self.assertEqual(em.connection_limit(em.load_config(str(path))), (20, "minute", 30))
            path.write_text(json.dumps({**CFG, "ssh_rate": "20/minute", "ssh_burst": 30}))
            self.assertIsNone(em.connection_limit(em.load_config(str(path))),
                              "the names before 2026-12-14: accepted until the role writes them again, not read")  # fmt: skip

    def test_reject_counters(self):
        values = self.metrics(TABLE)
        self.assertEqual(values[prom.key("egress_policy_rejected_packets_total", reason="port")], "4")
        self.assertEqual(
            values[prom.key("egress_policy_rejected_packets_total", reason="connection_node")], "2"
        )
        self.assertNotIn(prom.key("egress_policy_rejected_packets_total", reason="dropped_inbound"), values)

    def test_audit_counts_per_rule_user_protocol_and_port(self):
        values = self.metrics(AUDIT)
        audit = {tuple(dict(labels)[k] for k in ("reason", "user", "proto", "port")): v
                 for (name, labels), v in values.items() if name == "egress_policy_audit_packets_total"}  # fmt: skip
        self.assertEqual(audit, {("port", "dave", "tcp", "9"): "1", ("port", "dave", "udp", "5000"): "1",
                                 ("port", "carol", "gre", "0"): "3", ("connection_user", "dave", "tcp", "22"): "4"})  # fmt: skip
        self.assertFalse(
            [k for k in values if k[0] == "egress_policy_rejected_packets_total"], "audit rejects none"
        )
        self.assertTrue(em.in_set(em.policy(AUDIT), "internal4", ipaddress.ip_address("10.0.0.1")))
        self.assertFalse([k for k in self.metrics(TABLE) if k[0] == "egress_policy_audit_packets_total"])

    def test_tunnels_by_name_script_and_subcommand_not_root(self):
        values = self.metrics(TABLE)
        tunnels = {dict(labels)["process"]: (dict(labels)["user"], dict(labels)["allowed"], v)
                   for (name, labels), v in values.items() if name == "egress_policy_tunnel_processes"}  # fmt: skip
        self.assertEqual(tunnels, {
            "cloudflared": ("bob", "false", "1"), "lt": ("dave", "false", "1"), "code tunnel": ("dave", "false", "1"),
            "frpc": ("bob", "false", "1"), "ssh -R": ("bob", "false", "1"), "tailscaled": ("dave", "true", "1"),
        })  # fmt: skip

    def test_a_funnel_is_a_tunnel_the_site_allows_only_by_name(self):
        """A Funnel is blocked by default. Dave's tailscaled that lets one
        through, at the top of its serve configuration or in a foreground session's, and
        bob's whose socket is gone are the tunnel program FUNNEL; their tailscaled itself
        stays allowed, and so does dave's that serves its tailnet alone."""
        self.process(210, 2001, "tailscaled", ["/home/dave/tailscaled", "--socket=/home/dave/f.sock"],
                     "/home/dave/tailscaled")  # fmt: skip
        self.localapi(210, "/home/dave/f.sock", FUNNEL)
        self.process(211, 2000, "tailscaled", ["tailscaled", "--socket", "gone.sock"], "/home/bob/tailscaled")
        os.symlink("/home/bob", self.proc / "211" / "cwd")
        for pid in (205, 210, 211):
            found = em.process(self.proc, pid, em.uid_ranges(CFG["user_uids"]))
            with self.subTest(pid):
                self.assertEqual(
                    sorted((hit, allowed) for _, hit, allowed in em.tunnels(found, CFG, self.proc, pid)),
                    {205: [], 210: [(em.FUNNEL, False)], 211: [(em.FUNNEL, False), (em.ROUTES, False)]}[pid]
                    + [("tailscaled", True)],
                )
        unwatched = dict(CFG, tunnel_programs=[p for p in CFG["tunnel_programs"] if p not in em.SHARES])
        self.assertEqual([hit for _, hit, _ in em.tunnels(found, unwatched, self.proc, 211)], ["tailscaled"])
        lines = [(dict(labels)["user"], dict(labels)["allowed"])
                 for (name, labels), _ in self.metrics(TABLE).items()
                 if name == "egress_policy_tunnel_processes" and dict(labels)["process"] == em.FUNNEL]  # fmt: skip
        self.assertEqual(sorted(lines), [("bob", "false"), ("dave", "false")])
        allowed = dict(CFG, tunnel_programs_allowed=["tailscaled", em.FUNNEL])
        found = em.process(self.proc, 210, em.uid_ranges(CFG["user_uids"]))
        self.assertEqual(
            [a for _, hit, a in em.tunnels(found, allowed, self.proc, 210) if hit == em.FUNNEL], [True]
        )

    def test_advertised_routes_are_a_tunnel_of_their_own(self):
        """A tailscaled the site allows still may not offer its tailnet the networks it
        reaches, as a subnet router or an exit node."""
        self.process(212, 2001, "tailscaled", ["/home/dave/tailscaled", "--socket=/home/dave/r.sock"],
                     "/home/dave/tailscaled")  # fmt: skip
        self.localapi(212, "/home/dave/r.sock", None, EXIT_NODE)
        found = em.process(self.proc, 212, em.uid_ranges(CFG["user_uids"]))
        self.assertEqual(
            sorted((hit, allowed) for _, hit, allowed in em.tunnels(found, CFG, self.proc, 212)),
            [(em.ROUTES, False), ("tailscaled", True)],
        )
        self.assertTrue(em.routes_offered({"AdvertiseRoutes": ["192.0.2.0/24"]}))
        for prefs in (None, {}, {"AdvertiseRoutes": None}, {"AdvertiseRoutes": []}):
            self.assertFalse(em.routes_offered(prefs), prefs)

    def test_what_lets_a_funnel_through(self):
        self.assertTrue(em.funnel_open(FUNNEL))
        self.assertTrue(em.funnel_open({"Foreground": {"session": FUNNEL, "other": None}}))
        for serve in (None, {}, {"AllowFunnel": {"n:443": False}}, {"Foreground": {}}, {"TCP": {"443": {}}}):
            self.assertFalse(em.funnel_open(serve), serve)
        for argv, path in (
            (["tailscaled"], em.TAILSCALED_SOCKET), (["tailscaled", "--socket=/a"], "/a"),
            (["tailscaled", "-socket", "b"], "b"), (["tailscaled", "--state=x", "--socket", "/c"], "/c"),
            (["tailscaled", "--socket"], em.TAILSCALED_SOCKET), (["tailscaled", "--socketx=/d"], em.TAILSCALED_SOCKET),
        ):  # fmt: skip
            self.assertEqual(em.tailscaled_socket(argv), path, argv)

    def test_an_ssh_that_publishes_a_port(self):
        for argv, reverse in (
            (["ssh", "-R", "80:localhost:1", "serveo"], True), (["ssh", "-o", "RemoteForward=1 h:2", "vps"], True),
            (["ssh", "-w", "0:0", "vps"], True), (["ssh", "ssh://me@n1:22", "-R", "1"], False),
            (["ssh", "-R", "1:h:2", "ssh://me@n1:22"], False), (["ssh", "-D", "1080", "vps"], False),
            (["ssh", "--bad", "vps"], False), (["ssh"], False),
        ):  # fmt: skip
            self.assertEqual(em.ssh_reverse(argv, ["n1"]), reverse, argv)

    def test_addresses_decode_in_host_order(self):
        self.assertEqual(str(em.decode_address("0100007F")), "127.0.0.1")
        self.assertEqual(str(em.decode_address("00000000000000000000000001000000")), "::1")
        self.assertTrue(em.is_loopback(em.decode_address("0000000000000000FFFF00000100007F")))


class Unit(unittest.TestCase):
    def test_a_stop_waits_for_no_child_left_in_the_kernel(self):
        """With systemd's own KillMode a unit whose child waits on a dead filesystem took its
        whole TimeoutStopSec to stop and failed (seen with a user's units, 2026-12-26)."""
        unit = (ROLE / "templates/egress-policy-metrics.service.j2").read_text().splitlines()
        self.assertIn("KillMode=process", unit)


if __name__ == "__main__":
    unittest.main()
