"""cluster_tools.private_dirs: what the way back finds of each login's instance, and a
move that never takes another's entry (the rest: test_maintenance_window, Works)."""

import errno
import os
import pwd
import socket
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests/lib"))
import swaps  # noqa: E402
from cluster_tools import files, move_to_owners, private_dirs  # noqa: E402
import site_facts  # noqa: E402

ME = os.getuid()

# A login's namespace as proc(5) shows it: /var on a filesystem of its own, the
# instance bind-mounted on /var/tmp (its root there /tmp-inst/alice), and /tmp's from /.
SEPARATE_VAR = """\
22 1 8:1 / / rw,relatime shared:1 - ext4 /dev/sda1 rw
23 22 8:2 / /var rw,relatime shared:2 - ext4 /dev/sda2 rw
301 23 8:2 /tmp-inst/alice /var/tmp rw,relatime shared:2 - ext4 /dev/sda2 rw
302 22 8:1 /tmp-inst/alice /tmp rw,relatime shared:1 - ext4 /dev/sda1 rw
303 22 0:40 / /run/user/1001 rw,nosuid shared:3 - tmpfs tmpfs rw
"""
# One whose /var/tmp is the shared one, a tmpfs of its own, and a service's private /tmp.
OTHERS = """\
22 1 8:1 / / rw,relatime shared:1 - ext4 /dev/sda1 rw
23 22 8:2 / /var rw,relatime shared:2 - ext4 /dev/sda2 rw
401 23 0:41 / /var/tmp rw shared:4 - tmpfs tmpfs rw
402 22 8:1 /tmp/systemd-private-abc-unit/tmp /tmp rw,relatime shared:1 - ext4 /dev/sda1 rw
"""


def setUpModule():
    site_facts.given(service_uids=[])


class Lookers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.proc = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def process(self, pid, space, mountinfo):
        (self.proc / pid / "ns").mkdir(parents=True)
        os.symlink(f"mnt:[{space}]", self.proc / pid / "ns" / "mnt")
        (self.proc / pid / "mountinfo").write_text(mountinfo)

    def test_an_instance_on_a_separate_var_is_found_by_its_mount_point(self):
        """Field 4 is the root within its own filesystem: with /var a filesystem of its own
        it never equals /var/tmp-inst/alice, so give_back never took the instance off
        /var/tmp and the login kept writing into an instance being emptied."""
        self.process("100", 1, SEPARATE_VAR)
        self.process("101", 1, SEPARATE_VAR)  # the same namespace: one process of it
        self.process("200", 2, OTHERS)
        for theirs, path in (("/var/tmp-inst/alice", "/var/tmp"), ("/tmp-inst/alice", "/tmp")):
            found = private_dirs.lookers(theirs, path, str(self.proc))
            self.assertTrue(len(found) == 1 and found[0] in ("100", "101"), (path, found))
        self.assertEqual(private_dirs.lookers("/var/tmp-inst/bob", "/var/tmp", str(self.proc)), [])

    def test_only_the_instance_on_the_shared_directory_counts(self):
        line = "301 23 8:2 /tmp-inst/alice /var/tmp rw shared:2 - ext4 /dev/sda2 rw"
        self.assertTrue(private_dirs.covers(line.split(), "/var/tmp-inst/alice", "/var/tmp"))
        self.assertFalse(
            private_dirs.covers(line.split(), "/var/tmp-inst/alice", "/tmp"), "another mount point"
        )
        self.assertFalse(
            private_dirs.covers(line.split(), "/var/tmp-inst/malice", "/var/tmp"), "a whole name only"
        )
        whole = "401 23 0:41 / /var/tmp rw shared:4 - tmpfs tmpfs rw"
        self.assertFalse(
            private_dirs.covers(whole.split(), "/var/tmp-inst/alice", "/var/tmp"), "a filesystem's root"
        )
        spaced = "301 23 8:2 /tmp-inst/a\\040b /var/tmp rw shared:2 - ext4 /dev/sda2 rw"
        self.assertTrue(
            private_dirs.covers(spaced.split(), "/var/tmp-inst/a b", "/var/tmp"), "escaped as mountinfo does"
        )


def swap(path, text="another's"):
    """PATH removed and a new file made in its name: what its owner's rm and another
    person's program can do between root's look at it and root's rename of it."""
    os.unlink(path)
    Path(path).write_text(text)


class Moves(unittest.TestCase):
    """A move out of a directory everyone writes in (sticky /tmp) takes only the entry it
    looked at: its name may change hands between the look and the rename."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_rename_keeps_only_the_entry_looked_at(self):
        a, b = self.dir / "a", self.dir / "b"
        a.write_text("mine")
        with files.held_open(a) as seen:
            self.assertTrue(files.rename_seen(str(a), str(b), seen))
        self.assertEqual((a.exists(), b.read_text()), (False, "mine"))
        b.rename(a)
        with files.held_open(a) as seen:
            swap(a)
            self.assertFalse(files.rename_seen(str(a), str(b), seen))
        self.assertEqual((a.read_text(), b.exists()), ("another's", False), "put back where it was")

    def test_private_dirs_never_move_an_entry_that_changed_hands(self):
        tmp, inst = self.dir / "tmp", self.dir / "tmp-inst"
        tmp.mkdir()
        inst.mkdir(mode=0o755)
        os.chmod(inst, 0o755)
        (tmp / "x").write_text("mine")
        real = private_dirs._instance_of

        def late(path, login, shared):  # runs between the look at x and its rename
            if (tmp / "x").exists():
                swap(tmp / "x")
            return real(path, login, shared)

        with mock.patch.object(private_dirs, "_instance_of", late):
            out = private_dirs.migrate([str(tmp)], [], first_uid=0, owned=(ME, 0o755))
        self.assertEqual(out["moved"], [])
        self.assertEqual(out["failed"], [[str(tmp / "x"), private_dirs.CHANGED]])
        self.assertEqual((tmp / "x").read_text(), "another's", "put back in the shared directory")
        self.assertEqual(os.listdir(private_dirs.instance(str(tmp), pwd.getpwuid(ME).pw_name)), [])

    def across(self, work):
        """WORK() where every rename crosses filesystems, as from a /tmp in memory."""
        rename = files.rename_new

        def apart(src, *more):
            if src == "entry":  # out of the directory beside its place, on one filesystem
                return rename(src, *more)
            raise OSError(errno.EXDEV, os.strerror(errno.EXDEV))

        with mock.patch.object(files, "rename_new", side_effect=apart), \
                mock.patch.object(private_dirs, "rename_new", side_effect=apart):  # fmt: skip
            return work()

    def tree(self, top):
        """What a person may leave: a directory with a hidden file, a link out of it, a
        pipe and a file only they read, beside a plain file."""
        (top / "work").mkdir(mode=0o750)
        (top / "work").chmod(0o750)
        (top / "work/.hidden").write_text("h")
        (top / "work/secret").write_text("s")
        (top / "work/secret").chmod(0o600)
        (top / "work/link").symlink_to("/etc/passwd")
        os.mkfifo(top / "work/pipe")
        (top / "note").write_text("n")
        os.utime(top / "note", (1000, 1000))

    def assertCarried(self, top):
        self.assertEqual(stat.S_IMODE((top / "work").stat().st_mode), 0o750)
        self.assertEqual(sorted(os.listdir(top / "work")), [".hidden", "link", "pipe", "secret"])
        self.assertEqual(os.readlink(top / "work/link"), "/etc/passwd", "a link stays one")
        self.assertTrue(stat.S_ISFIFO((top / "work/pipe").lstat().st_mode))
        self.assertEqual(stat.S_IMODE((top / "work/secret").stat().st_mode), 0o600)
        self.assertEqual(((top / "note").read_text(), (top / "note").stat().st_mtime), ("n", 1000))

    def test_files_are_carried_into_an_instance_on_another_filesystem(self):
        """Ubuntu 26.04's /tmp is in memory and its instances are on the disk."""
        tmp, inst = self.dir / "tmp", self.dir / "tmp-inst"
        tmp.mkdir()
        inst.mkdir(mode=0o755)
        os.chmod(inst, 0o755)
        self.tree(tmp)
        with socket.socket(socket.AF_UNIX) as s:
            s.bind(str(tmp / "agent"))
            out = self.across(lambda: private_dirs.migrate([str(tmp)], [], first_uid=0, owned=(ME, 0o755)))
        mine = Path(private_dirs.instance(str(tmp), pwd.getpwuid(ME).pw_name))
        self.assertEqual(sorted(os.listdir(tmp)), ["agent"], "only the socket stays")
        self.assertEqual(out["failed"], [[str(tmp / "agent"), private_dirs.SOCKET]])
        self.assertEqual(len(out["moved"]), 2)
        self.assertCarried(mine)

    def test_files_are_given_back_to_another_filesystem(self):
        tmp, inst = self.dir / "tmp", self.dir / "tmp-inst"
        login = pwd.getpwuid(ME).pw_name
        (inst / login).mkdir(parents=True)
        os.chmod(inst, 0o755)
        tmp.mkdir()
        self.tree(inst / login)
        out = self.across(
            lambda: private_dirs.give_back(
                [str(tmp)], [login], owned=(ME, 0o755), looking=lambda *a: [], take_off=None
            )
        )
        self.assertEqual((out["failed"], (inst / login).exists()), ([], False))
        self.assertCarried(tmp)

    def test_an_owner_without_an_account_and_a_copy_without_an_end_stop_nothing(self):
        """Either ended the whole way back with the rest of a person's files not moved."""
        seen, asked = mock.Mock(st_uid=4_000_000, st_gid=77), []

        def run(argv, **kw):
            asked.append(argv)
            raise private_dirs.proc.TimeoutExpired(argv, kw["timeout"])

        with mock.patch.object(os, "geteuid", return_value=0), \
                mock.patch.object(private_dirs.proc, "run", run):  # fmt: skip
            with self.assertRaises(OSError) as error:
                private_dirs._as_owner(seen, ["cp"], ())
        self.assertEqual(asked, [["setpriv", "--reuid=4000000", "--regid=77", "--clear-groups", "--", "cp"]])
        self.assertEqual(error.exception.errno, errno.ETIMEDOUT)

    def test_a_directory_whose_process_listens_in_it_stays(self):
        """An ssh agent's and a tmux server's sockets are in a directory: its copy had a
        socket nobody listens on, and the one they listen on was removed."""
        a, b = self.dir / "a", self.dir / "b"
        (a / "tmux").mkdir(parents=True)
        b.mkdir()
        fds = [os.open(d, os.O_RDONLY | os.O_DIRECTORY) for d in (a, b)]
        self.addCleanup(lambda: [os.close(fd) for fd in fds])
        with socket.socket(socket.AF_UNIX) as s, socket.socket(socket.AF_UNIX) as client:
            s.bind(str(a / "tmux/default"))
            s.listen()
            with self.assertRaises(OSError) as error:
                private_dirs._carry("tmux", "tmux", os.lstat(a / "tmux"), *fds)
            client.connect(str(a / "tmux/default"))
        self.assertEqual((error.exception.strerror, os.listdir(b)), (private_dirs.SOCKET, []))

    def test_a_carried_file_is_not_written_into_what_has_its_name(self):
        """The copy went into the file somebody had made there, or through their link."""
        a, b = self.dir / "a", self.dir / "b"
        a.mkdir()
        b.mkdir()
        (a / "note").write_text("mine")
        (b / "theirs").write_text("another's")
        fds = [os.open(d, os.O_RDONLY | os.O_DIRECTORY) for d in (a, b)]
        self.addCleanup(lambda: [os.close(fd) for fd in fds])
        for made in (lambda: (b / "note").symlink_to("theirs"), lambda: (b / "note").write_text("another's")):
            made()
            with self.assertRaises(FileExistsError):
                private_dirs._carry("note", "note", os.lstat(a / "note"), *fds)
            self.assertEqual(((b / "note").read_text(), (a / "note").read_text()), ("another's", "mine"))
            self.assertEqual(sorted(os.listdir(b)), ["note", "theirs"], "nothing is left beside it")
            (b / "note").unlink()

    def test_a_name_made_meanwhile_in_the_shared_directory_is_not_replaced(self):
        """Root's rename puts its entry over whatever has the name, in a sticky directory too:
        another person's file, made after the look that found the name free, was gone."""
        tmp, inst = self.dir / "tmp", self.dir / "tmp-inst"
        login = pwd.getpwuid(ME).pw_name
        (inst / login).mkdir(parents=True)
        os.chmod(inst, 0o755)
        tmp.mkdir()
        (inst / login / "note").write_text("mine")
        look, made = private_dirs._lstat, []

        def late(name, fd):  # somebody is as fast as the move, twice
            found = look(name, fd)
            if found is None and len(made) < 2:
                (tmp / name).write_text("another's")
                made.append(name)
            return found

        with mock.patch.object(private_dirs, "_lstat", late):
            out = private_dirs.give_back(
                [str(tmp)], [login], owned=(ME, 0o755), looking=lambda *a: [], take_off=None
            )
        self.assertEqual(made, ["note", "note.private"])
        self.assertEqual({p.name: p.read_text() for p in tmp.iterdir()},
                         {"note": "another's", "note.private": "another's", "note.private.2": "mine"})  # fmt: skip
        self.assertEqual((out["failed"], out["moved"][0][1]), ([], str(tmp / "note.private.2")))

    @unittest.skipIf(ME == 0, "root reads every file")
    def test_an_entry_that_cannot_be_carried_stays_whole(self):
        tmp, inst = self.dir / "tmp", self.dir / "tmp-inst"
        tmp.mkdir()
        inst.mkdir(mode=0o755)
        os.chmod(inst, 0o755)
        self.tree(tmp)
        (tmp / "work/shut").write_text("x")
        (tmp / "work/shut").chmod(0)
        out = self.across(lambda: private_dirs.migrate([str(tmp)], [], first_uid=0, owned=(ME, 0o755)))
        self.assertEqual([entry for entry, _ in out["failed"]], [str(tmp / "work")])
        self.assertEqual(len(os.listdir(tmp / "work")), 5)
        mine = Path(private_dirs.instance(str(tmp), pwd.getpwuid(ME).pw_name))
        self.assertEqual(os.listdir(mine), ["note"], "nothing half copied is left")

    def test_move_to_owners_never_moves_an_entry_that_changed_hands(self):
        data, home = self.dir / "data", self.dir / "home"
        (data).mkdir()
        (home / "alice").mkdir(parents=True)
        (data / "set.tar").write_text("mine")
        cfg = {"source": str(data), "home_root": str(home), "subdir": "from-data",
               "logins": {str(ME): "alice"}, "home_mode": "0755"}  # fmt: skip
        real, looks = os.stat, []

        def racing(name, *args, **kwargs):  # the first is at the destination, the source held
            if name == "set.tar" and kwargs.get("dir_fd") is not None:
                looks.append(name)
                if len(looks) == 1:
                    swap(data / "set.tar")
            return real(name, *args, **kwargs)

        with mock.patch.object(move_to_owners.os, "stat", racing):
            done = move_to_owners.apply(cfg)
        self.assertEqual((done["moved"], done["blocked"]), ([], [str(data / "set.tar")]))
        self.assertEqual((data / "set.tar").read_text(), "another's", "put back where it was")
        self.assertFalse((home / "alice/from-data/set.tar").exists())

    def test_a_directory_put_in_the_new_ones_place_is_not_given(self):
        """The subdirectory a person's entries move into, and the directory a file is carried
        through: each made in a place its owner writes in."""
        data, home, others = self.dir / "data", self.dir / "home", self.dir / "others"
        for path in (data, home / "alice", others):
            path.mkdir(parents=True)
        (data / "set.tar").write_text("mine")
        (others / "inner").write_text("theirs")
        os.chmod(others, 0o711)
        cfg = {"source": str(data), "home_root": str(home), "subdir": "from-data",
               "logins": {str(ME): "alice"}, "home_mode": "0750"}  # fmt: skip

        def act(*_):
            os.rename(home / "alice/from-data", home / "alice/aside")
            os.rename(others, home / "alice/from-data")

        with swaps.given() as given, swaps.after("mkdir", act, lambda name, *_: name == "from-data"):
            done = move_to_owners.apply(cfg)
        self.assertEqual((given, done["moved"], done["blocked"]), ([], [], [str(data / "set.tar")]))
        st = (home / "alice/from-data").stat()
        self.assertEqual((stat.S_IMODE(st.st_mode), os.listdir(home / "alice/from-data")), (0o711, ["inner"]))

    def test_a_directory_on_the_way_that_changed_hands_takes_and_gives_nothing(self):
        """The two sides of a merge are looked at, then opened: each may be another by then."""
        for side in ("source", "target"):
            with self.subTest(side):
                top = self.dir / side
                dirs = {name: top / name / "work" for name in ("source", "target", "others")}
                for name, path in dirs.items():
                    path.mkdir(parents=True)
                    (path / name).write_text(name)
                fds = [os.open(dirs[name].parent, os.O_RDONLY) for name in ("source", "target")]
                self.addCleanup(lambda fds=fds: [os.close(fd) for fd in fds])
                out = {"moved": [], "failed": []}

                def act(*_, dirs=dirs, side=side, top=top):
                    os.rename(dirs[side], top / "aside")
                    os.rename(dirs["others"], dirs[side])

                look = private_dirs._lstat  # the last look before the two are opened
                with mock.patch.object(
                    private_dirs, "_lstat", lambda *a, look=look, act=act: (look(*a), act())[0]
                ):
                    private_dirs._merge(*fds, str(top / "source"), str(top / "target"), out)
                self.assertEqual(out["moved"], [])
                self.assertEqual(out["failed"], [[str(dirs["source"]), private_dirs.CHANGED]])
                self.assertEqual(os.listdir(dirs[side]), ["others"])


if __name__ == "__main__":
    unittest.main()
