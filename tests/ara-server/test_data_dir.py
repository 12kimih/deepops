"""roles/ara_server keeps the run history on the deploy host's own disk: an existing
~/.ara/server is copied there once (sqlite's online backup), kept aside, and replaced by a
link, so every client goes on using the one path.

The database sat in the home, on disks every user's jobs read: under their 1 GB/s of
reads a checkpoint waited past every timeout and results went unrecorded (ARA 446-451,
2026-11-29). The tasks run here for real, unprivileged, against a throwaway home."""

import contextlib
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import in_tree  # noqa: E402
import unrecorded  # noqa: E402

adopt = in_tree.load("roles/ara_server/files/adopt_database.py")

PLAY = """
- hosts: localhost
  gather_facts: false
  tasks:
    - ansible.builtin.include_role:
        name: ara_server
        tasks_from: data_dir
"""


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
        self.home, self.data = Path(tmp.name, "home"), Path(tmp.name, "data")
        self.home.mkdir()
        self.data.mkdir()

    def test_a_copy_while_a_writer_holds_the_database_is_whole_and_checked(self):
        writer = history(self.home / adopt.NAME, 1000)  # open, as the server's is
        (self.home / "settings.yaml").write_text("BASE_DIR: x\n")
        self.assertEqual(adopt.adopt(self.home, self.data), "copied")
        writer.close()
        self.assertEqual(count(self.data / adopt.NAME), 1000)
        self.assertEqual((self.data / "settings.yaml").read_text(), "BASE_DIR: x\n")
        self.assertFalse((self.data / (adopt.NAME + ".partial")).exists())

    def test_a_database_already_there_is_never_overwritten(self):
        history(self.home / adopt.NAME, 5).close()
        history(self.data / adopt.NAME, 7).close()
        self.assertEqual(adopt.adopt(self.home, self.data), "kept")
        self.assertEqual(count(self.data / adopt.NAME), 7)

    def test_a_link_is_no_directory_of_its_own(self):
        link = self.home.with_name("link")
        link.symlink_to(self.data)
        with self.assertRaises(SystemExit):
            adopt.main(["adopt", str(link), str(self.data)])


class Play(unittest.TestCase):
    def play(self, home, data):
        (home.parent / "play.yml").write_text(PLAY)
        env = unrecorded.env(ANSIBLE_ROLES_PATH=str(ROOT / "roles"), HOME=str(home))
        return subprocess.run(
            [str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,", "-c", "local",
             str(home.parent / "play.yml"), "-e", "ansible_become=false",
             "-e", f"ara_server_user={os.environ.get('USER') or os.getlogin()}",
             "-e", f"ara_server_base_dir={home / '.ara' / 'server'}", "-e", f"ara_server_data_dir={data}",
             "-e", f"ara_server_venv={Path(sys.executable).parent.parent}"],
            capture_output=True, text=True, env=env, cwd=ROOT, timeout=unrecorded.TIMEOUT,
        )  # fmt: skip

    def test_the_history_moves_to_the_hosts_disk_and_the_path_follows(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, data = Path(tmp, "home"), Path(tmp, "var", "deepops-ara-x")
            base = home / ".ara" / "server"
            base.mkdir(parents=True)
            history(base / adopt.NAME, 42).close()
            done = self.play(home, data)
            self.assertEqual(done.returncode, 0, done.stdout[-3000:] + done.stderr[-2000:])
            self.assertTrue(
                base.is_symlink() and base.resolve() == data.resolve(), "~/.ara/server links there"
            )
            self.assertEqual(oct(data.stat().st_mode & 0o777), "0o700")
            self.assertEqual(count(base / adopt.NAME), 42, "read by the old path")
            kept = [p for p in (home / ".ara").iterdir() if p.name.startswith("server.moved-")]
            self.assertEqual(len(kept), 1, "the old directory is kept aside, not deleted")
            again = self.play(home, data)
            self.assertEqual(again.returncode, 0, again.stdout[-3000:])
            self.assertRegex(again.stdout, r"changed=0\b", "a second run changes nothing")

    def test_a_new_home_gets_the_link_and_an_empty_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, data = Path(tmp, "home"), Path(tmp, "var", "deepops-ara-x")
            home.mkdir()
            done = self.play(home, data)
            self.assertEqual(done.returncode, 0, done.stdout[-3000:])
            self.assertTrue((home / ".ara" / "server").is_symlink() and data.is_dir())


if __name__ == "__main__":
    unittest.main()
