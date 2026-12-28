"""The certificate the role makes itself is for the domain the site has now, and is made again
before it ends. It was made only where none was, so another runai_platform_domain kept the
old name's certificate, and nothing renewed one at its end (2026-12-26)."""

import re
import ssl
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
from ansible_yaml import load, render  # noqa: E402

NAME = "Generate a local CA and a certificate for the domain (lab use)"


class LocalCertificate(unittest.TestCase):
    def setUp(self):
        held = tempfile.TemporaryDirectory()
        self.addCleanup(held.cleanup)
        self.dir = Path(held.name)

    def run_role(self, domain="runai.example.com", days=825):
        """The role's script in a directory of its own; DAYS, what a certificate lasts."""
        task = next(t for t in load("roles/runai/tasks/platform_tls.yml") if t.get("name") == NAME)
        script = render(
            task["change_shell"]["cmd"], {"runai_work_dir": str(self.dir), "runai_platform_domain": domain}
        )
        script = re.sub(r"-days 825\b", f"-days {days}", script)
        done = subprocess.run(
            ["bash", "-c", script], capture_output=True, text=True, check=True, timeout=bounds.CHILD
        )
        return "generated" in done.stdout

    def valid_for(self, domain):
        argv = ["openssl", "verify", "-verify_hostname", domain, "-CAfile", "ca.pem", "tls.crt"]
        return subprocess.run(argv, cwd=self.dir, capture_output=True, timeout=bounds.CHILD).returncode == 0

    def test_it_is_made_once_and_again_for_another_domain(self):
        self.assertTrue(self.run_role())
        self.assertTrue(self.valid_for("runai.example.com") and self.valid_for("x.runai.example.com"))
        ca = (self.dir / "ca.pem").read_text()
        self.assertFalse(self.run_role(), "a second run makes nothing")
        self.assertTrue(self.run_role("gpu.example.com"))
        self.assertTrue(self.valid_for("gpu.example.com"))
        self.assertEqual((self.dir / "ca.pem").read_text(), ca, "whoever trusts the CA goes on trusting it")

    def test_a_strict_client_takes_it(self):
        """Python 3.13 and newer asks a CA for its key usage (VERIFY_X509_STRICT), and refused
        the role's own, seen in a lab on 2026-12-28; one made before is made again."""

        def handshake():
            server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server.load_cert_chain(self.dir / "tls.crt", self.dir / "tls.key")
            client = ssl.create_default_context(cafile=self.dir / "ca.pem")
            client.verify_flags |= ssl.VERIFY_X509_STRICT
            to_server, to_client = ssl.MemoryBIO(), ssl.MemoryBIO()
            ends = [
                client.wrap_bio(to_client, to_server, server_hostname="runai.example.com"),
                server.wrap_bio(to_server, to_client, server_side=True),
            ]
            for end in ends * 3:
                try:
                    end.do_handshake()
                except ssl.SSLWantReadError:
                    pass
            return ends[0].version()

        old = ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "825", "-subj", "/CN=old"]
        subprocess.run(
            [*old, "-keyout", "ca.key", "-out", "ca.pem"],
            cwd=self.dir,
            capture_output=True,
            check=True,
            timeout=bounds.CHILD,
        )
        self.assertTrue(self.run_role())
        self.assertIsNotNone(handshake())
        self.assertFalse(self.run_role(), "a second run makes nothing")

    def test_it_is_made_again_before_it_ends(self):
        self.assertTrue(self.run_role(days=20))
        self.assertTrue(self.run_role(), "the CA and the certificate end within a month")
        self.assertTrue(self.valid_for("runai.example.com"))
        self.assertFalse(self.run_role())


if __name__ == "__main__":
    unittest.main()
