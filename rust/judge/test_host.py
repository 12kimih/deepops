#!/usr/bin/env python3
"""judge/host.c by itself: each of its settings seen by a small Python caller, nothing of them
done to the disk, and what a run never came by failed by the judge."""

import json
import os
import pwd
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import judge  # noqa: E402
import world  # noqa: E402


class Host(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.libraries = tempfile.TemporaryDirectory()
        cls.library = Path(cls.libraries.name) / "host.so"
        subprocess.run(["cc", "-shared", "-fPIC", "-Wall", "-Wextra", "-Werror", "-O2", "-o", str(cls.library),
                        str(HERE / "host.c"), "-ldl"], check=True)  # fmt: skip

    @classmethod
    def tearDownClass(cls):
        cls.libraries.cleanup()

    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.dir = Path(holder.name)

    def python(self, code, *lines):
        """What CODE prints as JSON where LINES are the settings; which of them it came by."""
        settings, used = self.dir / "host", self.dir / "host.used"
        settings.write_text("".join(line + "\n" for line in lines))
        used.unlink(missing_ok=True)
        env = {"LD_PRELOAD": str(self.library), "JUDGE_HOST": str(settings), "PATH": "/usr/bin:/bin",
               "JUDGE_CALLS": str(self.dir / "calls")}  # fmt: skip
        head = "import json, os, pwd, grp, stat\ndef say(x): print(json.dumps(x))\n"
        done = subprocess.run([sys.executable, "-I", "-c", head + code], cwd=self.dir, env=env,
                              capture_output=True, text=True, errors="replace", check=False)  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stderr)
        self.used = sorted(map(int, used.read_text().split())) if used.exists() else []
        return json.loads(done.stdout)

    def test_an_owner_and_a_filesystem_by_every_way_to_look(self):
        file = self.dir / "a"
        file.touch()
        st = file.stat()
        code = """
fd = os.open("a", os.O_RDONLY)
here = os.open(".", os.O_RDONLY)
seen = [os.stat("a"), os.lstat("a"), os.fstat(fd), os.stat("a", dir_fd=here, follow_symlinks=False)]
say([[s.st_uid, s.st_dev] for s in seen])
"""
        self.assertEqual(
            self.python(code, f"owner\t{st.st_ino}\t4242", f"device\t{st.st_ino}"),
            [[4242, st.st_dev + 1]] * 4,
        )
        self.assertEqual(self.used, [0, 1])
        self.assertEqual(self.python(code), [[st.st_uid, st.st_dev]] * 4)

    def test_no_socket_of_the_hosts_own_kind(self):
        code = """
import socket
def made(family):
    try:
        return bool(socket.socket(family))
    except OSError as e:
        return e.errno
say([made(socket.AF_UNIX), made(socket.AF_INET)])
"""
        self.assertEqual(self.python(code, "sockets\t97"), [97, True])
        self.assertEqual(self.used, [0])
        self.assertEqual(self.python(code), [True, True])

    def test_a_disk_of_a_number_and_the_times_nobody_can_keep(self):
        path = self.dir / "x"
        path.write_text("")
        inode, written = path.stat().st_ino, path.stat().st_mtime
        code = f"st = os.stat({str(path)!r}); say([os.major(st.st_dev), os.minor(st.st_dev), st.st_ctime, st.st_atime, st.st_mtime])"
        lines = (f"device\t{inode}\t8:300", f"changed\t{inode}\t1700000000", f"used\t{inode}\t1600000000")
        self.assertEqual(self.python(code, *lines), [8, 300, 1700000000, 1600000000, written])
        self.assertEqual(self.used, [0, 1, 2])

    def test_a_chown_is_written_down_and_never_made(self):
        for name in "abc":
            (self.dir / name).touch()
        said = self.python("""
fd = os.open("a", os.O_RDONLY)
os.fchown(fd, 7, 8)
os.chown("b", 9, -1)
os.chown("c", -1, 5, dir_fd=os.open(".", os.O_RDONLY), follow_symlinks=False)
here = [os.stat(n).st_uid for n in "abc"]
child = os.popen("python3 -I -c 'import os; print(os.stat(\\"b\\").st_uid)'").read()
say([here, int(child)])
""")
        me = os.getuid()
        self.assertEqual(said, [[7, 9, me], 9], "the rest of the run, and what it starts, see them")
        self.assertEqual({(self.dir / n).stat().st_uid for n in "abc"}, {me})
        self.assertEqual({(self.dir / n).stat().st_gid for n in "abc"}, {(self.dir / "a").stat().st_gid})
        here = str(self.dir).encode()
        self.assertEqual((self.dir / "calls").read_bytes().split(b"\0\n")[:-1], [
            b"chown\0" + here + b"/a\x007\x008", b"chown\0b\x009\0-1", b"chown\0" + here + b"/c\0-1\x005"])  # fmt: skip

    def test_a_quota_however_it_is_asked(self):
        code = """
import ctypes, struct
libc, own = ctypes.CDLL(None, use_errno=True), ctypes.create_string_buffer(72)
def ask(call, *args):
    failed = call(*args, own)
    return ctypes.get_errno() if failed else struct.unpack("=8QI4x", own.raw)[:6]
get = 0x800007 << 8
say([ask(libc.syscall, 443, 3, get, 7), ask(libc.quotactl, get, b"/dev/none", 7),
     ask(libc.syscall, 443, 3, get, 8), ask(libc.quotactl, get, b"/dev/none", 8), libc.syscall(39) == os.getpid()])
"""
        held = [10, 0, 5000, 20, 0, 3]  # the hard limit in blocks of 1024 bytes
        self.assertEqual(
            self.python(code, "quota\t7\t5000\t3\t10240\t20", "quota\t8\terrno\t1"), [held, held, 1, 1, True]
        )
        self.assertEqual(self.used, [0, 1])

    def test_a_real_chown_is_the_system_s_own(self):
        for name in "ab":
            (self.dir / name).touch()
        said = self.python("""
fd = os.open("a", os.O_RDONLY)
def refused(uid, *args, **kwargs):
    try: (os.fchown if args and isinstance(args[0], int) else os.chown)(*args, uid, -1, **kwargs)
    except PermissionError: return True
    return False
say([refused(7, fd), refused(7, "b"), refused(os.getuid(), fd), refused(os.getuid(), "b"),
     os.stat("a").st_uid == os.getuid()])
""", "chown\treal")  # fmt: skip
        # Nobody but root gives a file away, and nothing is written down of either.
        self.assertEqual(said, [True, True, False, False, True])
        self.assertFalse((self.dir / "calls").exists())
        self.assertEqual(self.used, [0])

    def test_paths_read_from_elsewhere(self):
        (self.dir / "mounts").write_text("made up")
        (self.dir / "sys").mkdir()
        (self.dir / "sys/x").write_text("below")
        code = """
def read(path):
    with open(path) as f: return f.read()
say([read("/proc/self/mounts"), read("/sys/x"), os.path.exists("/system"), os.listdir("/sys"), os.path.isdir("/sys/x"), os.lstat("/sys/x").st_size])
"""
        self.assertEqual(
            self.python(code, f"path\t/proc/self/mounts\t{self.dir}/mounts", f"path\t/sys\t{self.dir}/sys"),
            ["made up", "below", False, ["x"], False, 5],
        )

    def test_a_command_started_from_elsewhere(self):
        (self.dir / "bin").mkdir()
        (self.dir / "bin/tool").symlink_to("/bin/echo")
        code = """
import subprocess
argv = ["/usr/lpp/tool", "x"]
spawned = os.waitpid(os.posix_spawnp(argv[0], ["/usr/lpp/tool"], os.environ, file_actions=[(os.POSIX_SPAWN_CLOSE, 1)]), 0)
say([subprocess.run(argv, capture_output=True, text=True).stdout, spawned[1] != 127 << 8])
"""
        self.assertEqual(self.python(code, f"path\t/usr/lpp\t{self.dir}/bin"), ["x\n", True])

    def test_the_figures_of_the_filesystem_or_its_failure(self):
        code = """
try:
    s = os.statvfs(".")
    say([s.f_frsize, s.f_blocks, s.f_bfree, s.f_bavail])
except OSError as e:
    say(e.errno)
"""
        self.assertEqual(self.python(code, "space\t4096\t1000\t300\t200"), [4096, 1000, 300, 200])
        self.assertEqual(self.python(code, "space\t5"), 5)

    def test_accounts_and_groups_and_no_others(self):
        (self.dir / "passwd").write_text("kim:x:5001:5001::/home/kim:/bin/bash\n")
        (self.dir / "group").write_text("vision:x:600:kim,lee\n")
        code = """
def ask(what, key):
    try: return list(what(key))
    except KeyError: return None
say([ask(pwd.getpwnam, "kim"), ask(pwd.getpwuid, 5001), ask(pwd.getpwuid, 0), ask(grp.getgrgid, 600),
     ask(grp.getgrnam, "wheel"), os.geteuid()])
"""
        kim = ["kim", "x", 5001, 5001, "", "/home/kim", "/bin/bash"]
        lines = (f"passwd\t{self.dir}/passwd", f"group\t{self.dir}/group", "euid\t0")
        self.assertEqual(
            self.python(code, *lines), [kim, kim, None, ["vision", "x", 600, ["kim", "lee"]], None, 0]
        )
        self.assertNotEqual(pwd.getpwuid(0).pw_name, "")

    def test_an_act_fails_the_nth_time_and_only_then(self):
        code = """
def tried(act, *args, **more):
    try:
        act(*args, **more)
        return 0
    except OSError as e:
        return e.errno
os.mkdir("d"); os.mkdir("e")
open("x", "w").close(); open("y", "w").close()
here = os.open(".", os.O_RDONLY)
fd = os.open("x", os.O_WRONLY)
say([tried(os.open, "x", os.O_RDONLY), tried(os.open, "x", os.O_RDONLY, dir_fd=here), tried(os.listdir, "d"),
     tried(os.open, "e", os.O_RDONLY | os.O_DIRECTORY), tried(os.write, fd, b"1"), tried(os.fsync, fd),
     tried(os.rename, "x", "new"), tried(os.unlink, "y", dir_fd=here), tried(os.rmdir, "d"), tried(os.lstat, "e"),
     tried(os.mkdir, "made"), tried(os.symlink, "a", "ln"), tried(os.chown, "e", 1, 1)])
"""
        lines = [
            "at\topen\tx\t4\terrno\t13", "at\tlist\t[de]\t1\terrno\t5", "at\twrite\tx\t1\terrno\t28",
            "at\tfsync\tx\t1\terrno\t28", "at\trename\tnew\t1\terrno\t18", "at\tunlink\ty\t1\terrno\t30",
            "at\tunlink\td\t1\terrno\t16", "at\tstat\te\t1\terrno\t13", "at\tmkdir\tmade\t1\terrno\t28",
            "at\tlink\tln\t1\terrno\t17", "at\tchown\te\t1\terrno\t1", "at\tchown\tnever\t1\terrno\t1",
        ]  # fmt: skip
        self.assertEqual(self.python(code, *lines), [0, 13, 5, 0, 28, 28, 18, 30, 16, 13, 28, 17, 1])
        self.assertEqual(self.used, list(range(11)), "the last was never come by")

    def test_a_command_runs_just_before_the_act_without_the_preload(self):
        said = self.python(
            """
with open("x", "w") as f: f.write("mine")
os.rename("x", "y")
with open("y") as f: say([f.read(), open("seen").read().split()])
""",
            "at\trename\ty\t1\trun\trm x; echo other >x; echo ${LD_PRELOAD:-none} >seen",
        )
        self.assertEqual(said, ["other\n", ["none"]])

    def test_the_judge_fails_a_case_that_never_came_by_a_setting(self):
        python = judge.reference() or self.skipTest(f"no Python {judge.REFERENCE} here")
        runner = judge.Runner(python)
        self.addCleanup(runner.holder.cleanup)
        code = "import os; os.stat('x'); print(os.path.exists('made'))"
        case = judge.Case(name="n", program="", files={"x": "1"}, host=["at\tstat\tx\t1\terrno\t0", "euid\t0"],
                          prepare=lambda directory: (directory / "made").mkdir())  # fmt: skip
        argv = [python, "-I", "-c", code]
        found = judge.judge(runner, case, runner.top / "case", argv, argv)
        self.assertEqual([what for what, _ in found], ["host", "host"])
        self.assertTrue(all("'euid\\t0'" in how for _, how in found), found)


class Ended(unittest.TestCase):
    def test_what_the_program_ended_goes_though_the_program_was_gone_first(self):
        """A process takes its signal when the kernel next runs it: a program that ended one and
        was gone at once left its directory in the host, in four of five runs."""
        host, went = world.World.__new__(world.World), []
        host.ended = lambda pid, status, one: went.append((pid, os.waitstatus_to_exitcode(status), one))
        stays, goes = (subprocess.Popen(["sleep", "60"]) for _ in range(2))
        self.addCleanup(stays.wait)
        self.addCleanup(stays.kill)
        goes.kill()
        host.settle({stays.pid: "stays", goes.pid: "goes"})
        goes.returncode = -signal.SIGKILL  # it was waited for there
        self.assertEqual(went, [(goes.pid, -signal.SIGKILL, "goes")])


class Mounts(unittest.TestCase):
    def test_none_covers_what_the_run_needs(self):
        """A checkout in /tmp/m, which a case of private_dirs mounts over: ten differences of ten."""
        for needed, path, hidden in (
            ("/tmp/m", "/tmp/m", True), ("/tmp/m/roles", "/tmp/m", True), ("/tmp/m/roles", "/tmp/m/", True),
            ("/tmp/m2", "/tmp/m", False), ("/tmp", "/tmp/m", False),
        ):  # fmt: skip
            with self.subTest(needed=needed, path=path):
                refused = (
                    self.assertRaisesRegex(ValueError, f"would hide {needed}") if hidden else mock.MagicMock()
                )
                with refused:
                    world.refuse_to_hide(["/usr", needed], path)


class Pipes(unittest.TestCase):
    def test_a_file_gone_before_its_next_reader_ends_the_telling(self):
        host = world.World.__new__(world.World)
        host.place = "/none"
        self.assertIsNone(host.tell("/none/proc/2/stat", ["one"]))

    def test_a_reader_that_came_before_its_file_went_is_not_left_waiting(self):
        """A program held a process's stat open as the process ended, and hung: in one of some
        thousands of runs on a busy node."""
        with tempfile.TemporaryDirectory() as place:
            host = world.World.__new__(world.World)
            host.place = place
            process = Path(place, "2")
            process.mkdir()
            os.mkfifo(process / "stat")
            said, calls, real = [], [], os.open

            def reads():
                for _ in range(2):  # it waits in the second as the directory goes
                    said.append((process / "stat").read_text())

            def opened(path, *how):
                calls.append(path)
                if len(calls) == 2:
                    time.sleep(0.5)
                    process.rename(Path(place, "gone"))
                return real(path, *how)

            telling = {"target": host.tell, "args": (str(process / "stat"), ["one", "two"])}
            with mock.patch.object(world.os, "open", opened):
                threading.Thread(**telling, daemon=True).start()
                reader = threading.Thread(target=reads, daemon=True)
                reader.start()
                reader.join(10)
            self.assertEqual(said, ["one", "two"])


if __name__ == "__main__":
    unittest.main()
