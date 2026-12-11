"""roles/sshd/files/listen-probe: whether ssh.socket could bind its new addresses, asked
before the socket moves (roles/sshd/tasks/apply.yml). A port another socket holds is
refused; a free one, on IPv4 and IPv6 alike, passes; nothing stays bound after."""

import contextlib
import importlib.machinery
import importlib.util
import io
import socket
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_loader = importlib.machinery.SourceFileLoader("listen_probe", str(ROOT / "roles/sshd/files/listen-probe"))
_spec = importlib.util.spec_from_loader("listen_probe", _loader)
probe = importlib.util.module_from_spec(_spec)
_loader.exec_module(probe)


def free_port(family=socket.AF_INET, host="127.0.0.1"):
    with socket.socket(family, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return s.getsockname()[1]


class Probe(unittest.TestCase):
    def test_a_free_port_passes_and_stays_free(self):
        port = free_port()
        self.assertIsNone(probe.probe(f"127.0.0.1:{port}", True, "ipv6-only"))
        self.assertIsNone(probe.probe(f"127.0.0.1:{port}", True, "ipv6-only"), "closed after the probe")

    def test_a_held_port_is_refused_by_name(self):
        with socket.socket() as held:
            held.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            held.bind(("127.0.0.1", 0))
            held.listen(1)
            port = held.getsockname()[1]
            said = io.StringIO()
            with contextlib.redirect_stdout(said):
                self.assertEqual(probe.main(["yes", "ipv6-only", f"127.0.0.1:{port}"]), 1)
            self.assertIn(f"127.0.0.1:{port}", said.getvalue())
            self.assertIn("in use", probe.probe(f"127.0.0.1:{port}", True, "ipv6-only"))

    @unittest.skipUnless(socket.has_ipv6, "no IPv6")
    def test_ipv6_brackets(self):
        try:
            port = free_port(socket.AF_INET6, "::1")
        except OSError:
            self.skipTest("no IPv6 loopback")
        self.assertEqual(probe.parse(f"[::1]:{port}"), (socket.AF_INET6, "::1", port))
        self.assertIsNone(probe.probe(f"[::1]:{port}", True, "ipv6-only"))

    def test_usage(self):
        self.assertEqual(probe.main(["yes"]), 2)


if __name__ == "__main__":
    unittest.main()
