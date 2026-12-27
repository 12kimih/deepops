"""roles/ingress_policy's table in a real kernel, in throwaway containers on a throwaway
bridge (each its own network namespace through NET_ADMIN, never privileged, all removed
after): the inventory's hosts get in and a free address of the range does not; with MAC
binding a cluster host's address from another MAC is dropped, and so is an ARP message
claiming it, while the host itself still gets in; nothing new is forwarded into a
protected interface while the way out still works; roles/nat_gateway's table carries the
inner network out and nobody in; arp_ignore=1 stops the host answering
ARP for another interface's address; roles/nft_table's port owner table lets only the
owner's socket answer from its port; a socket in the people's cgroup is reached from the
inventory's hosts alone. h sees the host's cgroup tree (--cgroupns host, read-only), where
nft resolves the cgroup a rule names; a port Docker publishes, in either of its two ways to
write that, is reached by whom the policy lets in. On every platform deepops deploys to. Opt in with
DEEPOPS_CONTAINER_TESTS=1 (needs Docker and downloads each one's nftables, iproute,
arping and python3); the rendering itself is test_egress_policy.py. Documentation-style private ranges only."""

import os
import re
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "tests/lib"))
import containers  # noqa: E402
import platform_images  # noqa: E402
import test_egress_policy as rendering  # noqa: E402

NAME = "deepops-ingress-policy-test"
PACKAGES = {
    "Debian": ["nftables", "iproute2", "iputils-arping", "python3"],
    "RedHat": ["nftables", "iproute", "iputils", "python3"],
}
DOCKERFILE = 'CMD ["sleep", "infinity"]\n'
# One host under the policy (h), a cluster peer (peer), a stranger on the same segment
# (stranger), and a host behind h on a second, protected network (inner).
LAN, INNER = "10.254.0.0/16", "10.253.0.0/24"
H, PEER, STRANGER, H_INNER, INNER_HOST = (
    "10.254.0.10",
    "10.254.0.20",
    "10.254.0.30",
    "10.253.0.10",
    "10.253.0.20",
)
STRICT, STRICT_INNER = "10.254.0.40", "10.253.0.40"
MAC = {"h": "02:42:0a:fe:00:0a", "peer": "02:42:0a:fe:00:14", "stranger": "02:42:0a:fe:00:1e"}
# A TCP listener on h; a client connect with a timeout, printing ok or the error.
SERVE = "import socket\ns=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)\n" \
        "s.bind(('0.0.0.0',7));s.listen()\nwhile True:\n    c,_=s.accept();c.close()\n"  # fmt: skip
CONNECT = "import socket,sys\ns=socket.socket();s.settimeout(2)\ntry:\n    s.connect((sys.argv[1],7));print('ok')\n" \
          "except socket.timeout:\n    print('TimeoutError')\nexcept OSError as e:\n    print(type(e).__name__)\n"  # fmt: skip


# arping's raw socket is in Docker's default set, not in every engine's.
CAPS = ("--cap-add", "NET_ADMIN", "--cap-add", "NET_RAW")


def docker(*argv, check=True, stdin=None):
    result = containers.docker(*argv, input=stdin, capture_output=True, text=True)
    if check and result.returncode != 0:
        raise AssertionError(f"docker {' '.join(argv)}: {result.stderr}")
    return result.stdout


@unittest.skipUnless(os.environ.get("DEEPOPS_CONTAINER_TESTS") == "1" and containers.available(),
                     "DEEPOPS_CONTAINER_TESTS=1 and Docker")  # fmt: skip
class Kernel:
    """The tests, run on each platform (PLATFORM, a key of deepops_platforms) below."""

    PLATFORM = ""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="ingress-policy-")
        (Path(cls.dir) / "Dockerfile").write_text(
            platform_images.dockerfile(cls.PLATFORM, PACKAGES) + DOCKERFILE
        )
        docker("build", "-q", "-t", NAME, cls.dir)
        # Not --internal: Docker drops an internal network's packets from other subnets on
        # the bridge (DOCKER-INTERNAL), which the forwarding case needs to carry.
        docker("network", "create", "--subnet", LAN, f"{NAME}-lan")
        docker("network", "create", "--subnet", INNER, f"{NAME}-inner")
        for name, ip in (("h", H), ("peer", PEER), ("stranger", STRANGER)):
            # The images declare /sys/fs/cgroup a volume: without the mount h sees an empty one.
            tree = "/sys/fs/cgroup:/sys/fs/cgroup:ro"
            cgroupns = ["--cgroupns", "host", "-v", tree] if name == "h" else []
            docker("run", "-d", "--rm", "--name", f"{NAME}-{name}", *CAPS, "--network", f"{NAME}-lan",
                   "--ip", ip, "--mac-address", MAC[name], "--sysctl", "net.ipv4.ip_forward=1", *cgroupns, NAME)  # fmt: skip
        docker("network", "connect", "--ip", H_INNER, f"{NAME}-inner", f"{NAME}-h")
        # A second host with arp_ignore=1 on both networks (/proc/sys is read-only inside).
        docker("run", "-d", "--rm", "--name", f"{NAME}-strict", *CAPS, "--network", f"{NAME}-lan",
               "--ip", STRICT, "--sysctl", "net.ipv4.conf.all.arp_ignore=1", NAME)  # fmt: skip
        docker("network", "connect", "--ip", STRICT_INNER, f"{NAME}-inner", f"{NAME}-strict")
        docker("run", "-d", "--rm", "--name", f"{NAME}-inner", *CAPS, "--network", f"{NAME}-inner",
               "--ip", INNER_HOST, NAME)  # fmt: skip
        # The inner host's way to the LAN is through h; the peer's way to the inner network too.
        cls.at("inner", "ip", "route", "add", LAN, "via", H_INNER)
        cls.at("peer", "ip", "route", "add", INNER, "via", H)
        cls.at("stranger", "ip", "route", "add", INNER, "via", H)
        for name in ("h", "inner", "peer"):
            docker("exec", "-d", f"{NAME}-{name}", "python3", "-c", SERVE)
        time.sleep(1)

    @classmethod
    def tearDownClass(cls):
        for name in ("h", "peer", "stranger", "inner", "strict"):
            containers.docker("stop", "-t", "1", f"{NAME}-{name}", capture_output=True)
        for net in ("lan", "inner"):
            containers.docker("network", "rm", f"{NAME}-{net}", capture_output=True)
        containers.docker("rmi", "-f", NAME, capture_output=True)
        shutil.rmtree(cls.dir, ignore_errors=True)

    # h's own link: only the cluster hosts on it are bound to their MAC.
    FACTS = {"interfaces": ["eth0"], "eth0": {"ipv4": {"address": H, "netmask": "255.255.0.0"}}}

    @staticmethod
    def at(name, *argv, stdin=None):
        return docker("exec", "-i", f"{NAME}-{name}", *argv, stdin=stdin)

    def connect(self, name, target=H):
        return self.at(name, "python3", "-c", CONNECT, target).strip()

    def load(self, **settings):
        hostvars = {
            "h": {"ansible_host": H, "cluster_mac": MAC["h"]},
            "peer": {"ansible_host": PEER, "cluster_mac": MAC["peer"]},
        }
        ruleset = rendering.render(rendering.INGRESS, "ingress-policy.nft.j2", cluster_networks=[LAN], hostvars=hostvars,
                                   cluster_hosts=["h", "peer"], sshd_ports=[22], ansible_facts=self.FACTS, **settings)  # fmt: skip
        self.at("h", "nft", "-c", "-f", "-", stdin=ruleset)
        self.at("h", "nft", "-f", "-", stdin=ruleset)
        for name in ("peer", "stranger"):  # forget what an earlier case taught the neighbour tables
            self.at(name, "ip", "neigh", "flush", "all")
        self.at("h", "ip", "neigh", "flush", "all")
        return ruleset

    def test_1_only_the_inventory_hosts_get_in(self):
        self.load(ingress_policy_internal_sources=[LAN])
        self.assertEqual((self.connect("peer"), self.connect("stranger")), ("ok", "ok"))
        self.load(ingress_policy_internal_sources=[H, PEER])
        self.assertEqual((self.connect("peer"), self.connect("stranger")), ("ok", "TimeoutError"))

    def test_2_a_host_address_from_another_mac_is_dropped(self):
        self.load(ingress_policy_internal_sources=[H, PEER], ingress_policy_mac_binding=True)
        self.assertEqual(self.connect("peer"), "ok")
        # The stranger takes the peer's address (its own MAC): dropped, and its ARP claim
        # never reaches h's neighbour table.
        self.at("stranger", "ip", "addr", "add", f"{PEER}/16", "dev", "eth0")
        try:
            self.at("stranger", "arping", "-c", "2", "-U", "-I", "eth0", "-s", PEER, H)
            neigh = self.at("h", "ip", "neigh", "show", PEER)
            self.assertNotIn(MAC["stranger"], neigh)
            # h never answers its ARP as the peer either; with h's MAC known by other
            # means its packets reach h and meet the inet table's binding.
            self.at(
                "stranger", "ip", "neigh", "replace", H, "lladdr", MAC["h"], "dev", "eth0", "nud", "permanent"
            )
            self.assertEqual(self.at("stranger", "python3", "-c",
                                     CONNECT.replace("s=socket.socket()", f"s=socket.socket();s.bind(('{PEER}',0))"),
                                     H).strip(), "TimeoutError")  # fmt: skip
            counters = self.at("h", "nft", "list", "counters")
            self.assertRegex(counters, r"counter dropped_mac \{\s*packets [1-9]")
            self.assertRegex(counters, r"counter dropped_arp \{\s*packets [1-9]")
        finally:
            self.at("stranger", "ip", "addr", "del", f"{PEER}/16", "dev", "eth0")
            self.at("stranger", "ip", "neigh", "flush", "all")
        self.assertEqual(self.connect("peer"), "ok")

    def test_3_nothing_new_is_forwarded_into_a_protected_interface(self):
        self.load(ingress_policy_internal_sources=[H, PEER])
        self.assertEqual(self.connect("peer", INNER_HOST), "ok")
        inner_if = self.at("h", "sh", "-c", f"ip -o addr show to {H_INNER} | awk '{{print $2}}'").strip()
        self.load(
            ingress_policy_internal_sources=[H, PEER], ingress_policy_forward_protected_interfaces=[inner_if]
        )
        self.assertEqual(self.connect("peer", INNER_HOST), "TimeoutError")
        # The way out of the protected network still works, replies included.
        self.assertEqual(self.connect("inner", PEER), "ok")
        self.assertRegex(
            self.at("h", "nft", "list", "counters"), r"counter dropped_forward \{\s*packets [1-9]"
        )

    def test_4_arp_ignore_stops_answers_for_another_interfaces_address(self):
        def ask(target):
            return containers.docker("exec", f"{NAME}-stranger", "arping", "-c", "2", "-w", "3", "-I", "eth0", target,
                                  capture_output=True, text=True).returncode  # fmt: skip

        # h (arp_ignore 0, the kernel's default) answers on the LAN for its inner address;
        # the strict host does not, and still answers for its own LAN address.
        self.assertEqual((ask(H_INNER), ask(STRICT_INNER), ask(STRICT)), (0, 1, 0))

    def test_5_only_the_owner_of_a_port_answers_from_it(self):
        ruleset = rendering.render(ROOT / "roles/nft_table", "port-owner.nft.j2", nft_table_port_owner="svc", nft_table_name="port_owner_svc",
                                   nft_table_port_owner_ports=[{"port": 7100, "uids": [2001]}])  # fmt: skip
        self.at("h", "nft", "-c", "-f", "-", stdin=ruleset)
        self.at("h", "nft", "-f", "-", stdin=ruleset)
        try:
            results = {}
            for uid in (2001, 2002, 0):
                server = ("import os,socket\nos.setgid({u});os.setuid({u})\ns=socket.socket();s.setsockopt(socket.SOL_SOCKET,"
                          "socket.SO_REUSEADDR,1)\ns.bind(('127.0.0.1',7100));s.listen()\nc,_=s.accept();c.close()\n").format(u=uid)  # fmt: skip
                # Each listener ends by itself, so the next can take the port.
                docker("exec", "-d", f"{NAME}-h", "timeout", "5", "python3", "-c", server)
                time.sleep(1)
                results[uid] = self.at(
                    "h", "python3", "-c", CONNECT.replace(",7)", ",7100)"), "127.0.0.1"
                ).strip()
                time.sleep(4)
            self.assertEqual(results, {2001: "ok", 2002: "TimeoutError", 0: "TimeoutError"})
            self.assertRegex(
                self.at("h", "nft", "list", "counters"), r"counter dropped_not_owner \{\s*packets [1-9]"
            )
        finally:
            self.at("h", "nft", "delete", "table", "inet", "port_owner_svc")

    def test_6_the_inner_network_goes_out_under_the_gateways_address_alone(self):
        self.at("h", "nft", "delete", "table", "inet", "ingress_policy")
        lan_if = self.at("h", "sh", "-c", f"ip -o addr show to {H} | awk '{{print $2}}'").strip()
        # The peer, outside, knows no way back to the inner network, as the internet does not.
        self.at("peer", "ip", "route", "del", INNER, "via", H)
        try:
            self.assertEqual(self.connect("inner", PEER), "TimeoutError")
            ruleset = rendering.render(rendering.NAT, "nat-gateway.nft.j2", cluster_networks=[INNER],
                                       nat_gateway_external_interface=lan_if)  # fmt: skip
            self.assertEqual(self.connect("stranger", INNER_HOST), "ok")
            self.at("h", "nft", "-c", "-f", "-", stdin=ruleset)
            self.at("h", "nft", "-f", "-", stdin=ruleset)
            self.assertEqual(self.connect("inner", PEER), "ok")
            # Somebody outside who routes into the inner network through h gets nowhere;
            # h itself is still reached (the ingress policy's matter, not this table's).
            self.assertEqual(self.connect("stranger", INNER_HOST), "TimeoutError")
            self.assertEqual(self.connect("stranger"), "ok")
            self.assertRegex(
                self.at("h", "nft", "list", "counters"), r"counter dropped_routed \{\s*packets [1-9]"
            )
        finally:
            self.at("peer", "ip", "route", "add", INNER, "via", H)
            gone = "table inet nat_gateway {}\ndelete table inet nat_gateway\n"
            self.at("h", "nft", "-f", "-", stdin=gone)

    def test_7_a_persons_socket_is_reached_from_the_inventorys_hosts_alone(self):
        """h's listener runs in its container's scope under system.slice; rendered as the
        people's slice it stands for a person's socket. The peer (srun's compute node)
        reaches it; the stranger does not, though the trusted sources hold it and the port
        is open to everyone, unless the port is given the stranger by name."""
        person = {"_ingress_policy_people_slice": "system.slice", "ingress_policy_internal_sources": [LAN]}
        self.load(ingress_policy_tcp_ports=[7], **person)
        self.assertEqual((self.connect("peer"), self.connect("stranger")), ("ok", "TimeoutError"))
        self.assertRegex(
            self.at("h", "nft", "list", "counters"), r"counter dropped_people_sockets \{\s*packets [1-9]"
        )
        self.load(ingress_policy_tcp_ports_from={7: [STRANGER]}, **person)
        self.assertEqual(self.connect("stranger"), "ok")
        self.load(ingress_policy_people_sockets_cluster_only=False, **person)
        self.assertEqual(self.connect("stranger"), "ok")

    def test_8_new_ssh_connections_past_the_limit_are_dropped_by_address(self):
        """The listener's port stands for sshd's. Each address has a bucket of its own: the
        stranger's is empty after its burst while another address still gets in."""
        self.load(ingress_policy_tcp_ports=[7], sshd_listen_ports=[7], ingress_policy_internal_sources=[H, PEER],
                  ingress_policy_people_sockets_cluster_only=False, ingress_policy_ssh_new_per_minute=1,
                  ingress_policy_ssh_new_burst=2)  # fmt: skip
        self.assertEqual(
            [self.connect("stranger") for _ in range(4)], ["ok", "ok", "TimeoutError", "TimeoutError"]
        )
        self.assertRegex(self.at("h", "nft", "list", "set", "inet", "ingress_policy", "ssh_new4"), STRANGER)
        self.assertRegex(
            self.at("h", "nft", "list", "counters"), r"counter dropped_ssh_rate \{\s*packets [1-9]"
        )
        self.at("strict", "ip", "route", "get", H)
        self.assertEqual(self.connect("strict"), "ok")

    # Docker's DNAT of a published port, as its iptables backend writes it (iptables-nft) and
    # as its nftables one does: another table, one thing to conntrack.
    PUBLISHING = {
        "nat": """table ip nat {
            chain PREROUTING {
                type nat hook prerouting priority dstnat; policy accept;
                fib daddr type local tcp dport 8007 counter dnat to %s:7
            }
        }
        """,
        "docker-bridges": """table ip docker-bridges {
            chain nat-DOCKER {
                tcp dport 8007 counter dnat to %s:7
            }
            chain nat-PREROUTING {
                type nat hook prerouting priority dstnat; policy accept;
                fib daddr type local counter jump nat-DOCKER
            }
        }
        """,
    }

    def dropped(self, counter):
        text = self.at("h", "nft", "list", "counter", "inet", "ingress_policy", counter)
        return int(re.search(r"packets (\d+)", text)[1])

    def test_9_a_published_port_is_reached_by_whom_the_policy_lets_in(self):
        def ask(name, target=H, port=8007):
            return self.at(name, "python3", "-c", CONNECT.replace(",7)", f",{port})"), target).strip()

        for table, rules in self.PUBLISHING.items():
            with self.subTest(table=table):
                self.at("h", "nft", "-f", "-", stdin=rules % INNER_HOST)
                try:
                    self.load()
                    self.at("h", "nft", "delete", "table", "inet", "ingress_policy")
                    self.assertEqual(ask("stranger"), "ok", "Docker alone lets everyone in")
                    trusted = {"ingress_policy_internal_sources": [H, PEER]}
                    # The container's own port open says nothing of the one published.
                    self.load(ingress_policy_tcp_ports=[7], **trusted)
                    self.assertEqual((ask("peer"), ask("stranger")), ("ok", "TimeoutError"))
                    self.assertGreater(self.dropped("dropped_published"), 0)
                    self.assertEqual(self.dropped("dropped_inbound"), 0, "counted once")
                    self.assertEqual(
                        ask("stranger", INNER_HOST, 7), "ok", "what h carries for others is no port of its"
                    )
                    self.load(ingress_policy_tcp_ports=[8007], **trusted)
                    self.assertEqual(ask("stranger"), "ok")
                    self.load(ingress_policy_tcp_ports_from={8007: [STRANGER]}, **trusted)
                    self.assertEqual(ask("stranger"), "ok")
                    self.load(ingress_policy_mac_binding=True, **trusted)
                    self.assertEqual((ask("peer"), ask("stranger")), ("ok", "TimeoutError"))
                finally:
                    self.at("h", "nft", "delete", "table", "ip", table)
        # The userland proxy answers on a listener of the host's: the input chain's matter.
        self.load(ingress_policy_internal_sources=[H, PEER])
        self.assertEqual((self.connect("peer"), self.connect("stranger")), ("ok", "TimeoutError"))
        self.assertGreater(self.dropped("dropped_inbound"), 0)
        self.assertEqual(self.dropped("dropped_published"), 0, "counted once")


platform_images.each(globals(), Kernel)


if __name__ == "__main__":
    unittest.main()
