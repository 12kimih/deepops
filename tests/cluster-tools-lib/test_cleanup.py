"""cluster_tools.cleanup: the folders worth cleaning, one way for every scanner: a folder
is one level below a base, sized by its files, last used by its newest, owned by who
holds most of it, ranked by size times the days past the stale period."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import cleanup, prom  # noqa: E402

DAY = 86400
NOW = 2_000_000_000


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


if __name__ == "__main__":
    unittest.main()
