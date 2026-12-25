"""roles/egress_policy's table in a real kernel, in a throwaway container (its own network
namespace through NET_ADMIN, never privileged, removed after): reject mode refuses a user's
connection to a port it denies (mail submission, UDP outside the list); audit mode lets it through and counts it
per user, protocol and port, and cluster_tools.egress_metrics reports the counts.
roles/dns_resolver's unbound (each platform's) follows the same mode: a blocked name's
address is the one the table refuses, or, in audit, the name is looked up as usual and
logged. On every platform deepops deploys to. Opt in with
DEEPOPS_CONTAINER_TESTS=1 (it needs Docker and downloads each one's nftables and
unbound); the rendering itself is test_egress_policy.py.

Proven here before the first audit deploy (2026-12-01)."""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "tests/lib"))
import containers  # noqa: E402
import platform_images  # noqa: E402
import test_egress_policy as rendering  # noqa: E402
from cluster_tools import prom  # noqa: E402

NAME = "deepops-egress-policy-test"
PACKAGES = {
    "Debian": ["nftables", "python3", "unbound", "procps"],
    "RedHat": ["nftables", "python3", "unbound", "procps-ng", "util-linux"],
}
DOCKERFILE = """RUN useradd -m -u 2001 kim
COPY lib /opt/lib
COPY probe.py metrics.py config.json /opt/
CMD ["sleep", "infinity"]
"""
# A user's connection attempts outside the cluster: TCP to the denied port (25), UDP
# likewise, DNS to a resolver other than the host's own. 192.0.2.0/24 is TEST-NET-1.
PROBE = """import errno, socket
s = socket.socket()
s.settimeout(3)  # the refusal is told at the first retransmission, after a second
try:
    s.connect(("192.0.2.1", 25))
    print("tcp ok")
except OSError as e:
    print("tcp", errno.errorcode.get(e.errno, "timeout") if e.errno else "timeout")
u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
for address in (("192.0.2.1", 5000), ("192.0.2.54", 53)):
    try:
        u.sendto(b"x", address)
        print("udp", address[1], "sent")
    except OSError as e:
        print("udp", address[1], errno.errorcode[e.errno])
"""
METRICS = """import sys
sys.path.insert(0, "/opt/lib")
from cluster_tools import egress_metrics as em
cfg = em.load_config("/opt/config.json")
sys.stdout.write(em.textfile(cfg, em.load_table(cfg["table"]), em.load_table(cfg["inbound_table"])))
"""
CONFIG = '{"table": "egress_policy", "inbound_table": "ingress_policy", "user_uids": ["1000-60000"],' \
         ' "tunnel_programs": []}'  # fmt: skip


@unittest.skipUnless(os.environ.get("DEEPOPS_CONTAINER_TESTS") == "1" and containers.available(),
                     "DEEPOPS_CONTAINER_TESTS=1 and Docker")  # fmt: skip
class Kernel:
    """The tests, run on each platform (PLATFORM, a key of deepops_platforms) below."""

    PLATFORM = ""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="egress-policy-")
        ctx = Path(cls.dir)
        shutil.copytree(ROOT / "roles/cluster_tools_lib/files/cluster_tools", ctx / "lib/cluster_tools",
                        ignore=shutil.ignore_patterns("__pycache__"))  # fmt: skip
        for name, text in (("probe.py", PROBE), ("metrics.py", METRICS), ("config.json", CONFIG),
                           ("Dockerfile", platform_images.dockerfile(cls.PLATFORM, PACKAGES) + DOCKERFILE)):  # fmt: skip
            (ctx / name).write_text(text)
        containers.docker("build", "-q", "-t", NAME, str(ctx), check=True, capture_output=True)
        containers.docker("run", "-d", "--rm", "--name", NAME, "--cap-add", "NET_ADMIN", NAME,
                       check=True, capture_output=True)  # fmt: skip

    @classmethod
    def tearDownClass(cls):
        containers.docker("stop", NAME, capture_output=True)
        containers.docker("rmi", "-f", NAME, capture_output=True)
        shutil.rmtree(cls.dir, ignore_errors=True)

    def inside(self, *argv, stdin=None):
        result = containers.docker("exec", "-i", NAME, *argv, input=stdin, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def load(self, mode):
        ruleset = rendering.render(rendering.ROLE, "egress-policy.nft.j2", egress_policy_mode=mode,
                                   cluster_networks=["10.255.0.0/16"])  # fmt: skip
        self.inside("nft", "-c", "-f", "-", stdin=ruleset)
        self.inside("nft", "-f", "-", stdin=ruleset)
        return self.inside("su", "kim", "-c", "python3 /opt/probe.py").split("\n")

    def test_reject_refuses_and_audit_counts(self):
        rejected = self.load("reject")
        self.assertIn("tcp EHOSTUNREACH", rejected)
        self.assertIn("udp 5000 EPERM", rejected)  # a datagram fails at sendto
        self.assertIn("udp 53 EPERM", rejected)

        audited = self.load("audit")  # the table is replaced: the counts start empty
        self.assertNotIn("tcp EHOSTUNREACH", audited)
        self.assertIn("udp 5000 sent", audited)
        self.assertIn("udp 53 sent", audited)
        values = prom.parse(self.inside("python3", "-I", "/opt/metrics.py"))
        counted = {tuple(dict(labels)[k] for k in ("reason", "user", "proto", "port"))
                   for (name, labels), v in values.items() if name == "egress_policy_audit_packets_total" and int(v) > 0}  # fmt: skip
        self.assertEqual(counted, {("port", "kim", "tcp", "25"), ("port", "kim", "udp", "5000"),
                                   ("dns", "kim", "udp", "53")})  # fmt: skip
        self.assertFalse([k for k in values if k[0] == "egress_policy_rejected_packets_total"])

    def test_a_denied_network_is_refused_on_an_allowed_port(self):
        probe = ("import errno,socket\ns=socket.socket();s.settimeout(2)\ntry:\n    s.connect(('192.0.2.1',443));print('ok')\n"
                 "except OSError as e:\n    print(errno.errorcode.get(e.errno,'timeout') if e.errno else 'timeout')\n")  # fmt: skip
        for denied, expected in (([], "timeout"), (["192.0.2.0/24"], "EHOSTUNREACH")):
            ruleset = rendering.render(rendering.ROLE, "egress-policy.nft.j2", cluster_networks=["10.255.0.0/16"],
                                       egress_policy_denied_networks=denied)  # fmt: skip
            self.inside("nft", "-c", "-f", "-", stdin=ruleset)
            self.inside("nft", "-f", "-", stdin=ruleset)
            with self.subTest(denied=denied):
                self.assertEqual(self.inside("su", "kim", "-c", f'python3 -c "{probe}"').strip(), expected)

    def test_whoever_tries_a_tunnel_service_is_counted(self):
        """2026-12-13: a script had started a tunnel program every minute for ten days; each
        died at the refused name within a second, and no metric had seen one. At the address
        the resolver answers, the kernel knows whose connection it is, the administrators'
        (exempt from the limits) and root's too."""
        self.load("reject")
        probe = ("import errno,socket\ns=socket.socket();s.settimeout(2)\ntry:\n    s.connect(('192.0.2.53',443));print('ok')\n"
                 "except OSError as e:\n    print(errno.errorcode.get(e.errno,'timeout') if e.errno else 'timeout')\n")  # fmt: skip
        for who in ("kim", "root"):
            self.assertEqual(self.inside("su", who, "-c", f'python3 -c "{probe}"').strip(), "EHOSTUNREACH")
        values = prom.parse(self.inside("python3", "-I", "/opt/metrics.py"))
        tried = {dict(labels)["user"] for (name, labels), v in values.items()
                 if name == "egress_policy_user_rejected_packets" and dict(labels)["reason"] == "tunnel"}  # fmt: skip
        self.assertEqual(tried, {"kim", "root"})

    def resolver(self, mode):
        """unbound in the foreground with the role's config, logging to a file; what it
        answers for a blocked name and a DNS over HTTPS one, and the log. No upstreams and
        no network needed: the answers are local, and inform logs before it looks up."""
        conf = rendering.render(rendering.RESOLVER, "unbound.conf.j2", egress_policy_mode=mode,
                                deepops_components={"egress_policy": "present"})  # fmt: skip
        # chroot: as both families' own unbound.conf or build has it, which this one file lacks.
        conf += 'server:\n    chroot: ""\n    use-syslog: no\n    logfile: /tmp/unbound.log\n    do-daemonize: no\n'
        self.inside(
            "sh", "-c", "pkill -x unbound; rm -f /tmp/unbound.log; cat > /tmp/unbound.conf", stdin=conf
        )
        self.inside("unbound-checkconf", "/tmp/unbound.conf")
        self.inside("sh", "-c", "unbound -c /tmp/unbound.conf >/dev/null 2>&1 &")
        query = (ROOT / "roles/dns_resolver/vars/main.yml").read_text()
        script = rendering.yaml.safe_load(query)["_dns_resolver_query"]
        answers = []
        for name in ("www.ngrok.io", "dns.google"):
            for _ in range(20):  # unbound takes a moment to listen
                result = containers.docker("exec", "-i", NAME, "python3", "-", "127.0.0.1", name, "1",
                                        input=script, capture_output=True, text=True)  # fmt: skip
                if result.returncode == 0 or "timed out" not in result.stderr:
                    break
            answers.append(result.stdout.strip())
        return answers, self.inside("cat", "/tmp/unbound.log")

    def test_the_resolver_blocks_or_only_logs(self):
        answers, _ = self.resolver("reject")
        self.assertEqual(answers, ["0 1 192.0.2.53", "3 0 -"], "the sinkhole, and NXDOMAIN")
        _, log = self.resolver("audit")
        self.assertRegex(log, r"ngrok\.io\. inform 127\.0\.0\.1@\d+ www\.ngrok\.io\. A IN")


platform_images.each(globals(), Kernel)


if __name__ == "__main__":
    unittest.main()
