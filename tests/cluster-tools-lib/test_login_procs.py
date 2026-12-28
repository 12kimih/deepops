"""cluster_tools.login_procs: which of a person's login processes moved how much, from a
stand-in /proc, and ending one: a child this test starts, never another process."""

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import login_procs  # noqa: E402

sys.path.insert(0, str(ROOT / "tests/lib"))
import bounds  # noqa: E402

G = 2**30


def proc(
    root,
    pid,
    comm,
    uid=1003,
    slice_uid=1003,
    session=None,
    start=7,
    moved=(0, 0),
    cgroup=None,
    state="S",
    tty=0,
    io=True,
):
    """A process under ROOT: its stat (COMM, its SESSION's leader pid, its terminal TTY,
    its START), its status (UID), its io (bytes read and written) and its cgroup
    (SLICE_UID's slice)."""
    base = Path(root, str(pid))
    base.mkdir(parents=True)
    rest = [state, "1", str(pid), str(session or 1), str(tty)] + ["0"] * 14 + [str(start)] + ["0"] * 10
    (base / "stat").write_text(f"{pid} ({comm}) {' '.join(rest)}\n")
    (base / "status").write_text(f"Name:\t{comm}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
    if io:  # else unreadable, as another's /proc/<pid>/io is to anyone but root
        (base / "io").write_text(f"rchar: 9\nread_bytes: {moved[0]}\nwrite_bytes: {moved[1]}\n")
    (base / "cgroup").write_text(cgroup or f"0::/user.slice/user-{slice_uid}.slice/session-3.scope\n")


class Sample(unittest.TestCase):
    def test_a_persons_login_processes_are_theirs_in_their_slice_and_in_no_job(self):
        with tempfile.TemporaryDirectory() as d:
            proc(d, 10, "rsync", moved=(3 * G, G))
            proc(d, 11, "bash", session=11, tty=34816)  # a login shell: its session's leader, on a terminal
            proc(d, 20, "rsync", session=20)  # setsid rsync: a session's leader with no terminal
            proc(d, 12, "tmux: server", session=12)
            proc(d, 13, "sshd")
            proc(d, 14, "python", cgroup="0::/system.slice/slurmstepd.scope/job_5/step_0/user/task_0\n")
            proc(d, 15, "cp", uid=1004, slice_uid=1004)
            proc(d, 16, "sudo", uid=0)  # root's, in their slice
            proc(d, 17, "tar (x) y", moved=(1, 1))  # a name with spaces and parentheses
            proc(d, 18, "cat", state="Z")  # ended, not yet reaped
            proc(d, 19, "cron-job", cgroup="0::/system.slice/cron.service\n")
            Path(d, "self").mkdir()
            got = login_procs.sample(1003, d)
        self.assertEqual(sorted(got), ["10:7", "11:7", "12:7", "13:7", "17:7", "20:7"])
        self.assertEqual(got["10:7"], {"pid": 10, "comm": "rsync", "bytes": 4 * G, "keep": False})
        self.assertEqual(got["17:7"]["comm"], "tar (x) y")
        self.assertEqual({k for k, p in got.items() if p["keep"]}, {"11:7", "12:7", "13:7"},
                         "a session's leader and what a session stands on are never ended")  # fmt: skip

    def test_editor_servers_and_tmux_clients_are_kept_by_name_or_by_path(self):
        """`code-*` and `tmux: client` by name; a node only where its
        executable lies in the editor server's folder in the user's own home, by the exe
        link, never the name. What the server starts is judged as any other."""
        with tempfile.TemporaryDirectory() as d:
            home = Path(d, "home", "kim")
            server = home / ".vscode-server/cli/servers/Stable-abc/server/node"
            proc(d, 30, "tmux: client")
            proc(d, 31, "code-1a5daa3a0b")
            proc(d, 32, "node")  # the editor's server
            proc(d, 33, "extensionHost")  # the server's node, renamed: kept by its path
            proc(d, 34, "node")  # a node of the person's own, outside the folder
            proc(d, 35, "node")  # another's home's editor folder
            proc(d, 36, "node")  # a link that cannot be read (another's process to a non-root reader)
            proc(d, 37, "bash")  # the editor terminal's shell: its child, not a session's leader here
            proc(d, 38, "python")  # started from that terminal
            proc(d, 39, "rg")  # the editor's search, a program of its folder but not its node
            proc(d, 40, "node")  # a folder whose name only starts the same
            proc(d, 41, "code")  # not code-*
            links = {32: server, 33: f"{server} (deleted)", 34: home / "bin/node",
                     35: Path(d, "home/lee/.vscode-server/bin/node"), 37: "/usr/bin/bash", 38: "/usr/bin/python3",
                     39: home / ".vscode-server/cli/servers/Stable-abc/server/node_modules/rg",
                     40: home / ".vscode-server-old/node", 41: home / ".local/bin/code"}  # fmt: skip
            for pid, target in links.items():
                os.symlink(target, Path(d, str(pid), "exe"))
            with mock.patch.object(login_procs, "home_of", lambda uid: str(home) if uid == 1003 else None):
                got = login_procs.sample(1003, d)
            with mock.patch.object(login_procs, "home_of", lambda uid: None):
                self.assertTrue(
                    login_procs.editor_server(str(Path(d, "32")), 1003), "no home known: it may be"
                )
                self.assertFalse(
                    login_procs.editor_server(str(Path(d, "37")), 1003), "never an editor's program"
                )
        kept = {p["pid"] for p in got.values() if p["keep"]}
        self.assertEqual(kept, {30, 31, 32, 33})
        self.assertEqual({p["pid"] for p in got.values() if not p["keep"]}, {34, 35, 36, 37, 38, 39, 40, 41})

    def test_each_ones_part_is_of_what_the_logins_moved_since_the_last_sample(self):
        """The whole is the more of the processes' bytes and the slice's own: what a
        process that ended since moved is no one's. A kept process counts in the whole
        and is not named; one started since has no figure yet."""
        before = {"bytes": {"10:7": 1 * G, "11:7": 0, "12:7": 5 * G}, "slice": 10 * G}
        now = {"10:7": {"pid": 10, "comm": "rsync", "bytes": 7 * G, "keep": False},
               "11:7": {"pid": 11, "comm": "bash", "bytes": 2 * G, "keep": True},
               "12:7": {"pid": 12, "comm": "idle", "bytes": 5 * G, "keep": False},
               "20:9": {"pid": 20, "comm": "new", "bytes": 9 * G, "keep": False}}  # fmt: skip
        self.assertEqual(login_procs.named(now, 18 * G, before),
                         [{"key": "10:7", "pid": 10, "comm": "rsync", "part": 0.75, "measured": True}])  # fmt: skip
        self.assertEqual(login_procs.named(now, 30 * G, before)[0]["part"], 0.3, "the slice moved more")
        self.assertEqual([(r["part"], r["measured"]) for r in login_procs.named(now, None, before)], [(0.75, False)],
                         "no io.stat: the processes' bytes alone, not measured")  # fmt: skip
        self.assertEqual(login_procs.remember(now, 18 * G)["bytes"]["20:9"], 9 * G)

    def test_a_sample_is_remembered_in_one_order(self):
        """A directory lists its entries in an order of its own: the same processes gave another
        state file from run to run."""
        now = {key: {"bytes": n} for n, key in enumerate(("7:1", "20:9", "3:5"))}
        self.assertEqual(list(login_procs.remember(now, 1)["bytes"]), ["20:9", "3:5", "7:1"])

    def test_an_unread_figure_is_unknown_never_zero_and_leaves_the_parts_unmeasured(self):
        """An unreadable /proc/<pid>/io was 0 bytes: the process was never named and the
        others' parts grew by its I/O. Unknown now stays unknown (None), and one unknown
        figure of a process on the mount, now or before, or of the slice, leaves every
        part of the person's unmeasured: said, never acted on."""
        with tempfile.TemporaryDirectory() as d:
            proc(d, 10, "rsync", moved=(G, 0))
            proc(d, 11, "cp", io=False)
            got = login_procs.sample(1003, d)
        self.assertEqual((got["10:7"]["bytes"], got["11:7"]["bytes"]), (G, None))
        before = {"bytes": {"10:7": 0, "11:7": 0}, "slice": 0}
        now = {"10:7": {"pid": 10, "comm": "rsync", "bytes": G, "keep": False, "on": True},
               "11:7": {"pid": 11, "comm": "cp", "bytes": None, "keep": False, "on": True}}  # fmt: skip
        self.assertEqual(
            [(r["pid"], r["measured"]) for r in login_procs.named(now, 4 * G, before)], [(10, False)]
        )
        now["11:7"]["on"] = False  # holds no file on the mount: not a part of it
        self.assertEqual([r["measured"] for r in login_procs.named(now, 4 * G, before)], [True])
        now["11:7"].update(on=True, bytes=G)
        self.assertEqual([r["measured"] for r in login_procs.named(now, 4 * G, dict(before, slice=None))],
                         [False, False], "the slice's figure at the last sample unread")  # fmt: skip
        self.assertEqual([r["measured"] for r in login_procs.named(now, 4 * G, {"bytes": {"10:7": 0, "11:7": None},
                                                                              "slice": 0})], [False])  # fmt: skip

    def test_only_a_process_with_a_file_on_the_mount_is_named_for_its_load(self):
        """2026-12-06: a process's bytes are every disk's, so a build on the local disk
        was named for the shared disk's load. Whatever the bytes, a process that holds no
        file on the mount is never chosen; the whole is what the slice moved on that
        disk, a process weighs at most that, and where the slice moved nothing there
        nobody is named."""
        before = {"bytes": {"10:7": 0, "30:7": 0, "40:7": 0}, "slice": 100}
        for build in (1, G, 500 * G):  # the property: at any size of the other disk's I/O
            now = {"10:7": {"pid": 10, "comm": "rsync", "bytes": 4 * G, "keep": False, "on": True},
                   "30:7": {"pid": 30, "comm": "cc1", "bytes": build, "keep": False, "on": False},
                   "40:7": {"pid": 40, "comm": "idle", "bytes": 0, "keep": False, "on": True}}  # fmt: skip
            with self.subTest(build=build):
                got = login_procs.named(now, 100 + 4 * G, before)
                self.assertEqual([(r["pid"], r["part"]) for r in got], [(10, 1.0)])
                self.assertEqual(login_procs.named(now, 100, before), [], "nothing moved on that disk")
        # both hold files there: neither weighs more than the slice moved on the disk
        now = {"10:7": {"pid": 10, "comm": "rsync", "bytes": 1 * G, "keep": False, "on": True},
               "30:7": {"pid": 30, "comm": "cc1", "bytes": 99 * G, "keep": False, "on": True}}  # fmt: skip
        self.assertEqual([r["part"] for r in login_procs.named(now, 100 + G, before)], [0.5, 0.5])

    def test_what_a_process_holds_is_its_directory_and_its_open_files(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as mount:
            proc(d, 10, "rsync")
            proc(d, 11, "cc1")
            proc(d, 12, "gone")
            there = os.stat(mount).st_dev
            os.symlink(mount, Path(d, "10", "cwd"))
            Path(d, "10", "fd").mkdir()
            os.symlink("/proc/self/status", Path(d, "11", "cwd"))  # on procfs: another device
            Path(d, "11", "fd").mkdir()
            os.symlink(Path(mount, "closed-meanwhile"), Path(d, "11", "fd", "3"))
            for pid in (10, 11):
                shutil.copy("/proc/self/mountinfo", Path(d, str(pid), "mountinfo"))
            self.assertEqual(
                [login_procs.has_file_on(d, pid, there) for pid in (10, 11, 12)], [True, False, False],
                "what cannot be read holds nothing",
            )  # fmt: skip
            self.assertEqual(login_procs.sample(1003, d, device=there)["10:7"]["on"], True)
            self.assertNotIn("on", login_procs.sample(1003, d)["10:7"])

    def test_the_slices_bytes_are_every_disks_or_one(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d, "user.slice", "user-1003.slice")
            base.mkdir(parents=True)
            (base / "io.stat").write_text("8:0 rbytes=10 wbytes=5 rios=1 wios=1\n8:16 rbytes=1 wbytes=2\n")
            self.assertEqual(login_procs.slice_bytes(1003, d), 18)
            self.assertEqual(login_procs.slice_bytes(1003, d, disk="8:16"), 3)
            self.assertEqual(login_procs.slice_bytes(1003, d, disk="9:0"), 0, "a disk it never touched")
            self.assertIsNone(login_procs.slice_bytes(1004, d))


@unittest.skipUnless(hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"), "no pidfd here")
class End(unittest.TestCase):
    """On a child of this test, in this account's own slice."""

    def child(self, *argv, **kw):
        child = subprocess.Popen(argv, **kw)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        return child

    def key(self, child):
        row = login_procs.describe("/proc", child.pid)
        if row is None or row["slice_uid"] != os.getuid():  # none, or another's: su within a session
            self.skipTest("this test does not run in its account's own user slice")
        return row["key"]

    def test_it_is_told_to_end_then_made_to(self):
        child = self.child("sleep", "300")
        self.assertTrue(login_procs.end(self.key(child), os.getuid()))
        self.assertEqual(child.wait(timeout=5), -signal.SIGTERM)
        stubborn = self.child(sys.executable, "-c", "import signal,time; signal.signal(15, signal.SIG_IGN); "
                              "print(1, flush=True); time.sleep(300)", stdout=subprocess.PIPE)  # fmt: skip
        stubborn.stdout.read(1)  # it ignores SIGTERM by now
        self.addCleanup(stubborn.stdout.close)
        self.assertTrue(login_procs.end(self.key(stubborn), os.getuid(), grace=0.5))
        self.assertEqual(stubborn.wait(timeout=5), -signal.SIGKILL)

    def test_a_process_still_there_after_sigkill_is_not_gone(self):
        """A task in uninterruptible sleep takes no signal until its wait ends: end()
        waits after SIGKILL too, and says it is not gone. Here a stand-in /proc keeps
        showing the child (signalled for real) as running."""
        child = self.child("sleep", "300")
        key = self.key(child)
        start = int(key.split(":")[1])
        clock = iter(range(0, 1000))
        with tempfile.TemporaryDirectory() as d:
            proc(d, child.pid, "sleep", uid=os.getuid(), slice_uid=os.getuid(), start=start, state="D")
            # The stand-in clock passes the grace at once; each wait lasts until SIGTERM has
            # ended the child, which a busy host does later than the SIGKILL after it.
            got = login_procs.end(key, os.getuid(), proc_root=d, grace=3, clock=lambda: next(clock),
                                  sleep=lambda s: os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT))  # fmt: skip
        self.assertFalse(got)
        self.assertEqual(child.wait(timeout=5), -signal.SIGTERM, "it was signalled through its pidfd")

    def test_nothing_else_is_ever_signalled(self):
        child = self.child("sleep", "300")
        key = self.key(child)
        with self.assertRaises(PermissionError, msg="another account's"):
            login_procs.end(key, os.getuid() + 1)
        with tempfile.TemporaryDirectory() as d:  # what a session stands on, by its name
            os.symlink(shutil.which("sleep"), f"{d}/screen")
            kept = self.child(f"{d}/screen", "300")
            # exec closes the pipe Popen waits on before it gives the process its new name.
            end = time.monotonic() + bounds.CHILD
            while Path(f"/proc/{kept.pid}/comm").read_text() != "screen\n" and time.monotonic() < end:
                time.sleep(0.01)
            with self.assertRaises(PermissionError, msg="what a session stands on"):
                login_procs.end(self.key(kept), os.getuid())
            self.assertIsNone(kept.poll())
            kept.kill()
            kept.wait()
        pid, start = key.split(":")
        self.assertTrue(
            login_procs.end(f"{pid}:{int(start) + 1}", os.getuid()), "another process had that pid: gone"
        )
        self.assertIsNone(child.poll(), "and the one that has it now is left alone")


if __name__ == "__main__":
    unittest.main()
