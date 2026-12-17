"""A vendor's release package is fetched only where the host lacks it
(plugins/filter/packages.py release_package_kept, roles/package_repos)."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402

release_package_kept = in_tree.load("plugins/filter/packages.py").release_package_kept

KEY = "0123456789ABCDEF0123456789ABCDEF01234567"
SIGNED = "RSA/SHA256, Mon 01 Jan 2024 00:00:00 AM UTC, Key ID 89abcdef01234567"


def have(version, signature=SIGNED, rc=0):
    return {
        "rc": rc,
        "stdout": f"x-release-{version}.noarch.rpm (none) {signature}\ngpg-pubkey-01234567-1.(none).rpm (none) (none)\n",
    }


def ask(file):
    return {"name": "x-release", "fingerprint": KEY, "url": f"https://example.org/pub/{file}"}


class Kept(unittest.TestCase):
    def test_a_latest_link_is_met_by_any_version(self):
        self.assertTrue(release_package_kept(have("9-11.el9"), ask("x-release-latest-9.noarch.rpm")))

    def test_a_named_version_is_met_by_itself_alone(self):
        self.assertTrue(release_package_kept(have("3-1.el9"), ask("x-release-3-1.el9.noarch.rpm")))
        self.assertFalse(release_package_kept(have("3-1.el9"), ask("x-release-4-1.el9.noarch.rpm")))

    def test_another_signer_a_missing_package_or_key_is_not_kept(self):
        latest = ask("x-release-latest-9.noarch.rpm")
        self.assertFalse(release_package_kept(have("9-11.el9", "(none)"), latest))
        self.assertFalse(
            release_package_kept(have("9-11.el9", SIGNED.replace("01234567", "76543210")), latest)
        )
        self.assertFalse(release_package_kept(have("9-11.el9", rc=1), latest))
        self.assertFalse(release_package_kept({"skipped": True}, latest))


if __name__ == "__main__":
    unittest.main()
