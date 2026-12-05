"""cluster_tools.scratch_space: files unused for stale_days are listed for their owner and
removed grace_days after they were first listed, unless used before; nothing is
followed through a link or across a filesystem; each person sees their list, files used
since shown as spared; a folder all due on one date is one line of the list."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import prom  # noqa: E402
from cluster_tools import scratch_space as ss  # noqa: E402

DAY = 86400
NOW = 2_000_000_000
ME = os.getuid()


class Everyone(dict):
    """A record in which everyone was told at NOW, when the tests' files are first listed."""

    def get(self, key, default=None):
        return NOW


EVERYONE = Everyone()


class Host(ss.Host):
    """The real filesystem, with paths that seem to be another filesystem."""

    def __init__(self, other=(), busy=frozenset(), members=None, told=EVERYONE):
        self.other, self.busy, self.members = set(other), busy, members or {}
        self.told_at = told

    def told(self, cfg):
        """{login: when their notice was delivered}; EVERYONE: each as their files were
        first listed (NOW); None: the record cannot be read."""
        return self.told_at

    def running_users(self):
        return self.busy  # None: Slurm unreadable

    def folder_members(self, folder):
        return self.members.get(os.path.basename(folder), set())  # None: unreadable

    def lstat(self, path):
        st = os.lstat(path)
        if any(path == o or path.startswith(o + os.sep) for o in self.other):
            return os.stat_result((st.st_mode, st.st_ino, st.st_dev + 1, *st[3:]))
        return st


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

    def run_at(self, now, host=None, check=False):
        ss.purge(host or Host(), self.cfg, now, check=check, say=self.said.append)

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

    def test_a_stale_file_is_listed_then_removed_after_the_grace_period(self):
        old = self.file("alice/run1/out.bin", 70, b"12345")
        fresh = self.file("alice/keep.txt", 3)
        self.run_at(NOW)
        self.assertEqual(list(self.due()), [old])
        self.assertEqual(self.due()[old]["due"], NOW + 14 * DAY, "the clock starts when it is first listed")
        self.assertTrue(os.path.exists(old))
        self.run_at(NOW + 13 * DAY)
        self.assertTrue(os.path.exists(old), "not before its date")
        self.assertEqual(self.due()[old]["due"], NOW + 14 * DAY, "the date is kept, not restarted")
        self.run_at(NOW + 14 * DAY)
        self.assertFalse(os.path.exists(old))
        self.assertFalse(os.path.exists(os.path.dirname(old)), "the directory it emptied goes")
        self.assertTrue(os.path.exists(fresh) and os.path.isdir(os.path.join(self.root, "alice")))
        values = prom.parse(Path(self.cfg["textfile"]).read_text())
        self.assertEqual(values[prom.key("scratch_space_purge_removed_files")], "1")

    def test_a_file_goes_only_once_its_owner_was_told(self):
        """Owner 2026-12-06: the first real removal was four days off, of files of eleven
        people, and nothing tied it to the notice having reached them: it went by the
        day the file was listed. A notice promised must have been delivered."""
        old = self.file("alice/run1/out.bin", 70)

        def run(day, told, **cfg):
            self.cfg.update(cfg)
            self.run_at(NOW + day * DAY, host=Host(told=told))
            values = prom.parse(Path(self.cfg["textfile"]).read_text())
            return os.path.exists(old), values

        run(0, {})
        there, values = run(14, {})  # no Slack member, or the DM failed: no record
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
        with mock.patch.object(ss, "Prometheus", lambda url: mock.Mock(query=lambda expr: rows)):
            self.assertEqual(ss.Host().told(cfg), {"alice": 300.0}, "another host's record is not this one's")
            self.assertEqual(ss.Host().told(dict(cfg, notice_host="")), {"alice": 300.0, "bob": 200.0})
        self.assertIsNone(ss.Host().told(self.cfg), "no Prometheus set: unknown, so nothing goes")

        def down(url):
            raise ss.PrometheusError("no answer")

        with mock.patch.object(ss, "Prometheus", down):
            self.assertIsNone(ss.Host().told(cfg))

    def test_a_running_jobs_files_are_deferred_once_then_go(self):
        # Over NFS a job re-reading a cached file leaves its server atime old: while its
        # owner has a running job a due file is deferred, once, by stale_days.
        old = self.file("alice/code/train.py", 70)
        self.run_at(NOW)
        self.run_at(NOW + 14 * DAY, host=Host(busy={"alice"}))
        self.assertTrue(os.path.exists(old))
        self.assertEqual(self.due()[old]["due"], NOW + (14 + 60) * DAY)
        self.assertEqual(self.due()[old]["deferred"], NOW + 14 * DAY)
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
        files, *_, truncated = ss.scan(Host(), self.cfg, now)
        due = ss.plan(self.cfg, files, {"due": {}}, truncated, now)
        for entry in due.values():
            entry["due"] = now
        return due

    def test_a_directory_swapped_for_a_link_leads_nowhere(self):
        # Between the scan and the removal a person swaps a directory of theirs for a
        # link to another's tree: the removal walks without following links, so the
        # other's file stays (it went, with the path string followed as root).
        mine = self.file("alice/sub/x", 70)
        theirs = self.file("bob/data/x", 70)
        due = self.scanned(NOW)
        os.rename(os.path.dirname(mine), os.path.join(self.root, "alice", "sub.real"))
        os.symlink(os.path.dirname(theirs), os.path.dirname(mine))
        ss.remove(Host(), self.cfg, due, NOW, False, self.said.append)
        self.assertTrue(os.path.exists(theirs))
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
        text, _ = ss.show(Host(), self.root, "alice", NOW)
        self.assertIn(ss.escape(old), text)
        self.run_at(NOW + 15 * DAY)
        self.assertFalse(os.path.lexists(old))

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

    def test_a_truncated_walk_keeps_the_dates_it_did_not_reach(self):
        old = self.file("alice/a", 70)
        self.run_at(NOW)
        self.cfg["max_entries"] = 0
        self.run_at(NOW + DAY)
        self.assertIn(old, self.due())


class Listing(Base):
    """The list file stays small: a folder whose every file is due on one date is one line."""

    def rows(self, login="alice"):
        with open(os.path.join(self.root, login, ss.LIST_NAME), encoding="utf-8") as f:
            return ss.read_list(f.read())[1]

    def test_a_folder_all_due_on_one_date_is_one_line(self):
        for n in range(1000):
            self.file(f"alice/runs/old/r{n % 7}/f{n}", 70, b"ab")
        self.file("alice/live.txt", 1)
        self.run_at(NOW)
        when = ss.time.strftime("%Y-%m-%d", ss.time.localtime(NOW + 14 * DAY))
        self.assertEqual(self.rows(), [(when, 2000, 1000, os.path.join(self.root, "alice", "runs") + os.sep)],
                         "the highest folder that holds only due files")  # fmt: skip
        self.assertEqual(len(self.due()), 1000, "the cleanup still keeps each file")

    def test_a_folder_with_a_file_in_use_lists_its_due_files_apart(self):
        a = self.file("alice/d/a", 70)
        self.file("alice/d/b", 1)
        sub = self.file("alice/d/old/c", 70)
        self.run_at(NOW)
        paths = [r[3] for r in self.rows()]
        self.assertEqual(sorted(paths), sorted([a, os.path.dirname(sub) + os.sep]))

    def test_different_dates_split_the_folder(self):
        first = self.file("alice/d/x/a", 70)
        self.run_at(NOW)
        second = self.file("alice/d/y/b", 70)
        self.run_at(NOW + DAY)
        self.assertEqual(
            [r[3] for r in self.rows()], [os.path.dirname(first) + os.sep, os.path.dirname(second) + os.sep]
        )

    def test_a_whole_personal_directory_is_one_line(self):
        self.file("alice/a", 70)
        self.file("alice/b/c", 70)
        self.run_at(NOW)
        self.assertEqual(
            [(r[2], r[3]) for r in self.rows()], [(2, os.path.join(self.root, "alice") + os.sep)]
        )

    def test_a_folder_shared_with_someone_else_is_not_one_persons_line(self):
        self.cfg["people"] = {"alice": ME, "bob": ME + 1}
        os.makedirs(os.path.join(self.root, "bob"))
        mine = self.file("projects/p/mine", 70)
        theirs = self.file("projects/p/theirs", 70)
        host = Host()
        real = host.lstat

        def lstat(path):
            st = real(path)
            if path == theirs:
                return os.stat_result((st.st_mode, st.st_ino, st.st_dev, 1, ME + 1, *st[5:]))
            return st

        host.lstat = lstat
        with mock.patch.object(ss, "walk", side_effect=lambda h, top, dev, skip, budget: (
                (p, h.lstat(p)) for p in [mine, theirs] if p.startswith(top + os.sep))):  # fmt: skip
            self.run_at(NOW, host=host)
        self.assertEqual([r[3] for r in self.rows()], [mine])

    def test_a_cut_short_walk_lists_each_file(self):
        a = self.file("alice/d/a", 70)
        self.run_at(NOW)
        self.cfg["max_entries"] = 0
        self.run_at(NOW + DAY)
        self.assertEqual([r[3] for r in self.rows()], [a], "files it did not reach are unknown")

    def test_a_folder_entry_shows_whole_and_gone_once_removed(self):
        for n in range(3):
            self.file(f"alice/d/f{n}", 70, b"x" * 1024)
        self.file("alice/live", 1)
        self.run_at(NOW)
        text, _ = ss.show(Host(), self.root, "alice", NOW)
        self.assertRegex(text, r"goes \d{4}-\d\d-\d\d +3K +3  " + os.path.join(self.root, "alice", "d") + "/")
        self.assertIn("3 due", text)
        shutil.rmtree(os.path.join(self.root, "alice", "d"))
        text, _ = ss.show(Host(), self.root, "alice", NOW)
        self.assertIn("gone", text)


class Show(Base):
    def test_a_person_sees_what_goes_and_what_was_used_since(self):
        a = self.file("alice/a", 70, b"x" * 2048)
        b = self.file("alice/b", 80)
        self.file("alice/live", 1)  # so each due file is its own line
        self.run_at(NOW)
        os.utime(b, (NOW + DAY, os.lstat(b).st_mtime))
        text, status = ss.show(Host(), self.root, "alice", NOW + DAY)
        self.assertEqual(status, 0)
        self.assertIn("1 due", text)
        self.assertIn("1 spared", text)
        self.assertRegex(text, r"goes \d{4}-\d\d-\d\d +2K +1  " + a)
        self.assertIn("spared (used", text)

    def test_nothing_due(self):
        text, _ = ss.show(Host(), self.root, "alice", NOW)
        self.assertIn("Nothing of yours", text)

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
        # people see their files through usage disk (show), not a command of this module
        with mock.patch("sys.stderr"):
            self.assertEqual(ss.main(["bogus", "args", "x", "y"]), 2)
            self.assertEqual(ss.main(["--root", self.root]), 2)

    def test_a_person_sees_their_files_and_a_long_list_is_cut(self):
        for n in range(3):
            self.file(f"alice/a{n}", 70)
        self.file("alice/live", 1)  # so each due file is its own line
        self.run_at(NOW)
        text, status = ss.show(ss.Host(), self.root, "alice", NOW)
        self.assertEqual(status, 0)
        self.assertIn("alice/a0", text)
        short, _ = ss.show(ss.Host(), self.root, "alice", NOW, top=1)
        self.assertIn("3 listed", short)
        self.assertEqual(sum("alice/a" in line for line in short.splitlines()), 1)
        with open(os.path.join(self.root, "alice", ss.LIST_NAME), encoding="utf-8") as f:
            files, _, first = ss.summarize_list(f)
        self.assertEqual(files, 3)
        self.assertTrue(first)

    def test_config_is_checked(self):
        path = os.path.join(self.tmp.name, "c.json")
        Path(path).write_text(json.dumps({**self.cfg, "stale_days": 0}))
        with self.assertRaises(ss.config.ConfigError):
            ss.load_config(path)
        Path(path).write_text(json.dumps(self.cfg))
        self.assertEqual(ss.load_config(path)["grace_days"], 14)


if __name__ == "__main__":
    unittest.main()
