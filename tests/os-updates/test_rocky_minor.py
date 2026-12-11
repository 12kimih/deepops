"""os_updates_rocky_minor points the rocky-repos files at one minor's vault tree.

Each repository keeps its own path under the vault; only the prefix its stock baseurl
names ($contentdir/$releasever) changes, and the mirror list, which serves the newest
minor alone, goes out of use. A second run with another minor moves the prefix.
"""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load, role_variables  # noqa: E402

# Two sections as rocky-repos 9 ships them (rocky.repo, rocky-addons.repo).
STOCK = """[baseos]
name=Rocky Linux $releasever - BaseOS
mirrorlist=https://mirrors.rockylinux.org/mirrorlist?arch=$basearch&repo=BaseOS-$releasever$rltype
#baseurl=http://dl.rockylinux.org/$contentdir/$releasever/BaseOS/$basearch/os/
gpgcheck=1

[highavailability-source]
name=Rocky Linux $releasever - High Availability - Source
mirrorlist=https://mirrors.rockylinux.org/mirrorlist?arch=source&repo=HighAvailability-$releasever-source$rltype
#baseurl=http://dl.rockylinux.org/$contentdir/$releasever/HighAvailability/source/tree/
"""
TASKS = load("roles/os_updates/tasks/rocky_minor.yml")


def task(name):
    return next(t for t in TASKS if t.get("name") == name)


def held(text, minor):
    """TEXT as the role's two replace tasks leave it for MINOR (Ansible's replace is
    Python's re.sub in MULTILINE mode)."""
    for name in (
        "Stop using the mirror list, which serves the newest minor only",
        "Read the minor's vault tree",
    ):
        args = task(name)["replace"]  # tests/lib load() names modules without their collection
        regexp = args["regexp"]
        if regexp == "{{ os_updates_rocky_baseurl_pattern }}":
            regexp = role_variables("os_updates_defaults")["os_updates_rocky_baseurl_pattern"]
        url = role_variables("os_updates_defaults")["os_updates_rocky_vault_url"]
        url = url.replace("{{ os_updates_rocky_minor }}", minor)
        replace = args["replace"].replace("{{ os_updates_rocky_vault_url }}", url)
        text = re.sub(regexp, replace.replace("\\", "\\\\"), text, flags=re.M)
    return text


class RockyMinor(unittest.TestCase):
    def test_off_by_default(self):
        self.assertEqual(role_variables("os_updates_defaults")["os_updates_rocky_minor"], "")

    def test_every_repository_reads_the_vault_of_the_minor(self):
        text = held(STOCK, "9.7")
        self.assertNotIn("\nmirrorlist=", "\n" + text)
        self.assertIn("baseurl=https://dl.rockylinux.org/vault/rocky/9.7/BaseOS/$basearch/os/\n", text)
        self.assertIn(
            "baseurl=https://dl.rockylinux.org/vault/rocky/9.7/HighAvailability/source/tree/\n", text
        )

    def test_a_later_run_moves_the_minor(self):
        text = held(held(STOCK, "9.7"), "9.8")
        self.assertNotIn("/9.7/", text)
        self.assertEqual(text.count("baseurl=https://dl.rockylinux.org/vault/rocky/9.8/"), 2)
        self.assertEqual(held(text, "9.8"), text)  # idempotent

    def test_the_rest_of_the_file_is_kept(self):
        text = held(STOCK, "9.7")
        self.assertEqual(len(text.splitlines()), len(STOCK.splitlines()))
        self.assertIn("gpgcheck=1\n", text)


if __name__ == "__main__":
    unittest.main()
