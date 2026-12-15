"""internal_ca's trust: the CA is written where a caller asks, its directory made first
on a host where no package makes it (/etc/ldap on Rocky Linux; the node images failed
there while the LDAP server, which makes it for itself, passed)."""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import role_tasks  # noqa: E402

TRUST = "roles/internal_ca/tasks/trust.yml"
NAMES = ["Make the directory the CA is trusted in", "Trust the CA"]
# Run as the test's own account: the ownership is root's on a host.
AS_ME = {"    owner: root\n": "", "    group: root\n": ""}


class Trust(unittest.TestCase):
    def test_a_missing_directory_is_made_and_the_ca_written(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "etc" / "ldap" / "deepops-ca.crt"
            code, out = role_tasks.run(TRUST, NAMES, {"internal_ca_trust_path": str(path),
                                                      "internal_ca_certificate": "CERT\n"}, replace=AS_ME)  # fmt: skip
            self.assertEqual(code, 0, out[-3000:])
            self.assertEqual(path.read_text(), "CERT\n")
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o755)

    def test_no_certificate_makes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "etc" / "ldap" / "deepops-ca.crt"
            code, out = role_tasks.run(TRUST, NAMES, {"internal_ca_trust_path": str(path),
                                                      "internal_ca_certificate": ""}, replace=AS_ME)  # fmt: skip
            self.assertEqual(code, 0, out[-3000:])
            self.assertFalse(path.parent.exists())


if __name__ == "__main__":
    unittest.main()
