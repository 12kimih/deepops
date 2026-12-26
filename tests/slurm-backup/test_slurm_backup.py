"""cluster_tools.slurm_backup: retention, metrics, and full runs against stub tools; with
cluster_tools.ldap_backup, which delivers through it, at one destination."""

import gzip
import json
import os
import random
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import zlib
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from sandbox_path import sandbox_path  # noqa: E402

# What slurm_backup runs besides the database clients the tests fake.
TOOLS = ("sh", "bash", "gzip", "cat", "ls", "rm", "mkdir", "mv", "sha256sum", "timeout", "sleep")

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles" / "cluster_tools_lib" / "files"))
from cluster_tools import ldap_backup as lb  # noqa: E402
from cluster_tools import prom  # noqa: E402
from cluster_tools import slurm_backup as sb  # noqa: E402


class Pure(unittest.TestCase):
    def test_to_remove_keeps_the_newest(self):
        names = ["2026-11-01", "2026-11-03", "2026-11-02", "notes", "2026-10-31"]
        self.assertEqual(sb.to_remove(names, 2), ["2026-10-31", "2026-11-01"])
        self.assertEqual(sb.to_remove(names, 10), [])

    def test_to_remove_takes_partial_sets_left_by_an_interrupted_run(self):
        names = ["2026-11-02", ".2026-11-01.partial", "2026-11-03"]
        self.assertEqual(sb.to_remove(names, 5), [".2026-11-01.partial"])

    def test_problems_in_a_configuration(self):
        good = {
            "database": "d",
            "state_dir": "/s",
            "metrics_file": "/m",
            "textfile_dir": "/t",
            "textfile": "x.prom",
            "work_dir": "/w",
            "destinations": [{"path": "/a"}, {"path": "/b", "daily": 3, "weekly": 1}],
        }
        self.assertEqual(sb.problems_in(good), [])
        for change, word in (
            ({"destinations": []}, "no destinations"),
            ({"destinations": [{"path": "/a", "daily": 0}]}, "daily"),
            ({"destinations": [{"path": "/a", "weekly": True}]}, "weekly"),
            ({"destinations": [{"path": "a"}]}, "absolute"),
            ({"destinations": [{"path": "/a"}, {"path": "/a"}]}, "twice"),
            ({"weekly_day": 8}, "weekly_day"),
            ({"work_dir": ""}, "work_dir"),
        ):
            with self.subTest(change=change):
                self.assertIn(word, " ".join(sb.problems_in({**good, **change})))

    def test_series_of_removed_destinations_are_stale(self):
        self.assertTrue(sb.stale(sb.series("last_status", destination="/old"), {"/a"}))
        self.assertFalse(sb.stale(sb.series("last_status", destination="/a"), {"/a"}))
        self.assertFalse(sb.stale(sb.series("restore_test_status"), {"/a"}))

    def test_metrics_lines(self):
        values = {sb.series("last_status", destination="/b"): 1, sb.series("last_run_timestamp_seconds"): 5}
        text = prom.render(values)
        self.assertEqual(
            text,
            'slurm_backup_last_run_timestamp_seconds{} 5\nslurm_backup_last_status{destination="/b"} 1\n',
        )
        self.assertEqual(prom.parse(text), {k: str(v) for k, v in values.items()})


def replace(made, name, data):
    """The file NAME of the set at MADE as DATA, its checksum that of DATA: damaged before it
    was summed (a full disk, a program killed), so the checksums say nothing."""
    sums = made / sb.SUMS_FILE
    was = sb.sha256(made / name)
    (made / name).write_bytes(data)
    sums.write_text(sums.read_text().replace(was, sb.sha256(made / name)))


def cut_short(made, name):
    whole = (made / name).read_bytes()
    replace(made, name, whole[: len(whole) // 2])


class Controller(unittest.TestCase):
    """A controller with stub tools and two destinations; no tests of its own."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        bin_dir = base / "bin"
        bin_dir.mkdir()
        dump = bin_dir / "mariadb-dump"
        dump.write_text("#!/bin/sh\necho 'CREATE TABLE t (i int);'\n")
        dump.chmod(dump.stat().st_mode | stat.S_IEXEC)
        client = bin_dir / "mariadb"  # a lone server: wsrep_on is not ON
        client.write_text("#!/bin/sh\n")
        client.chmod(client.stat().st_mode | stat.S_IEXEC)
        state = base / "slurmctld"
        state.mkdir()
        (state / "job_state").write_text("jobs")
        key = base / "munge.key"
        key.write_bytes(b"k" * 32)
        self.cfg = {
            "database": "slurm_acct_db",
            "state_dir": str(state),
            "munge_key": str(key),
            "weekly_day": 7,
            "textfile_dir": str(base / "prom"),
            "textfile": "slurm-backup.prom",
            "metrics_file": str(base / "state" / "slurm-backup.prom"),
            "work_dir": str(base / "state"),
            "destinations": [
                {"path": str(base / "primary"), "munge_key": True, "daily": 2},
                {"path": str(base / "secondary")},
            ],
        }
        self.base = base
        # The fake dump and the programs the tool runs, never the host's database client
        # (the controller runs the accounting database): tests/lib/sandbox_path.py.
        self.env = mock.patch.dict(os.environ, {"PATH": sandbox_path(bin_dir, TOOLS)})
        self.env.start()
        self.addCleanup(self.env.stop)

    def run_on(self, day, weekday):
        fake = mock.MagicMock(wraps=sb.dt.datetime)
        fake.now.return_value = sb.dt.datetime.strptime(day, "%Y-%m-%d")
        with mock.patch.object(sb.dt, "datetime", fake):
            return sb.backup(self.cfg)


class Mounts(unittest.TestCase):
    FSTAB = "# srv:/old /old nfs\nUUID=1 / ext4\nUUID=2 /home ext4\nsrv:/s /scratch nfs rw 0 0\nUUID=3 none swap\n"
    TABLE = "1 0 8:1 / / rw - ext4 /dev/sda1 rw\n2 1 8:2 / /home rw - ext4 /dev/sda2 rw\n"

    def ask(self, path, table=TABLE, text=FSTAB):
        # What mounted() ran for PATH, the mount TABLE the same before and after, the
        # host's fstab holding TEXT (None: it has no fstab).
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(sb.proc, "run") as run:
            run.return_value.stdout = "scratch.mount\n"
            fstab = Path(tmp) / "fstab"
            if text is not None:
                fstab.write_text(text)
            try:
                sb.mounted(path, 5, str(fstab), table)
            finally:
                self.ran = [c.args[0] for c in run.call_args_list]
        return self.ran

    def test_the_mount_a_path_is_kept_on(self):
        for path, point in (("/scratch/.b", "/scratch"), ("/scratches", None), ("/old/x", None), ("/", None)):
            with self.subTest(path=path):
                self.assertEqual(sb.mount_point(path, self.FSTAB), point)

    def test_a_mounted_destination_and_one_of_the_root_disk_start_nothing(self):
        self.assertEqual(self.ask("/home/.b") + self.ask("/srv/b"), [])

    def test_a_host_without_an_fstab_has_no_mount_to_wait_for(self):
        self.assertEqual(self.ask("/scratch/.b", text=None), [])

    def test_one_not_mounted_is_mounted_or_refused(self):
        with self.assertRaisesRegex(RuntimeError, "/scratch is not mounted"):
            self.ask("/scratch/.b")
        self.assertEqual(self.ran[-1], ["systemctl", "start", "scratch.mount"])


class Backup(Controller):
    def test_a_destination_whose_file_server_is_off_costs_its_own_copy_alone(self):
        def mounted(path, timeout):
            if path.endswith("secondary"):
                raise RuntimeError(f"{path} is not mounted")

        with mock.patch.object(sb, "mounted", mounted):
            self.assertEqual(self.run_on("2026-11-21", 6), 1)
        self.assertTrue((self.base / "primary" / "slurm" / "daily" / "2026-11-21").is_dir())
        self.assertFalse((self.base / "secondary").exists())

    def test_a_run_writes_both_destinations_with_checksums(self):
        self.assertEqual(self.run_on("2026-11-21", 6), 0)
        primary = self.base / "primary" / "slurm" / "daily" / "2026-11-21"
        secondary = self.base / "secondary" / "slurm" / "daily" / "2026-11-21"
        self.assertEqual(
            sorted(os.listdir(primary)), sorted([sb.DB_FILE, sb.STATE_FILE, sb.MUNGE_FILE, sb.SUMS_FILE])
        )
        self.assertNotIn(sb.MUNGE_FILE, os.listdir(secondary))
        self.assertNotIn(sb.MUNGE_FILE, (secondary / sb.SUMS_FILE).read_text())
        with gzip.open(primary / sb.DB_FILE) as f:
            self.assertIn(b"CREATE TABLE", f.read())
        for line in (primary / sb.SUMS_FILE).read_text().splitlines():
            digest, name = line.split()
            self.assertEqual(sb.sha256(primary / name), digest)
        self.assertEqual(oct((primary / sb.MUNGE_FILE).stat().st_mode & 0o777), "0o600")
        prom = (self.base / "prom" / "slurm-backup.prom").read_text()
        self.assertIn(f'slurm_backup_last_status{{destination="{self.base / "secondary"}"}} 1', prom)

    def test_a_controller_without_the_database_backs_up_its_state_alone(self):
        """Each Slurm cluster of one shared slurmdbd backs up its own controller; only the
        DbdHost dumps the database (roles/slurm_backup tasks/present.yml)."""
        os.remove(self.base / "bin" / "mariadb-dump")  # it is never run
        self.cfg["database"] = ""
        self.assertEqual(sb.problems_in(self.cfg), [])
        self.assertEqual(self.run_on("2026-11-21", 6), 0)
        primary = self.base / "primary" / "slurm" / "daily" / "2026-11-21"
        self.assertEqual(sorted(os.listdir(primary)), sorted([sb.STATE_FILE, sb.MUNGE_FILE, sb.SUMS_FILE]))
        self.assertEqual(sb.required(self.cfg), (sb.STATE_FILE,))
        self.assertEqual(sb.restore_test(self.cfg), 0)
        prom = (self.base / "prom" / "slurm-backup.prom").read_text()
        self.assertIn("slurm_backup_restore_test_status{} 1", prom)

    def test_the_directories_named_go_in_one_archive(self):
        ledger = self.base / "energy-ledger"
        (ledger / "days").mkdir(parents=True)
        (ledger / "days" / "2026-11-20.json").write_text("{}")
        self.cfg["dirs"] = [str(ledger), str(self.base / "absent")]
        self.assertEqual(self.run_on("2026-11-21", 6), 0)
        primary = self.base / "primary" / "slurm" / "daily" / "2026-11-21"
        with tarfile.open(primary / sb.DIRS_FILE) as tar:
            self.assertIn("energy-ledger/days/2026-11-20.json", tar.getnames())
        self.assertIn(sb.DIRS_FILE, (primary / sb.SUMS_FILE).read_text())
        self.assertEqual(
            sb.problems_in({**self.cfg, "dirs": ["relative"]})[-1:], ["dirs must be absolute paths"]
        )

    def test_the_weeks_set_is_due_from_the_weekly_day_until_one_is_made(self):
        day = sb.dt.datetime(2026, 11, 25, 3)  # a Wednesday
        self.assertEqual([sb.weekly_since(day, d) for d in (3, 7, 1, 4)],
                         ["2026-11-25", "2026-11-22", "2026-11-23", "2026-11-19"])  # fmt: skip

    def test_weekly_copy_and_retention(self):
        for day in ("2026-11-20", "2026-11-21", "2026-11-22"):  # 22nd is a Sunday
            self.run_on(day, 0)
        self.assertEqual(
            sorted(os.listdir(self.base / "primary" / "slurm" / "daily")), ["2026-11-21", "2026-11-22"]
        )
        self.assertEqual(os.listdir(self.base / "primary" / "slurm" / "weekly"), ["2026-11-22"])
        self.assertEqual(len(os.listdir(self.base / "secondary" / "slurm" / "daily")), 3)
        for day in ("2026-11-28", "2026-12-01", "2026-12-02"):  # down on Sunday the 29th
            self.run_on(day, 0)
        self.assertIn("2026-12-01", os.listdir(self.base / "secondary" / "slurm" / "weekly"))
        self.assertNotIn(
            "2026-12-02", os.listdir(self.base / "secondary" / "slurm" / "weekly"), "once a week"
        )

    def prom(self):
        return (self.base / "prom" / "slurm-backup.prom").read_text()

    def test_failed_dump_fails_every_destination_and_is_reported(self):
        (self.base / "bin" / "mariadb-dump").write_text("#!/bin/sh\necho partial; exit 3\n")
        self.assertEqual(self.run_on("2026-11-21", 6), 1)
        for dest in ("primary", "secondary"):
            self.assertIn(f'slurm_backup_last_status{{destination="{self.base / dest}"}} 0', self.prom())
            self.assertFalse((self.base / dest / "slurm" / "daily").exists())
        self.assertIn("slurm_backup_last_run_timestamp_seconds", self.prom())

    def test_the_dump_waits_for_a_server_that_catches_up(self):
        """2026-12-24: a host of a Galera cluster booted, its missed backup ran at once, and
        the dump was refused ("WSREP has not yet prepared node", 1047) seconds before the
        server was in step. One cut off for good fails the dump, and says why."""
        waiting = (
            "wsrep_cluster_status\tnon-Primary\nwsrep_local_state_comment\tInitialized\nwsrep_ready\tOFF\n"
        )
        clustered = "wsrep_on\tON\n"
        answers, slept = [clustered, waiting, waiting, "wsrep_ready\tON\n"], []
        with mock.patch.object(sb, "mysql", lambda sql, timeout: answers.pop(0)):
            sb.await_database(5, sleep=slept.append, clock=lambda: 0)
        self.assertEqual((answers, slept), ([], [sb.READY_EVERY] * 2))
        clock = iter([0, 0, sb.READY_WAIT])
        with mock.patch.object(
            sb, "mysql", lambda sql, timeout: clustered if "VARIABLES" in sql else waiting
        ):
            with self.assertRaisesRegex(RuntimeError, "not in step .*non-Primary, Initialized"):
                sb.await_database(5, sleep=slept.append, clock=lambda: next(clock))

    def test_a_lone_server_is_not_waited_for_whatever_its_wsrep_status_says(self):
        """A lone MariaDB 12.3 reports wsrep_ready OFF and Disconnected (2026-12-25)."""
        alone = "wsrep_cluster_status\tDisconnected\nwsrep_ready\tOFF\n"
        for setting in ("wsrep_on\tOFF\n", ""):
            with mock.patch.object(
                sb, "mysql", lambda sql, timeout, on=setting: on if "VARIABLES" in sql else alone
            ):
                sb.await_database(5, sleep=self.fail, clock=lambda: 0)

    def test_a_state_file_replaced_during_the_archive_is_skipped(self):
        real = sb.os.fwalk

        def walk(root, onerror):
            for dirpath, dirnames, filenames, there in real(root, onerror=onerror):
                yield dirpath, dirnames, [*filenames, "job_state.new"], there  # renamed away since

        with mock.patch.object(sb.os, "fwalk", walk):
            self.assertEqual(self.run_on("2026-11-21", 6), 0)

    def archived(self, day="2026-11-21"):
        with tarfile.open(self.base / "primary" / "slurm" / "daily" / day / sb.STATE_FILE) as tar:
            return {m.name: tar.extractfile(m).read() if m.isreg() else m.type for m in tar.getmembers()}

    def test_a_state_file_replaced_while_it_is_archived_is_whole(self):
        """It was described, then opened: slurmctld's rename in between left the new file cut
        to the old one's size, which nothing said, or failed the whole backup."""
        state = self.base / "slurmctld" / "job_state"
        for old, new in (("jobs", "more of the jobs"), ("more of the jobs", "jobs")):
            state.write_text(old)
            real = tarfile.TarFile.gettarinfo

            def gettarinfo(tar, *args, new=new, **kwargs):
                info = real(tar, *args, **kwargs)
                if info.name.endswith("job_state"):
                    state.with_name("job_state.new").write_text(new)
                    state.with_name("job_state.new").rename(state)
                return info

            with self.subTest(old=old), mock.patch.object(tarfile.TarFile, "gettarinfo", gettarinfo):
                self.assertEqual(self.run_on("2026-11-21", 6), 0)
                self.assertEqual(self.archived()["slurmctld/job_state"], old.encode())

    def test_a_link_in_the_state_directory_is_never_followed(self):
        """Its account could have root archive any file: a link put there after the look."""
        secret, state = self.base / "secret", self.base / "slurmctld" / "job_state"
        secret.write_text("root's own")
        real = os.open

        def swapped(path, flags, *args, **kwargs):
            if path == "job_state" and not state.is_symlink():
                state.unlink()
                state.symlink_to(secret)
            return real(path, flags, *args, **kwargs)

        with mock.patch.object(sb.os, "open", swapped):
            self.assertEqual(self.run_on("2026-11-21", 6), 0)
        self.assertEqual(self.archived()["slurmctld/job_state"], tarfile.SYMTYPE)

    def test_every_kind_of_entry_is_archived_as_tar_describes_it(self):
        state = self.base / "slurmctld"
        (state / "hash.0").mkdir()
        (state / "hash.0" / "job.7").write_text("script")
        (state / "link").symlink_to("job_state")
        os.link(state / "job_state", state / "job_state.old")
        os.mkfifo(state / "pipe")
        with socket.socket(socket.AF_UNIX) as s:
            s.bind(str(state / "socket"))
        members = {}
        for how in ("ours", "tar's"):
            with tarfile.open(self.base / "x.tar", "w") as tar:
                sb.add_tree(tar, state) if how == "ours" else tar.add(state, arcname=state.name)
            with tarfile.open(self.base / "x.tar") as tar:
                members[how] = {
                    m.name: (m.type, m.mode, m.uid, m.uname, m.size, m.mtime, m.linkname) for m in tar
                }
        self.assertEqual(members["ours"], members["tar's"])
        self.assertEqual(len(members["ours"]), 7)

    def test_a_state_directory_that_is_a_link_is_archived_with_all_in_it(self):
        kept, state = self.base / "elsewhere", self.base / "slurmctld"
        state.rename(kept)
        state.symlink_to(kept)
        self.assertEqual(self.run_on("2026-11-21", 6), 0)
        self.assertEqual(self.archived(), {"slurmctld": tarfile.SYMTYPE, "slurmctld/job_state": b"jobs"})

    def test_a_link_on_a_share_is_followed_there_too(self):
        """The mount table says where a path enters a share, not where a link there leads: the
        state directory of a link on it was archived empty, and the backup counted as whole."""
        share, table = self.base / "share", sb.shares.table()
        (share / "state-1").mkdir(parents=True)
        (share / "state-1/job_state").write_text("shared")
        (share / "current").symlink_to("state-1")
        served = [(str(share), "nfs4"), *table]
        with mock.patch.object(sb.shares, "table", lambda text=None: served):
            self.assertTrue(sb.shares.at(share / "current")["network"])
            for state in (share / "current", self.base / "spool"):
                if state.name == "spool":
                    state.symlink_to(share / "current")
                with self.subTest(state.name), tarfile.open(self.base / "x.tar", "w") as tar:
                    sb.add_tree(tar, state)
                with tarfile.open(self.base / "x.tar") as tar:
                    self.assertIn(f"{state.name}/job_state", tar.getnames())

    def left(self):
        return [n for n in os.listdir(self.base / "state") if n.startswith(sb.WORKSPACES)]

    def test_what_a_killed_run_left_goes_at_the_next(self):
        """Each run killed or cut off by a reboot left a whole dump in work_dir, for ever."""
        for command in sb.WORKSPACES:
            (self.base / "state" / f"{command}abc").mkdir(parents=True)
            (self.base / "state" / f"{command}abc" / sb.DB_FILE).write_text("a dump")
        self.assertEqual(self.run_on("2026-11-21", 6), 0)
        self.assertEqual(self.left(), [])

    def test_a_stopped_run_leaves_no_dump(self):
        dump, begun = self.base / "bin" / "mariadb-dump", self.base / "begun"
        dump.write_text(f"#!/bin/sh\necho a dump\n: >{begun}\nexec sleep 60\n")
        config = self.base / "config.json"
        config.write_text(json.dumps(self.cfg | {"step_timeout": 100}))
        run = subprocess.Popen(
            [sys.executable, "-B", "-m", "cluster_tools.slurm_backup", "backup", str(config)],
            env={**os.environ, "PYTHONPATH": str(ROOT / "roles/cluster_tools_lib/files")},
        )
        for _ in range(600):
            if begun.exists():
                break
            time.sleep(0.05)
        self.assertEqual(len(self.left()), 1)
        run.terminate()
        self.assertEqual(run.wait(timeout=30), -signal.SIGTERM, "as a program that catches nothing")
        self.assertEqual(self.left(), [])

    def test_a_directory_that_cannot_be_read_fails_the_backup(self):
        """os.walk leaves one out without a word: the set lacked it and was reported whole."""
        kept = self.base / "slurmctld" / "hash.1"
        kept.mkdir()
        (kept / "job.7").write_text("script")
        real = os.open

        def opened(path, flags, *args, **kwargs):
            if path == "hash.1":
                raise error
            return real(path, flags, *args, **kwargs)

        with mock.patch.object(sb.os, "open", opened):
            error = PermissionError(13, "Permission denied", str(kept))
            self.assertEqual(self.run_on("2026-11-21", 6), 1)
            self.assertNotIn("2026-11-21", self.sets())
            error = FileNotFoundError(2, "No such file or directory", str(kept))  # removed since
            self.assertEqual(self.run_on("2026-11-22", 7), 0)
        self.assertIn("2026-11-22", self.sets())

    def sets(self):
        daily = self.base / "primary" / "slurm" / "daily"
        return os.listdir(daily) if daily.exists() else []

    def test_an_archive_cut_short_before_its_checksum_fails_the_restore_test_and_is_reported(self):
        """gzip says so with EOFError, which ended the run in a traceback, the last test's
        success still in the metrics."""
        (self.base / "slurmctld" / "hash.1").write_bytes(random.Random(3).randbytes(1 << 18))
        self.run_on("2026-11-21", 6)
        cut_short(self.base / "primary" / "slurm" / "daily" / "2026-11-21", sb.STATE_FILE)
        self.assertEqual(sb.restore_test(self.cfg), 1)
        self.assertIn("slurm_backup_restore_test_status{} 0", self.prom())

    def test_an_archive_damaged_inside_fails_the_restore_test(self):
        """Its names were listed and nothing else of it read: a state nobody could restore had
        passed every month."""
        extra = self.base / "ledger"
        extra.mkdir()
        (extra / "day.json").write_text("x " * 3000 + "end")
        (self.base / "slurmctld" / "job_state").write_text("jobs and nodes " * 9000)
        self.cfg["dirs"] = [str(extra)]
        self.run_on("2026-11-21", 6)
        made = self.base / "primary" / "slurm" / "daily" / "2026-11-21"
        for name in (sb.STATE_FILE, sb.DIRS_FILE):
            whole = (made / name).read_bytes()
            for at in (len(whole) // 2, len(whole) - 6):  # in what it holds, and in its checksum
                with self.subTest(name=name, at=at):
                    replace(made, name, whole[:at] + bytes([whole[at] ^ 0x55]) + whole[at + 1 :])
                    self.assertEqual(sb.restore_test(self.cfg), 1)
            replace(made, name, whole)
        problems = sb.fetch_newest(self.cfg["destinations"][0], self.base, 60, sb.PRODUCER)[1]
        self.assertEqual(problems, [], "whole again")

    def test_a_set_appears_only_when_complete(self):
        stale = self.base / "primary" / "slurm" / "daily" / ".2026-11-20.partial"
        stale.mkdir(parents=True)
        real = sb.run_as

        def run_as(owner, argv, timeout, **kwargs):
            if argv[0] == "mv":
                raise sb.proc.CalledProcessError(1, argv)
            return real(owner, argv, timeout, **kwargs)

        with mock.patch.object(sb, "run_as", run_as):
            self.assertEqual(self.run_on("2026-11-21", 6), 1)
        self.assertNotIn("2026-11-21", os.listdir(self.base / "primary" / "slurm" / "daily"))
        self.assertEqual(self.run_on("2026-11-21", 6), 0)
        self.assertEqual(os.listdir(self.base / "primary" / "slurm" / "daily"), ["2026-11-21"])

    def test_a_removed_destination_loses_its_series(self):
        self.run_on("2026-11-21", 6)
        self.cfg["destinations"] = self.cfg["destinations"][:1]
        self.run_on("2026-11-22", 7)
        self.assertNotIn(str(self.base / "secondary"), self.prom())
        self.assertIn(str(self.base / "primary"), self.prom())

    def test_restore_test_without_a_backup_is_reported(self):
        self.assertEqual(sb.restore_test(self.cfg), 1)
        self.assertIn("slurm_backup_restore_test_status{} 0", self.prom())

    def test_restore_test_of_a_set_without_checksums_is_reported(self):
        self.run_on("2026-11-21", 6)
        (self.base / "primary" / "slurm" / "daily" / "2026-11-21" / sb.SUMS_FILE).unlink()
        self.assertEqual(sb.restore_test(self.cfg), 1)
        self.assertIn("slurm_backup_restore_test_status{} 0", self.prom())

    def test_fetch_checks_every_file_and_trusts_no_path(self):
        self.run_on("2026-11-21", 6)
        into = self.base / "fetched"
        into.mkdir()
        newest, problems = sb.fetch_newest(self.cfg["destinations"][0], into, 60, sb.PRODUCER)
        self.assertEqual((newest.name, problems), ("2026-11-21", []))
        sums = self.base / "primary" / "slurm" / "daily" / "2026-11-21" / sb.SUMS_FILE
        sums.write_text(sums.read_text() + "0" * 64 + "  ../outside\n")
        _, problems = sb.fetch_newest(self.cfg["destinations"][0], into, 60, sb.PRODUCER)
        self.assertIn("unexpected entry", " ".join(problems))
        self.assertFalse((self.base / "outside").exists())

    def test_a_malformed_checksum_line_is_a_problem_not_a_crash(self):
        self.run_on("2026-11-21", 6)
        sums = self.base / "primary" / "slurm" / "daily" / "2026-11-21" / sb.SUMS_FILE
        sums.write_text(sums.read_text() + "garbage\n")
        _, problems = sb.fetch_newest(self.cfg["destinations"][0], self.base, 60, sb.PRODUCER)
        self.assertIn("malformed line", " ".join(problems))
        self.assertEqual(sb.restore_test(self.cfg), 1)
        self.assertIn("slurm_backup_restore_test_status{} 0", self.prom())

    def test_a_hung_destination_fails_alone_and_is_reported(self):
        real = sb.run_as

        def run_as(owner, argv, timeout, **kwargs):
            if str(self.base / "secondary") in " ".join(argv):
                raise sb.proc.TimeoutExpired(argv, timeout)
            return real(owner, argv, timeout, **kwargs)

        with mock.patch.object(sb, "run_as", run_as):
            self.assertEqual(self.run_on("2026-11-21", 6), 1)
        prom_text = (self.base / "prom" / "slurm-backup.prom").read_text()
        self.assertIn(f'slurm_backup_last_status{{destination="{self.base / "secondary"}"}} 0', prom_text)
        self.assertIn(f'slurm_backup_last_status{{destination="{self.base / "primary"}"}} 1', prom_text)

    def test_metrics_survive_a_lost_textfile_dir(self):
        self.run_on("2026-11-21", 6)
        published = self.base / "prom" / "slurm-backup.prom"
        published.unlink()  # a reboot empties the tmpfs textfile directory
        self.assertEqual(sb.publish(self.cfg), 0)
        self.assertIn("slurm_backup_last_success_timestamp_seconds", published.read_text())

    def test_publish_dates_every_destination_and_the_restore_test_before_their_first_run(self):
        # Nothing has run: these times are what the staleness alerts count from.
        self.assertEqual(sb.publish(self.cfg), 0)
        text = (self.base / "prom" / "slurm-backup.prom").read_text()
        for dest in self.cfg["destinations"]:
            self.assertIn(
                f'slurm_backup_destination_configured_timestamp_seconds{{destination="{dest["path"]}"}}', text
            )
        self.assertIn("slurm_backup_restore_test_configured_timestamp_seconds{}", text)
        self.assertNotIn("last_status", text)

    def test_the_configured_times_are_kept_and_a_new_destination_gets_its_own(self):
        self.run_on("2026-11-20", 5)
        first = sb.parse((self.base / "state" / "slurm-backup.prom").read_text())
        self.cfg["destinations"].append({"path": str(self.base / "third")})
        self.run_on("2026-11-22", 0)
        later = sb.parse((self.base / "prom" / "slurm-backup.prom").read_text())
        for k, v in first.items():
            if "configured" in k[0]:
                self.assertEqual(later[k], v)
        third = sb.series("destination_configured_timestamp_seconds", destination=str(self.base / "third"))
        self.assertEqual(int(later[third]), int(sb.dt.datetime(2026, 11, 22).timestamp()))


class Producers(Controller):
    """The Slurm controller's and the directory's backups (cluster_tools.ldap_backup, on
    this code) given one destination keep both: each producer has its own folder there.
    Before, the later run replaced the earlier one's set of that day (rm -rf
    <path>/daily/<day>, then mv) and each pruned the other's."""

    def setUp(self):
        super().setUp()
        slapcat = self.base / "bin" / "slapcat"
        slapcat.write_text('#!/bin/sh\necho "dn: n$2"\n')
        slapcat.chmod(slapcat.stat().st_mode | stat.S_IEXEC)
        self.ldap = {"weekly_day": 7, "textfile_dir": str(self.base / "prom"), "textfile": "ldap-backup.prom",
                     "work_dir": str(self.base / "ldap-state"),
                     "metrics_file": str(self.base / "ldap-state" / "ldap-backup.prom"), "step_timeout": 60,
                     "suffix": "dc=example", "destinations": [{"path": str(self.base / "primary"), "daily": 2}]}  # fmt: skip

    def ldap_on(self, day):
        fake = mock.MagicMock(wraps=lb.dt.datetime)
        fake.now.return_value = lb.dt.datetime.strptime(day, "%Y-%m-%d")
        with mock.patch.object(lb.dt, "datetime", fake):
            return lb.backup(self.ldap)

    def sets(self, producer, kind="daily"):
        return sorted(os.listdir(self.base / "primary" / producer / kind))

    def test_both_producers_keep_their_sets_at_one_destination(self):
        for day in ("2026-11-20", "2026-11-21", "2026-11-22"):
            self.assertEqual(self.ldap_on(day), 0)
            self.assertEqual(self.run_on(day, 0), 0)
        self.assertEqual(self.sets("ldap"), ["2026-11-21", "2026-11-22"])
        self.assertEqual(self.sets("slurm"), ["2026-11-21", "2026-11-22"])
        newest = self.base / "primary" / "ldap" / "daily" / "2026-11-22"
        self.assertEqual(sorted(os.listdir(newest)), sorted([*lb.DUMPS, sb.SUMS_FILE]))
        self.assertEqual(self.sets("ldap", "weekly"), ["2026-11-22"])
        into = self.base / "fetched"
        for producer, required, allowed in (
            (lb.PRODUCER, lb.DUMPS, lb.DUMPS),
            (sb.PRODUCER, (sb.DB_FILE,), sb.FILES),
        ):
            with self.subTest(producer=producer):
                shutil.rmtree(into, ignore_errors=True)
                into.mkdir()
                found, problems = sb.fetch_newest(
                    self.ldap["destinations"][0], into, 60, producer, required, allowed
                )
                self.assertEqual(
                    (found.parent.parent.name, found.name, problems), (producer, "2026-11-22", [])
                )

    def test_a_damaged_dump_of_the_directory_fails_its_restore_test_and_is_reported(self):
        made = self.base / "primary" / "ldap" / "daily" / "2026-11-21"
        whole = gzip.compress(b"dn: n0\n" * 100)
        for error, data in ((EOFError, whole[:-12]), (zlib.error, whole[:10] + b"\xff" * 20),
                            (gzip.BadGzipFile, b"dn: n0\n")):  # fmt: skip
            with self.subTest(error=error.__name__):
                self.ldap_on("2026-11-21")
                replace(made, lb.DUMPS[0], data)
                with self.assertRaises(error):
                    gzip.decompress(data)
                self.assertEqual(lb.restore_test(self.ldap), 1)
                text = (self.base / "prom" / "ldap-backup.prom").read_text()
                self.assertIn("ldap_backup_restore_test_status{} 0", text)

    def earlier(self, kind, name, files):
        """A set where every producer wrote before each had its own folder."""
        where = self.base / "primary" / kind / name
        where.mkdir(parents=True)
        for f in files:
            (where / f).write_text(f)
        (where / sb.SUMS_FILE).write_text("".join(f"{sb.sha256(where / f)}  {f}\n" for f in files))
        return where

    def test_sets_from_before_the_folders_move_into_their_producers(self):
        self.earlier("daily", "2026-11-19", [sb.DB_FILE, sb.STATE_FILE])
        self.earlier("daily", "2026-11-18", lb.DUMPS)
        self.earlier("weekly", "2026-11-15", [sb.DB_FILE, sb.STATE_FILE, sb.MUNGE_FILE])
        self.earlier("daily", ".2026-11-17.partial", [sb.DB_FILE])
        into = self.base / "fetched"
        into.mkdir()
        # The restore test before the first backup since finds the sets made before.
        found, problems = sb.fetch_newest(self.cfg["destinations"][0], into, 60, sb.PRODUCER)
        self.assertEqual((found, problems), (self.base / "primary" / "slurm" / "daily" / "2026-11-19", []))
        self.assertEqual(os.listdir(self.base / "primary" / "daily"), ["2026-11-18"], "the directory's stay")
        self.assertFalse((self.base / "primary" / "weekly").exists(), "emptied, gone")
        self.assertEqual(self.sets("slurm", "weekly"), ["2026-11-15"])
        self.assertEqual(self.run_on("2026-11-21", 6), 0)
        self.assertEqual(self.sets("slurm"), ["2026-11-19", "2026-11-21"], "pruned with the moved ones")
        self.assertEqual(self.ldap_on("2026-11-21"), 0)
        self.assertFalse((self.base / "primary" / "daily").exists())
        self.assertEqual(self.sets("ldap"), ["2026-11-18", "2026-11-21"])


class Main(unittest.TestCase):
    def test_usage(self):
        self.assertEqual(sb.main([]), 2)

    def test_a_bad_configuration_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "c.json"
            cfg.write_text(json.dumps({"destinations": [{"path": "/a", "daily": 0}]}))
            for command in ("check", "backup", "restore-test"):
                with self.subTest(command=command):
                    self.assertEqual(sb.main([command, str(cfg)]), 2)


if __name__ == "__main__":
    unittest.main()
