"""roles/recorded_files: a name the caller no longer publishes leaves its directories, and
nothing else in them is touched (its module, run by Ansible)."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402


class RecordedFiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.record = self.dir / "state" / "recorded" / "names"
        self.bin, self.doc = self.dir / "bin", self.dir / "doc"
        for d in (self.bin, self.doc):
            d.mkdir()

    def files(self, *names):
        for name in names:
            for d in (self.bin, self.doc):
                (d / name).write_text(name)

    def there(self):
        return sorted(str(p.relative_to(self.dir)) for d in (self.bin, self.doc) for p in d.iterdir())

    def publish(self, names, retired=(), check=False, dirs=None):
        args = {"record": str(self.record), "names": list(names), "retired": list(retired),
                "dirs": dirs or [str(self.bin), str(self.doc)]}  # fmt: skip
        argv = ["ansible", "localhost", "-M", "roles/recorded_files/library", "-m", "recorded_files",
                "-a", json.dumps(args)] + (["--check", "--diff"] if check else [])  # fmt: skip
        env = unrecorded.env(
            ANSIBLE_LOAD_CALLBACK_PLUGINS="1", ANSIBLE_STDOUT_CALLBACK="ansible.builtin.json"
        )
        done = subprocess.run(
            argv, cwd=ROOT, capture_output=True, text=True, env=env, timeout=unrecorded.TIMEOUT
        )
        return json.loads(done.stdout)["plays"][0]["tasks"][0]["hosts"]["localhost"]

    def test_a_dropped_and_a_retired_name_go_and_what_others_put_there_stays(self):
        self.files("a", "b", "theirs", "old")
        got = self.publish(["b", "a", "a"])
        self.assertEqual((got["changed"], got["removed"]), (True, []))
        self.assertEqual(self.record.read_text(), "a\nb\n")
        self.assertEqual((self.record.stat().st_mode & 0o777, self.record.parent.stat().st_mode & 0o777), (0o644, 0o755))  # fmt: skip
        self.assertFalse(self.publish(["a", "b"])["changed"], "a rerun")
        preview = self.publish(["b", "c"], retired=["old", "never"], check=True)
        gone = [str(d / n) for n in ("a", "old") for d in (self.bin, self.doc)]
        self.assertEqual((preview["changed"], preview["removed"]), (True, gone))
        self.assertEqual(preview["diff"][0]["prepared"], "".join(f"remove {p}\n" for p in gone))
        self.assertEqual((preview["diff"][1]["before"], preview["diff"][1]["after"]), ("a\nb\n", "b\nc\n"))
        self.assertEqual(
            (len(self.there()), self.record.read_text()), (8, "a\nb\n"), "--check writes nothing"
        )
        self.assertEqual(self.publish(["b", "c"], retired=["old", "never"])["removed"], gone)
        self.assertEqual(self.there(), ["bin/b", "bin/theirs", "doc/b", "doc/theirs"])

    def test_nothing_published_leaves_no_record(self):
        self.files("a")
        self.publish(["a"])
        self.assertTrue(self.publish([])["changed"])
        self.assertEqual((self.there(), self.record.exists()), ([], False))
        self.assertFalse(self.publish([])["changed"])

    def test_a_directory_goes_whole_and_a_link_alone(self):
        self.files("keep")
        (self.bin / "d").mkdir()
        (self.bin / "d" / "f").write_text("x")
        (self.bin / "l").symlink_to(self.doc)
        self.publish(["d", "l"])
        self.publish([])
        self.assertEqual(self.there(), ["bin/keep", "doc/keep"])

    def test_a_mode_changed_by_hand_is_mended(self):
        self.publish(["a"])
        self.record.chmod(0o600)
        self.assertTrue(self.publish(["a"], check=True)["changed"])
        self.assertTrue(self.publish(["a"])["changed"])
        self.assertEqual(self.record.stat().st_mode & 0o777, 0o644)

    def test_what_names_no_file_is_refused_and_nothing_removed(self):
        self.files("a")
        for bad in (dict(names=["x/y"]), dict(names=["a"], retired=[".."]), dict(names=[], dirs=["bin"])):
            self.assertTrue(self.publish(**bad)["failed"], bad)
        self.record.parent.mkdir(parents=True)
        self.record.write_text("..\n")
        self.assertIn("not '..'", self.publish(["a"])["msg"], "a record edited by hand")
        self.assertEqual(self.there(), ["bin/a", "doc/a"])


if __name__ == "__main__":
    unittest.main()
