"""plugins/filter/systemd.py systemd_write_throttles, and the roles that render resource
control for cgroups people's processes run in: a write cap in the block layer is found
and refused (2026-12-06: the login node's per-user write caps on the home server's disk
stalled every node's NFS writes through the ext4 journal; a read cap never did)."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402
from repo_scan import tracked  # noqa: E402

_systemd = in_tree.load("plugins/filter/systemd.py")
write_throttles = _systemd.systemd_write_throttles

# A write cap as a unit file or a cgroup file states it.
WRITE_CAP = re.compile(r"\b(IOWrite(Bandwidth|IOPS)Max|BlockIOWriteBandwidth)\s*=|\b(wbps|wiops)\s*=\s*\d")


class WriteThrottles(unittest.TestCase):
    def test_the_write_caps_are_found_and_the_read_caps_are_not(self):
        limits = {
            "CPUQuota": "800%", "MemoryMax": "64G", "IOAccounting": "yes",
            "IOReadIOPSMax": "/home 400", "IOReadBandwidthMax": "/home 250M",
            "IOWriteIOPSMax": "/home 150", "IOWriteBandwidthMax": "/home 200M",
        }  # fmt: skip
        self.assertEqual(write_throttles(limits), ["IOWriteBandwidthMax", "IOWriteIOPSMax"])
        for key in ("IOWriteIOPSMax", "IOWriteBandwidthMax"):
            del limits[key]
        self.assertEqual(write_throttles(limits), [])
        self.assertEqual(write_throttles({}), [])
        self.assertEqual(write_throttles({"BlockIOWriteBandwidth": "/dev/sda 1M"}), ["BlockIOWriteBandwidth"])

    def test_a_list_is_refused(self):
        with self.assertRaises(Exception):
            write_throttles(["IOWriteIOPSMax=/home 150"])

    def test_the_user_slices_are_checked_before_they_are_written(self):
        text = (ROOT / "roles/cluster_tools/tasks/publish.yml").read_text()
        refuse = text.index("item.value | systemd_write_throttles | length == 0")
        self.assertLess(refuse, text.index("- name: Publish the per-user resource limits"))
        self.assertLess(refuse, text.index("- name: Publish the limits of the people whose role has its own"))

    def test_no_role_writes_a_write_cap_itself(self):
        found = [
            f"{path.relative_to(ROOT)}:{n}"
            for path in tracked("roles") + tracked("playbooks") + tracked("config.example")
            if path.is_file() and path.suffix != ".md"
            for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1)
            if WRITE_CAP.search(line) and not line.lstrip().startswith("#")
        ]
        self.assertEqual(
            found, [], "a block-layer write cap inverts through the journal; cap reads, or slow the writer"
        )


if __name__ == "__main__":
    unittest.main()
