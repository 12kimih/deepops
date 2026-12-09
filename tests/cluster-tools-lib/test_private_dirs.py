"""cluster_tools.private_dirs: what the way back finds of each login's instance, and a
move that never takes another's entry (the rest: test_maintenance_window, Works)."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import private_dirs  # noqa: E402

# A login's namespace as proc(5) shows it: /var on a filesystem of its own, the
# instance bind-mounted on /var/tmp (its root there /tmp-inst/alice), and /tmp's from /.
SEPARATE_VAR = """\
22 1 8:1 / / rw,relatime shared:1 - ext4 /dev/sda1 rw
23 22 8:2 / /var rw,relatime shared:2 - ext4 /dev/sda2 rw
301 23 8:2 /tmp-inst/alice /var/tmp rw,relatime shared:2 - ext4 /dev/sda2 rw
302 22 8:1 /tmp-inst/alice /tmp rw,relatime shared:1 - ext4 /dev/sda1 rw
303 22 0:40 / /run/user/1001 rw,nosuid shared:3 - tmpfs tmpfs rw
"""
# One whose /var/tmp is the shared one, a tmpfs of its own, and a service's private /tmp.
OTHERS = """\
22 1 8:1 / / rw,relatime shared:1 - ext4 /dev/sda1 rw
23 22 8:2 / /var rw,relatime shared:2 - ext4 /dev/sda2 rw
401 23 0:41 / /var/tmp rw shared:4 - tmpfs tmpfs rw
402 22 8:1 /tmp/systemd-private-abc-unit/tmp /tmp rw,relatime shared:1 - ext4 /dev/sda1 rw
"""


class Lookers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.proc = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def process(self, pid, space, mountinfo):
        (self.proc / pid / "ns").mkdir(parents=True)
        os.symlink(f"mnt:[{space}]", self.proc / pid / "ns" / "mnt")
        (self.proc / pid / "mountinfo").write_text(mountinfo)

    def test_an_instance_on_a_separate_var_is_found_by_its_mount_point(self):
        """Field 4 is the root within its own filesystem: with /var a filesystem of its own
        it never equals /var/tmp-inst/alice, so give_back never took the instance off
        /var/tmp and the login kept writing into an instance being emptied."""
        self.process("100", 1, SEPARATE_VAR)
        self.process("101", 1, SEPARATE_VAR)  # the same namespace: one process of it
        self.process("200", 2, OTHERS)
        for theirs, path in (("/var/tmp-inst/alice", "/var/tmp"), ("/tmp-inst/alice", "/tmp")):
            found = private_dirs.lookers(theirs, path, str(self.proc))
            self.assertTrue(len(found) == 1 and found[0] in ("100", "101"), (path, found))
        self.assertEqual(private_dirs.lookers("/var/tmp-inst/bob", "/var/tmp", str(self.proc)), [])

    def test_only_the_instance_on_the_shared_directory_counts(self):
        line = "301 23 8:2 /tmp-inst/alice /var/tmp rw shared:2 - ext4 /dev/sda2 rw"
        self.assertTrue(private_dirs.covers(line, "/var/tmp-inst/alice", "/var/tmp"))
        self.assertFalse(private_dirs.covers(line, "/var/tmp-inst/alice", "/tmp"), "another mount point")
        self.assertFalse(private_dirs.covers(line, "/var/tmp-inst/malice", "/var/tmp"), "a whole name only")
        whole = "401 23 0:41 / /var/tmp rw shared:4 - tmpfs tmpfs rw"
        self.assertFalse(private_dirs.covers(whole, "/var/tmp-inst/alice", "/var/tmp"), "a filesystem's root")
        spaced = "301 23 8:2 /tmp-inst/a\\040b /var/tmp rw shared:2 - ext4 /dev/sda2 rw"
        self.assertTrue(
            private_dirs.covers(spaced, "/var/tmp-inst/a b", "/var/tmp"), "escaped as mountinfo does"
        )


if __name__ == "__main__":
    unittest.main()
