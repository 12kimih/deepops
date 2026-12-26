"""cluster_tools.cleanup: the folders worth cleaning, one way for every scanner: a folder
is one level below a base, sized by its files, last used by its newest, owned by who
holds most of it, ranked by size times the days past the stale period."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import cleanup, disk_quota, prom, scratch_space, shared_data, tmpfiles_age  # noqa: E402

DAY = 86400
NOW = 2_000_000_000


class NoTrace(unittest.TestCase):
    """A walk moves no directory's access time, on a filesystem that records them."""

    OLD = NOW - 900 * DAY

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = tmp.name
        self.dirs = [self.top, *(os.path.join(self.top, d) for d in ("a", "a/b", "c"))]
        for d in self.dirs[1:]:
            os.mkdir(d)
        Path(self.top, "a/b/f").write_text("x")
        self.age()

    def age(self):
        for d in self.dirs:
            os.utime(d, (self.OLD, self.OLD))

    def moved(self):
        out = [d for d in self.dirs if os.lstat(d).st_atime != self.OLD]
        self.age()
        return out

    def test_every_walker_leaves_the_access_times(self):
        dev = os.lstat(self.top).st_dev
        scratch = scratch_space.Host()
        scratch.root = self.top
        for name, host in (("shared", cleanup.Disk), ("quota scan", disk_quota.Host()), ("scratch", scratch)):
            found = [p for p, _ in cleanup.walk(host, self.top, dev, set(), [100])]
            self.assertEqual((name, found, self.moved()), (name, [os.path.join(self.top, "a/b/f")], []))
        fd = cleanup.open_dir(self.top)
        self.assertIsNone(scratch_space._tree(fd, dev, lambda st, is_dir: None, remove=False))
        os.close(fd)
        self.assertEqual(self.moved(), [])
        shared_data.sizes({"root": os.path.dirname(self.top), "kinds": [os.path.basename(self.top)]})
        tmpfiles_age.oldest(tmpfiles_age.Rule(self.top, 1, False, "abcm", "ABM"))
        self.assertEqual(self.moved(), [])

    def test_another_persons_directory_is_still_read(self):
        real, asked = os.open, []

        def refuses(path, flags, **kw):
            asked.append(bool(flags & os.O_NOATIME))
            if flags & os.O_NOATIME:
                raise PermissionError(1, "Operation not permitted")
            return real(path, flags, **kw)

        with mock.patch.object(cleanup.os, "open", refuses):
            self.assertEqual(sorted(cleanup.names(self.top)), ["a", "c"])
        self.assertEqual(asked, [True, False])


class Folders(unittest.TestCase):
    def setUp(self):
        self.f = cleanup.Folders(["/home/alice", "/home/bob", "/scratch/projects/vision"])

    def test_a_file_counts_to_the_folder_one_level_below_its_base(self):
        self.assertEqual(self.f.folder("/home/alice/runs/a/b.pt"), "/home/alice/runs")
        self.assertEqual(self.f.folder("/home/alice/notes.txt"), "/home/alice")
        self.assertEqual(self.f.folder("/scratch/projects/vision/cache/x"), "/scratch/projects/vision/cache")
        self.assertIsNone(self.f.folder("/home/carol/x"))
        self.assertIsNone(self.f.folder("/home/alicex/y"), "a base is matched by whole components")

    def test_large_and_long_unused_first_recent_never(self):
        self.f.add("/home/alice/old/a", "alice", 10 * 1024**3, NOW - 200 * DAY)
        self.f.add("/home/alice/old/b", "alice", 1, NOW - 300 * DAY)  # newest of the folder: 200 days
        self.f.add("/home/bob/small/c", "bob", 1024**3, NOW - 400 * DAY)
        self.f.add("/home/bob/live/d", "bob", 50 * 1024**3, NOW - 5 * DAY)
        ranked = self.f.ranked(NOW, 60, 10)
        self.assertEqual([c["path"] for c in ranked], ["/home/alice/old", "/home/bob/small"])
        self.assertEqual(ranked[0]["unused_days"], 200)
        self.assertEqual(self.f.ranked(NOW, 60, 1)[0]["path"], "/home/alice/old", "only the top N")

    def test_the_owner_is_who_holds_most_of_it(self):
        self.f.add("/scratch/projects/vision/cache/a", "alice", 10, NOW - 100 * DAY)
        self.f.add("/scratch/projects/vision/cache/b", "bob", 30, NOW - 100 * DAY)
        self.assertEqual(self.f.ranked(NOW, 60, 5)[0]["user"], "bob")

    def test_metrics(self):
        self.f.add("/home/alice/old/a", "alice", 5, NOW - 100 * DAY)
        values = prom.parse(prom.render(cleanup.values("/home", self.f.ranked(NOW, 60, 5), NOW)))
        labels = {"filesystem": "/home", "path": "/home/alice/old", "user": "alice"}
        self.assertEqual(values[prom.key("disk_cleanup_candidate_bytes", **labels)], "5")
        self.assertEqual(values[prom.key("disk_cleanup_candidate_unused_days", **labels)], "100")
        self.assertEqual(
            values[prom.key("disk_cleanup_scan_timestamp_seconds", filesystem="/home")], str(NOW)
        )

    def test_a_folder_no_person_holds_is_in_no_list(self):
        f = cleanup.Folders(["/scratch/p"])
        f.add("/scratch/p/ours/a", None, 9, 0)
        f.add("/scratch/p/ours/b", "alice", 9, 0)
        f.add("/scratch/p/root/a", None, 9, 0)
        self.assertEqual([x["path"] for x in f.sized()[0]], ["/scratch/p/ours"])
        self.assertEqual([x["path"] for x in f.ranked(100 * cleanup.DAY, 30, 5)], ["/scratch/p/ours"])

    def test_every_folder_is_sized_the_largest_of_each_person_first(self):
        """2026-12-06: a person 14 TB over the coming limit ran du on their home for
        100 minutes to find what to delete. The scan's own walk says it."""
        self.f.add("/home/alice/runs/a", "alice", 30, NOW)
        self.f.add("/home/alice/runs/b", "alice", 20, NOW)
        self.f.add("/home/alice/data/c", "alice", 100, NOW - 500 * DAY)
        self.f.add("/home/alice/notes.txt", "alice", 1, NOW)  # the home's own file
        self.f.add("/home/bob/x/y", "bob", 7, NOW)
        listed, rest = self.f.sized()
        self.assertEqual(
            listed,
            [
                {"path": "/home/alice/data", "user": "alice", "bytes": 100, "files": 1},
                {"path": "/home/alice/runs", "user": "alice", "bytes": 50, "files": 2},
                {"path": "/home/alice", "user": "alice", "bytes": 1, "files": 1},
                {"path": "/home/bob/x", "user": "bob", "bytes": 7, "files": 1},
            ],
        )
        self.assertEqual(rest, {})

    def test_past_the_largest_the_rest_is_one_figure_and_nothing_is_lost(self):
        for i in range(5):
            self.f.add(f"/home/alice/d{i}/f", "alice", 10 * (i + 1), NOW)
            self.f.add(f"/home/alice/d{i}/g", "alice", 0, NOW)
        listed, rest = self.f.sized(top=2)
        self.assertEqual([f["path"] for f in listed], ["/home/alice/d4", "/home/alice/d3"])
        self.assertEqual(rest, {"alice": {"folders": 3, "bytes": 60, "files": 6}})
        self.assertEqual(sum(f["bytes"] for f in listed) + rest["alice"]["bytes"], 150)
        self.assertEqual(cleanup.SIZED_TOP, 50)

    def test_the_sizes_are_metrics_beside_the_candidates(self):
        self.f.add("/home/alice/data/c", "alice", 100, NOW)
        self.f.add("/home/alice/small/d", "alice", 5, NOW)
        values = prom.parse(prom.render(cleanup.values("/home", [], NOW, self.f.sized(top=1))))
        labels = {"filesystem": "/home", "path": "/home/alice/data", "user": "alice"}
        self.assertEqual(values[prom.key("disk_folder_bytes", **labels)], "100")
        self.assertEqual(values[prom.key("disk_folder_files", **labels)], "1")
        rest = {"filesystem": "/home", "user": "alice"}
        self.assertEqual(values[prom.key("disk_folder_rest_folders", **rest)], "1")
        self.assertEqual(values[prom.key("disk_folder_rest_bytes", **rest)], "5")
        self.assertEqual(values[prom.key("disk_folder_rest_files", **rest)], "1")
        self.assertNotIn(
            "disk_folder_bytes", prom.render(cleanup.values("/home", [], NOW)), "none without a sizing"
        )


MOUNTINFO = """\
31 1 8:4 / / rw,relatime shared:1 - ext4 /dev/sda4 rw,errors=remount-ro
51 31 8:17 / /home rw,relatime shared:50 - ext4 /dev/sdb1 rw,lazytime,errors=remount-ro
60 31 8:33 / /data rw,noatime shared:51 - xfs /dev/sdc1 rw,usrquota
61 31 8:34 / /strict rw shared:52 - xfs /dev/sdc2 rw
62 31 8:35 / /with\\040space rw,noatime shared:53 - xfs /dev/sdc3 rw
63 60 8:33 /sub /data/bind rw,relatime shared:54 - xfs /dev/sdc1 rw
425 31 0:51 / /scratch rw,relatime shared:322 - nfs4 server:/scratch rw,vers=4.2
"""


class Clocks(unittest.TestCase):
    """Which clock a cleanup judges by, and whether the filesystem records it."""

    def test_the_clocks(self):
        st = type("St", (), {"st_atime": 30, "st_mtime": 10, "st_ctime": 20})()
        self.assertEqual(cleanup.last_use(st), 30, "access: the latest of reading, writing and arriving")
        self.assertEqual(cleanup.last_use(st, "modification"), 20, "modification: never a read")
        self.assertEqual(cleanup.dir_use(st, "modification"), 20)
        listed = type("St", (), {"st_atime": 30, "st_mtime": 10, "st_ctime": 5})()
        self.assertEqual(cleanup.dir_use(listed), 10, "a directory's access time moves with every listing")

    def test_data_moved_in_from_another_filesystem_is_in_use_by_either_clock(self):
        """mv across filesystems (rsync -a, cp -a) keeps the access and modification times
        the data had there; only the change time says it arrived."""
        moved = type("St", (), {"st_atime": 10, "st_mtime": 10, "st_ctime": 500})()
        for clock in cleanup.CLOCKS:
            with self.subTest(clock=clock):
                self.assertEqual(cleanup.last_use(moved, clock), 500)
                self.assertEqual(cleanup.dir_use(moved, clock), 500)

    def test_the_mount_table_says_whether_reads_are_recorded(self):
        def known(path, clock="access"):
            return cleanup.clock_known(path, clock, MOUNTINFO)

        self.assertEqual(known("/home/kim/x"), (True, "access and modification times, /home relatime"))
        self.assertEqual(known("/strict/a")[1], "access and modification times, /strict strictatime")
        self.assertFalse(known("/data/x")[0], "noatime: reads are not recorded")
        self.assertIn("noatime", known("/data/x")[1])
        self.assertTrue(known("/data/bind/x")[0], "a bind mount's own options, the deepest mount")
        self.assertFalse(known("/with space/x")[0], "an escaped mount point")
        self.assertFalse(known("/scratch/kim")[0], "NFS: the server keeps the times")
        self.assertIn("kept by its server", known("/scratch/kim")[1])
        self.assertTrue(known("/data/x", "modification")[0], "the modification clock needs no reads")

    def test_a_folder_is_used_when_a_directory_in_it_changed(self):
        f = cleanup.Folders(["/home/alice"])
        f.add("/home/alice/old/a", "alice", 1, NOW - 200 * DAY)
        f.touch("/home/alice/old/sub", NOW - DAY)
        self.assertEqual(f.ranked(NOW, 60, 5), [], "an entry made in it yesterday")


if __name__ == "__main__":
    unittest.main()
