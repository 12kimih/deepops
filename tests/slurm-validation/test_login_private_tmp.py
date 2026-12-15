"""validate_slurm.login_private_tmp: whether this session's /tmp is its own instance, read
from mountinfo, wherever the instance parent comes from."""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "validation"))
import validate_slurm  # noqa: E402

RULE = "/tmp /tmp-inst/ user root,adm\n"


def line(n, root, point, device="8:0"):
    return f"{n} 1 {device} {root} {point} rw - xfs /dev/sda rw\n"


class LoginPrivateTmp(unittest.TestCase):
    def read(self, mountinfo):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "namespace.conf").write_text(RULE)
            info = Path(d) / "mountinfo"
            info.write_text(mountinfo)
            return validate_slurm.login_private_tmp("alice", Path(d), info)

    def test_an_instance_on_the_root_filesystem(self):
        info = line(1, "/", "/") + line(2, "/tmp-inst/alice", "/tmp")
        self.assertEqual(self.read(info), (True, True))

    def test_an_instance_from_a_parent_bound_from_a_local_disk(self):
        # roles/local_tmp: the disk at /var/lib/local-tmp, its tmp-inst bound at /tmp-inst.
        info = (
            line(1, "/", "/", "253:0")
            + line(2, "/", "/var/lib/local-tmp")
            + line(3, "/tmp-inst", "/tmp-inst")
            + line(4, "/tmp", "/tmp")
            + line(5, "/tmp-inst/alice", "/tmp")
        )
        self.assertEqual(self.read(info), (True, True))

    def test_the_shared_tmp_is_not_ones_own(self):
        info = (
            line(1, "/", "/var/lib/local-tmp") + line(2, "/tmp-inst", "/tmp-inst") + line(3, "/tmp", "/tmp")
        )
        self.assertEqual(self.read(info), (True, False))

    def test_anothers_instance_is_not_ones_own(self):
        info = (
            line(1, "/", "/var/lib/local-tmp")
            + line(2, "/tmp-inst", "/tmp-inst")
            + line(3, "/tmp-inst/bob", "/tmp")
        )
        self.assertEqual(self.read(info), (True, False))


if __name__ == "__main__":
    unittest.main()
