"""cluster_tools.people_renumber (playbooks/utilities/people-renumber.yml), run from the
package as roles/cluster_tools_lib ships it. Nothing is chowned: the walk's system calls
are recorded, on a tree of the test's own files."""

import importlib
import io
import json
import os
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "roles/cluster_tools_lib"
SHARED = [p.replace("{{ role_path }}/../../", "") for p in
          yaml.safe_load((LIB / "vars/main.yml").read_text())["_cluster_tools_lib_shared_modules"]]  # fmt: skip

PACKAGE = Path(tempfile.mkdtemp())
(PACKAGE / "cluster_tools").mkdir()
for source in sorted((LIB / "files/cluster_tools").glob("*.py")) + [ROOT / p for p in SHARED]:
    shutil.copy(source, PACKAGE / "cluster_tools" / source.name)
for name in [m for m in sys.modules if m == "cluster_tools" or m.startswith("cluster_tools.")]:
    del sys.modules[name]
sys.path.insert(0, str(PACKAGE))
pr = importlib.import_module("cluster_tools.people_renumber")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import swaps  # noqa: E402

SETXATTR = os.setxattr  # the real one: the tests of the walk stand in for it

sys.path.remove(str(PACKAGE))

UID, GID = os.getuid(), os.getgid()

# alice and bob swap numbers here (each wants the other's), carol keeps hers, svc is a
# service account the roster does not name.
LINES = {
    "passwd": [
        "root:x:0:0:root:/root:/bin/bash",
        "alice:x:1001:1001::/home/alice:/bin/bash",
        "bob:x:1002:1002::/home/bob:/bin/bash",
        "carol:x:1003:1003::/home/carol:/bin/bash",
        "svc:x:22078:22078::/local/svc:/usr/sbin/nologin",
    ],
    "group": [
        "root:x:0:",
        "alice:x:1001:",
        "bob:x:1002:",
        "carol:x:1003:",
        "sudo:x:27:alice",
        "svc:x:22078:",
    ],
    "subuid": ["alice:100000:65536", "bob:165536:65536", "root:1000000:65536"],
    "subgid": ["alice:100000:65536", "bob:165536:65536", "root:1000000:65536"],
}
CFG = {
    "people": {
        "alice": {"uid": 1002, "gid": 1002},
        "bob": {"uid": 1001, "gid": 1001},
        "carol": {"uid": 1003, "gid": 1003},
        "dave": {"uid": 1004, "gid": 1004},
    },
    "subids": {"alice": {"start": 165536, "count": 65536}, "bob": {"start": 100000, "count": 65536}},
    "record": "/nonexistent",
}


def tearDownModule():
    shutil.rmtree(PACKAGE)


class Plan(unittest.TestCase):
    def test_swapped_numbers_move_once_each(self):
        moves = pr.plan(CFG, LINES)
        self.assertEqual(moves["uids"], {1001: 1002, 1002: 1001})
        self.assertEqual(moves["gids"], {1001: 1002, 1002: 1001})
        self.assertEqual(moves["subuids"], [[100000, 65536, 165536], [165536, 65536, 100000]])
        self.assertEqual(moves["refused"], [])

    def test_matching_accounts_plan_nothing(self):
        cfg = dict(CFG, people={"carol": {"uid": 1003, "gid": 1003}}, subids={})
        moves = pr.plan(cfg, LINES)
        self.assertEqual((moves["accounts"], moves["groups"], moves["subuids"]), ([], [], []))

    def test_a_number_a_service_holds_is_refused(self):
        cfg = dict(CFG, people={"carol": {"uid": 22078, "gid": 1003}}, subids={})
        self.assertIn("held by svc", pr.plan(cfg, LINES)["refused"][0])
        cfg = dict(CFG, people={"carol": {"uid": 1003, "gid": 27}}, subids={})
        self.assertIn("held by group sudo", pr.plan(cfg, LINES)["refused"][0])

    def test_a_range_over_one_not_moved_is_refused(self):
        cfg = dict(CFG, subids={"alice": {"start": 1000000, "count": 65536}})
        self.assertTrue(any("overlaps root's" in why for why in pr.plan(cfg, LINES)["refused"]))

    def test_rewritten_files(self):
        new = pr.rewritten(LINES, pr.plan(CFG, LINES), CFG["subids"])
        self.assertIn("alice:x:1002:1002::/home/alice:/bin/bash", new["passwd"])
        self.assertIn("bob:x:1001:1001::/home/bob:/bin/bash", new["passwd"])
        self.assertIn("svc:x:22078:22078::/local/svc:/usr/sbin/nologin", new["passwd"])
        self.assertIn("sudo:x:27:alice", new["group"])
        self.assertEqual(new["subuid"], ["alice:165536:65536", "bob:100000:65536", "root:1000000:65536"])

    def test_a_range_is_its_owners_not_whatever_starts_where_it_did(self):
        lines = dict(LINES, subuid=["alice:100000:65536", "guest:100000:10"])
        cfg = dict(CFG, subids={"alice": {"start": 700000, "count": 65536}})
        new = pr.rewritten(lines, pr.plan(cfg, lines), cfg["subids"])
        self.assertEqual(new["subuid"], ["alice:700000:65536", "guest:100000:10"])

    def test_a_smaller_range_grows_once_and_moves_no_number(self):
        """Its line kept its own count, so each plan found the same move again and the
        playbook, which asks for an empty one at its end, never passed."""
        cfg = dict(CFG, people={}, subids={"alice": {"start": 100000, "count": 65536}})
        lines = dict(LINES, subuid=["alice:100000:10", "bob:165536:65536"])
        moves = pr.plan(cfg, lines)
        self.assertEqual((moves["subuids"], moves["refused"]), ([[100000, 10, 100000]], []))
        self.assertIsNone(pr.mapper({}, moves["subuids"])(100005))
        after = pr.rewritten(lines, moves, cfg["subids"])
        self.assertEqual(after["subuid"], ["alice:100000:65536", "bob:165536:65536"])
        self.assertEqual(pr.plan(cfg, after)["subuids"], [])
        beside = dict(lines, subuid=["alice:100000:10", "guest:100500:10"])
        self.assertIn("overlaps guest's", pr.plan(cfg, beside)["refused"][0])

    def test_an_entry_without_its_numbers_is_refused_by_name(self):
        for name, line in (("passwd", "+::::::"), ("group", "wheel"), ("subuid", "alice:x:1")):
            with self.subTest(line), self.assertRaisesRegex(pr.CannotRun, f"/etc/{name}: an entry without"):
                pr.plan(CFG, dict(LINES, **{name: [line]}))

    def test_a_line_ends_at_a_newline_alone(self):
        with tempfile.TemporaryDirectory() as etc:
            name = "alice:x:1001:1001:A\fB\u2028C:/home/alice:/bin/bash"
            Path(etc, "passwd").write_text(f"{name}\n\n# x\n", encoding="utf-8")
            Path(etc, "subuid").write_text("")
            lines = pr.read_lines(etc)
            self.assertEqual((lines["passwd"], lines["subuid"]), ([name, "", "# x"], []))
            pr.write_databases(lines, etc)
            self.assertEqual(Path(etc, "passwd").read_text(encoding="utf-8"), f"{name}\n\n# x\n")
            self.assertEqual(Path(etc, "subuid").read_text(), "")
            Path(etc, "group").write_bytes(b"caf\xe9:x:5:\n")
            with self.assertRaisesRegex(pr.CannotRun, "group: not UTF-8"):
                pr.read_lines(etc)

    def test_mapper_ranges(self):
        new = pr.mapper({1001: 1002}, [[100000, 65536, 300000]])
        self.assertEqual((new(1001), new(100005), new(165536), new(7)), (1002, 300005, None, None))


class OtherGroups(unittest.TestCase):
    def test_a_shared_group_in_the_way_moves_too(self):
        lines = dict(
            LINES,
            passwd=LINES["passwd"] + ["erin:x:1006:1006::/home/erin:/bin/bash"],
            group=LINES["group"] + ["erin:x:1006:", "lab:x:1005:erin"],
        )
        cfg = dict(CFG, people=dict(CFG["people"], erin={"uid": 1005, "gid": 1005}))
        refused = pr.plan(cfg, lines)["refused"]
        self.assertTrue([r for r in refused if "held by group lab" in r])
        moves = pr.plan(dict(cfg, groups={"lab": 50001}), lines)
        self.assertEqual(moves["refused"], [])
        self.assertIn(["lab", 1005, 50001], moves["groups"])
        self.assertEqual((moves["gids"][1005], moves["gids"][1006]), (50001, 1005))

    def test_one_gid_of_two_groups_is_refused(self):
        lines = dict(LINES, group=LINES["group"] + ["twin:x:1001:"])
        refused = pr.plan(CFG, lines)["refused"]
        self.assertTrue([r for r in refused if "GID 1001 is held by several groups" in r], refused)


class Acl(unittest.TestCase):
    def test_named_entries_move(self):
        acl = struct.pack("<I", 2) + b"".join(
            struct.pack("<HHI", tag, 7, number)
            for tag, number in ((0x01, 0xFFFFFFFF), (0x02, 1001), (0x08, 1002), (0x20, 0xFFFFFFFF))
        )
        new = pr.acl_renumbered(acl, pr.mapper({1001: 1002}, []), pr.mapper({1002: 1001}, []))
        self.assertEqual(struct.unpack_from("<HHI", new, 12)[2], 1002)
        self.assertEqual(struct.unpack_from("<HHI", new, 20)[2], 1001)
        self.assertIsNone(pr.acl_renumbered(acl, pr.mapper({}, []), pr.mapper({}, [])))


class Mounts(unittest.TestCase):
    def test_one_path_per_device_local_only(self):
        info = tempfile.NamedTemporaryFile("w", delete=False)
        info.write(
            "22 1 259:4 / / rw - ext4 /dev/a rw\n"
            "30 22 259:1 / /media/ssd\\040one rw - xfs /dev/b rw\n"
            "31 22 259:1 /sw /sw rw - xfs /dev/b rw\n"
            "32 22 0:5 / /run rw - tmpfs tmpfs rw\n"
            "33 22 0:50 / /mnt/nfs rw - nfs4 h:/x rw\n"
        )
        info.close()
        self.addCleanup(os.unlink, info.name)
        self.assertEqual(pr.filesystems(info.name), [("259:1", "/media/ssd one"), ("259:4", "/")])


class Processes(unittest.TestCase):
    def setUp(self):
        self.proc = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.proc)
        for pid, ppid, uid in ((10, 1, 1001), (11, 10, 1001), (12, 1, 1001), (13, 1, 120000), (14, 1, 1003)):
            (self.proc / str(pid)).mkdir()
            (self.proc / str(pid) / "stat").write_text(f"{pid} (x y) S {ppid} 0 0\n")
            (self.proc / str(pid) / "status").write_text(f"Name:\tx\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")

    def test_ancestors_spared_ranges_ended(self):
        self.assertEqual(pr.ancestors(11, str(self.proc)), {10, 11})
        moves = pr.mapper({1001: 1002}, [[100000, 65536, 300000]])
        self.assertEqual(sorted(pr.processes_of(moves, {10, 11}, str(self.proc))), [12, 13])


class Ending(unittest.TestCase):
    """The end of a process of the old numbers: a child of the test's, the only one ever found."""

    def end(self, moves):
        """What became of the child, where the first look finds it and MOVES says whether what
        has its number by the time of the signal is of a number that moves."""
        child = subprocess.Popen(["sleep", "60"])
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        looks = [[child.pid]]
        with mock.patch.object(pr, "processes_of", lambda *_: looks.pop() if looks else []):
            pr.end_processes(lambda uid: UID + 1 if moves else None, set(), wait=0)
        try:
            return child.wait(timeout=5 if moves else 0.3)
        except subprocess.TimeoutExpired:
            return None

    def test_one_that_moves_is_ended(self):
        self.assertEqual(self.end(True), -signal.SIGTERM)

    def test_another_that_has_its_number_by_then_is_not(self):
        self.assertIsNone(self.end(False))

    def test_one_that_ended_meanwhile_is_nothing(self):
        child = subprocess.Popen(["true"])
        child.wait()
        with mock.patch.object(pr, "processes_of", side_effect=[[child.pid], [], [], [], []]):
            pr.end_processes(lambda uid: None, set(), wait=0)


class Walking(unittest.TestCase):
    """The walk on a tree of the test's own files, its owner moved to another number."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / "d/e").mkdir(parents=True)
        (self.tmp / "d/e/f").write_text("x")
        os.link(self.tmp / "d/e/f", self.tmp / "d/g")
        (self.tmp / "s").write_text("x")
        os.chmod(self.tmp / "s", 0o4755)
        os.symlink("d", self.tmp / "l")
        self.calls = []

        def noted(name):
            def call(entry, *more):  # what is changed is an entry held open: which one, by its path
                self.calls.append((name, os.path.relpath(self.held(entry), self.tmp), *more))

            return call

        for owner, name in ((pr.files, "give"), (pr.os, "chmod"), (pr.os, "setxattr")):
            patch = mock.patch.object(owner, name, noted(name))
            patch.start()
            self.addCleanup(patch.stop)

    @staticmethod
    def held(entry):
        """The path of the entry held open as ENTRY, a descriptor or its name in /proc."""
        return os.readlink(entry if isinstance(entry, str) else f"/proc/self/fd/{entry}")

    def test_every_entry_once_bits_back(self):
        uid = pr.mapper({UID: UID + 1}, [])
        counts = pr.Walk("0:0", str(self.tmp), uid, pr.mapper({}, []), workers=3).run()
        chowned = sorted(c[1] for c in self.calls if c[0] == "give")
        self.assertEqual(len([p for p in chowned if p in ("d/e/f", "d/g")]), 1)
        self.assertEqual(sorted(set(chowned) - {"d/e/f", "d/g"}), [".", "d", "d/e", "l", "s"])
        self.assertIn(("chmod", "s", 0o4755), self.calls)
        self.assertEqual((counts["seen"], counts["changed"], counts["errors"]), (7, 6, 0))

    def test_capabilities_back_after_the_owner(self):
        real = pr.os.getxattr
        self.addCleanup(setattr, pr.os, "getxattr", real)

        def getxattr(path, name, **kw):
            if name == pr.CAPABILITY and self.held(path).endswith("/s"):
                return b"caps"
            return real(path, name, **kw)

        pr.os.getxattr = getxattr
        pr.Walk("0:0", str(self.tmp), pr.mapper({UID: UID + 1}, []), pr.mapper({}, []), workers=2).run()
        on_s = [c for c in self.calls if c[1] == "s"]
        self.assertEqual([c[0] for c in on_s], ["give", "chmod", "setxattr"])
        self.assertEqual(on_s[-1][2:], (pr.CAPABILITY, b"caps"))

    def test_the_numbers_in_a_real_acl_move(self):
        """Read of the file itself, however it is held: of a file with nothing else to move, of a
        directory's two, and beside a new owner."""
        named = struct.pack("<I", 2) + b"".join(
            struct.pack("<HHI", *entry)
            for entry in ((1, 7, 0xFFFFFFFF), (2, 4, 70001), (4, 4, 0xFFFFFFFF), (16, 4, 0xFFFFFFFF), (32, 0, 0xFFFFFFFF))
        )  # fmt: skip
        for path, name in (("s", pr.ACL_ACCESS), ("d", pr.ACL_ACCESS), ("d", pr.ACL_DEFAULT)):
            try:
                SETXATTR(self.tmp / path, name, named)
            except OSError as e:
                self.skipTest(f"no ACLs on this filesystem: {e}")
        for owner in ({}, {UID: UID + 1}):
            with self.subTest(owner=owner):
                self.calls.clear()
                walk = pr.Walk(
                    "0:0", str(self.tmp), pr.mapper({**owner, 70001: 70002}, []), pr.mapper({}, []), workers=1
                )
                walk.run()
                wanted = pr.acl_renumbered(named, {70001: 70002}.get, {}.get)
                found = sorted(c[1:] for c in self.calls if c[0] == "setxattr")
                self.assertEqual(
                    found,
                    [
                        ("d", pr.ACL_ACCESS, wanted),
                        ("d", pr.ACL_DEFAULT, wanted),
                        ("s", pr.ACL_ACCESS, wanted),
                    ],
                )

    def test_a_file_put_in_anothers_place_is_judged_itself(self):
        """The one looked at moves; what has its name by the time it is given keeps its own."""
        other = self.tmp / "other"
        other.write_text("x")
        ino, moved = other.stat().st_ino, self.tmp / "s"
        uid = pr.mapper({UID: UID + 1}, [])

        def act(*_):
            os.rename(moved, self.tmp / "aside")
            os.rename(other, moved)

        def of_s(name, *_):
            return os.path.basename(str(name)) == "s"

        with swaps.anothers(other), swaps.given() as given:
            walk = pr.Walk("0:0", str(self.tmp), uid, pr.mapper({}, []), workers=1)
            with swaps.after("getxattr", act, of_s) as done:
                walk.run()
        self.assertTrue(done)
        self.assertNotIn(ino, given)

    def test_nothing_to_move_touches_nothing(self):
        pr.Walk("0:0", str(self.tmp), pr.mapper({}, []), pr.mapper({}, []), workers=2).run()
        self.assertEqual(self.calls, [])

    def test_an_error_is_said_as_the_system_does(self):
        walk = pr.Walk("0:0", str(self.tmp), pr.mapper({}, []), pr.mapper({}, []), workers=1)
        walk.error("/x", OSError(5, "Input/output error"))
        walk.error("/y", ValueError("odd"))
        self.assertEqual(walk.counts["first_errors"], ["/x: Input/output error", "/y: ValueError('odd')"])


class UidDirs(unittest.TestCase):
    """Directories named by a UID follow their person; swapped names move once."""

    def test_swap_and_one_made_ahead(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        for uid in (1001, 1002, 1003, 1004):
            (tmp / f"user-{uid}").mkdir()
            (tmp / f"user-{uid}" / "owner").write_text(str(uid))
        done = pr.move_uid_dirs(
            [str(tmp / "user-{uid}"), str(tmp / "absent/{uid}")], {1001: 1002, 1002: 1001, 1003: 1004}
        )
        self.assertEqual((tmp / "user-1002/owner").read_text(), "1001")
        self.assertEqual((tmp / "user-1001/owner").read_text(), "1002")
        self.assertEqual((tmp / "user-1004/owner").read_text(), "1003")
        self.assertEqual((tmp / "user-1004.before-renumber/owner").read_text(), "1004")
        self.assertFalse((tmp / "user-1003").exists())
        self.assertEqual(len(done), 4)
        self.assertEqual(sorted(p.name for p in tmp.iterdir() if p.name.endswith(".renumbering")), [])


class Apply(unittest.TestCase):
    """apply's order and its refusals, on files of a temporary /etc; the walk and the
    process ending stand in."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.etc = self.tmp / "etc"
        self.etc.mkdir()
        for name, lines in LINES.items():
            (self.etc / name).write_text("\n".join(lines) + "\n")
        self.cfg = dict(CFG, record=str(self.tmp / "record"))
        for name, value in (("NOLOGIN", str(self.tmp / "nologin")), ("end_processes", lambda *a: None)):
            self.addCleanup(setattr, pr, name, getattr(pr, name))
            setattr(pr, name, value)
        self.locked = []

        @contextmanager
        def locked():
            self.locked.append("taken")
            yield
            self.locked.append("given back")

        self.addCleanup(setattr, pr, "databases_locked", pr.databases_locked)
        pr.databases_locked = locked

    def walk(self, uid, gid, workers, out):
        self.assertTrue(os.path.exists(pr.NOLOGIN))
        self.assertEqual(self.locked, ["taken"], "held from before the first change to the last")
        self.assertEqual(uid(1001), 1002)
        return [{"path": "/", "seen": 1, "changed": 1}]

    def test_apply_then_nothing_left(self):
        result = pr.apply(self.cfg, out=io.StringIO(), etc=str(self.etc), walk=self.walk)
        self.assertTrue(result["changed"])
        self.assertFalse(os.path.exists(pr.NOLOGIN))
        self.assertIn("alice:x:1002:1002::/home/alice:/bin/bash", (self.etc / "passwd").read_text())
        state = json.loads((self.tmp / "record/state.json").read_text())
        self.assertEqual(state["state"], "done")
        self.assertTrue((self.tmp / "record/passwd.before").exists())
        self.locked.clear()
        again = pr.apply(self.cfg, out=io.StringIO(), etc=str(self.etc), walk=self.walk)
        self.assertEqual(again, {"changed": False})

    def test_a_walk_cut_short_stops_the_next_apply(self):
        def broken(*a):
            raise OSError(5, "Input/output error")

        with self.assertRaises(OSError):
            pr.apply(self.cfg, out=io.StringIO(), etc=str(self.etc), walk=broken)
        self.assertFalse(os.path.exists(pr.NOLOGIN))
        self.assertIn("alice:x:1001:", (self.etc / "passwd").read_text())
        with self.assertRaisesRegex(pr.CannotRun, "stopped while it walked"):
            pr.apply(self.cfg, out=io.StringIO(), etc=str(self.etc), walk=self.walk)

    def test_a_lock_that_cannot_be_had_changes_nothing(self):
        """Taken only for the last step, it failed with every file renumbered and the accounts
        not: the record then says walking, and no later apply goes on."""

        @contextmanager
        def busy():
            raise pr.CannotRun("lckpwdf: Interrupted system call")
            yield

        pr.databases_locked = busy
        with self.assertRaisesRegex(pr.CannotRun, "lckpwdf"):
            pr.apply(self.cfg, out=io.StringIO(), etc=str(self.etc), walk=self.fail)
        self.assertFalse(os.path.exists(pr.NOLOGIN) or (self.tmp / "record").exists())

    def test_a_directory_whose_place_is_taken_is_refused_before_anything_changes(self):
        dirs = self.tmp / "dirs"
        cfg = dict(self.cfg, uid_dirs=[f"{dirs}/user-{{uid}}"], subids={},
                   people={"alice": {"uid": 1500, "gid": 1001}})  # fmt: skip
        (dirs / "user-1001").mkdir(parents=True)
        (dirs / "user-1500.before-renumber").mkdir()
        self.assertEqual(pr.places_taken(cfg["uid_dirs"], {1001: 1500}), [], "nothing is at the new name")
        (dirs / "user-1500").mkdir()
        with self.assertRaisesRegex(pr.CannotRun, r"user-1500\.before-renumber is there"):
            pr.apply(cfg, out=io.StringIO(), etc=str(self.etc), walk=self.fail)
        self.assertFalse(os.path.exists(pr.NOLOGIN) or (self.tmp / "record/state.json").exists())
        (dirs / "user-1500.before-renumber").rmdir()
        (dirs / "user-1001.renumbering").mkdir()
        self.assertIn("user-1001.renumbering is there", pr.places_taken(cfg["uid_dirs"], {1001: 1500})[0])

    def test_logins_open_again_when_closing_them_failed(self):
        def full(path, text):
            Path(path).write_text(text)
            raise OSError(28, "No space left on device", path)

        with mock.patch.object(pr, "write_atomic", full), self.assertRaises(OSError):
            pr.apply(self.cfg, out=io.StringIO(), etc=str(self.etc), walk=self.fail)
        self.assertFalse(os.path.exists(pr.NOLOGIN))

    def test_logins_an_administrator_closed_stay_closed(self):
        """Theirs was written over, and removed at the end: people logged in where somebody
        still worked."""
        for theirs in ("Disks are being replaced until 18:00.\n", ""):
            (self.etc / "passwd").write_text("\n".join(LINES["passwd"]) + "\n")
            Path(pr.NOLOGIN).write_text(theirs)
            self.locked.clear()
            result = pr.apply(self.cfg, out=io.StringIO(), etc=str(self.etc), walk=self.walk)
            self.assertEqual((result["changed"], Path(pr.NOLOGIN).read_text()), (True, theirs))
        Path(pr.NOLOGIN).write_text(pr.CLOSED)  # of a run that was killed
        (self.etc / "passwd").write_text("\n".join(LINES["passwd"]) + "\n")
        self.locked.clear()
        pr.apply(self.cfg, out=io.StringIO(), etc=str(self.etc), walk=self.walk)
        self.assertFalse(os.path.exists(pr.NOLOGIN))

    def test_refused_changes_nothing(self):
        cfg = dict(self.cfg, people={"carol": {"uid": 22078, "gid": 1003}}, subids={})
        with self.assertRaisesRegex(pr.CannotRun, "held by svc"):
            pr.apply(cfg, out=io.StringIO(), etc=str(self.etc), walk=self.walk)
        self.assertFalse(os.path.exists(pr.NOLOGIN))
        self.assertEqual((self.etc / "passwd").read_text().splitlines(), LINES["passwd"])


class Config(unittest.TestCase):
    def test_bad_entries_refused(self):
        path = Path(tempfile.mkdtemp()) / "c.json"
        self.addCleanup(shutil.rmtree, path.parent)
        path.write_text(json.dumps(dict(CFG, people={"a": {"uid": "1"}})))
        with self.assertRaisesRegex(Exception, "people: each a"):
            pr.load_config(str(path))
        path.write_text(json.dumps(dict(CFG, uid_dirs=["/var/lib/x/user"])))
        with self.assertRaisesRegex(Exception, "uid_dirs"):
            pr.load_config(str(path))


class Slurm(unittest.TestCase):
    """slurmdbd and slurmctld keep the number they first read for a person (Slurm's FAQ)."""

    def test_the_daemons_that_run_here_start_anew(self):
        play = yaml.safe_load((ROOT / "playbooks/utilities/people-renumber.yml").read_text())[0]
        names = [t["name"] for t in play["tasks"]]
        task = play["tasks"][names.index("Let Slurm's daemons read the people's new numbers")]
        self.assertGreater(
            names.index(task["name"]),
            names.index("Check every account, group and range has the roster's numbers"),
        )
        unit = task["systemd_unit"]
        self.assertEqual(task["loop"], ["slurmdbd.service", "slurmctld.service"])
        self.assertEqual((unit["state"], unit["start"], unit["own_files"]), ("current", False, False))
        self.assertTrue(unit["reads"].endswith("/state.json"), "what a renumbering writes last")
        self.assertNotIn("when", task, "a run cut short before this is made good by the next")


if __name__ == "__main__":
    unittest.main()
