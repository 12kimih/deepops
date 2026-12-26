"""cluster_tools.procfs, and that every reader of /proc goes through it: a process chooses
its name, and one the kernel cut in the middle of a letter ended each run of host-evidence,
one with a line break of its own passed for root's."""

import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "roles/cluster_tools_lib/files"), str(ROOT / "tests/lib")]
from cluster_tools import (container_gc, egress_metrics, forbidden, host_evidence, io_usage, login_leftovers,  # noqa: E402
                           login_load, login_procs, procfs)  # fmt: skip
from repo_scan import tracked  # noqa: E402

KOREAN = "1학습프로그램".encode()[:15]  # as the kernel keeps it: cut in a letter's middle
SPOOF = b"x\x0bUid:\t0\t0\t0\t0"[:15]  # a line's end to str.splitlines(), none to the kernel


def process(root, pid, name, uid=1001, ppid=1, start=500):
    d = Path(root, str(pid))
    d.mkdir()
    (d / "comm").write_bytes(name + b"\n")
    (d / "status").write_bytes(
        b"Name:\t"
        + name
        + b"\nState:\tS (sleeping)\nPPid:\t%d\nUid:\t%d\t%d\t%d\t%d\n" % (ppid, uid, uid, uid, uid)
    )
    (d / "stat").write_bytes(
        b"%d (" % pid + name + b") S %d " % ppid + b" ".join([b"0"] * 17) + b" %d 0\n" % start
    )
    (d / "cgroup").write_text(f"0::/user.slice/user-{uid}.slice/session-1.scope\n")
    (d / "cmdline").write_bytes(name + b"\0--run\0")
    (d / "io").write_text("rchar: 1\nwchar: 1\nsyscr: 1\nsyscw: 1\nread_bytes: 5\nwrite_bytes: 7\n"
                          "cancelled_write_bytes: 0\n")  # fmt: skip
    (d / "fd").mkdir()


class Names(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        process(self.root, 10, KOREAN)
        process(self.root, 11, SPOOF)

    def test_a_name_no_text_holds_ends_no_reader(self):
        with self.assertRaises(UnicodeDecodeError):
            KOREAN.decode()  # five letters alone are 15 bytes, and whole
        for pid in (10, 11):
            with self.subTest(pid=pid):
                self.assertEqual(procfs.uid(procfs.read(f"{self.root}/{pid}/status")), 1001)
                self.assertTrue(procfs.comm(self.root, pid))
                self.assertFalse(forbidden.gone(self.root, pid, 500))
                self.assertEqual(login_procs.describe(self.root, pid)["uid"], 1001)
                self.assertEqual(egress_metrics.process(self.root, pid, [(1000, 2000)])[0], 1001)
                self.assertEqual(io_usage.process(self.root, str(pid))[3], 1001)
                self.assertTrue(login_load._stat(self.root, pid))
        self.assertEqual({p.uid for p in login_leftovers.read(self.root).values()}, {1001})
        self.assertEqual(set(container_gc.processes(self.root)), {1001})
        self.assertEqual(host_evidence.uid_of(host_evidence.read(f"{self.root}/11/status")), 1001)

    def test_a_process_gone_is_none(self):
        self.assertIsNone(procfs.read(f"{self.root}/99/status"))
        self.assertIsNone(procfs.uid(None))
        self.assertEqual((procfs.comm(self.root, 99), procfs.fields(None), procfs.lines(None)), ("", {}, []))
        self.assertTrue(forbidden.gone(self.root, 99, 500))

    def test_parents_in_a_circle_end(self):
        a = login_leftovers.read(self.root)[10]
        b = login_leftovers.read(self.root)[11]
        a.children[:], b.children[:] = [b], [a]
        self.assertEqual(login_leftovers.tree(a), [a, b])


class OneReader(unittest.TestCase):
    def test_nothing_reads_a_process_by_itself(self):
        """Every file under /proc/PID is read by procfs (or as bytes, its own business)."""
        reads = re.compile(
            r"""(open\(|read_text\().*(proc_root|/proc/)|"(?:comm|status|stat|cmdline)"\)\.read_text\("""
        )
        own = [
            f"{path.name}:{n}: {line.strip()}"
            for path in tracked("roles/cluster_tools_lib/files/cluster_tools/*.py")
            # private_dirs acts on the paths mountinfo names: their very bytes.
            if path.name not in ("procfs.py", "private_dirs.py")
            for n, line in enumerate(path.read_text().splitlines(), 1)
            if reads.search(line) and "uptime" not in line  # no process wrote that
        ]
        self.assertEqual(own, [], "read it with cluster_tools.procfs")


if __name__ == "__main__":
    unittest.main()
