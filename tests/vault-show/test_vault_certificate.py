"""scripts/deepops/vault_certificate.py: the issuer's files, in any order, become the chain a
server sends and a key only the config's password opens; what a server could not use
writes nothing."""

import contextlib
import datetime
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import vault_certificate  # noqa: E402

NOW = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
PEM = serialization.Encoding.PEM


def pem(key, passphrase=None):
    how = serialization.BestAvailableEncryption(passphrase) if passphrase else serialization.NoEncryption()
    return key.private_bytes(PEM, serialization.PrivateFormat.TraditionalOpenSSL, how)


def signed(name, key, issuer=None, by=None, days=(-1, 100)):
    """A certificate NAME of KEY, by the ISSUER whose key is BY (none: itself)."""
    named = lambda n: x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, n)])  # noqa: E731
    built = x509.CertificateBuilder(
        named(issuer or name), named(name), key.public_key(), x509.random_serial_number(),
        *(NOW + datetime.timedelta(days=d) for d in days))  # fmt: skip
    return built.sign(by or key, hashes.SHA256())


class Certificate(unittest.TestCase):
    def setUp(self):
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        self.base = Path(base.name)
        self.keys = {n: ec.generate_private_key(ec.SECP256R1()) for n in ("root", "ca", "site", "other")}
        self.root = signed("root", self.keys["root"])
        self.ca = signed("ca", self.keys["ca"], "root", self.keys["root"])
        self.leaf = self.site()
        self.places = [self.base / "one", self.base / "two"]
        for n, place in enumerate(self.places):
            place.mkdir()
            (place / ".vault-pass").write_text(f"password {n}\n")

    def site(self, days=(-1, 100)):
        return signed("*.example.org", self.keys["site"], "ca", self.keys["ca"], days)

    def run_it(self, certs, key="site", passphrase=None):
        """What it printed, and the exit's words."""
        (self.base / "issued.pem").write_bytes(b"".join(c.public_bytes(PEM) for c in certs))
        (self.base / "issued.key").write_bytes(pem(self.keys[key], passphrase))
        argv = [str(self.base / "issued.pem"), str(self.base / "issued.key")]
        for place in self.places:
            argv += ["--into", str(place / "tls/chain.pem"), str(place / "tls/key.pem")]
        if passphrase:
            (self.base / "passphrase").write_bytes(passphrase + b"\r\n")
            argv += ["--passphrase", str(self.base / "passphrase")]
        said = io.StringIO()
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            try:
                vault_certificate.main(argv, NOW)
            except SystemExit as e:
                return said.getvalue(), str(e)
        return said.getvalue(), ""

    def test_each_config_gets_the_chain_and_a_key_its_password_opens(self):
        for passphrase in (None, b"secret1"):
            with self.subTest(passphrase=passphrase):
                said, refused = self.run_it([self.root, self.ca, self.leaf], passphrase=passphrase)
                self.assertEqual(refused, "")
                self.assertNotIn("PRIVATE", said)
                for place in self.places:
                    text = (place / "tls/chain.pem").read_bytes()
                    self.assertEqual(x509.load_pem_x509_certificates(text), [self.leaf, self.ca])
                    vaulted = (place / "tls/key.pem").read_bytes()
                    self.assertTrue(vaulted.startswith(b"$ANSIBLE_VAULT;"))
                    opened = subprocess.run(
                        [Path(sys.executable).parent / "ansible-vault", "decrypt", "--output", "-",
                         "--vault-password-file", place / ".vault-pass", place / "tls/key.pem"],
                        capture_output=True, check=True, cwd=self.base).stdout  # fmt: skip
                    key = serialization.load_pem_private_key(opened, None)
                    self.assertEqual(key.public_key(), self.leaf.public_key())
                    (place / "tls/chain.pem").unlink()

    def test_what_a_server_could_not_use_writes_nothing(self):
        for why, certs, key in (
            ("belongs to none", [self.ca, self.leaf], "other"),
            ("no certificate of its issuer", [self.leaf], "site"),
            ("not today", [self.ca, self.site((-9, -1))], "site"),
            ("not today", [self.ca, self.site((1, 9))], "site"),
        ):
            with self.subTest(why=why):
                self.assertIn(why, self.run_it(certs, key)[1])
                self.assertFalse(any((p / "tls").exists() for p in self.places))

    def test_one_that_ends_no_later_replaces_none_in_any_place(self):
        self.run_it([self.ca, self.leaf])
        kept = [(p / "tls/chain.pem").read_bytes() for p in self.places]
        (self.places[0] / "tls/chain.pem").unlink()
        self.assertIn("no earlier", self.run_it([self.ca, self.site((-1, 50))])[1])
        self.assertFalse((self.places[0] / "tls/chain.pem").exists())
        self.assertEqual((self.places[1] / "tls/chain.pem").read_bytes(), kept[1])


if __name__ == "__main__":
    unittest.main()
