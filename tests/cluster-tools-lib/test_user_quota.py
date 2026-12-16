"""cluster_tools.user_quota: the kernel's own count of what an account holds."""

import errno
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import user_quota  # noqa: E402


class Held(unittest.TestCase):
    def test_the_reply_is_read_in_the_kernels_units(self):
        asked = []

        def call(fd, command, uid, buffer):
            asked.append((os.readlink(f"/proc/self/fd/{fd}"), command, uid))
            # struct if_dqblk: blocks of 1 KiB for the limits, bytes for what is held.
            user_quota.DQBLK.pack_into(buffer, 0, 52428800, 0, 697_000_000, 1_000_000, 0, 80_401, 0, 0, 63)

        with tempfile.TemporaryDirectory() as d:
            got = user_quota.held(d, 1000, call)
            self.assertEqual(asked, [(os.path.realpath(d), 0x80000700, 1000)])
        self.assertEqual(got, user_quota.Held(697_000_000, 80_401, 50 << 30, 1_000_000))

    def test_where_there_is_none_the_kernels_error_passes(self):
        def call(fd, command, uid, buffer):
            raise OSError(errno.ESRCH, "no quota")

        with self.assertRaises(OSError):
            user_quota.held("/", 1000, call)


if __name__ == "__main__":
    unittest.main()
