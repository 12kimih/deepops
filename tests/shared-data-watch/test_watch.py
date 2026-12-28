"""The shared data's open watch (roles/shared_data_watch/files/shared-data-watch.py):
events read by handle, the directories marked, and every case the watch cannot vouch
for counted as opened now, so nothing is judged unused early."""

import contextlib
import importlib.util
import io
import json
import os
import signal
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "watch", ROOT / "roles/shared_data_watch/files/shared-data-watch.py"
)
watch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watch)


class FakeKernel:
    """Handles by inode number; marks recorded; paths in REFUSE cannot be marked."""

    def __init__(self, refuse=()):
        self.marks, self.refuse, self.fd = [], set(refuse), None

    def handle(self, path):
        return (1, os.stat(path).st_ino.to_bytes(8, "little"))

    def mark(self, path):
        if path in self.refuse:
            raise PermissionError(13, f"fanotify_mark {path}: Permission denied")
        self.marks.append(path)


def event(handle, name, mask=watch.FAN_OPEN):
    """One event as the kernel writes it: metadata, then a DFID_NAME record."""
    htype, hbytes = handle
    name_b = name.encode() + b"\0"
    body = b"\0" * watch.FSID_BYTES + watch.HANDLE.pack(len(hbytes), htype) + hbytes + name_b
    body += b"\0" * (-(watch.INFO.size + len(body)) % 4)
    info = watch.INFO.pack(watch.INFO_DFID_NAME, 0, watch.INFO.size + len(body)) + body
    meta = watch.META.pack(
        watch.META.size + len(info), watch.METADATA_VERSION, 0, watch.META.size, mask, -1, 4242
    )
    return meta + info


def overflow():
    return watch.META.pack(
        watch.META.size, watch.METADATA_VERSION, 0, watch.META.size, watch.FAN_Q_OVERFLOW, -1, 0
    )


class Tree(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name, "shared")
        for p in ("datasets/imagenet/train", "datasets/imagenet/val", "models/hub/a/b"):
            (root / p).mkdir(parents=True)
        (root / "datasets/imagenet/train/shard-0.tar").write_text("x")
        (root / "datasets/coco.tar").write_text("x")
        (root / "models/hub/a/b/w.bin").write_text("x")
        self.root = root
        self.cfg = {"root": str(root), "kinds": ["datasets", "models", "containers"],
                    "state": str(Path(self.tmp.name, "state.json")), "textfile": str(Path(self.tmp.name, "w.prom")),
                    "rescan_seconds": 600, "save_seconds": 60, "person_uids": [[1000, 60000]], "service_uids": []}  # fmt: skip
        self.clock = [1_000_000]

    def make(self, kernel=None, boot="b2", persons=False):
        return watch.Watch(self.cfg, kernel or FakeKernel(), now=lambda: self.clock[0],
                           boot=lambda: boot, persons=lambda: persons)  # fmt: skip

    def handle(self, rel):
        return FakeKernel().handle(self.root / rel)


class Events(Tree):
    def test_an_open_is_its_directorys_handle_and_its_name(self):
        buf = event((1, b"\x01\x02"), "shard-0.tar") + event((7, b"abc"), "w.bin", watch.FAN_OPEN_EXEC)
        got = list(watch.events(buf))
        self.assertEqual(got, [(watch.FAN_OPEN, [((1, b"\x01\x02"), "shard-0.tar")]),
                               (watch.FAN_OPEN_EXEC, [((7, b"abc"), "w.bin")])])  # fmt: skip

    def test_a_record_cut_short_or_of_another_version_is_refused(self):
        buf = event((1, b"\x01"), "f")
        with self.assertRaises(ValueError):
            list(watch.events(buf[:-4]))
        bad = bytearray(buf)
        bad[4] = 2
        with self.assertRaises(ValueError):
            list(watch.events(bytes(bad)))


class Marks(Tree):
    def test_every_directory_of_each_entry_and_each_kind_is_marked(self):
        kernel = FakeKernel()
        w = self.make(kernel)
        w.scan()
        rel = sorted(os.path.relpath(p, self.root) for p in kernel.marks)
        self.assertEqual(rel, ["datasets", "datasets/imagenet", "datasets/imagenet/train", "datasets/imagenet/val",
                               "models", "models/hub", "models/hub/a", "models/hub/a/b"])  # fmt: skip
        self.assertEqual(w.unmarked, set())

    def test_an_open_deep_in_an_entry_or_of_a_file_beside_the_kinds_entries_is_that_entry(self):
        w = self.make()
        w.start({"boot_id": "b1", "stopped": 1, "last": {}})
        self.clock[0] += 100
        w.take(event(self.handle("models/hub/a/b"), "w.bin") + event(self.handle("datasets"), "coco.tar"))
        self.assertEqual(w.last, {"models/hub": self.clock[0], "datasets/coco.tar": self.clock[0]})

    def test_an_open_in_a_directory_not_of_the_data_is_nothing(self):
        w = self.make()
        w.start({"boot_id": "b1", "stopped": 1, "last": {}})
        w.take(event((9, b"elsewhere"), "f"))
        self.assertEqual(w.last, {})

    def test_a_directory_that_cannot_be_marked_makes_its_entry_opened_at_every_scan(self):
        w = self.make(FakeKernel(refuse={str(self.root / "datasets/imagenet/val")}))
        w.start({"boot_id": "b1", "stopped": 1, "last": {}})
        self.assertEqual(w.unmarked, {"datasets/imagenet"})
        self.assertIn('shared_data_watch_unmarked_info{entry="datasets/imagenet"} 1\n', w.metrics())
        self.assertEqual(w.last, {"datasets/imagenet": 1_000_000})
        self.clock[0] += 600
        w.scan()
        self.assertEqual(w.last["datasets/imagenet"], 1_000_600)

    def test_a_new_directory_is_marked_at_the_next_scan_and_a_gone_entry_forgotten(self):
        kernel = FakeKernel()
        w = self.make(kernel)
        w.start({"boot_id": "b1", "stopped": 1, "last": {"datasets/old": 5}})
        self.assertNotIn("datasets/old", w.last)
        (self.root / "datasets/imagenet/test").mkdir()
        w.scan()
        self.assertIn(str(self.root / "datasets/imagenet/test"), kernel.marks)


class Uncertain(Tree):
    def test_a_clean_stop_in_an_earlier_boot_before_any_person_keeps_the_times(self):
        w = self.make(boot="b2")
        self.assertTrue(w.start({"boot_id": "b1", "stopped": 999, "last": {"datasets/coco.tar": 5}}))
        self.assertEqual(w.last, {"datasets/coco.tar": 5})

    def test_each_case_it_cannot_vouch_for_makes_every_entry_opened_now(self):
        now = self.clock[0]
        everything = {"datasets/coco.tar": now, "datasets/imagenet": now, "models/hub": now}
        for why, state, persons in (
            ("no state", None, False),
            ("stopped uncleanly", {"boot_id": "b1", "stopped": None, "last": {}}, False),
            ("stopped in this boot", {"boot_id": "b2", "stopped": 999, "last": {}}, False),
            ("a person's process runs", {"boot_id": "b1", "stopped": 999, "last": {}}, True),
        ):
            with self.subTest(why):
                w = self.make(boot="b2", persons=persons)
                self.assertFalse(w.start(state))
                self.assertEqual(w.last, everything)

    def test_an_overflow_makes_every_entry_opened_now(self):
        w = self.make()
        w.start({"boot_id": "b1", "stopped": 1, "last": {}})
        self.clock[0] += 50
        w.take(overflow())
        self.assertEqual(set(w.last.values()), {self.clock[0]})
        self.assertEqual(len(w.last), 3)
        self.assertEqual(w.overflows, 1)

    def test_a_time_never_goes_back(self):
        w = self.make()
        w.start({"boot_id": "b1", "stopped": 1, "last": {"models/hub": 2_000_000}})
        w.take(event(self.handle("models/hub"), "a"))
        self.assertEqual(w.last["models/hub"], 2_000_000)

    def test_a_person_is_a_uid_in_the_ranges_and_no_service_account(self):
        with tempfile.TemporaryDirectory() as proc:
            Path(proc, "1").mkdir()
            Path(proc, "self").mkdir()
            mine = os.getuid()
            self.assertTrue(watch.person_running([[mine, mine]], [], proc))
            self.assertFalse(watch.person_running([[mine, mine]], [mine], proc))
            self.assertFalse(watch.person_running([[mine + 1, mine + 5]], [], proc))


class Saved(Tree):
    def test_the_state_and_the_textfile_say_each_entry(self):
        w = self.make()
        w.start(None)
        watch.save(self.cfg, w, stopped=1_000_001)
        state = json.loads(Path(self.cfg["state"]).read_text())
        self.assertEqual(state["stopped"], 1_000_001)
        self.assertEqual(state["boot_id"], "b2")
        text = Path(self.cfg["textfile"]).read_text()
        self.assertIn('shared_data_watch_last_open_timestamp_seconds{entry="models/hub"} 1000000', text)
        self.assertIn("shared_data_watch_marks 8", text)
        self.assertNotIn("shared_data_watch_unmarked_info{", text)
        self.assertIn("shared_data_watch_last_success_timestamp_seconds 1000000", text)
        self.assertEqual(watch.read_state(self.cfg["state"])["last"], w.last)

    def test_a_damaged_state_is_set_aside_and_an_unreadable_one_ends_the_run(self):
        path = Path(self.cfg["state"])
        path.write_text("{")
        self.assertIsNone(watch.read_state(self.cfg["state"]))
        self.assertEqual([p.read_text() for p in path.parent.glob(path.name + ".bad.*")], ["{"])
        self.assertFalse(path.exists())
        path.mkdir()
        with self.assertRaises(OSError):
            watch.read_state(self.cfg["state"])

    def test_the_configuration_is_checked(self):
        path = Path(self.tmp.name, "cfg.json")
        path.write_text(json.dumps(self.cfg))
        self.assertEqual(watch.main([str(path), "check"]), 0)
        path.write_text(json.dumps({**self.cfg, "kinds": ["a/b"]}))
        self.assertEqual(watch.main([str(path), "check"]), 1)
        path.write_text(json.dumps({**self.cfg, "extra": 1}))
        self.assertEqual(watch.main([str(path), "check"]), 1)


class Stop(Tree):
    def test_the_signal_ends_the_wait_at_once(self):
        kernel = FakeKernel()
        kernel.fd, events = os.pipe2(os.O_NONBLOCK)
        kernel.init, kernel.read = lambda: None, lambda: b""
        for fd in (kernel.fd, events):
            self.addCleanup(os.close, fd)
        self.addCleanup(signal.set_wakeup_fd, -1)
        for number in (signal.SIGTERM, signal.SIGINT):
            self.addCleanup(signal.signal, number, signal.getsignal(number))
        threading.Timer(0.3, os.kill, (os.getpid(), signal.SIGTERM)).start()
        begun = time.monotonic()
        with mock.patch.object(watch, "Kernel", lambda: kernel), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(watch.run(self.cfg), 0)
        self.assertLess(time.monotonic() - begun, self.cfg["save_seconds"] / 4)
        self.assertIsNotNone(json.loads(Path(self.cfg["state"]).read_text())["stopped"])


if __name__ == "__main__":
    unittest.main()
