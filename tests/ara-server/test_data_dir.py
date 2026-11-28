"""roles/ara_server keeps the run history on the deploy host's own disk, and ~/.ara/server, the
one path every client uses, links there. The unit makes it so before every start
(files/adopt_database.py, ExecStartPre), while the server is stopped.

The database sat in the home, on disks every user's jobs read: under their 1 GB/s of reads a
checkpoint waited past every timeout and results went unrecorded (ARA 446-451). The first
move was a playbook's own tasks, done while that playbook recorded through the running
server: results written after the copy were lost (ARA 453, 2026-11-29)."""

import contextlib
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402
from ansible_yaml import role_defaults  # noqa: E402

adopt = in_tree.load("roles/ara_server/files/adopt_database.py")
UNIT = (ROOT / "roles/ara_server/templates/deepops-ara.service.j2").read_text()


def count(path):
    with contextlib.closing(sqlite3.connect(path)) as db:
        return db.execute("SELECT count(*) FROM t").fetchone()[0]


def history(path, rows):
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE IF NOT EXISTS t (n INTEGER)")
    db.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(rows)])
    db.commit()
    return db


class Adopt(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dot, self.data = Path(tmp.name, "home", ".ara"), Path(tmp.name, "var", "deepops-ara-x")
        self.dot.mkdir(parents=True)
        self.data.mkdir(parents=True)
        self.link = self.dot / "server"

    def run_adopt(self):
        return adopt.adopt(self.link, self.data, now=0)

    def test_a_directory_of_its_own_moves_whole_and_the_path_follows(self):
        self.link.mkdir()
        history(self.link / adopt.NAME, 1000).close()
        (self.link / "settings.yaml").write_text("BASE_DIR: x\n")
        said = self.run_adopt()
        self.assertTrue(self.link.is_symlink() and self.link.resolve() == self.data.resolve())
        self.assertEqual(count(self.link / adopt.NAME), 1000, "read by the old path")
        self.assertEqual((self.data / "settings.yaml").read_text(), "BASE_DIR: x\n")
        aside = [p for p in self.dot.iterdir() if p.name.startswith("server.moved-")]
        self.assertEqual(len(aside), 1, "the old directory is kept aside, never deleted")
        self.assertEqual(count(aside[0] / adopt.NAME), 1000)
        self.assertFalse((self.data / (adopt.NAME + ".partial")).exists())
        self.assertTrue(any("copied" in s for s in said))
        self.assertEqual(self.run_adopt(), [f"{self.link} links {self.data}"], "a second start does nothing")

    def test_a_database_already_on_the_disk_is_never_overwritten(self):
        self.link.mkdir()
        history(self.link / adopt.NAME, 5).close()
        history(self.data / adopt.NAME, 7).close()
        self.run_adopt()
        self.assertEqual(count(self.data / adopt.NAME), 7)

    def test_a_new_home_gets_the_link(self):
        self.run_adopt()
        self.assertTrue(self.link.is_symlink() and self.link.resolve() == self.data.resolve())

    def test_another_layout_is_refused_and_left_as_it_is(self):
        other = self.dot / "elsewhere"
        other.mkdir()
        self.link.symlink_to(other)
        with self.assertRaises(SystemExit):
            self.run_adopt()
        self.assertEqual(self.link.resolve(), other.resolve())
        self.link.unlink()
        self.link.write_text("x")
        with self.assertRaises(SystemExit):
            self.run_adopt()

    def test_a_missing_directory_stops_the_start(self):
        with self.assertRaises(SystemExit):
            adopt.main(["adopt", str(self.link), str(self.data / "nope")])


class Unit(unittest.TestCase):
    def test_the_move_runs_before_each_start_while_nothing_records(self):
        self.assertIn(
            "ExecStartPre={{ ara_server_venv }}/bin/python -I {{ role_path }}/files/adopt_database.py "
            "{{ ara_server_base_dir }} {{ ara_server_data_dir }}",
            UNIT,
        )
        self.assertIn("ReadWritePaths=-{{ ara_server_base_dir | dirname }}", UNIT, "only where the link goes")

    def test_a_restart_returns_once_the_server_answers(self):
        self.assertIn("Type=notify", UNIT)

    def test_the_role_makes_the_directory_the_link_goes_in(self):
        tasks = (ROOT / "roles/ara_server/tasks/main.yml").read_text()
        self.assertIn('path: "{{ ara_server_base_dir | dirname }}"', tasks)
        self.assertTrue(role_defaults("ara_server")["ara_server_base_dir"].endswith("/.ara/server"))


if __name__ == "__main__":
    unittest.main()
