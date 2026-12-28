"""cluster_tools.package_copies: an upgrade's copies go after each package run, nothing else."""

import hashlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles" / "cluster_tools_lib" / "files"))
from cluster_tools import package_copies  # noqa: E402


class PackageCopies(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        # Everyone may enter the test's tree, read from its top (host_audit.hidden): a
        # temporary directory and what is above it are not everyone's.
        self.tmp.chmod(0o755)
        top = mock.patch.object(package_copies.host_audit, "TOP", str(self.tmp))
        top.start()
        self.addCleanup(top.stop)

    def put(self, name, text, mode=0o644):
        path = self.tmp / name
        path.write_text(text)
        path.chmod(mode)
        return path

    def test_only_a_packages_spent_copies_go_and_the_journal_keeps_what_they_held(self):
        self.put("ca.conf", "new\n")
        self.put("ca.conf.dpkg-old", "before\n")
        self.put("sudoers", "root\n", 0o440)
        self.put("sudoers.dpkg-old", "hidden\n", 0o440)
        role = self.put("sshd_config", "role\n")
        self.put("sshd_config.ucf-dist", "package\n")
        self.put("grub", "hand\n")
        self.put("owned.conf", "x\n")
        owned = self.put("owned.conf.dpkg-old", "y\n")
        stays = [self.put("grub.ucf-dist", "package\n"), self.put("ca.conf.dpkg-new", "next\n"),
                 self.put("ca.conf.bak", "new\n"), self.put("moved.conf.update-old", "only copy\n"), owned]  # fmt: skip
        record = self.tmp.parent / (self.tmp.name + ".json")
        record.write_text(json.dumps({"items": {f"edit:{role}": ["sshd"]}}))
        self.addCleanup(record.unlink)
        out = io.StringIO()
        with (
            mock.patch.object(package_copies.package_files, "owned_paths", return_value={str(owned)}),
            mock.patch.object(package_copies.package_files, "shipped_checksums", return_value={}),
        ):
            package_copies.run(str(self.tmp), str(record), out)
            again = io.StringIO()
            package_copies.run(str(self.tmp), str(record), again)
        left = {p.name for p in self.tmp.iterdir()}
        self.assertEqual(
            left, {"ca.conf", "sudoers", "sshd_config", "grub", "owned.conf"} | {p.name for p in stays}
        )
        self.assertIn("-new\n+before", out.getvalue())
        self.assertIn("sudoers.dpkg-old", out.getvalue())
        self.assertNotIn("hidden", out.getvalue())
        self.assertEqual(again.getvalue(), "", "a second run finds nothing")

    def test_rpms_offer_goes_beside_a_roles_file_and_what_rpm_moved_away_stays(self):
        role = self.put("chrony.conf", "role\n")
        self.put("chrony.conf.rpmnew", "package\n")
        shipped = self.put("dnf.conf", "shipped\n")
        self.put("dnf.conf.rpmnew", "older offer\n")
        self.put("sshd_config", "hand\n")
        self.put("krb5.conf", "package\n")
        stays = [self.put("sshd_config.rpmnew", "package\n"), self.put("krb5.conf.rpmsave", "what someone wrote\n"),
                 self.put("krb5.conf.rpmorig", "package\n")]  # fmt: skip
        record = self.tmp.parent / (self.tmp.name + ".json")
        record.write_text(json.dumps({"items": {f"file:{role}": ["chrony"]}}))
        self.addCleanup(record.unlink)
        digest = hashlib.sha256(b"shipped\n").hexdigest()
        out = io.StringIO()
        with (
            mock.patch.object(package_copies.package_files, "owned_paths", return_value=set()),
            mock.patch.object(
                package_copies.package_files, "shipped_checksums", return_value={str(shipped): digest}
            ),
        ):
            package_copies.run(str(self.tmp), str(record), out)
        left = {p.name for p in self.tmp.iterdir()}
        self.assertEqual(
            left, {"chrony.conf", "dnf.conf", "sshd_config", "krb5.conf"} | {p.name for p in stays}
        )
        self.assertIn("+package", out.getvalue(), "the journal keeps what the offer held")
        self.assertNotIn("someone", out.getvalue())


if __name__ == "__main__":
    unittest.main()
