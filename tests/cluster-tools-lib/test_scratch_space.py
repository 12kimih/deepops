"""cluster_tools.scratch_space: what is unused for stale_days is listed for its owner, a
unit at a time (a wholly unused folder whole, never part of a repository or an
environment in use), and removed grace_days after it was first listed, unless used
before, only on enforce; nothing is followed through a link or across a filesystem;
each person sees their list, what was used since shown as spared."""

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from cluster_tools import prom  # noqa: E402
from cluster_tools import scratch_space as ss  # noqa: E402
import site_facts  # noqa: E402

DAY = 86400
NOW = 2_000_000_000
ME = os.getuid()


def setUpModule():
    site_facts.given(service_uids=[])


class Everyone(dict):
    """A record in which everyone was told at NOW, when the tests' files are first listed."""

    def get(self, key, default=None):
        return NOW


EVERYONE = Everyone()


class Told:
    """The record as ss.Host.told gives it: (when tried, whether it reached no one)."""

    def __init__(self, at, missed):
        self.at, self.missed = at, missed

    def get(self, login, default=None):
        at = self.at.get(login)
        return default if at is None else (at, login in self.missed)


class Host(ss.Host):
    """The real filesystem, with paths that seem to be another filesystem."""

    def __init__(self, other=(), busy=frozenset(), members=None, told=EVERYONE, missed=(), uids=None):
        self.other, self.busy, self.members = set(other), busy, members or {}
        self.told_at, self.missed = told, set(missed)
        self.uids = uids or {}  # {path: the UID it seems to have}

    def told(self, cfg):
        """{login: when their notice reached them}; EVERYONE: each as their files were
        first listed (NOW); None: the record cannot be read."""
        if self.told_at is None:
            return None
        return Told(self.told_at, self.missed)

    def running_users(self):
        return self.busy  # None: Slurm unreadable

    def folder_members(self, folder):
        return self.members.get(os.path.basename(folder), set())  # None: unreadable

    def lstat(self, path):
        st = os.lstat(path)
        if any(path == o or path.startswith(o + os.sep) for o in self.other):
            return os.stat_result((st.st_mode, st.st_ino, st.st_dev + 1, *st[3:]))
        if path in self.uids:
            return owned(st, self.uids[path])
        return st


def owned(st, uid):
    """The lstat ST as if UID owned it."""
    times = {name: getattr(st, name) for name in ("st_atime", "st_mtime", "st_ctime")}
    return os.stat_result((*st[:4], uid, *st[5:10]), times)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "scratch")
        self.projects = os.path.join(self.root, "projects")
        os.makedirs(os.path.join(self.root, "alice"))
        self.cfg = {
            "root": self.root, "projects": self.projects, "people": {"alice": ME},
            "list_name": ".purge-list", "stale_days": 60, "grace_days": 14, "max_entries": 100000,
            "cleanup_top": 5,
            "state": os.path.join(self.tmp.name, "state.json"), "textfile": os.path.join(self.tmp.name, "s.prom"),
            "textfile_kept": os.path.join(self.tmp.name, "keep", "s.prom"),
            "notice_required": True, "prometheus_url": "", "notice_host": "",
            "mode": "enforce", "clock": "access", "markers": ss.MARKERS, "mixed": "split", "keep_marker": "",
        }  # fmt: skip
        self.said = []

    def tearDown(self):
        self.tmp.cleanup()

    def file(self, rel, used_days_ago, data=b"x", atime=None):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        t = NOW - used_days_ago * DAY
        os.utime(path, (atime if atime is not None else t, t))
        return path

    def run_at(self, now, host=None, check=False, known=True):
        ss.purge(host or Host(), self.cfg, now, check=check, say=self.said.append,
                 clock_known=lambda root, clock: (known, "the test's"))  # fmt: skip

    def path(self, rel):
        return os.path.join(self.root, rel)

    def touch_dir(self, rel, days_ago):
        t = NOW - days_ago * DAY
        os.utime(self.path(rel), (t, t))

    def due(self):
        return json.loads(Path(self.cfg["state"]).read_text())["due"]


class Cleanup(Base):
    def test_the_folders_worth_cleaning_come_from_the_same_walk(self):
        self.file("alice/old-runs/out.bin", 200, b"x" * 100)
        self.file("alice/live/out.bin", 1)
        self.run_at(NOW)
        text = Path(self.cfg["textfile"]).read_text()
        self.assertEqual(Path(self.cfg["textfile_kept"]).read_text(), text, "the copy restored at boot")
        self.assertIn(
            f'disk_cleanup_candidate_unused_days{{filesystem="{self.root}",path="{self.root}/alice/old-runs",user="alice"}} 200',
            text,
        )
        self.assertFalse(
            [n for n in text.splitlines() if n.startswith("disk_cleanup_candidate") and "/alice/live" in n],
            "recent: never a candidate",
        )
        self.assertIn(
            f'disk_folder_bytes{{filesystem="{self.root}",path="{self.root}/alice/live",user="alice"}} 1',
            text,
        )

    def test_a_stale_folder_is_listed_then_removed_whole_after_the_grace_period(self):
        old = self.file("alice/run1/out.bin", 70, b"12345")
        unit = os.path.dirname(old)
        fresh = self.file("alice/keep.txt", 3)
        self.run_at(NOW)
        self.assertEqual(list(self.due()), [unit], "the folder all of whose files are unused is the unit")
        self.assertEqual(self.due()[unit]["due"], NOW + 14 * DAY, "the clock starts when it is first listed")
        self.assertEqual((self.due()[unit]["files"], self.due()[unit]["bytes"]), (1, 5))
        self.assertTrue(os.path.exists(old))
        self.run_at(NOW + 13 * DAY)
        self.assertTrue(os.path.exists(old), "not before its date")
        self.assertEqual(self.due()[unit]["due"], NOW + 14 * DAY, "the date is kept, not restarted")
        self.run_at(NOW + 14 * DAY)
        self.assertFalse(os.path.exists(unit), "the folder goes whole")
        self.assertTrue(os.path.exists(fresh) and os.path.isdir(os.path.join(self.root, "alice")))
        values = prom.parse(Path(self.cfg["textfile"]).read_text())
        self.assertEqual(values[prom.key("scratch_space_purge_removed_files")], "1")

    def test_a_file_goes_only_once_its_owner_was_told(self):
        """A file goes by its notice, not by the day it was listed: one that reached its
        owner while it was listed, the grace period ago."""
        old = self.file("alice/run1/out.bin", 70)

        def run(day, told, **cfg):  # noqa: E306
            self.cfg.update(cfg)
            self.run_at(NOW + day * DAY, host=Host(told=told))
            values = prom.parse(Path(self.cfg["textfile"]).read_text())
            return os.path.exists(old), values

        run(0, {})
        there, values = run(14, {})  # no notice reached alice
        self.assertTrue(there)
        self.assertEqual(values[prom.key("scratch_space_purge_untold_files", user="alice")], "1")
        self.assertEqual(
            values[prom.key("scratch_space_purge_listed_timestamp_seconds", user="alice")], str(NOW)
        )
        self.assertIn("keep 1 files of alice", " ".join(self.said))
        there, values = run(15, None)  # the record cannot be read
        self.assertTrue(there)
        self.assertEqual(values[prom.key("scratch_space_purge_notice_known")], "0")
        self.assertTrue(run(16, {"alice": NOW - DAY})[0], "told before the file was listed: not of this file")
        self.assertTrue(run(20, {"alice": NOW + 10 * DAY})[0], "told on day 10: not before day 24")
        self.assertTrue(run(23, {"alice": NOW + 10 * DAY})[0])
        self.assertFalse(run(24, {"alice": NOW + 10 * DAY})[0], "the grace period after the notice")

    def test_a_notice_that_reached_no_one_removes_nothing(self):
        """A removal waits for a notice that reached its owner (TOLD is
        when it first did); one that reached no one keeps the files, counted, however long
        ago it was tried. A later notice not delivered leaves the one before standing."""
        old = self.file("alice/run1/out.bin", 70)
        self.run_at(NOW, host=Host(told={}, missed=["alice"]))
        self.run_at(NOW + 30 * DAY, host=Host(told={}, missed=["alice"]))
        values = prom.parse(Path(self.cfg["textfile"]).read_text())
        self.assertTrue(os.path.exists(old), "never delivered: kept")
        self.assertEqual(values[prom.key("scratch_space_purge_untold_files", user="alice")], "1")
        self.assertIn("no notice of it reached them", " ".join(self.said))
        self.run_at(NOW + 44 * DAY, host=Host(told={"alice": NOW + 31 * DAY}, missed=["alice"]))
        self.assertTrue(os.path.exists(old), "delivered on day 31: not before day 45")
        self.run_at(NOW + 45 * DAY, host=Host(told={"alice": NOW + 31 * DAY}, missed=["alice"]))
        self.assertFalse(os.path.exists(old))
        line = next(s for s in self.said if s.startswith("remove ") and "emptied" not in s)
        self.assertNotIn("not delivered", line, "every removal had its notice delivered")

    def test_a_notice_that_arrived_is_not_said_missing(self):
        self.file("alice/run1/out.bin", 70)
        self.run_at(NOW, host=Host())
        self.run_at(NOW + 14 * DAY, host=Host())
        self.assertNotIn("not delivered", " ".join(self.said))

    def test_a_site_that_sends_no_notice_says_so_and_removes_by_the_list(self):
        old = self.file("alice/run1/out.bin", 70)
        self.cfg["notice_required"] = False
        self.run_at(NOW, host=Host(told=None))
        self.run_at(NOW + 14 * DAY, host=Host(told=None))
        self.assertFalse(os.path.exists(old))

    def test_the_record_is_read_from_prometheus_under_this_hosts_name(self):
        rows = [{"metric": {"user": "alice", "scratch_host": "s1"}, "value": [0, "100"]},
                {"metric": {"user": "alice", "scratch_host": "s1"}, "value": [0, "300"]},
                {"metric": {"user": "bob", "scratch_host": "s2"}, "value": [0, "200"]}]  # fmt: skip
        cfg = dict(self.cfg, prometheus_url="http://p", notice_host="s1")
        lost = [{"metric": {"user": "bob", "scratch_host": "s2"}, "value": [0, "1"]}]
        answer = {ss.TOLD: rows, ss.MISSED: lost}.get
        with mock.patch.object(ss, "Prometheus", lambda url: mock.Mock(query=answer)):
            self.assertEqual(
                ss.Host().told(cfg), {"alice": (300.0, False)}, "another host's record is not this one's"
            )
            self.assertEqual(
                ss.Host().told(dict(cfg, notice_host="")), {"alice": (300.0, False), "bob": (200.0, True)}
            )
        self.assertIsNone(ss.Host().told(self.cfg), "no Prometheus set: unknown, so nothing goes")

        def down(url):
            raise ss.PrometheusError("no answer")

        with mock.patch.object(ss, "Prometheus", down):
            self.assertIsNone(ss.Host().told(cfg))

    def test_a_running_jobs_files_are_deferred_once_then_go(self):
        # Over NFS a job re-reading a cached file leaves its server atime old: while its
        # owner has a running job a due unit is deferred, once, by stale_days.
        old = self.file("alice/code/train.py", 70)
        unit = os.path.dirname(old)
        self.run_at(NOW)
        self.run_at(NOW + 14 * DAY, host=Host(busy={"alice"}))
        self.assertTrue(os.path.exists(old))
        self.assertEqual(self.due()[unit]["due"], NOW + (14 + 60) * DAY)
        self.assertEqual(self.due()[unit]["deferred"], NOW + 14 * DAY)
        values = prom.parse(Path(self.cfg["textfile"]).read_text())
        self.assertEqual(values[prom.key("scratch_space_purge_deferred_files", user="alice")], "1")
        listing = Path(self.root, "alice", ".purge-list").read_text()
        self.assertIn("deferred once because you had running jobs", listing)
        self.run_at(NOW + (14 + 60) * DAY, host=Host(busy={"alice"}))
        self.assertFalse(os.path.exists(old), "deferred once only: it goes though jobs still run")

    def test_a_job_still_configuring_counts_as_running(self):
        # vocab.job_holds, not a list of codes: CONFIGURING (nodes booting, prolog) holds
        # its allocation, and its job reads its files as soon as it starts.
        jobs = {"jobs": [{"user_name": "alice", "job_state": ["RUNNING", "CONFIGURING"]},
                         {"user_name": "bob", "job_state": ["PENDING"]}]}  # fmt: skip
        with mock.patch.object(ss.slurm, "load", return_value=jobs):
            self.assertEqual(ss.Host().running_users(), {"alice"})
        # What Slurm writes for a user the directory did not answer it: anybody's job.
        for unnamed in ("", "1001"):
            jobs["jobs"].append({"user_name": unnamed, "job_state": ["RUNNING"]})
            with mock.patch.object(ss.slurm, "load", return_value=jobs):
                self.assertIsNone(ss.Host().running_users(), unnamed)
            jobs["jobs"].pop()

    def test_a_collaboration_folders_file_waits_for_any_members_job(self):
        old = self.file("projects/vision/shared.bin", 70)
        self.run_at(NOW)
        self.run_at(NOW + 14 * DAY, host=Host(busy={"carol"}, members={"vision": {"alice", "carol"}}))
        self.assertTrue(os.path.exists(old), "a member's job may read a colleague's files")
        self.assertTrue(any("carol (a member of vision)" in s for s in self.said))
        unreadable = self.file("projects/audio/a.bin", 70)
        self.run_at(NOW + 15 * DAY, host=Host(busy={"dave"}, members={"audio": None}))
        self.assertTrue(os.path.exists(unreadable), "members unknown: deferred, not removed")

    def scanned(self, now):
        """The due map of one run, its dates come: the removal still to do."""
        units, _, _, unseen = ss.scan(Host(), self.cfg, now)
        due = ss.plan(self.cfg, units, {"due": {}}, unseen, now)
        for entry in due.values():
            entry["due"], entry["dated"] = now, now - self.cfg["grace_days"] * DAY
        return due

    def test_a_directory_swapped_for_a_link_leads_nowhere(self):
        # Between the scan and the removal a person swaps a directory of theirs for a
        # link to another's tree: the removal walks without following links, so the
        # other's file stays (it went, with the path string followed as root).
        mine = self.file("alice/sub/x", 70)
        theirs = self.file("bob/data/x", 70)
        due = self.scanned(NOW)
        self.assertEqual(list(due), [os.path.dirname(mine)])
        os.rename(os.path.dirname(mine), os.path.join(self.root, "alice", "sub.real"))
        os.symlink(os.path.dirname(theirs), os.path.dirname(mine))
        ss.remove(Host(told={"alice": NOW - 14 * DAY}), self.cfg, due, NOW, False, self.said.append)
        self.assertTrue(os.path.exists(theirs))
        self.assertTrue(any("no longer the folder that was listed" in s for s in self.said))
        self.assertTrue(os.path.exists(os.path.join(self.root, "alice", "sub.real", "x")))

    def test_the_walk_lists_nothing_through_a_swapped_directory(self):
        theirs = self.file("bob/data/x", 70)
        os.makedirs(os.path.join(self.root, "alice", "sub"))
        host = Host()
        host.root = self.root
        self.assertEqual([e.name for e in host.scandir(os.path.join(self.root, "alice"))], ["sub"])
        os.rmdir(os.path.join(self.root, "alice", "sub"))
        os.symlink(os.path.dirname(theirs), os.path.join(self.root, "alice", "sub"))
        with self.assertRaises(OSError):  # a link where the walk found a directory
            host.scandir(os.path.join(self.root, "alice", "sub"))

    def test_a_file_replaced_after_the_scan_stays(self):
        old = self.file("alice/data.bin", 70)
        due = self.scanned(NOW)
        new = self.file("alice/new.bin", 70, data=b"new")  # another inode, made to look old
        os.rename(new, old)
        ss.remove(Host(told={"alice": NOW - 14 * DAY}), self.cfg, due, NOW, False, self.said.append)
        self.assertTrue(os.path.exists(old))
        self.assertTrue(any("no longer the file that was listed" in s for s in self.said))

    def test_another_persons_jobs_defer_nothing(self):
        old = self.file("alice/data.bin", 70)
        self.run_at(NOW)
        self.run_at(NOW + 14 * DAY, host=Host(busy={"bob"}))
        self.assertFalse(os.path.exists(old))

    def test_nothing_goes_when_slurm_cannot_be_read(self):
        old = self.file("alice/data.bin", 70)
        self.run_at(NOW)
        self.run_at(NOW + 14 * DAY, host=Host(busy=None))
        self.assertTrue(os.path.exists(old))
        self.assertEqual(self.due()[old]["due"], NOW + 14 * DAY, "its date is kept for the next run")
        self.assertTrue(any("nothing is removed" in s for s in self.said))

    def test_a_file_used_in_the_grace_period_is_spared(self):
        old = self.file("alice/data.bin", 70)
        self.run_at(NOW)
        os.utime(old, (NOW + 5 * DAY, os.lstat(old).st_mtime))  # read on day 5
        self.run_at(NOW + 6 * DAY)
        self.assertEqual(self.due(), {})
        self.run_at(NOW + 15 * DAY)
        self.assertTrue(os.path.exists(old))
        self.assertFalse(
            os.path.exists(os.path.join(self.root, "alice", ".purge-list")), "nothing due: no list"
        )

    def test_check_mode_changes_nothing(self):
        old = self.file("alice/a", 70)
        self.run_at(NOW)
        self.run_at(NOW + 15 * DAY, check=True)
        self.assertTrue(os.path.exists(old))
        self.assertIn(f"remove {old}", self.said)

    def test_links_are_never_followed_and_other_filesystems_never_entered(self):
        outside = os.path.join(self.tmp.name, "outside")
        os.makedirs(outside)
        target = os.path.join(outside, "precious")
        Path(target).write_bytes(b"x")
        os.utime(target, (NOW - 90 * DAY, NOW - 90 * DAY))
        link = os.path.join(self.root, "alice", "link")
        os.symlink(outside, link)
        os.utime(link, (NOW - 90 * DAY, NOW - 90 * DAY), follow_symlinks=False)
        mounted = self.file("alice/mnt/file", 90)
        host = Host(other=[os.path.join(self.root, "alice", "mnt")])
        self.run_at(NOW, host)
        self.run_at(NOW + 15 * DAY, host)
        self.assertTrue(os.path.exists(target), "never through a link")
        self.assertFalse(os.path.lexists(link), "the stale link itself goes")
        self.assertTrue(os.path.exists(mounted), "another filesystem is not entered")

    def test_names_with_any_bytes(self):
        name = os.fsdecode(b"alice/odd\tname\nwith\xff")
        old = self.file(name, 70)
        self.file("alice/live", 1)  # so the due file is its own line
        self.run_at(NOW)
        found = ss.listed(Host(), self.root, "alice", NOW)
        shown = ss.escape(old).replace(os.fsdecode(b"\xff"), "\\xff")
        self.assertEqual([e["path"] for e in found["entries"]], [shown], "any byte as text")
        self.run_at(NOW + 15 * DAY)
        self.assertFalse(os.path.lexists(old))

    def test_a_name_is_one_line_wherever_it_is_shown(self):
        """A carriage return or a line separator in a name cut its entry in the list in two,
        and a newline in the reason a unit was kept forged a line of the log."""
        odd = "a\rb\x0bc\x1cd\x85e\u2028f\u2029g\x1b[31m\\x41\\\\ \udcff"
        self.assertEqual(ss.unescape(ss.escape(odd)), odd)
        self.assertEqual(ss.escape("a\r\x1b\u2028\\"), "a\\r\\x1b\\u2028\\\\")
        name = "odd\rx\u2028y"
        self.file(f"alice/{name}/old", 70)
        self.file("alice/live", 1)
        self.run_at(NOW)
        listing = Path(self.root, "alice", ".purge-list").read_bytes().decode()
        rows = ss.read_list(listing.split("\n"))["rows"]
        self.assertEqual([r[3] for r in rows], [self.path(f"alice/{name}/")])
        (entry,) = ss.listed(Host(), self.root, "alice", NOW)["entries"]
        self.assertEqual(len(entry["path"].splitlines()), 1)
        used = "new\nremove /etc/passwd"
        self.file(f"alice/{name}/{used}", 0, data=b"")
        due = {self.path(f"alice/{name}"): {**self.due()[self.path(f"alice/{name}")]}}
        due[self.path(f"alice/{name}")].update(due=NOW, dated=NOW - 14 * DAY, told=NOW - 14 * DAY)
        os.utime(self.path(f"alice/{name}"), (NOW - 70 * DAY, NOW - 70 * DAY))
        ss.remove(Host(told={"alice": NOW - 14 * DAY}), self.cfg, due, NOW, False, self.said.append)
        kept = [s for s in self.said if s.startswith("keep ")]
        self.assertEqual(len(kept), 1)
        self.assertIn("new\\nremove /etc/passwd: used", kept[0])
        self.assertEqual([s for s in self.said if len(s.splitlines()) > 1], [])

    def test_a_growing_list_goes_grace_days_after_its_first_notice(self):
        """The record keeps each person's latest notice, and a person whose list grows is
        told again a week later: with grace_days of 7 or more the latest notice was never
        grace_days old, so nothing of a growing list ever went."""
        self.cfg["grace_days"] = 7
        old = self.file("alice/run1/out.bin", 70)
        self.run_at(NOW, host=Host(told={}))  # listed and dated; the notice follows
        self.run_at(NOW + DAY, host=Host(told={"alice": NOW + 3600}))
        self.assertEqual(self.due()[os.path.dirname(old)]["told"], NOW + 3600)
        self.file("alice/run2/out.bin", 70)  # the list grew: told again a week on
        again = Host(told={"alice": NOW + 7 * DAY + 3600})
        self.run_at(NOW + 7 * DAY + 7200, host=again)
        self.assertFalse(os.path.exists(old), "seven days after its first notice")
        self.assertTrue(os.path.exists(self.path("alice/run2/out.bin")), "its own notice is a week old")

    def test_a_folder_name_that_is_not_utf8_never_stops_the_metrics(self):
        """Its label holds the bytes as \\xNN (cluster_tools.prom): written as they came,
        anyone's folder named so stopped the textfile, and the run, every day."""
        self.file(os.fsdecode(b"alice/run\xff/out.bin"), 200, b"x" * 100)
        self.run_at(NOW)
        with open(self.cfg["textfile"], encoding="utf-8") as f:
            text = f.read()
        self.assertIn(f'path="{self.root}/alice/run\\\\xff"', text)

    def test_the_list_file_and_the_persons_directory_stay(self):
        self.file("alice/a", 70)
        self.run_at(NOW)
        listing = os.path.join(self.root, "alice", ".purge-list")
        os.utime(listing, (NOW - 90 * DAY, NOW - 90 * DAY))
        self.run_at(NOW + 15 * DAY)
        self.assertTrue(os.path.isdir(os.path.join(self.root, "alice")))
        self.assertNotIn(listing, self.due())

    def test_a_list_file_link_is_replaced_never_written_through(self):
        self.file("alice/a", 70)
        victim = os.path.join(self.tmp.name, "victim")
        Path(victim).write_text("keep")
        os.symlink(victim, os.path.join(self.root, "alice", ".purge-list"))
        self.run_at(NOW)
        self.assertEqual(Path(victim).read_text(), "keep")
        self.assertFalse(os.path.islink(os.path.join(self.root, "alice", ".purge-list")))

    def test_collaboration_folders_count_to_each_files_owner(self):
        shared = self.file("projects/team/data.bin", 70)
        self.run_at(NOW)
        self.assertEqual(self.due()[shared]["user"], "alice")
        self.run_at(NOW + 15 * DAY)
        self.assertFalse(os.path.exists(shared))
        self.assertTrue(os.path.isdir(os.path.join(self.projects, "team")), "the folder itself stays")

    def test_kept_collaboration_folders_are_measured_and_never_listed_or_removed(self):
        """The shared projects and the shared data are kept, and what goes
        unused in them is the administrators' to decide on (ProjectFolderUnused)."""
        self.cfg["projects_kept"] = True
        shared = self.file("projects/team/data.bin", 70)
        self.file("projects/team/sub/new.bin", 3)
        self.file("projects/old/x.bin", 90)
        mine = self.file("alice/a", 70)
        self.run_at(NOW)
        self.assertEqual(set(self.due()), {mine}, "a person's own files are listed as before")
        self.run_at(NOW + 15 * DAY)
        self.assertTrue(os.path.exists(shared))
        self.assertFalse(os.path.exists(mine))
        text = Path(self.cfg["textfile"]).read_text()
        used = {line.split('project="')[1].split('"')[0]: int(line.split()[-1]) for line in text.splitlines()
                if line.startswith("project_folder_last_used_timestamp_seconds")}  # fmt: skip
        self.assertEqual(used, {"team": NOW - 3 * DAY, "old": NOW - 90 * DAY})
        self.assertIn("scratch_space_purge_projects_kept{} 1", text)
        self.assertIn(f'project_folder_stale_seconds{{filesystem="{self.root}"}} {60 * DAY}', text)

    def test_a_truncated_walk_keeps_the_dates_it_did_not_reach(self):
        old = self.file("alice/a", 70)
        self.run_at(NOW)
        self.cfg["max_entries"] = 0
        self.run_at(NOW + DAY)
        self.assertIn(old, self.due())
        self.assertIsNone(self.due()[old]["ident"], "not seen this run: it cannot go until a walk sees it")
        self.run_at(NOW + 15 * DAY)
        self.assertTrue(os.path.exists(old))
        self.cfg["max_entries"] = 100000
        self.run_at(NOW + 16 * DAY)
        self.assertFalse(os.path.exists(old), "seen again with its date come: it goes")


class Listing(Base):
    """The list says what will go: one line per unit, a folder whole (ending in /)."""

    def rows(self, login="alice"):
        with open(os.path.join(self.root, login, ss.LIST_NAME), encoding="utf-8") as f:
            return ss.read_list(f)["rows"]

    def test_a_folder_all_unused_is_one_line_and_one_unit(self):
        for n in range(1000):
            self.file(f"alice/runs/old/r{n % 7}/f{n}", 70, b"ab")
        self.file("alice/live.txt", 1)
        self.run_at(NOW)
        when = ss.time.strftime("%Y-%m-%d", ss.time.localtime(NOW + 14 * DAY))
        self.assertEqual(self.rows(), [(when, 2000, 1000, self.path("alice/runs") + os.sep)],
                         "the highest folder all of whose entries are unused")  # fmt: skip
        self.assertEqual(list(self.due()), [self.path("alice/runs")], "and the cleanup removes it as one")

    def test_a_folder_with_a_file_in_use_lists_its_unused_parts_apart(self):
        a = self.file("alice/d/a", 70)
        self.file("alice/d/b", 1)
        sub = self.file("alice/d/old/c", 70)
        self.run_at(NOW)
        paths = [r[3] for r in self.rows()]
        self.assertEqual(sorted(paths), sorted([a, os.path.dirname(sub) + os.sep]))

    def test_a_unit_that_grows_starts_its_clock_again(self):
        self.file("alice/d/x/a", 70)
        self.run_at(NOW)
        self.file("alice/d/y/b", 70)
        self.run_at(NOW + DAY)
        self.assertEqual([r[3] for r in self.rows()], [self.path("alice/d") + os.sep])
        self.assertEqual(self.due()[self.path("alice/d")]["due"], NOW + 15 * DAY,
                         "it is not what its owner was told of")  # fmt: skip

    def test_the_persons_own_directory_is_never_a_unit(self):
        self.file("alice/a", 70)
        self.file("alice/b/c", 70)
        self.run_at(NOW)
        self.assertEqual(
            sorted((r[2], r[3]) for r in self.rows()),
            [(1, self.path("alice/a")), (1, self.path("alice/b") + os.sep)],
        )

    def test_a_folder_shared_with_someone_else_is_not_one_persons_line(self):
        self.cfg["people"] = {"alice": ME, "bob": ME + 1}
        os.makedirs(os.path.join(self.root, "bob"))
        mine = self.file("projects/p/sub/mine", 70)
        theirs = self.file("projects/p/sub/theirs", 70)
        host = Host()
        real = host.lstat

        def lstat(path):
            st = real(path)
            if path == theirs:
                return os.stat_result((st.st_mode, st.st_ino, st.st_dev, 1, ME + 1, *st[5:]))
            return st

        host.lstat = lstat
        self.run_at(NOW, host=host)
        self.assertEqual(
            [r[3] for r in self.rows()], [mine], "each file to its owner, the folder not one unit"
        )
        self.assertEqual(self.due()[theirs]["user"], "bob")

    def test_a_cut_short_walk_keeps_what_it_did_not_reach_as_listed(self):
        self.file("alice/d/a", 70)
        self.run_at(NOW)
        self.cfg["max_entries"] = 0
        self.run_at(NOW + DAY)
        self.assertEqual([r[3] for r in self.rows()], [self.path("alice/d") + os.sep])

    def test_a_folder_entry_shows_whole_and_gone_once_removed(self):
        for n in range(3):
            self.file(f"alice/d/f{n}", 70, b"x" * 1024)
        self.file("alice/live", 1)
        self.run_at(NOW)
        (entry,) = ss.listed(Host(), self.root, "alice", NOW)["entries"]
        self.assertEqual((entry["path"], entry["bytes"], entry["files"], entry["state"]),
                         (os.path.join(self.root, "alice", "d") + "/", 3072, 3, ss.GOES))  # fmt: skip
        self.assertRegex(entry["date"], r"^\d{4}-\d\d-\d\d$")
        shutil.rmtree(os.path.join(self.root, "alice", "d"))
        (entry,) = ss.listed(Host(), self.root, "alice", NOW)["entries"]
        self.assertEqual(entry["state"], ss.GONE)


class Units(Base):
    """What goes is a unit, never part of one: the proof on a synthetic tree."""

    TREE = {
        # A repository in use: one file of .git read two days ago, the rest old.
        "alice/projects/aegis/.git/config": 70, "alice/projects/aegis/.git/description": 2,
        "alice/projects/aegis/.git/objects/ab/cdef": 200, "alice/projects/aegis/src/main.py": 70,
        # A repository nobody touched: all of it old.
        "alice/projects/oldrepo/.git/HEAD": 100, "alice/projects/oldrepo/README": 100,
        # A Python environment in daily use, most packages never imported.
        "alice/env/pyvenv.cfg": 90, "alice/env/lib/site-packages/torch/__init__.py": 1,
        "alice/env/lib/site-packages/unused/x.py": 90,
        # A plain folder of independent outputs, old and new, and an old archive in it.
        "alice/results/run-old-1.log": 80, "alice/results/run-old-2.log": 75,
        "alice/results/run-new.log": 1, "alice/results/archive/a.tar": 120,
        # A dataset nobody read.
        "alice/datasets/imagenet-old/train/0.jpg": 150, "alice/datasets/imagenet-old/val/1.jpg": 150,
    }  # fmt: skip

    def build(self):
        for rel, days in self.TREE.items():
            self.file(rel, days)

    def units(self):
        return sorted(
            os.path.relpath(p, self.root) + ("/" if e["dir"] else "") for p, e in self.due().items()
        )

    def test_the_synthetic_tree_by_unit(self):
        self.build()
        self.run_at(NOW)
        self.assertEqual(self.units(), [
            "alice/datasets/",                 # all of it unused: the highest such folder, whole
            "alice/projects/oldrepo/",         # a repository all unused: whole
            "alice/results/archive/",          # an unused folder beside files in use: whole
            "alice/results/run-old-1.log",     # a plain folder's unused files: each its own
            "alice/results/run-old-2.log",
        ])  # fmt: skip
        # aegis (a .git, one file in use) and env (pyvenv.cfg, torch in use) stay whole.
        listed = self.units()
        self.run_at(NOW + 14 * DAY, host=Host(told={"alice": NOW}))
        for rel in self.TREE:
            gone = any(rel == u or rel.startswith(u) for u in listed)
            self.assertEqual(os.path.exists(self.path(rel)), not gone, rel)
        self.assertEqual(self.units(), [], "every unit went")
        for rel in ("alice/datasets", "alice/projects/oldrepo", "alice/results/archive"):
            self.assertFalse(os.path.lexists(self.path(rel)), f"{rel}: the folder itself too")

    def test_mixed_keep_takes_nothing_from_a_folder_with_anything_in_use(self):
        self.build()
        self.cfg["mixed"] = "keep"
        self.run_at(NOW)
        self.assertEqual(
            self.units(), ["alice/datasets/"], "only what is unused whole below the person's own"
        )

    def test_a_file_used_after_the_listing_keeps_its_whole_unit(self):
        self.build()
        due = self.scanned(NOW)
        readme = self.path("alice/projects/oldrepo/README")
        os.utime(readme, (NOW + 13 * DAY, os.lstat(readme).st_mtime))  # read on day 13
        ss.remove(
            Host(told={"alice": NOW - 14 * DAY}), self.cfg, due, NOW + 14 * DAY, False, self.said.append
        )
        self.assertTrue(os.path.exists(self.path("alice/projects/oldrepo/.git/HEAD")), "nothing of it goes")
        self.assertTrue(any("oldrepo: README: used" in s for s in self.said), self.said)

    def test_another_persons_file_in_a_unit_keeps_it(self):
        self.file("alice/old/a", 70)
        due = self.scanned(NOW)
        entry = due[self.path("alice/old")]
        judge = ss.judge_for(
            dict(self.cfg, people={"alice": ME + 5, "bob": ME}),
            {**entry, "path": self.path("alice/old")},
            NOW,
        )
        self.assertEqual(judge(os.lstat(self.path("alice/old/a")), False), "another person's")

    def test_root_and_system_accounts_files_in_a_persons_directory_are_never_theirs(self):
        """A file of a UID the roster does not have counted, in a person's own directory, as
        that person's: root's and a service's too, which then went with their units."""
        mine = self.file("alice/run1/out.bin", 70)
        roots = self.file("alice/run1/root.log", 70)
        loose = self.file("alice/system-cache", 70)
        stranger = self.file("alice/from-a-tarball", 70)
        host = Host(uids={roots: 0, loose: 999, stranger: 4242})
        with mock.patch.object(ss, "uid_min", return_value=1000):
            units, *_ = ss.scan(host, self.cfg, NOW)
            self.assertEqual(
                sorted(units), sorted([mine, stranger]), "a person's UID not in the roster is still theirs"
            )
            due = ss.plan(self.cfg, units, {"due": {}}, set(), NOW)
            unit = self.path("alice/run1")
            judge = ss.judge_for(self.cfg, {**due[mine], "user": "alice", "path": unit}, NOW)
            for uid in (0, 999):
                self.assertEqual(judge(owned(os.lstat(roots), uid), False), "root's or a system account's")
            self.assertIsNone(judge(owned(os.lstat(roots), 4242), False))

    def test_the_keep_marker_keeps_a_folder_whole_when_the_site_offers_it(self):
        self.file("alice/data/a", 90)
        self.file("alice/data/.keep-scratch", 90)
        self.run_at(NOW)
        self.assertEqual(self.units(), ["alice/data/"], "off by default: a name like any other")
        self.cfg["keep_marker"] = ".keep-scratch"
        self.run_at(NOW + DAY)
        self.assertEqual(self.units(), [])

    def test_the_modification_clock_ignores_reads(self):
        self.file("alice/read-daily", 90, atime=NOW - DAY)
        self.run_at(NOW)
        self.assertEqual(self.units(), [], "the access clock sees the read")
        self.cfg["clock"] = "modification"
        self.run_at(NOW + DAY)
        self.assertEqual(self.units(), ["alice/read-daily"])

    def scanned(self, now):
        units, _, _, unseen = ss.scan(Host(), self.cfg, now)
        due = ss.plan(self.cfg, units, {"due": {}}, unseen, now)
        for entry in due.values():
            entry["due"], entry["dated"] = now, now - self.cfg["grace_days"] * DAY
        return due


class Modes(Base):
    """enforce removes; report lists, measures and tells, and removes nothing."""

    def test_report_removes_nothing_when_everything_else_says_remove(self):
        old = self.file("alice/run1/out.bin", 70, b"12345")
        loose = self.file("alice/loose", 70)
        self.cfg["mode"] = "report"
        long_ago = Host(told={"alice": NOW - 30 * DAY}, busy=set())
        self.run_at(NOW, host=long_ago)
        self.run_at(NOW + 30 * DAY, host=long_ago)
        self.assertTrue(os.path.exists(old) and os.path.exists(loose))
        values = prom.parse(Path(self.cfg["textfile"]).read_text())
        self.assertEqual(values[prom.key("scratch_space_purge_enforced")], "0")
        self.assertEqual(values[prom.key("scratch_space_purge_removed_files")], "0")
        self.assertEqual(values[prom.key("scratch_space_purge_would_remove_files")], "2")
        self.assertEqual(values[prom.key("scratch_space_purge_would_remove_bytes")], "6")
        self.assertTrue(any(s.startswith("would remove") for s in self.said))
        listing = Path(self.root, "alice", ".purge-list").read_text()
        self.assertIn("mode=report", listing)
        self.assertIn("nothing is removed", listing)
        found = ss.listed(Host(), self.root, "alice", NOW + 30 * DAY)
        self.assertFalse(found["removes"])
        self.assertEqual({e["state"] for e in found["entries"]}, {ss.GOES})

    def test_the_removing_function_refuses_but_on_enforce(self):
        old = self.file("alice/run1/out.bin", 70)
        units, *_ = ss.scan(Host(), self.cfg, NOW)
        due = ss.plan(self.cfg, units, {"due": {}}, set(), NOW)
        path = os.path.dirname(old)
        judge = ss.judge_for(self.cfg, {**due[path], "path": path}, NOW)
        with self.assertRaises(ss.enforcement.NotEnforced):
            Host().remove_unit(self.root, path, due[path], judge, "report")
        self.assertTrue(os.path.exists(old))
        self.assertIsNone(Host().remove_unit(self.root, path, due[path], judge, "enforce"))
        self.assertFalse(os.path.exists(path))

    def test_the_first_run_on_enforce_starts_every_clock_again(self):
        self.file("alice/run1/out.bin", 70)
        unit = self.path("alice/run1")
        self.cfg["mode"] = "report"
        self.run_at(NOW)
        self.assertEqual(self.due()[unit]["due"], NOW + 14 * DAY)
        self.cfg["mode"] = "enforce"
        self.run_at(NOW + 20 * DAY, host=Host(told={"alice": NOW}))
        self.assertTrue(os.path.exists(unit), "a date said with nothing removed is no notice of a removal")
        self.assertEqual(self.due()[unit]["due"], NOW + 34 * DAY)
        self.assertTrue(any("every date starts again" in s for s in self.said))

    def test_an_older_cleanups_plan_starts_every_clock_again(self):
        old = self.file("alice/run1/out.bin", 70)
        Path(self.cfg["state"]).write_text(json.dumps({"due": {old: {"user": "alice", "due": NOW - DAY}}}))
        self.run_at(NOW)
        self.assertEqual(self.due()[self.path("alice/run1")]["due"], NOW + 14 * DAY)

    def test_an_unknown_clock_lists_and_removes_nothing(self):
        old = self.file("alice/run1/out.bin", 70)
        self.run_at(NOW)
        self.assertTrue(Path(self.root, "alice", ".purge-list").exists())
        self.run_at(NOW + 14 * DAY, host=Host(told={"alice": NOW}), known=False)
        self.assertTrue(os.path.exists(old))
        self.assertEqual(self.due(), {})
        self.assertFalse(Path(self.root, "alice", ".purge-list").exists(), "nothing said to go")
        values = prom.parse(Path(self.cfg["textfile"]).read_text())
        self.assertEqual(values[prom.key("scratch_space_purge_clock_known", clock="access")], "0")
        self.assertTrue(any("clock is unknown" in s for s in self.said))

    def test_the_run_says_its_clock_and_mode(self):
        self.run_at(NOW)
        self.assertIn("clock: access (the test's); mode: enforce", self.said)


class FillHost(Host):
    """A filesystem of TOTAL bytes with USED of them in use (None: the fill is unreadable)."""

    def __init__(self, used, total=1000, **kw):
        super().__init__(**kw)
        self.used, self.total = used, total

    def fill(self, root):
        if self.used is None:
            raise OSError(5, "Input/output error")
        return self.used, self.total


class AboveFill(Base):
    """above_fill and down_to_fill: a unit is listed without a
    date while there is room; over the level the units unused longest get one, as many as
    bring the fill down, and go grace_days later unless there is room again by then."""

    def setUp(self):
        super().setUp()
        self.cfg.update(grace_days=3, above_fill=0.8, down_to_fill=0.7)
        # Three units of 100 bytes, unused 300, 200 and 100 days.
        self.units = {d: self.file(f"alice/{name}/out.bin", d, b"x" * 100)
                      for name, d in (("oldest", 300), ("older", 200), ("old", 100))}  # fmt: skip

    def left(self):
        return sorted(d for d, f in self.units.items() if os.path.exists(f))

    def dates(self):
        return {os.path.basename(p): e["due"] and (e["due"] - NOW) / DAY for p, e in self.due().items()}

    def values(self):
        return prom.parse(Path(self.cfg["textfile"]).read_text())

    def test_off_dates_every_unit_at_once(self):
        for name in ("above_fill", "down_to_fill"):
            del self.cfg[name]
        self.assertIsNone(ss.load_config(self.write_cfg())["above_fill"], "off by default")
        self.run_at(NOW, host=FillHost(used=10))
        self.assertEqual(set(self.dates().values()), {3})
        self.run_at(NOW + 3 * DAY, host=FillHost(used=10))
        self.assertEqual(self.left(), [], "the fill is not looked at")
        self.assertEqual([s for s in self.said if "full" in s], [])

    def test_with_room_units_are_listed_and_never_go(self):
        for day in (0, 3, 30):
            self.run_at(NOW + day * DAY, host=FillHost(used=800))
        self.assertEqual(self.left(), [100, 200, 300])
        self.assertEqual(set(self.dates().values()), {None})
        values = self.values()
        self.assertEqual(values[prom.key("scratch_space_purge_listed_files", user="alice")], "3")
        self.assertNotIn(
            prom.key("scratch_space_purge_due_files", user="alice"), values, "no date, no notice"
        )
        listing = Path(self.root, "alice", ".purge-list").read_text()
        self.assertEqual([r[0] for r in ss.read_list(listing.split("\n"))["rows"]], ["-"] * 3)
        found = ss.listed(Host(), self.root, "alice", NOW + 30 * DAY)
        self.assertEqual([(e["state"], e["date"]) for e in found["entries"]], [(ss.LISTED, None)] * 3)
        self.assertEqual(found["above_fill"], self.cfg["above_fill"])

    def test_over_the_level_the_oldest_get_a_date_and_go_on_it(self):
        self.run_at(NOW, host=FillHost(used=880))  # 88%: two units of 100 take it to 68%
        self.assertEqual(self.dates(), {"oldest": 3, "older": 3, "old": None})
        self.assertEqual(self.values()[prom.key("scratch_space_purge_due_files", user="alice")], "2")
        self.run_at(NOW + 2 * DAY, host=FillHost(used=880))
        self.assertEqual(self.dates(), {"oldest": 3, "older": 3, "old": None}, "no more than it takes")
        self.assertEqual(self.left(), [100, 200, 300], "not before the date")
        self.run_at(NOW + 3 * DAY, host=FillHost(used=880))
        self.assertEqual(self.left(), [100])
        values = self.values()
        self.assertEqual(values[prom.key("scratch_space_purge_removed_files")], "2")
        self.assertEqual(values[prom.key("scratch_space_purge_fill_ratio")], "0.88")
        self.assertEqual(values[prom.key("scratch_space_purge_user_removed_files", user="alice")], "2")
        self.assertIn(prom.key("scratch_space_purge_user_removed_timestamp_seconds", user="alice"), values)
        self.assertFalse([k for k in values if k[0].startswith("scratch_space_purge_user_removed") and "path" in dict(k[1])],
                         "no path: a path under a person's directory is no label of it")  # fmt: skip
        removed = [s for s in self.said if s.startswith("remove ")]
        self.assertEqual(removed, [f"remove {self.path('alice/oldest')}/ (1 files)",
                                   f"remove {self.path('alice/older')}/ (1 files)"])  # fmt: skip

    def test_room_made_before_the_date_takes_it_back(self):
        self.run_at(NOW, host=FillHost(used=880))
        self.run_at(NOW + 3 * DAY, host=FillHost(used=790))
        self.assertEqual(self.left(), [100, 200, 300])
        self.assertEqual(set(self.dates().values()), {None})
        self.run_at(NOW + 9 * DAY, host=FillHost(used=880))
        self.assertEqual(self.dates()["oldest"], 12, "a new date, the whole period ahead")
        self.run_at(NOW + 10 * DAY, host=FillHost(used=880))
        self.assertEqual(self.left(), [100, 200, 300])

    def test_once_dated_they_go_only_until_there_is_room_enough(self):
        self.run_at(NOW, host=FillHost(used=880))
        self.run_at(NOW + 3 * DAY, host=FillHost(used=801, total=1000))
        self.assertEqual(self.left(), [100], "80.1%: one takes it to 70.1%, so the second goes too")

    def test_every_dated_one_goes_when_all_of_them_are_not_enough(self):
        self.run_at(NOW, host=FillHost(used=880))
        self.run_at(NOW + 3 * DAY, host=FillHost(used=8001, total=10000))
        self.assertEqual(self.left(), [100], "two of 100 bytes off 8,001 of 10,000")

    def test_a_notice_from_before_the_date_is_none(self):
        self.run_at(NOW, host=FillHost(used=880, told={"alice": NOW - DAY}))
        self.run_at(NOW + 3 * DAY, host=FillHost(used=880, told={"alice": NOW - DAY}))
        self.assertEqual(self.left(), [100, 200, 300])
        self.run_at(NOW + 4 * DAY, host=FillHost(used=880, told={"alice": NOW + DAY}))
        self.assertEqual(self.left(), [100])

    def test_a_running_jobs_files_are_deferred_once_and_others_take_their_place(self):
        self.run_at(NOW, host=FillHost(used=780 + 30))  # 81%: two units
        self.run_at(NOW + 3 * DAY, host=FillHost(used=810, busy={"alice"}))
        self.assertEqual(self.left(), [100, 200, 300])
        self.assertEqual(self.dates()["oldest"], 63)
        self.run_at(NOW + 4 * DAY, host=FillHost(used=810))
        self.assertEqual(self.dates()["old"], 7, "the room is still needed")

    def test_an_unreadable_fill_changes_nothing(self):
        self.run_at(NOW, host=FillHost(used=880))
        before = self.dates()
        self.run_at(NOW + 3 * DAY, host=FillHost(used=None))
        self.assertEqual((self.left(), self.dates()), ([100, 200, 300], before))
        self.assertTrue(any("could not be read" in s for s in self.said))

    def test_report_removes_nothing_and_says_what_would_go(self):
        self.cfg["mode"] = "report"
        self.run_at(NOW, host=FillHost(used=880))
        self.run_at(NOW + 3 * DAY, host=FillHost(used=880))
        self.assertEqual(self.left(), [100, 200, 300])
        would = [s for s in self.said if s.startswith("would remove")]
        self.assertEqual(
            ["/alice/oldest/" in would[0], "/alice/older/" in would[1], len(would)], [True, True, 2]
        )
        self.assertEqual(self.values()[prom.key("scratch_space_purge_would_remove_files")], "2")

    def test_the_lower_level_goes_with_the_upper(self):
        for name in ("above_fill", "down_to_fill"):
            del self.cfg[name]
        self.assertEqual(ss.load_config(self.write_cfg(above_fill=0.8))["down_to_fill"], 0.8)
        for bad in (
            {"down_to_fill": 0.7},
            {"above_fill": 0.8, "down_to_fill": 0.9},
            {"above_fill": 0.8, "down_to_fill": 0},
        ):
            with self.assertRaises(ss.config.ConfigError, msg=bad):
                ss.load_config(self.write_cfg(**bad))

    def test_the_level_is_checked(self):
        for bad in (0, 1, 1.5, -0.1, True, "0.8"):
            with self.assertRaises(ss.config.ConfigError, msg=bad):
                ss.load_config(self.write_cfg(above_fill=bad))
        self.assertEqual(ss.load_config(self.write_cfg(above_fill=0.85))["above_fill"], 0.85)

    def write_cfg(self, **extra):
        path = os.path.join(self.tmp.name, "c.json")
        Path(path).write_text(json.dumps({**self.cfg, **extra}))
        return path


class Removed(Base):
    """What a run removed of each person, by top-level unit, in a record of root's alone
    (never a metric), for the DM after the run; read here or through the cleanup host's
    one service, and matched to the metrics by the run's time."""

    def setUp(self):
        super().setUp()
        self.cfg["removed"] = os.path.join(self.tmp.name, "removed.json")

    def record(self):
        return json.loads(Path(self.cfg["removed"]).read_text())

    def test_each_persons_top_level_units_largest_first_at_the_metrics_time(self):
        self.file("alice/run1/out.bin", 70, b"x" * 5)
        self.file("alice/run2/a/b.bin", 70, b"x" * 30)  # in a folder with something in use
        self.file("alice/run2/a/c.bin", 70, b"x" * 10)
        self.file("alice/run2/live.txt", 1)
        self.file("alice/loose.bin", 70, b"x" * 7)
        self.file("projects/team/data/d.bin", 70, b"x" * 2)
        self.run_at(NOW)
        self.assertEqual(self.record(), {"at": NOW, "people": {}}, "a run that removed nothing says so")
        self.run_at(NOW + 15 * DAY)
        record = self.record()
        self.assertEqual(record["at"], NOW + 15 * DAY)
        self.assertEqual(record["people"], {"alice": [
            [self.path("alice/run2") + "/", 40, 2],
            [self.path("alice/loose.bin"), 7, 1],
            [self.path("alice/run1") + "/", 5, 1],
            [self.path("projects/team/data") + "/", 2, 1],
        ]})  # fmt: skip
        values = prom.parse(Path(self.cfg["textfile"]).read_text())
        at = values[prom.key("scratch_space_purge_user_removed_timestamp_seconds", user="alice")]
        self.assertEqual(int(at), record["at"], "the record and the metric name the same run")
        self.assertFalse([k for k in values if any(name in ("path", "unit", "part") for name, _ in k[1])
                          and k[0].startswith("scratch_space_purge")], "no unit in a metric")  # fmt: skip

    def test_the_record_is_roots_alone_and_replaced_whole(self):
        self.file("alice/run1/out.bin", 70)
        self.run_at(NOW)
        self.run_at(NOW + 15 * DAY)
        self.assertEqual(os.stat(self.cfg["removed"]).st_mode & 0o777, 0o600)
        self.assertEqual(sorted(n for n in os.listdir(self.tmp.name) if n.startswith(".removed.json")), [],
                         "written aside and renamed: no partial file left")  # fmt: skip
        with mock.patch.object(ss, "write_atomic", wraps=ss.write_atomic) as written:
            self.run_at(NOW + 16 * DAY)
        self.assertIn(self.cfg["removed"], [c.args[0] for c in written.call_args_list])
        self.assertEqual(written.call_args_list[-1].kwargs.get("mode"), 0o600)

    def test_a_check_run_writes_no_record_and_a_name_of_any_bytes_is_one_line(self):
        self.file(os.fsdecode(b"alice/odd\tname\xff/f"), 70)
        self.run_at(NOW)
        self.run_at(NOW + 15 * DAY, check=True)
        self.assertEqual(self.record()["at"], NOW, "a check changes nothing")
        self.run_at(NOW + 15 * DAY)
        [[unit, _, _]] = self.record()["people"]["alice"]
        self.assertEqual(unit, self.path("alice/odd\\tname\\xff") + "/")

    def test_no_record_without_its_path(self):
        del self.cfg["removed"]
        self.file("alice/run1/out.bin", 70)
        self.run_at(NOW)
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "removed.json")))

    def test_the_units_of_the_metrics_run_or_none(self):
        record = {"at": NOW, "people": {"alice": [["/s/alice/b/", 5, 1], ["/s/alice/a/", 9, 2]]}}
        self.assertEqual(ss.removed_units(record, "alice", NOW + 0.0),
                         [{"part": "/s/alice/a/", "bytes": 9, "files": 2},
                          {"part": "/s/alice/b/", "bytes": 5, "files": 1}])  # fmt: skip
        self.assertEqual(ss.removed_units(record, "bob", NOW), [], "the run removed nothing of bob's")
        self.assertIsNone(ss.removed_units(record, "alice", NOW + DAY), "a record of another run")
        self.assertIsNone(ss.removed_units({}, "alice", NOW), "no run recorded yet")
        self.assertIsNone(ss.removed_units(None, "alice", NOW))
        self.assertIsNone(ss.removed_units({"at": NOW, "people": {"alice": [["x"]]}}, "alice", NOW))

    def test_the_service_answers_the_record_and_nothing_else(self):
        self.file("alice/run1/out.bin", 70)
        self.run_at(NOW)
        cfg = ss.load_config(self.write_cfg())
        self.assertEqual(json.loads(ss.serve(cfg, "removed")), self.record())
        for bad in (None, "", "removed x", "show", "removed;id", "cat /etc/shadow", "removed removed"):
            with self.subTest(request=bad), self.assertRaises(ss.bot_serve.Error):
                ss.serve(cfg, bad)
        os.unlink(self.cfg["removed"])
        self.assertEqual(ss.serve(cfg, "removed"), "{}", "before the first run")
        with self.assertRaises(ss.bot_serve.Error):
            ss.serve(dict(cfg, removed=""), "removed")

    def test_the_command_serves_only_from_its_forced_request(self):
        self.file("alice/run1/out.bin", 70)
        self.run_at(NOW)
        path = self.write_cfg()
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"SSH_ORIGINAL_COMMAND": "removed"}), \
                contextlib.redirect_stdout(out):  # fmt: skip
            self.assertEqual(ss.main([path, "serve"]), 0)
        self.assertEqual(json.loads(out.getvalue()), self.record())
        with mock.patch.dict(os.environ, {"SSH_ORIGINAL_COMMAND": "removed now"}), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):  # fmt: skip
            self.assertEqual(ss.main([path, "serve"]), 2)
        self.assertIn("not a request this key may make", err.getvalue())
        with contextlib.redirect_stderr(io.StringIO()):
            for argv in ([path, "serve", "removed"], [path, "removed"], [path], [path, "purge", "serve"]):
                with self.subTest(argv=argv):
                    self.assertEqual(ss.main(argv), 2)

    def test_the_report_reads_the_record_here_or_over_the_key(self):
        self.file("alice/run1/out.bin", 70)
        self.run_at(NOW)
        where = {"record": self.cfg["removed"], "key": "/k", "user": "cluster-bot", "known_hosts": "/kh",
                 "hosts": {"here": "", "there": "192.0.2.9"}}  # fmt: skip
        self.assertEqual(ss.removed_record(where, "here"), self.record(), "this host: the file itself")
        with mock.patch.object(ss.bot_serve.proc, "run") as run:
            run.return_value = mock.Mock(returncode=0, stdout=json.dumps(self.record()), stderr="")
            self.assertEqual(ss.removed_record(where, "there"), self.record())
        argv = run.call_args.args[0]
        self.assertEqual(
            argv, ss.bot_serve.client_argv("192.0.2.9", "/k", "cluster-bot", "/kh", "scratch-cleanup removed")
        )
        for answer, error in (
            (mock.Mock(returncode=255, stdout="", stderr="ssh: connect to host: Connection refused\n"), OSError),
            (mock.Mock(returncode=2, stdout="", stderr="cluster-bot-serve: this host offers no 'scratch-cleanup'\n"),
             OSError),
            (mock.Mock(returncode=0, stdout="[1]", stderr=""), ValueError),
            (mock.Mock(returncode=0, stdout="not json", stderr=""), ValueError),
        ):  # fmt: skip
            with self.subTest(answer=answer.stderr or answer.stdout), \
                    mock.patch.object(ss.bot_serve.proc, "run", return_value=answer), self.assertRaises(error):  # fmt: skip
                ss.removed_record(where, "there")
        with mock.patch.object(ss.bot_serve.proc, "run", side_effect=ss.bot_serve.proc.TimeoutExpired("ssh", 30)), \
                self.assertRaises(OSError):  # fmt: skip
            ss.removed_record(where, "there")
        with self.assertRaises(ValueError):
            ss.removed_record(where, "elsewhere")
        os.unlink(self.cfg["removed"])
        self.assertEqual(ss.removed_record(where, "here"), {}, "before the first run")

    def write_cfg(self):
        path = os.path.join(self.tmp.name, "c.json")
        Path(path).write_text(json.dumps(self.cfg))
        return path


class Show(Base):
    def test_a_person_sees_what_goes_and_what_was_used_since(self):
        a = self.file("alice/a", 70, b"x" * 2048)
        b = self.file("alice/b", 80)
        self.file("alice/live", 1)  # so each due file is its own line
        self.run_at(NOW)
        os.utime(b, (NOW + DAY, os.lstat(b).st_mtime))
        found = ss.listed(Host(), self.root, "alice", NOW + DAY)
        self.assertEqual({e["path"]: (e["bytes"], e["files"], e["state"]) for e in found["entries"]},
                         {a: (2048, 1, ss.GOES), b: (1, 1, ss.SPARED)})  # fmt: skip
        self.assertRegex(next(e["used"] for e in found["entries"] if "used" in e), r"^\d{4}-\d\d-\d\d$")

    def test_nothing_due(self):
        self.assertIsNone(ss.listed(Host(), self.root, "alice", NOW))

    def test_the_metrics_name_each_persons_files_and_date(self):
        self.file("alice/a", 70, b"abc")
        self.run_at(NOW)
        values = prom.parse(Path(self.cfg["textfile"]).read_text())
        self.assertEqual(values[prom.key("scratch_space_purge_due_files", user="alice")], "1")
        self.assertEqual(values[prom.key("scratch_space_purge_due_bytes", user="alice")], "3")
        self.assertEqual(
            values[prom.key("scratch_space_purge_next_timestamp_seconds", user="alice")], str(NOW + 14 * DAY)
        )
        self.assertIn(prom.key("scratch_space_last_success_timestamp_seconds"), values)


class Cli(Base):
    def test_only_the_purge_runs_from_the_command_line(self):
        # people see their files through usage storage (listed), not a command of this module
        with mock.patch("sys.stderr"):
            self.assertEqual(ss.main(["bogus", "args", "x", "y"]), 2)
            self.assertEqual(ss.main(["--root", self.root]), 2)

    def test_a_person_sees_their_files_and_a_long_list_is_cut(self):
        for n in range(3):
            self.file(f"alice/a{n}", 70)
        self.file("alice/live", 1)  # so each due file is its own line
        self.run_at(NOW)
        found = ss.listed(ss.Host(), self.root, "alice", NOW)
        self.assertEqual((found["count"], found["files"], len(found["entries"])), (3, 3, 3))
        short = ss.listed(ss.Host(), self.root, "alice", NOW, top=1)
        self.assertEqual((short["count"], short["files"], len(short["entries"])), (3, 3, 1))

    def test_a_slash_at_the_end_of_the_root_changes_nothing(self):
        """With it the walk followed links and an emptied folder stayed."""
        path = os.path.join(self.tmp.name, "c.json")
        slashed = {**self.cfg, "root": self.root + "/", "projects": self.projects + "//"}
        Path(path).write_text(json.dumps(slashed))
        cfg = ss.load_config(path)
        self.assertEqual((cfg["root"], cfg["projects"]), (self.root, self.projects))
        old = self.file("alice/run/deep/x", 70)
        self.file("alice/run/deep/y", 70)
        self.file("alice/live", 1)
        self.cfg = cfg
        self.run_at(NOW)
        host = Host()
        host.root = cfg["root"]
        os.rename(os.path.dirname(old), self.path("alice/run/real"))
        os.symlink("real", os.path.dirname(old))
        with self.assertRaises(OSError):
            host.scandir(os.path.dirname(old))
        for root in ("/", "//", "scratch/"):
            Path(path).write_text(json.dumps({**self.cfg, "root": root}))
            with self.subTest(root=root), self.assertRaises(ss.config.ConfigError):
                ss.load_config(path)

    def test_config_is_checked(self):
        path = os.path.join(self.tmp.name, "c.json")
        for bad in ({"stale_days": 0}, {"mode": "off"}, {"mode": "dry"}, {"clock": "ctime"}, {"mixed": "x"},
                    {"markers": ["a/b"]}, {"keep_marker": "../x"}):  # fmt: skip
            Path(path).write_text(json.dumps({**self.cfg, **bad}))
            with self.assertRaises(ss.config.ConfigError, msg=bad):
                ss.load_config(path)
        Path(path).write_text(json.dumps(self.cfg))
        self.assertEqual(ss.load_config(path)["grace_days"], 14)
        older = {
            k: v for k, v in self.cfg.items() if k not in ("mode", "clock", "markers", "mixed", "keep_marker")
        }
        Path(path).write_text(json.dumps(older))
        cfg = ss.load_config(path)
        self.assertEqual(
            (cfg["mode"], cfg["clock"], cfg["mixed"], cfg["keep_marker"]), ("enforce", "access", "split", "")
        )


if __name__ == "__main__":
    unittest.main()
