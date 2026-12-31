"""Tests for usage storage (cluster_tools.disk_usage): one person's figures from Prometheus."""

import re
import sys
import unittest

from common import HERE, run_tool
from cluster_tools import disk_report, disk_usage, render
from cluster_tools.prometheus import Error as PrometheusError

MATCHER = re.compile(r'(\w+)="((?:[^"\\]|\\.)*)"')


class FakePrometheus:
    """Answers an instant query from SERIES {metric: [labels with "value"]}, keeping the
    series whose labels match every matcher of the query's selector; records the queries."""

    def __init__(self, series, error=None):
        self.series, self.error, self.asked = series, error, []

    def query(self, expr, at=None):
        self.asked.append(expr)
        if self.error:
            raise PrometheusError(self.error)
        found = re.search(r"(\w+)\{([^}]*)\}", expr) or re.search(r"\((\w+)\)()", expr)
        metric, selector = found.groups()
        want = dict(MATCHER.findall(selector))
        return [
            {"metric": {k: v for k, v in s.items() if k != "value"}, "value": [0, str(s["value"])]}
            for s in self.series.get(metric, [])
            if all(s.get(k) == v for k, v in want.items())
        ]


def quota(user, host, fs, used, files, warn=0, hard=0, file_warn=0, file_hard=0):
    """The disk quota metrics of one person on one filesystem."""
    base = {"host": host, "filesystem": fs, "user": user}
    out = {
        "disk_quota_used_bytes": [{**base, "value": used}],
        "disk_quota_used_inodes": [{**base, "value": files}],
    }
    for metric, kind, v in (
        ("disk_quota_limit_bytes", "warn", warn),
        ("disk_quota_limit_bytes", "hard", hard),
        ("disk_quota_limit_inodes", "warn", file_warn),
        ("disk_quota_limit_inodes", "hard", file_hard),
    ):
        if v:
            out.setdefault(metric, []).append({**base, "kind": kind, "value": v})
    return out


def merged(*parts):
    out = {}
    for p in parts:
        for k, v in p.items():
            out.setdefault(k, []).extend(v)
    return out


T = 2**40
SERIES = merged(
    quota("kim", "nfs1", "/home", 4.5 * T, 900_000, warn=4 * T, hard=5 * T, file_hard=1_000_000),
    quota("kim", "scratch1", "/scratch", 2 * T, 10, hard=2 * T),
    quota("lee", "nfs1", "/home", 9 * T, 5),
    {
        "disk_cleanup_candidate_bytes": [
            {"host": "nfs1", "filesystem": "/home", "path": "/home/kim/old", "user": "kim", "value": 2**30},
            {"host": "nfs1", "filesystem": "/home", "path": "/home/kim/big", "user": "kim", "value": 2**40},
            {"host": "nfs1", "filesystem": "/home", "path": "/home/lee/x", "user": "lee", "value": 2**41},
        ],
        "disk_cleanup_candidate_unused_days": [
            {"host": "nfs1", "filesystem": "/home", "path": "/home/kim/old", "user": "kim", "value": 400},
            {"host": "nfs1", "filesystem": "/home", "path": "/home/kim/big", "user": "kim", "value": 90},
            {"host": "nfs1", "filesystem": "/home", "path": "/home/lee/x", "user": "lee", "value": 90},
        ],
        "disk_folder_bytes": [
            {"host": "nfs1", "filesystem": "/home", "path": "/home/kim/big", "user": "kim", "value": 2**40},
            {
                "host": "nfs1",
                "filesystem": "/home",
                "path": "/home/kim/runs",
                "user": "kim",
                "value": 3 * 2**40,
            },
            {"host": "nfs1", "filesystem": "/home", "path": "/home/kim", "user": "kim", "value": 2**20},
            {"host": "nfs1", "filesystem": "/home", "path": "/home/lee/x", "user": "lee", "value": 2**41},
        ],
        "disk_folder_files": [
            {"host": "nfs1", "filesystem": "/home", "path": "/home/kim/big", "user": "kim", "value": 12},
            {
                "host": "nfs1",
                "filesystem": "/home",
                "path": "/home/kim/runs",
                "user": "kim",
                "value": 4_000_000,
            },
            {"host": "nfs1", "filesystem": "/home", "path": "/home/kim", "user": "kim", "value": 30},
            {"host": "nfs1", "filesystem": "/home", "path": "/home/lee/x", "user": "lee", "value": 1},
        ],
        "disk_folder_rest_bytes": [{"host": "nfs1", "filesystem": "/home", "user": "kim", "value": 2**30}],
        "disk_folder_rest_files": [{"host": "nfs1", "filesystem": "/home", "user": "kim", "value": 700}],
        "disk_folder_rest_folders": [{"host": "nfs1", "filesystem": "/home", "user": "kim", "value": 120}],
        "disk_cleanup_scan_timestamp_seconds": [
            {"host": "nfs1", "filesystem": "/home", "value": 1_795_000_000},
            {"host": "scratch1", "filesystem": "/scratch", "value": 1_795_500_000},
        ],
        "io_usage_job_read_bytes_total": [
            {"host": "gpu1", "job_id": "11", "user": "kim", "value": 3 * 2**30},
            {"host": "gpu2", "job_id": "12", "user": "kim", "value": 2**20},
            {"host": "gpu2", "job_id": "13", "user": "lee", "value": 2**40},
        ],
        "io_usage_job_written_bytes_total": [
            {"host": "gpu2", "job_id": "12", "user": "kim", "value": 5 * 2**30},
        ],
        "io_usage_login_read_bytes_total": [
            {"host": "login1", "device": "sda", "user": "kim", "value": 0},
        ],
        "io_usage_login_written_bytes_total": [
            {"host": "login1", "device": "sda", "user": "kim", "value": 0},
        ],
    },
)


class QueryTests(unittest.TestCase):
    def test_every_query_selects_the_person(self):
        api = FakePrometheus(SERIES)
        disk_usage.collect(api, 'a"b', 10)
        self.assertTrue(api.asked)
        for expr in api.asked:
            # when a filesystem was scanned, and which the nodes mount (disk_report.EXPORTS
            # names a shared one by its path): everyone's
            if expr not in (disk_usage.SCANNED, disk_report.EXPORTS):
                self.assertIn('user="a\\"b"', expr)

    def test_the_dashboard_reads_the_same_definitions(self):
        sys.path.insert(0, str(HERE.parents[1] / "scripts/dashboards"))
        import storage_person

        exprs = [t["expr"] for p in storage_person.build()["panels"] for t in p.get("targets", [])]
        sel = storage_person.PERSON
        for figure, expr in disk_usage.space(sel).items():
            self.assertTrue(any(expr in e for e in exprs), figure)
        for figure, expr in disk_usage.folders(sel).items():
            self.assertTrue(any(expr in e for e in exprs), figure)


class CollectTests(unittest.TestCase):
    def test_one_persons_space_files_and_levels(self):
        data = disk_usage.collect(FakePrometheus(SERIES), "kim", 10)
        self.assertEqual(
            data["space"],
            [
                {"where": "nfs1:/home", "used": 4.5 * T, "warn": 4 * T, "hard": 5 * T,
                 "files": 900_000, "file_warn": None, "file_hard": 1_000_000},
                {"where": "scratch1:/scratch", "used": 2 * T, "warn": None, "hard": 2 * T,
                 "files": 10, "file_warn": None, "file_hard": None},
            ],
        )  # fmt: skip

    def test_every_folder_by_size_the_largest_first_then_the_rest(self):
        """2026-12-06: the list of folders worth cleaning names only those long unused, so
        a person far over a limit ran du on a home of tens of millions of files."""
        data = disk_usage.collect(FakePrometheus(SERIES), "kim", 1)
        self.assertEqual(
            [(s["path"], s["bytes"], s["files"]) for s in data["sizes"]],
            [
                ("/home/kim/runs", 3 * T, 4_000_000),
                ("/home/kim/big", T, 12),
                ("/home/kim", 2**20, 30),
                ("", 2**30, 700),
            ],
            "all of them whatever --top is, the rest of the person's last",
        )
        self.assertEqual(data["sizes"][-1]["folders"], 120)
        text = disk_usage.render(data, render.Theme(color=False, cols=100))
        self.assertIn("Your folders by size", text)
        self.assertRegex(text, r"/home/kim/runs +3T +4,000,000 +nfs1:/home")
        self.assertRegex(text, r"120 smaller folders +1G +700 +nfs1:/home")
        self.assertRegex(text, r"Your folders by size\s.*scanned nfs1:/home 20")
        self.assertNotIn("scratch1:/scratch 20", text, "only the filesystems whose folders are shown")
        self.assertNotIn("/home/lee/x", text)

    def test_folders_longest_unused_and_largest_first(self):
        data = disk_usage.collect(FakePrometheus(SERIES), "kim", 10)
        self.assertEqual([f["path"] for f in data["folders"]], ["/home/kim/big", "/home/kim/old"])
        self.assertEqual(data["folders"][1]["unused_days"], 400)

    def test_top_caps_each_list(self):
        data = disk_usage.collect(FakePrometheus(SERIES), "kim", 1)
        self.assertEqual(len(data["folders"]), 1)


class RenderTests(unittest.TestCase):
    def theme(self):
        return render.Theme(color=False, cols=100)

    def test_rows_with_levels(self):
        text = disk_usage.render(disk_usage.collect(FakePrometheus(SERIES), "kim", 10), self.theme())
        self.assertRegex(text, r"nfs1:/home\s+4\.5T\s+4T\s+5T\s+900,000\s+-\s+1,000,000")
        self.assertRegex(text, r"/home/kim/big\s+1T\s+90d\s+nfs1:/home")

    def test_an_announced_limit_shows_when_it_starts(self):
        """A limit that starts at 10:00 read "from 2026-12-09" here
        while the DM said the hour. The one reading, disk_report.starts_at: the day, and
        its time where it is not the day's first minute."""
        for hour, said in ((10, "2026-12-09 10:00"), (0, "2026-12-09")):
            day = int(disk_usage.time.mktime((2026, 12, 9, hour, 0, 0, 0, 0, -1)))
            series = merged(SERIES, {"disk_quota_limit_from_timestamp_seconds": [
                {"host": "nfs1", "filesystem": "/home", "user": "kim", "value": day}]})  # fmt: skip
            data = disk_usage.collect(FakePrometheus(series), "kim", 10)
            self.assertEqual(data["space"][0]["from"], day)
            self.assertNotIn("from", data["space"][1], "enforced: no moment")
            with self.subTest(hour=hour):
                self.assertEqual(disk_report.starts_at(data["space"][0]), said)
                self.assertRegex(disk_usage.render(data, self.theme()), rf"5T from {said}\s")

    def test_an_exception_shows_its_factor_and_its_end(self):
        """A larger limit approved for a while (people.yml disk_quota_exceptions): the
        person sees it with the day it ends, and that it ended once past it."""
        start = int(disk_usage.time.mktime((2026, 12, 15, 0, 0, 0, 0, 0, -1)))
        end = int(disk_usage.time.mktime((2027, 2, 13, 0, 0, 0, 0, 0, -1)))
        labels = {"host": "nfs1", "filesystem": "/home", "user": "kim"}
        series = merged(SERIES, {
            "disk_quota_exception_factor": [{**labels, "value": 1.5}],
            "disk_quota_exception_from_timestamp_seconds": [{**labels, "value": start}],
            "disk_quota_exception_until_timestamp_seconds": [{**labels, "value": end}],
        })  # fmt: skip
        data = disk_usage.collect(FakePrometheus(series), "kim", 10)
        self.assertEqual(data["space"][0]["exception"], {"factor": 1.5, "from": start, "until": end})
        self.assertNotIn("exception", data["space"][1])
        for now, said in (
            (start + 3600, "nfs1:/home: limit x1.5 (an exception) until 2027-02-13, then back"),
            (start - 3600, "nfs1:/home: limit x1.5 from 2026-12-15 until 2027-02-13"),
            (end, "nfs1:/home: the exception (limit x1.5) ended on 2027-02-13"),
        ):
            with self.subTest(now=now):
                self.assertIn(said, " ".join(disk_usage.render(data, self.theme(), now).split()))

    def test_the_folders_say_when_their_filesystem_was_scanned(self):
        # 2026-11-27: the help said "the last daily scan"; the home filesystem's is weekly
        data = disk_usage.collect(FakePrometheus(SERIES), "kim", 10)
        self.assertEqual(data["scans"][0], {"where": "nfs1:/home", "time": 1_795_000_000})
        text = disk_usage.render(data, self.theme())
        self.assertIn(f"scanned nfs1:/home {disk_usage._when(1_795_000_000)}", text)
        self.assertNotIn("scratch1:/scratch 20", text, "only the filesystems whose folders are shown")
        self.assertNotIn("daily scan", disk_usage.COMMAND.help(True))

    def test_past_a_level_is_painted(self):
        self.assertEqual(disk_usage._level(5, 4, 10), "warn")
        self.assertEqual(disk_usage._level(10, 4, 10), "crit")
        self.assertEqual(disk_usage._level(3, 4, 10), "text")
        self.assertEqual(disk_usage._level(3, 0, 0), "text")

    def test_the_scratch_list_fits_every_width_and_says_what_keeps_an_entry(self):
        """Its rows were lines of their own beside the tables: they ran past the terminal."""
        path = "/scratch/kim/a/rather/long/path/below/the/scratch/space/results.parquet"
        entry = {"bytes": 2**30, "files": 3, "date": "2026-12-21"}
        found = {"root": "/scratch", "stale_days": 60, "above_fill": 0.8, "removes": True,
                 "count": 5, "files": 1210, "bytes": 2**32, "entries": [
                     {**entry, "path": path, "state": "goes"},
                     {**entry, "path": "/scratch/kim/b/", "state": "spared", "used": "2026-12-09"},
                     {**entry, "path": "/scratch/kim/c", "state": "listed", "date": None},
                     {**entry, "path": "/scratch/kim/d", "state": "gone"}]}  # fmt: skip
        text = disk_usage.render_scratch(found, self.theme())
        self.assertRegex(text, r"/scratch/kim/b/ +1G +3 +spared \(used 2026-12-09\)")
        self.assertRegex(text, r"/scratch/kim/c +1G +3 +listed, no date")
        self.assertRegex(text, r"\n +1 more +0 +1,198\n")
        self.assertRegex(text, r"goes 2026-12-21")
        said = " ".join(text.split())
        self.assertIn("unused for 60 days 1,210 files, 4G", said)
        self.assertIn("while /scratch is over 80% full", said)
        self.assertNotIn("only reports", said)
        for cols in (30, 45, 60, 80, 120):
            with self.subTest(cols=cols):
                shown = disk_usage.render_scratch(found, render.Theme(color=False, cols=cols))
                self.assertLessEqual(max(map(render.width, shown.splitlines())), cols)
        report = " ".join(disk_usage.render_scratch({**found, "removes": False}, self.theme()).split())
        self.assertIn("would go 2026-12-21", report)
        self.assertIn("nothing is removed", report)

    def test_a_scratch_list_empty_or_unread_is_one_heading(self):
        none = {"root": "/scratch", "count": 0, "files": 0, "bytes": 0, "entries": []}
        self.assertIn("none listed for removal", disk_usage.render_scratch(none, self.theme()))
        gone = {"root": "/scratch", "unread": "it does not answer now"}
        text = disk_usage.render_scratch(gone, self.theme())
        self.assertIn("not shown: it does not answer now", text)
        self.assertEqual(len(text.splitlines()), 1)

    def test_nothing_counted_is_said(self):
        text = disk_usage.render(disk_usage.collect(FakePrometheus({}), "nobody", 10), self.theme())
        self.assertIn("no space of nobody is counted on any filesystem", text)


class CommandTests(unittest.TestCase):
    def test_help_names_the_command(self):
        done = run_tool("disk_usage", "-h")
        self.assertEqual(done.returncode, 0)
        self.assertIn("Usage: usage storage [OPTIONS]", done.stdout)


if __name__ == "__main__":
    unittest.main()
