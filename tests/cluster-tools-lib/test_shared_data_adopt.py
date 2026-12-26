"""cluster_tools.shared_data adopt and verify: published data someone has in their home
becomes shared data by renames, whole (or the part of a publication it has) or not at
all, with a link left where each file was and everything else in the folder untouched;
its contents are then compared with the strongest proof the publisher gives (git's names,
an S3 ETag) or, with none, recorded and their archives checked
(scripts/deepops/data_manifest.py)."""

import hashlib
import io
import json
import os
import pwd
import resource
import subprocess
import sys
import tempfile
import urllib.error
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "scripts/deepops"))
sys.path.insert(0, str(ROOT / "tests/lib"))
import data_manifest  # noqa: E402
import swaps  # noqa: E402
from cluster_tools import files, prom, shared_data, shared_data_adopt  # noqa: E402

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

    def adopt(self, part=False, **cfg):
        return shared_data.adopt({**self.cfg, **cfg}, "datasets", "set", str(self.home), str(self.manifest), ME,
                                 1000, part, start=self.started.append, writer=(os.getuid(), os.getgid()))  # fmt: skip

    def publish(self, files, **doc):
        self.manifest.write_text(json.dumps({"url": "https://pub.example/set", "revision": "r2", **doc,
                                             "files": files}))  # fmt: skip

    def verify(self):
        return shared_data.verify(self.cfg, "datasets", "set", now=lambda: 2000, pace=lambda size: None)

    def entry(self):
        return shared_data.read_ledger(self.cfg).get("datasets/set")

    def exported(self):
        """{(name, part): value} of the verification series metrics() writes."""
        cfg = {**self.cfg, "project": "shared-data", "usage_metrics": False, "textfile_kept": "",
               "textfile": str(Path(self.cfg["ledger"]).with_name("shared-data.prom"))}  # fmt: skip
        shared_data.metrics(cfg, 5000, clock_known=lambda root, clock: (True, "relatime"))
        values = prom.parse(Path(cfg["textfile"]).read_text())
        return {(n, dict(lb)["part"], dict(lb)["user"]): float(v) for (n, lb), v in values.items()
                if n.startswith("shared_data_") and "part" in dict(lb)}  # fmt: skip

    def test_an_adopted_entry_no_verify_finished_is_exported_with_when_it_came(self):
        with shared_data.ledger(self.cfg) as doc:  # a download: no manifest, no verify
            doc["datasets/fetched"] = {"kind": "datasets", "name": "fetched", "requester": "bob",
                                       "asked": 900, "ended": 950, "state": "done"}  # fmt: skip
        self.adopt()
        self.assertEqual(
            self.exported(), {("shared_data_unverified_since_seconds", "datasets/set", ME): 1000}
        )
        self.verify()
        self.assertEqual(self.exported(), {("shared_data_verified_bad_files", "datasets/set", ME): 0})

    def test_the_files_verify_found_differing_are_exported(self):
        (self.home / "B/EN/0.tar").write_bytes(b"c" * 9000)
        self.adopt()
        with self.assertRaises(shared_data.Error):
            self.verify()
        self.assertEqual(self.exported(), {("shared_data_verified_bad_files", "datasets/set", ME): 1})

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
        self.assertEqual(self.entry()["verified"], {"files": 3, "bad": [], "unproved": 0, "at": 2000})
        # What was read is not read again; a file found different is.
        with mock.patch.object(shared_data_adopt, "oid_of", side_effect=AssertionError("read again")):
            self.verify()

    def test_a_part_of_a_publication_is_taken_as_that_part(self):
        """A selection of a large publication (some of a hub repository's files): with
        PART the files the folder lacks are left out and the entry says of how many."""
        (self.home / "B/EN/0.tar").unlink()
        with self.assertRaisesRegex(shared_data_adopt.Error, "1 of 3 files are not as published"):
            self.adopt()
        self.assertEqual(self.adopt(part=True)["files"], 2)
        self.assertEqual((self.entry()["files"], self.entry()["of"], self.entry()["bytes"]), (2, 3, 9008))
        kept = json.loads(Path(shared_data.manifest_of(self.cfg, "datasets", "set")).read_text())
        self.assertEqual(sorted(kept["files"]), ["A/EN/0.tar", "README.md"])
        self.assertEqual(self.verify()["files"], 2)

    def test_a_part_with_a_file_not_as_published_moves_nothing(self):
        (self.home / "B/EN/0.tar").unlink()
        (self.home / "A/EN/0.tar").write_bytes(b"cut")
        with self.assertRaisesRegex(shared_data_adopt.Error, "1 of 3 files are not as published.*A/EN/0.tar"):
            self.adopt(part=True)
        self.assertFalse(self.place.exists())

    def test_a_part_holds_at_least_one_published_file(self):
        self.publish({"elsewhere.bin": {"size": 1, "etag": "0" * 32}})
        with self.assertRaisesRegex(shared_data_adopt.Error, "none of the 1 published files"):
            self.adopt(part=True)

    def test_an_s3_object_proves_itself_by_its_etag(self):
        """ABO's archive is an S3 object of 9873 parts: its ETag is the MD5 of the parts'
        MD5s, which the copy here gives again whatever carried it."""
        content = os.urandom(11 * shared_data_adopt.MIB + 5)
        (self.home / "one.tar").write_bytes(content)
        (self.home / "plain.bin").write_bytes(b"plain")
        parts = [
            content[i : i + 5 * shared_data_adopt.MIB]
            for i in range(0, len(content), 5 * shared_data_adopt.MIB)
        ]
        multi = hashlib.md5(b"".join(hashlib.md5(p).digest() for p in parts)).hexdigest() + "-3"
        self.publish({"one.tar": {"size": len(content), "etag": multi},
                      "plain.bin": {"size": 5, "etag": hashlib.md5(b"plain").hexdigest()}})  # fmt: skip
        self.adopt(budget=1 << 30)
        self.assertEqual(self.verify()["files"], 2)
        self.assertEqual(self.entry()["verified"]["unproved"], 0)

    def test_an_s3_object_of_another_content_is_found(self):
        self.publish({"A/EN/0.tar": {"size": 9000, "etag": "0" * 32 + "-2"}})
        self.adopt(part=True)
        with self.assertRaisesRegex(shared_data.Error, "1 files differ"):
            self.verify()

    def test_the_part_sizes_tried_are_the_whole_mibs_that_give_the_count(self):
        self.assertEqual(shared_data_adopt.part_sizes(165636444160, 9873), [16 * shared_data_adopt.MIB])
        self.assertEqual(
            shared_data_adopt.part_sizes(11 * shared_data_adopt.MIB + 5, 3), [5 * shared_data_adopt.MIB]
        )
        self.assertEqual(shared_data_adopt.part_sizes(100, 3), [])

    def test_a_file_without_a_proof_is_recorded_and_its_archive_checked(self):
        """3D-FUTURE and Toys4k come from a sign-in or a request form: nothing published
        to compare with, so each file's sha256 is recorded, a zip's CRC-32s checked."""
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("model/a.obj", b"v 0 0 0\n" * 500)
        good = buf.getvalue()
        (self.home / "set.zip").write_bytes(good)
        self.publish({"set.zip": {}, "README.md": {}})
        self.adopt()
        kept = json.loads(Path(shared_data.manifest_of(self.cfg, "datasets", "set")).read_text())
        self.assertEqual(kept["files"]["set.zip"], {"size": len(good)}, "the size found, kept")
        self.assertEqual(self.verify()["files"], 2)
        self.assertEqual(self.entry()["verified"]["unproved"], 2)
        found = json.loads(Path(shared_data.manifest_of(self.cfg, "datasets", "set") + ".found").read_text())
        self.assertEqual(found["set.zip"], "sha256:" + hashlib.sha256(good).hexdigest())

    def test_a_zip_whose_member_changed_fails_its_crc(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
            z.writestr("model/a.obj", b"v 0 0 0\n" * 500)
            z.writestr("model/b.obj", b"v 1 1 1\n" * 500)
            z.writestr("model/c.obj", b"v 2 2 2\n" * 500)
        broken = buf.getvalue().replace(b"v 0 0 0", b"v 0 0 1", 1).replace(b"v 2 2 2", b"v 2 2 3", 1)
        (self.home / "set.zip").write_bytes(broken)
        self.publish({"set.zip": {}})
        self.adopt()
        with self.assertRaisesRegex(
            shared_data.Error,
            "fail their own checks.*2 of its 3 members damaged .*: model/a.obj, model/c.obj",
        ):
            self.verify()
        (self.home / "cut.zip").write_bytes(broken[: len(broken) // 2])
        self.assertIn(
            "not a whole zip archive", shared_data_adopt.zip_fault(str(self.home / "cut.zip"), lambda n: None)
        )

    def test_a_member_whose_name_is_no_text_is_a_fault_not_the_end(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
            z.writestr("\u00e9.obj", b"v 0 0 0\n")
            z.writestr("b.obj", b"v 1 1 1\n")
        name, broken = "\u00e9".encode(), b"\xff\xfe"
        path = self.home / "set.zip"
        path.write_bytes(buf.getvalue().replace(name, broken))  # in both places it is written
        self.assertIn("not a whole zip archive", shared_data_adopt.zip_fault(str(path), lambda n: None))
        path.write_bytes(buf.getvalue().replace(name, broken, 1))  # in the member's own header
        self.assertIn("1 of its 2 members damaged", shared_data_adopt.zip_fault(str(path), lambda n: None))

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
        # A download of the same name would begin by removing what was brought so far.
        aside = Path(shared_data.adopting_of(self.cfg, "datasets", "set"))
        self.assertTrue(aside.is_dir())
        self.assertNotEqual(str(aside), shared_data.partial_of(self.cfg, "datasets", "set"))
        with (
            mock.patch.object(shared_data, "public_url"),
            self.assertRaisesRegex(shared_data.Error, "being adopted"),
        ):
            shared_data.fetch(
                {**self.cfg, "hosts": []}, "datasets", "set", "https://example.org/x", "-", "10", ME, 0
            )
        self.adopt()
        self.verify()

    def test_a_file_cut_short_between_its_steps_is_finished_too(self):
        """Stopped right after the rename, the file is the requester's still and has no link:
        the next run found it nowhere, or left no link where its owner's programs look."""
        for owner, step in ((os, "fchown"), (os, "symlink"), (files, "give")):
            with self.subTest(step):
                self.setUp()
                with (
                    mock.patch.object(owner, step, side_effect=OSError(28, "No space left")),
                    self.assertRaises(OSError),
                ):
                    self.adopt()
                self.adopt()
                self.verify()
                for path, (content, _) in FILES.items():
                    self.assertEqual((self.place / path).read_bytes(), content)
                    self.assertEqual(os.readlink(self.home / path), str(self.place / path))

    def test_what_its_owner_put_there_since_stays(self):
        first = sorted(FILES)[0]
        with (
            mock.patch.object(shared_data_adopt.os, "symlink", side_effect=OSError(28, "No space left")),
            self.assertRaises(OSError),
        ):
            self.adopt()
        (self.home / first).write_text("a new one")
        self.adopt()
        self.assertEqual((self.home / first).read_text(), "a new one")

    def test_what_takes_the_name_of_the_link_left_is_not_given(self):
        """Both ways to the link: of a file moved now, and of one a run cut short had moved."""
        for cut in (False, True):
            with self.subTest(cut=cut):
                self.setUp()
                first = sorted(FILES)[0]
                if cut:
                    broken = mock.patch.object(
                        shared_data_adopt.os, "symlink", side_effect=OSError(28, "full")
                    )
                    with broken, self.assertRaises(OSError):
                        self.adopt()
                other = self.home / "another's"
                other.write_text("theirs")
                there = other.stat().st_ino

                def act(*_, first=first, other=other):
                    os.unlink(self.home / first)
                    os.rename(other, self.home / first)

                with swaps.given() as given, swaps.after("symlink", act) as done:
                    self.adopt()
                self.assertTrue(done)
                self.assertNotIn(there, given)
                self.assertEqual((self.home / first).read_text(), "theirs")

    def test_a_directory_cut_short_while_it_was_made_is_whole_in_the_end(self):
        with (
            mock.patch.object(shared_data_adopt.os, "fchown", side_effect=OSError(28, "No space left")),
            self.assertRaises(OSError),
        ):
            self.adopt()
        aside = Path(shared_data.adopting_of(self.cfg, "datasets", "set"))
        with swaps.anothers(aside) as ino, swaps.given() as given:
            self.adopt()
        self.assertIn(ino, given)
        self.assertEqual(self.place.stat().st_mode & 0o7777, 0o2755)

    def test_more_directories_than_may_be_open_are_adopted(self):
        files = {f"d{i:03}/e/f": b"%d" % i for i in range(150)}
        for path, content in files.items():
            (self.home / path).parent.mkdir(parents=True)
            (self.home / path).write_bytes(content)
        self.publish({path: {"size": len(content)} for path, content in files.items()})
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        self.addCleanup(resource.setrlimit, resource.RLIMIT_NOFILE, (soft, hard))
        resource.setrlimit(resource.RLIMIT_NOFILE, (100, hard))
        self.assertEqual(self.adopt()["files"], 150)
        self.assertEqual((self.place / "d149/e/f").read_bytes(), b"149")

    def test_an_account_that_is_not_there_is_a_refusal(self):
        with self.assertRaisesRegex(shared_data_adopt.Error, "no account 'nobody-by-this-name'"):
            shared_data.adopt({**self.cfg, "writer": "nobody-by-this-name"}, "datasets", "set", str(self.home),
                              str(self.manifest), ME, 1000)  # fmt: skip
        with self.assertRaisesRegex(shared_data_adopt.Error, "no account 'nobody-by-this-name'"):
            shared_data.adopt(self.cfg, "datasets", "set", str(self.home), str(self.manifest), "nobody-by-this-name",
                              1000, start=self.started.append, writer=(os.getuid(), os.getgid()))  # fmt: skip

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

    def test_each_file_carries_one_proof_well_formed(self):
        for want in ({"size": 1, "oid": "0" * 40}, {"size": 1, "etag": "x" * 32}, {"size": 1, "etag": "0" * 32, "oid": "0" * 40, "lfs": False},
                     {"size": -1}, {"size": True}, {"sha256": "0" * 64}, {"size": 1, "etag": "0" * 32 + "-0"}):  # fmt: skip
            with self.subTest(want):
                self.publish({"x": want})
                with self.assertRaisesRegex(shared_data_adopt.Error, "not a manifest"):
                    shared_data_adopt.load_manifest(str(self.manifest))
        self.publish({"x": {}, "y": {"size": 2}}, of=1)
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
    def test_every_page_of_the_revision_it_is_now_a_second_apart(self):
        pages = {
            "https://huggingface.co/api/datasets/o/n/revision/main": ({"id": "O/n", "sha": "c1"}, None),
            "https://huggingface.co/api/datasets/O/n/tree/c1?recursive=true&limit=1000": (
                [{"type": "directory", "path": "d"}, {"type": "file", "path": "R", "size": 1, "oid": "a"}], "more"),
            "more": ([{"type": "file", "path": "d/t", "size": 2, "oid": "b", "lfs": {"oid": "*"}}], None),
        }  # fmt: skip
        slept = []
        self.assertEqual(data_manifest.hub("datasets/o/n", read=pages.__getitem__, sleep=slept.append), {
            "url": "https://huggingface.co/datasets/O/n", "revision": "c1",
            "files": {"R": {"size": 1, "oid": "a", "lfs": False}, "d/t": {"size": 2, "oid": "b", "lfs": True}}})  # fmt: skip
        self.assertEqual(slept, [data_manifest.PAGE_PAUSE])
        with self.assertRaises(ValueError):
            data_manifest.hub("o/n", read=pages.__getitem__)

    def test_a_served_file_gives_its_size_and_s3_etag(self):
        headers = {"Content-Length": "165636444160", "ETag": '"c61975986172b501cb9c1a45d33a6f22-9873"',
                   "Last-Modified": "Mon, 17 Jul 2023 15:35:31 GMT"}  # fmt: skip
        doc = data_manifest.served(
            "https://bucket.example/archives/abo-3dmodels.tar", head=lambda url: headers
        )
        self.assertEqual(
            doc["files"],
            {"abo-3dmodels.tar": {"size": 165636444160, "etag": "c61975986172b501cb9c1a45d33a6f22-9873"}},
        )
        self.assertEqual(doc["revision"], "Mon, 17 Jul 2023 15:35:31 GMT")
        other = data_manifest.served(
            "https://x.example/f.zip", "g.zip", head=lambda url: {"Content-Length": "3", "ETag": 'W/"abc"'}
        )
        self.assertEqual(other["files"], {"g.zip": {"size": 3}}, "an ETag that is no MD5 proves nothing")
        for doc in (doc, other, data_manifest.unproved("https://pub.example/form", ["a.zip"])):
            with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
                json.dump(doc, f)
                f.flush()
                shared_data_adopt.load_manifest(f.name)
        with self.assertRaises(ValueError):
            data_manifest.served("http://x.example/f", head=lambda url: {"Content-Length": "1"})

    def test_a_429_is_waited_out_as_asked_a_few_times(self):
        def busy(*args, **kwargs):
            raise urllib.error.HTTPError("u", 429, "busy", {"Retry-After": "7"}, io.BytesIO())

        slept = []
        with mock.patch("urllib.request.urlopen", busy), self.assertRaises(urllib.error.HTTPError) as caught:
            data_manifest._open("u", sleep=slept.append)
        caught.exception.close()
        self.assertEqual(slept, [7] * data_manifest.RETRIES)


if __name__ == "__main__":
    unittest.main()
