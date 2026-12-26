"""cluster_tools.tls_expiry: certificates made here with openssl, their notAfter read from
the DER and compared with what openssl itself prints."""

import contextlib
import io
import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import prom  # noqa: E402
from cluster_tools import tls_expiry as te  # noqa: E402


@unittest.skipUnless(shutil.which("openssl"), "needs openssl to make certificates")
class Expiry(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def cert(self, name, days):
        """A self-signed P-256 certificate valid DAYS days, and openssl's own notAfter."""
        path = self.dir / f"{name}.crt"
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
             "-keyout", str(self.dir / f"{name}.key"), "-out", str(path), "-days", str(days), "-subj", f"/CN={name}"],
            check=True, capture_output=True,
        )  # fmt: skip
        return path, self.said(path, "-enddate")

    def said(self, path, which):
        """PATH's notAfter (-enddate) or notBefore (-startdate), as openssl prints it."""
        line = subprocess.run(
            ["openssl", "x509", "-in", str(path), "-noout", which], check=True, capture_output=True, text=True
        ).stdout.strip()
        return int(ssl.cert_time_to_seconds(line.partition("=")[2]))

    def test_utc_time_as_openssl_reads_it(self):
        path, expected = self.cert("leaf", 825)
        self.assertEqual(te.earliest(path.read_bytes()), (expected, self.said(path, "-startdate")))

    def test_generalized_time_from_2050(self):
        path, expected = self.cert("ca", 10000)  # past 2049: RFC 5280 GeneralizedTime
        self.assertEqual(te.earliest(path.read_bytes()), (expected, self.said(path, "-startdate")))

    def test_a_chain_lapses_with_its_earliest_certificate(self):
        leaf, soon = self.cert("leaf", 30)
        ca, _ = self.cert("ca", 7300)
        self.assertEqual(
            te.earliest(ca.read_bytes() + leaf.read_bytes()), (soon, self.said(leaf, "-startdate"))
        )

    def test_the_key_beside_a_certificate_is_never_decoded(self):
        path, expected = self.cert("both", 90)
        both = (self.dir / "both.key").read_bytes() + path.read_bytes()
        self.assertEqual(te.earliest(both)[0], expected)
        with self.assertRaises(ValueError):
            te.earliest((self.dir / "both.key").read_bytes())

    def test_metrics_for_each_declaration(self):
        path, expected = self.cert("ldap", 825)
        declared = self.dir / "declared"
        declared.mkdir()
        (declared / "ldap.json").write_text(json.dumps({"cert": str(path)}))
        (declared / "gone.json").write_text(json.dumps({"cert": str(self.dir / "missing.crt")}))
        out, kept = self.dir / "tls-expiry.prom", self.dir / "kept" / "tls-expiry.prom"
        with contextlib.redirect_stderr(io.StringIO()):
            code = te.main([str(declared), str(out), str(kept)])
        self.assertEqual(code, 0, "a missing certificate is a metric")
        values = prom.parse(out.read_text())
        self.assertEqual(values[prom.key("ldap_tls_cert_not_after_seconds")], str(expected))
        self.assertEqual(
            values[prom.key("ldap_tls_cert_not_before_seconds")], str(self.said(path, "-startdate"))
        )
        self.assertEqual(values[prom.key("ldap_tls_cert_readable")], "1")
        self.assertEqual(values[prom.key("gone_tls_cert_readable")], "0")
        self.assertNotIn(prom.key("gone_tls_cert_not_after_seconds"), values, "no made-up expiry")
        self.assertEqual(kept.read_text(), out.read_text())

        (declared / "ldap.json").unlink()
        with contextlib.redirect_stderr(io.StringIO()):
            te.main([str(declared), str(out)])
        self.assertNotIn(
            prom.key("ldap_tls_cert_readable"), prom.parse(out.read_text()), "an undeclared one goes"
        )

    def test_a_pattern_reads_its_newest_file(self):
        """nginx's ACME module names a certificate <name>-<hash>.crt itself; the one it
        wrote last is the one in use."""
        old, _ = self.cert("host-1a", 3)
        new, expected = self.cert("host-2b", 6)
        os.utime(old, (2_000_000_000, 2_000_000_000))
        os.utime(new, (2_000_000_100, 2_000_000_100))
        values, unread = te.collect({"web": str(self.dir / "host-*.crt"), "none": str(self.dir / "x-*.crt")})
        self.assertEqual(values[prom.key("web_tls_cert_not_after_seconds")], expected)
        self.assertEqual(values[prom.key("none_tls_cert_readable")], 0)
        self.assertEqual(len(unread), 1)

    def test_a_malformed_declaration_fails_the_run(self):
        declared = self.dir / "declared"
        declared.mkdir()
        (declared / "Bad-Name.json").write_text(json.dumps({"cert": "/x"}))
        (declared / "relative.json").write_text(json.dumps({"cert": "x.crt"}))
        (declared / "broken.json").write_text("{")
        (declared / "ended\n.json").write_text(json.dumps({"cert": "/x"}))
        got, problems = te.declarations(declared)
        self.assertEqual(got, {})
        self.assertEqual(len(problems), 4)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(te.main([str(declared), str(self.dir / "out.prom")]), 1)


def der(tag, *parts):
    """A DER element of PARTS."""
    content = b"".join(parts)
    return bytes([tag, len(content)]) + content


class Der(unittest.TestCase):
    def test_an_element_ends_within_the_one_it_is_in(self):
        times = der(0x17, b"260101000000Z"), der(0x17, b"270101000000Z")
        fields = der(0x02, b"\x01"), der(0x30), der(0x30)
        self.assertEqual(
            te.validity(der(0x30, der(0x30, *fields, der(0x30, *times)))), (1798761600, 1767225600)
        )
        # A validity that ends after its first time: the second is the next field's.
        damaged = der(0x30, der(0x30, *fields, der(0x30, times[0]), times[1]))
        with self.assertRaisesRegex(ValueError, "truncated DER"):
            te.validity(damaged)

    def test_damage_is_a_value_error(self):
        for der in (b"", b"\x30", b"\x30\x85\x00\x00\x00\x00\x01", b"\x02\x01\x00"):
            with self.assertRaises(ValueError):
                te.validity(der)
        with self.assertRaises(ValueError):
            te.earliest(b"-----BEGIN CERTIFICATE-----\n!!!\n-----END CERTIFICATE-----\n")


if __name__ == "__main__":
    unittest.main()
