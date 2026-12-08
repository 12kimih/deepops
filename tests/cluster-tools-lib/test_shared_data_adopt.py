"""cluster_tools.shared_data adopt and verify: a published dataset someone has in their home
becomes shared data by renames, whole or not at all, with a link left where each file was
and everything else in the folder untouched; its contents are then compared with the
names git gave them (scripts/deepops/hub_manifest.py)."""

import hashlib
import json
import os
import pwd
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "scripts/deepops"))
import hub_manifest  # noqa: E402
from cluster_tools import shared_data, shared_data_adopt  # noqa: E402

ME = pwd.getpwuid(os.getuid()).pw_name
FILES = {
    "README.md": (b"read me\n", False),
    "A/EN/0.tar": (b"a" * 9000, True),
    "B/EN/0.tar": (b"b" * 9000, True),
}


def git_name(content, lfs):
    if lfs:
        content = b"version https://git-lfs.github.com/spec/v1\noid sha256:%s\nsize %d\n" % (
            hashlib.sha256(content).hexdigest().encode(), len(content))  # fmt: skip
    done = subprocess.run(["git", "hash-object", "--stdin"], input=content, capture_output=True, check=True)
    return done.stdout.decode().strip()


class Adopt(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(os.path.realpath(tmp.name))
        self.root, self.home = base / "shared", base / "home/work/set"
        (self.root / "datasets").mkdir(parents=True)
        for path, (content, _) in {
            **FILES,
            ".cache/x.lock": (b"", False),
            "A/mine.txt": (b"mine", False),
        }.items():
            (self.home / path).parent.mkdir(parents=True, exist_ok=True)
            (self.home / path).write_bytes(content)
        self.manifest = base / "manifest.json"
        self.manifest.write_text(json.dumps({"url": "https://hub.example/set", "revision": "r1", "files": {
            p: {"size": len(c), "oid": git_name(c, lfs), "lfs": lfs} for p, (c, lfs) in FILES.items()}}))  # fmt: skip
        self.cfg = {"root": str(self.root), "kinds": ["datasets"], "writer": ME, "budget": 1 << 20,
                    "ledger": str(base / "ledger.json"), "command": "/c", "config": "/c.json"}  # fmt: skip
        self.started = []
        self.place = self.root / "datasets/set"

    def adopt(self, **cfg):
        return shared_data.adopt({**self.cfg, **cfg}, "datasets", "set", str(self.home), str(self.manifest), ME,
                                 1000, start=self.started.append, writer=(os.getuid(), os.getgid()))  # fmt: skip

    def verify(self):
        return shared_data.verify(self.cfg, "datasets", "set", now=lambda: 2000, pace=lambda size: None)

    def entry(self):
        return shared_data.read_ledger(self.cfg).get("datasets/set")

    def test_the_published_files_move_and_nothing_else(self):
        self.assertEqual(self.adopt()["files"], 3)
        there = sorted(str(p.relative_to(self.place)) for p in self.place.rglob("*") if p.is_file())
        self.assertEqual(there, sorted(FILES))
        for path, (content, _) in FILES.items():
            self.assertFalse((self.place / path).is_symlink())
            self.assertEqual(os.readlink(self.home / path), str(self.place / path))
            self.assertEqual((self.home / path).read_bytes(), content)  # as before, through the link
        self.assertEqual((self.home / "A/mine.txt").read_bytes(), b"mine")
        self.assertTrue((self.home / ".cache/x.lock").exists())
        self.assertEqual(self.place.stat().st_mode & 0o7777, 0o2755)
        entry = self.entry()
        self.assertEqual(
            (entry["state"], entry["requester"], entry["revision"], entry["bytes"]), ("done", ME, "r1", 18008)
        )
        self.assertEqual(self.started[0][-3:], ["verify", "datasets", "set"])

    def test_its_contents_prove_themselves(self):
        self.adopt()
        self.assertEqual(self.verify(), {"verified": "datasets/set", "files": 3})
        self.assertEqual(self.entry()["verified"], {"files": 3, "bad": [], "at": 2000})
        # What was read is not read again; a file found different is.
        with mock.patch.object(shared_data_adopt, "oid_of", side_effect=AssertionError("read again")):
            self.verify()

    def test_a_file_of_the_right_size_and_another_content_is_found(self):
        (self.home / "B/EN/0.tar").write_bytes(b"c" * 9000)
        self.adopt()
        with self.assertRaisesRegex(shared_data.Error, "1 files differ.*B/EN/0.tar"):
            self.verify()
        self.assertEqual(len(self.entry()["verified"]["bad"]), 1)

    def test_one_file_not_as_published_moves_nothing(self):
        def short(path):
            path.write_bytes(b"cut")

        def gone(path):
            path.unlink()

        def link(path):
            path.rename(path.with_suffix(".real"))
            path.symlink_to(path.with_suffix(".real"))

        def two_names(path):
            os.link(path, path.with_suffix(".second"))

        for change in (short, gone, link, two_names):
            with self.subTest(change.__name__):
                self.setUp()
                change(self.home / "B/EN/0.tar")
                with self.assertRaisesRegex(shared_data_adopt.Error, "1 of 3 files are not as published"):
                    self.adopt()
                self.assertFalse((self.home / "A/EN/0.tar").is_symlink())
                self.assertFalse(self.place.exists())
                self.assertIsNone(self.entry())

    def test_a_folder_reached_through_a_link_is_refused(self):
        real = self.home.with_name("real")
        self.home.rename(real)
        self.home.symlink_to(real)
        with self.assertRaises(shared_data_adopt.Error):
            self.adopt()

    def test_a_run_cut_short_is_finished_by_the_next(self):
        take, calls = shared_data_adopt.take, []

        def cut(*args):
            calls.append(args)
            if len(calls) == 3:
                raise OSError("stopped")
            take(*args)

        with mock.patch.object(shared_data_adopt, "take", cut), self.assertRaises(OSError):
            self.adopt()
        self.assertFalse(self.place.exists())
        self.adopt()
        self.verify()

    def test_an_entry_there_or_past_the_budget_is_refused(self):
        with self.assertRaisesRegex(shared_data.Error, "budget"):
            self.adopt(budget=1000)
        self.adopt()
        with self.assertRaisesRegex(shared_data.Error, "exists already"):
            self.adopt()

    def test_a_manifest_names_files_below_the_entry_only(self):
        for path in ("../x", "/x", "a//b", "./x"):
            with self.subTest(path):
                good = {"size": 1, "oid": "0" * 40, "lfs": False}
                self.manifest.write_text(json.dumps({"url": "u", "revision": "r", "files": {path: good}}))
                with self.assertRaisesRegex(shared_data_adopt.Error, "not a manifest"):
                    shared_data_adopt.load_manifest(str(self.manifest))

    def test_removing_the_entry_takes_its_manifest(self):
        self.adopt()
        self.verify()
        shared_data.remove(self.cfg, "datasets", "set")
        left = [p.name for p in Path(self.cfg["ledger"]).parent.glob("datasets-set*")]
        self.assertEqual(left, [])


class Pace(unittest.TestCase):
    def test_reading_is_held_to_the_rate(self):
        at = [0.0]
        pace = shared_data_adopt.pacer(100, clock=lambda: at[0], sleep=lambda s: at.__setitem__(0, at[0] + s))
        for _ in range(10):
            pace(100)
        self.assertGreaterEqual(at[0], 9)


class Manifest(unittest.TestCase):
    def test_every_page_of_the_revision_it_is_now(self):
        pages = {
            "https://huggingface.co/api/datasets/o/n/revision/main": ({"id": "O/n", "sha": "c1"}, None),
            "https://huggingface.co/api/datasets/O/n/tree/c1?recursive=true&limit=1000": (
                [{"type": "directory", "path": "d"}, {"type": "file", "path": "R", "size": 1, "oid": "a"}], "more"),
            "more": ([{"type": "file", "path": "d/t", "size": 2, "oid": "b", "lfs": {"oid": "*"}}], None),
        }  # fmt: skip
        self.assertEqual(hub_manifest.manifest("datasets/o/n", read=pages.__getitem__), {
            "url": "https://huggingface.co/datasets/O/n", "revision": "c1",
            "files": {"R": {"size": 1, "oid": "a", "lfs": False}, "d/t": {"size": 2, "oid": "b", "lfs": True}}})  # fmt: skip
        with self.assertRaises(ValueError):
            hub_manifest.manifest("o/n", read=pages.__getitem__)


if __name__ == "__main__":
    unittest.main()
