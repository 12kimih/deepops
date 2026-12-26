"""A person's process on a filesystem that has stopped answering (tests/lib/dead_mount.py):
the rules that judge what people run on a login node judge it, and do not wait for it."""

import os
import pwd
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "roles/cluster_tools_lib/files"), str(ROOT / "tests/lib")]
from cluster_tools import (accounts, egress_metrics, forbidden, login_leftovers, login_load, login_procs,  # noqa: E402
                           procfs)  # fmt: skip
import dead_mount  # noqa: E402


class Dead(unittest.TestCase):
    def test_the_mount_of_these_tests_hangs_who_asks_it(self):
        for ask in (os.stat, os.path.isdir, os.path.realpath):
            with self.subTest(ask=ask.__name__):
                self.assertEqual(
                    dead_mount.run(lambda directory, fds, ask=ask: bool(ask(f"{directory}/home/user1"))),
                    dead_mount.HUNG,
                )

    def test_login_load_sees_a_directory_open_there(self):
        def look(directory, fds):
            walks = login_load.reads_shared("self", [directory])
            os.close(fds[0])  # the file stays open: closing one waits for the filesystem too
            return [walks, login_load.reads_shared("self", [directory])]

        self.assertEqual(dead_mount.run(look), [True, False])

    def test_login_load_takes_no_file_for_a_directory(self):
        def look(directory, fds):
            os.close(fds[0])
            return login_load.reads_shared("self", [directory])

        self.assertIs(dead_mount.run(look), False)

    def test_a_home_there_is_compared_by_its_name(self):
        def look(directory, fds):
            home = f"{directory}/home/user1"
            server = login_leftovers.Proc(
                1, 1, 1001, "S", 0, "1", 0.0, "node", "", f"{home}/.vscode-server/node", []
            )
            other = login_leftovers.Proc(1, 1, 1001, "S", 0, "1", 0.0, "node", "", "/usr/bin/node", [])
            entry = pwd.struct_passwd(("user1", "x", 1001, 1001, "", home, "/bin/bash"))
            with mock.patch.object(pwd, "getpwuid", return_value=entry), \
                    mock.patch.object(login_procs, "EDITOR_PROGRAM", os.path.basename(os.readlink("/proc/self/exe"))):  # fmt: skip
                kept = login_procs.editor_server("/proc/self", 1001)
            return [login_leftovers.is_ide(server, home), login_leftovers.is_ide(other, home), kept]

        self.assertEqual(dead_mount.run(look), [True, False, False])

    def test_login_procs_says_who_has_a_file_there_and_who_works_there(self):
        def look(directory, fds):
            there, here = login_procs.device_of(directory), login_procs.device_of("/proc")
            said = [there != here, login_procs.has_file_on("/proc", "self", there)]  # it stands there too
            os.chdir("/proc")
            said.append(login_procs.has_file_on("/proc", "self", there))
            nowhere = login_procs.has_file_on("/proc", "self", login_procs.device_of("/sys"))
            return [*said, nowhere, login_procs.devices(directory)]

        self.assertEqual(dead_mount.run(look), [True, True, True, False, None])

    def test_a_tailscaled_whose_socket_is_there_is_silent(self):
        def ask(directory, fds):
            argv, began = ["tailscaled", f"--socket={directory}/home/t.sock"], time.monotonic()
            os.chdir("/")
            with mock.patch.object(egress_metrics, "LOCALAPI_TIMEOUT", 1):
                first = egress_metrics.shares("/proc", os.getpid(), argv, egress_metrics.FUNNEL)
                left, asked = egress_metrics.waiting(), time.monotonic()
                second = egress_metrics.shares("/proc", os.getpid(), argv, egress_metrics.ROUTES)
            start = forbidden.start_of(procfs.read("/proc/self/stat"))
            mine = [one for one in left if one == f"0:{os.getpid()}:{start}"]
            return [first, second, len(mine), asked - began < 9, time.monotonic() - asked < 0.5,
                    [one for one in egress_metrics.waiting() if one in mine] == mine]  # fmt: skip

        # One that still takes its questions keeps the child in the kernel for good: it is left,
        # and no second is started. One that takes none lets a killed child go.
        self.assertEqual(dead_mount.run(ask, taken=True, seconds=20), [True, True, 1, True, True, True])
        self.assertEqual(dead_mount.run(ask, seconds=20)[:4], [True, True, 0, True])


class Kernel(unittest.TestCase):
    """What the kernel says of a real process, beside what a stat does."""

    def test_a_descriptor_and_its_mount_are_those_a_stat_finds(self):
        with tempfile.TemporaryDirectory() as d, open(os.path.join(d, "f"), "w") as f:
            child = subprocess.Popen(["sleep", "60"], cwd="/proc", stdin=os.open(d, os.O_RDONLY | os.O_DIRECTORY),
                                     stdout=f, stderr=subprocess.DEVNULL)  # fmt: skip
            self.addCleanup(child.wait)
            self.addCleanup(child.kill)
            table = procfs.mounts("/proc", child.pid)
            for fd in (0, 1, 2):
                flags, mount = procfs.opened("/proc", child.pid, fd)
                st = os.stat(f"/proc/{child.pid}/fd/{fd}")
                self.assertEqual(table[mount][0], st.st_dev, fd)
                self.assertEqual(bool(flags & os.O_DIRECTORY), fd == 0)
            self.assertIsNone(procfs.opened("/proc", child.pid, 77))
            on = [
                login_procs.has_file_on("/proc", child.pid, os.stat(p).st_dev) for p in (d, "/proc", "/sys")
            ]
            self.assertEqual(on, [True, True, False])
            self.assertEqual(login_procs.device_of(d), os.stat(d).st_dev)
        self.assertEqual(procfs.mounts("/proc", 2**22 + 1), {})

    def test_the_longest_mount_above_a_path_the_last_of_several(self):
        table = {1: (10, "/"), 2: (20, "/data"), 3: (30, "/data"), 4: (40, "/data/x"), 5: (50, "/dat")}
        said = {
            p: procfs.mount_above(table, p)
            for p in ("/", "/data", "/data/y", "/data/x/1", "/database", "pipe:[1]")
        }
        self.assertEqual(
            said, {"/": 10, "/data": 30, "/data/y": 30, "/data/x/1": 40, "/database": 10, "pipe:[1]": None}
        )


class Home(unittest.TestCase):
    def test_a_program_in_a_directory_named_as_the_home_is(self):
        for path, home, own in (
            ("/home/user1/.vscode-server/node", "/home/user1", True),
            ("/home/user1/.vscode-server/node", "/home/user1/", True),
            ("/data/user1/.vscode-server/node", "/home/user1", True),  # the home a link, or its entry one
            ("/home/user2/.vscode-server/node", "/home/user1", False),
            ("/home/xuser1/.vscode-server/node", "/home/user1", False),
            ("/home/user1/.vscode-server-old/node", "/home/user1", False),
            ("/home/user1/x/.vscode-server/node", "/home/user1", False),
            ("/.vscode-server/node", "/", False),
            ("", "/home/user1", False),
        ):
            with self.subTest(path=path, home=home):
                self.assertIs(accounts.in_home(path, home, (".vscode-server",)), own)


if __name__ == "__main__":
    unittest.main()
