"""Tests for cluster_tools.files."""

import errno
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests/lib"))
import swaps  # noqa: E402
from cluster_tools import files  # noqa: E402
from cluster_tools.files import read_textfile, write_atomic, write_textfile  # noqa: E402


class WriteTests(unittest.TestCase):
    def test_atomic_replace_leaves_no_temporary_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "out.prom"
            path.write_text("old\n")
            write_atomic(str(path), "new\n")
            self.assertEqual(path.read_text(), "new\n")
            self.assertEqual([p.name for p in Path(d).iterdir()], ["out.prom"])
            self.assertEqual(path.stat().st_mode & 0o777, 0o644)
            write_atomic(str(path), "x", mode=0o600)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_an_error_names_the_file_asked_for(self):
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d) / "missing-dir" / "out.prom")
            with self.assertRaises(FileNotFoundError) as ctx:
                write_atomic(path, "x")
            self.assertEqual(ctx.exception.filename, path)
            os.mkdir(os.path.dirname(path))
            os.mkdir(path)  # a directory in its place: the last step fails, the rename
            with self.assertRaises(IsADirectoryError) as ctx:
                write_atomic(path, "x")
            self.assertEqual(
                (ctx.exception.filename, os.listdir(os.path.dirname(path))), (path, ["out.prom"])
            )


class Renames(unittest.TestCase):
    """rename_new replaces nothing; what a plain rename would do in its place is what it is for."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.a, self.b = str(self.dir / "a"), str(self.dir / "b")
        Path(self.a).write_text("mine")

    def test_a_name_that_is_there_keeps_what_it_has(self):
        Path(self.b).write_text("another's")
        with self.assertRaises(FileExistsError):
            files.rename_new(self.a, self.b)
        self.assertEqual((Path(self.a).read_text(), Path(self.b).read_text()), ("mine", "another's"))
        os.unlink(self.b)
        fd = os.open(self.dir, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        files.rename_new("a", "b", src_dir_fd=fd, dst_dir_fd=fd)
        self.assertEqual((os.path.exists(self.a), Path(self.b).read_text()), (False, "mine"))

    def test_without_such_a_rename_it_refuses_and_moves_nothing(self):
        def lacking(code):
            def call(*_):
                files.ctypes.set_errno(code)
                return -1

            return mock.Mock(renameat2=call)

        for libc in (mock.Mock(spec=[]), lacking(errno.EINVAL), lacking(errno.ENOSYS)):
            with mock.patch.object(files, "_libc", libc), self.assertRaises(OSError) as refused:
                files.rename_new(self.a, self.b)
            self.assertIn("no rename here that replaces nothing", refused.exception.strerror)
            self.assertEqual((os.path.exists(self.a), os.path.exists(self.b)), (True, False))

    def test_rename_seen_replaces_nothing_there_nor_on_the_way_back(self):
        with files.held_open(self.a) as seen:
            Path(self.b).write_text("another's")
            with self.assertRaises(FileExistsError):
                files.rename_seen(self.a, self.b, seen)
            self.assertEqual(Path(self.b).read_text(), "another's")
            os.unlink(self.b)
            os.unlink(self.a)  # its name changes hands, and is taken once more meanwhile
            Path(self.a).write_text("a second one's")
            real = files.rename_new

            def busy(src, dst, *fds):
                real(src, dst, *fds)
                if src == self.a:
                    Path(self.a).write_text("a third one's")

            with mock.patch.object(files, "rename_new", busy), self.assertRaises(OSError) as kept:
                files.rename_seen(self.a, self.b, seen)
        self.assertIn("stays where it went", kept.exception.strerror)
        self.assertEqual(
            (Path(self.a).read_text(), Path(self.b).read_text()), ("a third one's", "a second one's")
        )


class Made(unittest.TestCase):
    """A directory or a link made where a person writes is given to them only as it was made."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.theirs, self.elsewhere = Path(tmp.name) / "theirs", Path(tmp.name) / "elsewhere"
        self.theirs.mkdir()
        self.elsewhere.mkdir()
        self.fd = os.open(self.theirs, os.O_RDONLY)
        self.addCleanup(os.close, self.fd)

    def in_its_place(self, *_):
        """What ELSEWHERE holds takes the name of what was just made."""
        os.rename(self.theirs / "new", self.theirs / "aside")
        os.rename(self.elsewhere / "x", self.theirs / "new")

    def test_what_is_made_is_given_with_its_mode(self):
        with swaps.given() as given:
            fd = files.made_directory("new", 7, 8, 0o750, dir_fd=self.fd)
        self.addCleanup(os.close, fd)
        st = (self.theirs / "new").stat()
        self.assertEqual((given, st.st_mode & 0o7777), ([st.st_ino], 0o750))
        with swaps.given() as given:
            files.made_link("/x/y", "link", 7, 8, dir_fd=self.fd)
        self.assertEqual(given, [os.lstat(self.theirs / "link").st_ino])
        with self.assertRaises(FileExistsError):
            files.made_directory("new", 7, 8, dir_fd=self.fd)

    def test_a_full_directory_in_its_place_keeps_its_owner_and_mode(self):
        (self.elsewhere / "x/inner").mkdir(parents=True)
        os.chmod(self.elsewhere / "x", 0o711)
        with swaps.given() as given, swaps.after("mkdir", self.in_its_place), self.assertRaises(OSError):
            files.made_directory("new", 7, 8, 0o750, dir_fd=self.fd)
        self.assertEqual((given, (self.theirs / "new").stat().st_mode & 0o777), ([], 0o711))

    def test_an_empty_directory_of_anothers_keeps_its_owner(self):
        (self.elsewhere / "x").mkdir()
        with (
            swaps.anothers(self.elsewhere / "x"),
            swaps.given() as given,
            swaps.after("mkdir", self.in_its_place),
            self.assertRaises(OSError),
        ):
            files.made_directory("new", 7, 8, dir_fd=self.fd)
        self.assertEqual(given, [])

    def test_what_is_put_in_a_links_place_keeps_its_owner(self):
        for what in ("file", "link elsewhere", "directory", "nothing"):
            with self.subTest(what):
                self.setUp()
                if what == "file":
                    (self.elsewhere / "x").write_text("mine")
                elif what == "directory":
                    (self.elsewhere / "x").mkdir()
                else:
                    os.symlink("/another/place", self.elsewhere / "x")

                def act(*args, what=what):
                    self.in_its_place(*args)
                    if what == "nothing":
                        os.unlink(self.theirs / "new")

                with swaps.given() as given, swaps.after("symlink", act):
                    files.made_link("/x/y", "new", 7, 8, dir_fd=self.fd)
                self.assertEqual(given, [])

    def test_a_link_is_given_itself_and_not_what_it_leads_to(self):
        (self.elsewhere / "x").write_text("mine")
        before = os.stat(self.elsewhere / "x").st_ctime_ns
        os.symlink(self.elsewhere / "x", self.theirs / "link")
        made = os.lstat(self.theirs / "link").st_ctime_ns
        fd = os.open(self.theirs / "link", os.O_PATH | os.O_NOFOLLOW)
        self.addCleanup(os.close, fd)
        while time.time_ns() < made + 20_000_000:
            time.sleep(0.01)
        files.give(fd, os.getuid(), -1)  # to itself: all an ordinary account may
        self.assertGreater(os.lstat(self.theirs / "link").st_ctime_ns, made)
        self.assertEqual(os.stat(self.elsewhere / "x").st_ctime_ns, before)


class Held(unittest.TestCase):
    def test_a_lock_root_makes_is_the_state_directorys_owners(self):
        """Or the runs of the account whose state it is could not open it."""
        with tempfile.TemporaryDirectory() as d, swaps.given() as given:
            owner = os.stat(d)
            with mock.patch.object(os, "geteuid", return_value=0), files.held(f"{d}/state", "x", 0) as holder:
                self.assertEqual(holder, "")
            self.assertEqual(given, [], "the same owner already")
            other = os.stat_result([*owner[:4], owner.st_uid + 1, *owner[5:10]])
            real = os.stat
            with (
                mock.patch.object(os, "geteuid", return_value=0),
                mock.patch.object(os, "stat", lambda p, **k: other if p == d else real(p, **k)),
                files.held(f"{d}/state", "x", 0),
            ):
                pass
            self.assertEqual(given, [real(f"{d}/state.lock").st_ino])


class TextfileTests(unittest.TestCase):
    """write_textfile writes the live textfile and its kept copy; read_textfile falls back
    to the copy when the live one is gone (after a boot, before roles/textfile_keep's
    restore)."""

    def test_both_written_directories_made(self):
        with tempfile.TemporaryDirectory() as d:
            live, kept = Path(d, "prom", "x.prom"), Path(d, "keep", "x.prom")
            write_textfile(str(live), "a 1\n", str(kept))
            self.assertEqual((live.read_text(), kept.read_text()), ("a 1\n", "a 1\n"))

    def test_without_a_copy_only_the_live_file(self):
        with tempfile.TemporaryDirectory() as d:
            live = Path(d, "x.prom")
            write_textfile(str(live), "a 1\n")
            self.assertEqual(sorted(p.name for p in Path(d).iterdir()), ["x.prom"])

    def test_reading_falls_back_to_the_copy(self):
        with tempfile.TemporaryDirectory() as d:
            live, kept = Path(d, "x.prom"), Path(d, "k.prom")
            self.assertEqual(read_textfile(str(live), str(kept)), "")
            kept.write_text("old 1\n")
            self.assertEqual(read_textfile(str(live), str(kept)), "old 1\n")
            live.write_text("new 2\n")
            self.assertEqual(read_textfile(str(live), str(kept)), "new 2\n")


if __name__ == "__main__":
    unittest.main()
