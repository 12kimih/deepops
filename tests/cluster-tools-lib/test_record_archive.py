"""cluster_tools.record_archive: what a service deletes by age is kept, whole, first."""

import contextlib
import gzip
import io
import json
import os
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import config, record_archive  # noqa: E402

DAY = 86400
NOW = 1_800_000_000


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.root, self.source = self.tmp / "archive", self.tmp / "source"
        self.root.mkdir()
        self.source.mkdir()
        self.said = []

    def put(self, name, text, age):
        path = self.source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text)
        os.utime(path, (NOW - age * DAY,) * 2)
        return path

    def run_once(self, kind="files", age=2):
        record = {"kind": kind, "path": str(self.source), "min_age_days": age}
        cfg = {"dir": str(self.root), "records": {"r": record}}
        with contextlib.redirect_stderr(io.StringIO()) as self.err:
            return record_archive.run(cfg, now=NOW, log=self.said.append)

    def kept(self):
        return sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob("*") if p.is_file())


class Files(Base):
    def test_a_finished_file_is_kept_whole_and_the_source_stays(self):
        source = self.put("n1/day/syslog.log", b"line\n" * 1000, 3)
        self.put("n1/today/syslog.log", b"still written\n", 0)
        self.assertEqual(self.run_once(), 0)
        self.assertEqual(self.kept(), ["r/n1/day/syslog.log.gz"])
        copy = self.root / "r/n1/day/syslog.log.gz"
        self.assertEqual(gzip.decompress(copy.read_bytes()), source.read_bytes())
        self.assertEqual((copy.stat().st_mode & 0o777, int(copy.stat().st_mtime)), (0o600, NOW - 3 * DAY))
        self.run_once()
        self.assertEqual(self.said, ["record archive: r: 1 kept", "record archive: r: 0 kept"])

    def test_one_written_to_again_is_kept_anew(self):
        self.put("a", b"first", 9)
        self.run_once()
        self.put("a", b"first and more", 3)
        self.run_once()
        self.assertEqual(gzip.decompress((self.root / "r/a.gz").read_bytes()), b"first and more")

    def test_a_copy_that_does_not_read_back_takes_no_name(self):
        self.put("a", b"text", 9)
        with mock.patch.object(record_archive, "_digest", return_value="other"):
            self.assertEqual(self.run_once(), 1)
        self.assertEqual(self.kept(), [], "no half copy is left either")
        self.assertIn("does not read back", self.err.getvalue())

    def test_a_copy_is_its_owners_alone_from_its_first_byte(self):
        """It took its mode once it was whole: until then a login that reached it read
        the logs in it. One
        a killed run left, readable to all, is not written on either."""
        self.put("a", b"text", 9)
        self.put("block/meta.json", json.dumps({"minTime": 0, "maxTime": 1000, "ulid": "X"}).encode(), 9)
        modes = []

        def looked(of):
            def spy(*args, **kw):
                modes.extend(p.stat().st_mode & 0o777 for p in self.root.rglob("*.partial"))
                return of(*args, **kw)

            return spy

        old = os.umask(0o022)
        self.addCleanup(os.umask, old)
        copying, adding = record_archive.shutil.copyfileobj, tarfile.TarFile.add
        for kind, left in (("files", "a.gz"), ("blocks", "1970-01-01_1970-01-01_X.tar.gz")):
            with self.subTest(kind):
                modes.clear()
                (self.root / "r").mkdir(exist_ok=True)
                partial = self.root / "r" / f"{left}.partial"
                partial.write_bytes(b"half")
                partial.chmod(0o644)
                with mock.patch.object(record_archive.shutil, "copyfileobj", looked(copying)), \
                        mock.patch.object(tarfile.TarFile, "add", looked(adding)):  # fmt: skip
                    self.assertEqual(self.run_once(kind), 0, self.err.getvalue())
                self.assertIn(f"r/{left}", self.kept())
                self.assertEqual(set(modes), {0o600})

    def test_one_that_cannot_be_kept_keeps_none_of_the_others_back(self):
        """Those after it by name were not kept that day nor any other, and the service
        deleted them by age."""
        self.put("a", b"text", 9)
        self.put("b" * 250, b"its copy's name is too long", 9)
        self.put("bb" + "b" * 253, b"it cannot even be looked for", 9)
        self.put("c", b"text", 9)
        self.assertEqual(self.run_once(), 1)
        self.assertEqual(self.kept(), ["r/a.gz", "r/c.gz"])
        self.assertEqual(self.said, ["record archive: r: 2 kept"])
        self.assertRegex(self.err.getvalue(), r"r: OSError: 2 not kept: .*b+: OSError: .*File name too long")

    def test_one_removed_since_the_look_is_no_failure(self):
        self.put("a", b"text", 9)
        self.put("b", b"text", 9)
        keep = record_archive.keep_file

        def late(source, target):
            if source.name == "a":
                source.unlink()
            keep(source, target)

        with mock.patch.object(record_archive, "keep_file", late):
            self.assertEqual(self.run_once(), 0)
        self.assertEqual((self.kept(), self.said), (["r/b.gz"], ["record archive: r: 1 kept"]))


class Blocks(Base):
    def block(self, name, age, level=3):
        about = {"ulid": name, "minTime": (NOW - (age + 9) * DAY) * 1000, "maxTime": (NOW - age * DAY) * 1000}
        self.put(f"{name}/meta.json", json.dumps({**about, "compaction": {"level": level}}).encode(), age)
        self.put(f"{name}/chunks/000001", b"\0" * 5000, age)
        self.put(f"{name}/index", b"index", age)

    def test_a_block_is_kept_once_its_newest_sample_is_old_enough(self):
        self.block("01OLD", 40)
        self.block("01YOUNG", 10)
        self.put("wal/00000001", b"wal", 90)
        self.assertEqual(self.run_once("blocks", 31), 0)
        [name] = self.kept()
        self.assertRegex(name, r"^r/\d{4}-\d\d-\d\d_\d{4}-\d\d-\d\d_01OLD\.tar\.gz$")
        with tarfile.open(self.root / name) as tar:
            self.assertEqual(
                sorted(tar.getnames()), ["01OLD/chunks/000001", "01OLD/index", "01OLD/meta.json"]
            )
        self.run_once("blocks", 31)
        self.assertEqual(self.said[-1], "record archive: r: 0 kept")

    def test_a_block_that_does_not_say_its_time_keeps_none_of_the_others_back(self):
        self.block("01OLD", 40)
        for name, text in (("00BROKEN", b"{"), ("00EMPTY", b"{}"), ("00LIST", b"[]")):
            self.put(f"{name}/meta.json", text, 40)
        self.assertEqual(self.run_once("blocks", 31), 1)
        self.assertEqual(len(self.kept()), 1)
        self.assertIn("3 not kept: ", self.err.getvalue())


class Refusals(Base):
    def test_an_archive_directory_that_is_not_there_is_never_made(self):
        """Its filesystem is not mounted: the copies would fill the disk under it."""
        self.root.rmdir()
        with self.assertRaisesRegex(OSError, "mounted"):
            self.run_once()
        self.assertFalse(self.root.exists())

    def test_one_record_that_fails_stops_no_other_and_fails_the_run(self):
        self.put("a", b"text", 9)
        good = {"kind": "files", "path": str(self.source), "min_age_days": 2}
        cfg = {"dir": str(self.root), "records": {"gone": {**good, "path": "/nonexistent"}, "good": good}}
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(record_archive.run(cfg, now=NOW, log=self.said.append), 1)
        self.assertEqual(self.kept(), ["good/a.gz"])

    def test_a_setting_it_cannot_use_is_refused(self):
        good = {"kind": "files", "path": "/a", "min_age_days": 1}
        for records, where in (
            ({"dir": "relative", "records": {"r": good}}, "dir"),
            ({"dir": "/a", "records": {"r": {**good, "kind": "other"}}}, "records.r"),
            ({"dir": "/a", "records": {"r": {**good, "path": ""}}}, "records.r"),
            ({"dir": "/a", "records": {"r": {**good, "min_age_days": 0}}}, "records.r"),
            ({"dir": "/a", "records": {"a/b": good}}, "records.a/b"),
            ({"dir": "/a", "records": {"r": {**good, "more": 1}}}, "records.r"),
        ):
            path = self.tmp / "config.json"
            path.write_text(json.dumps(records))
            with self.subTest(where), self.assertRaisesRegex(config.ConfigError, where):
                record_archive.load_config(str(path))


if __name__ == "__main__":
    unittest.main()
