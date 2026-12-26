"""The mount table is read by one parser (plugins/module_utils/path_placement.py: mount_text,
rows). A person names their own FUSE mount, and the kernel escapes space, tab, newline and
backslash alone: splitlines() and split() cut at seven other characters, so such a mount was
in no table and what is below it passed for this host's own disk; a text file read with
universal newlines cuts at a carriage return too, and one read as strict UTF-8 ends the
program at a byte that is none."""

import contextlib
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "roles/cluster_tools_lib/files"), str(ROOT / "tests/lib")]
from cluster_tools import (cleanup, disk_quota, fs_usage, home_links, host_evidence, login_load, nfsd_usage,  # noqa: E402
                           path_placement, people_renumber, private_dirs, shares)  # fmt: skip
from repo_scan import tracked  # noqa: E402

NOT_UTF8 = "\udcff"
ODD = [*"\x0b\x0c\r\x1c\x1d\x1e\x85\u2028\u00a0", NOT_UTF8]
# A person's mount, and one of the host's own after it.
TABLE = (
    "20 1 8:1 / / rw - xfs /dev/sda1 rw\n"
    "40 20 0:50 / /home/u/a{0}b rw - fuse.x x rw\n"
    "41 20 8:2 / /data{0} rw,noatime - ext4 /dev/sdb1 rw\n"
)
MOUNTS = "/dev/sda1 / xfs rw 0 0\nx /home/u/a{0}b fuse.x rw 0 0\n/dev/sdb1 /data ext4 rw 0 0\n"


class Table(unittest.TestCase):
    @contextlib.contextmanager
    def table(self, odd, text):
        """The path of a mountinfo file of TEXT, its names holding ODD."""
        with self.subTest(name=ascii(odd)), tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "self").mkdir()
            path = Path(tmp, "self", "mountinfo")
            path.write_bytes(text.format(odd).encode("utf-8", "surrogateescape"))
            yield path

    def test_a_mount_of_any_name_is_in_it(self):
        for odd in ODD:
            with self.table(odd, TABLE) as path:
                mine, data, text = f"/home/u/a{odd}b", f"/data{odd}", path_placement.mount_text(path)
                self.assertEqual(text, TABLE.format(odd))
                self.assertEqual(path_placement.mounts(text)[0], (mine, "fuse.x"))
                at = shares.at(f"{mine}/x", text)
                self.assertEqual(
                    (at["mount"], at["network"]), (mine, True), "a share: asked, never looked at"
                )
                self.assertEqual(cleanup.mount_of(f"{data}/x", text)[0], data)
                self.assertEqual([m[2] for m in home_links.mount_table(text)], ["/", mine, data])
                self.assertEqual(fs_usage.mounts(path, ["ext4"]), {"8:2": (data, "ext4")})
                self.assertEqual(nfsd_usage.devices([data], path), {"8:2": data})
                self.assertIn(("8:2", data), people_renumber.filesystems(path))
                fields = path_placement.rows(text)[2][0]
                self.assertTrue(private_dirs.covers([*fields[:3], "/inst", data], "/x/inst", data))
                if odd != NOT_UTF8:  # procfs.read says U+FFFD for such a byte
                    self.assertEqual(host_evidence.mount_of(path.parents[1], "sdb1"), data)

    def test_a_dot_on_the_way_hides_no_mount(self):
        """Left in what remains below a share, it had the outer one's server asked for the inner's."""
        table = (
            "20 1 8:1 / / rw - xfs /dev/sda1 rw\n40 20 0:50 / /net rw - nfs4 a:/ rw\n"
            "41 40 0:51 / /net/x rw - nfs4 b:/ rw\n"
        )
        for path in ("/net/x/y", "/net/./x/y", "/./net/././x/./y"):
            at = shares.at(path, table)
            self.assertEqual((at["place"], at["mount"]), ("/net/x/y", "/net/x"), path)
        # A ".." below a share stays: the kernel walks it there.
        self.assertEqual(shares.at("/net/x/./../y", table)["place"], "/net/x/../y")

    def test_proc_mounts_too(self):
        for odd in ODD:
            with self.table(odd, MOUNTS) as path:
                self.assertEqual(login_load.shared_mounts(["ext4"], path), ["/data"])
                table = disk_quota.mounts(disk_quota.Host().read(path))
                self.assertEqual(sorted(table), sorted(["/", f"/home/u/a{odd}b", "/data"]))

    def test_a_disk_is_named_as_its_mount_is(self):
        table = "41 20 8:17 / /a\\040b rw - ext4 /dev/sdb1 rw\n"
        with self.table("", table) as path:
            self.assertEqual(host_evidence.mount_of(path.parents[1], "sdb1"), "/a b", "as every other metric")

    def test_no_second_mount_can_be_made_up(self):
        table = "40 20 0:50 / /home/u/a\\012b\\040-\\040xfs rw - fuse.x x rw\n"
        self.assertEqual(path_placement.mounts(table), [("/home/u/a\nb - xfs", "fuse.x")])

    def test_every_reader_goes_through_it(self):
        own = {"plugins/module_utils/path_placement.py", "roles/warewulf/files/warewulf-image-metrics"}
        found = []
        for path in tracked("plugins/**/*.py", "roles/*/files/**", "roles/*/library/*.py"):
            rel = path.relative_to(ROOT).as_posix()
            if rel in own or rel.startswith("roles/galaxy/") or not path.is_file():
                continue
            for line in path.read_bytes().decode("utf-8", "replace").split("\n"):
                if 'partition(" - ")' in line or ("open(" in line and "mountinfo" in line.lower()):
                    found.append(f"{rel}: {line.strip()}")
        self.assertEqual(found, [], "path_placement.rows(path_placement.mount_text(...))")


if __name__ == "__main__":
    unittest.main()
