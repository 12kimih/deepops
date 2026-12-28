"""roles/docker_daemon_json/files/daemon-json.py: one owner's keys in daemon.json, and never a
file the installed dockerd would not start with."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/lib"))
import bounds  # noqa: E402

SCRIPT = ROOT / "roles/docker_daemon_json/files/daemon-json.py"
# As dockerd 29.10.2 answers: it knows its options by name.
DOCKERD = """#!/usr/bin/python3 -I
import json, sys
path = next(a.partition("=")[2] for a in sys.argv if a.startswith("--config-file="))
assert "--validate" in sys.argv
odd = sorted(set(json.load(open(path))) - {"live-restore", "log-driver", "data-root"})
if odd:
    sys.exit(f"unable to configure the Docker daemon with file {path}: the following directives "
             f"don't match any configuration option: {', '.join(odd)}")
print("configuration OK")
"""


class DaemonJson(unittest.TestCase):
    def setUp(self):
        held = tempfile.TemporaryDirectory()
        self.addCleanup(held.cleanup)
        self.dir = Path(held.name)
        self.file, self.record = self.dir / "docker/daemon.json", self.dir / "record/docker.json"
        self.bin = self.dir / "bin"
        self.bin.mkdir()

    def apply(self, want, dockerd=True, check=False):
        if dockerd:
            (self.bin / "dockerd").write_text(DOCKERD)
            (self.bin / "dockerd").chmod(0o755)
        text = SCRIPT.read_text().replace('"/usr/bin:/usr/sbin:/usr/local/bin:" + ', "")
        args = {
            "path": str(self.file),
            "record": str(self.record),
            "want": want,
            "drop_if": {},
            "check": check,
        }
        return subprocess.run([sys.executable, "-I", "-c", text], input=json.dumps(args), capture_output=True, text=True,
                              env={**os.environ, "PATH": str(self.bin)}, timeout=bounds.CHILD)  # fmt: skip

    def test_a_file_dockerd_takes_is_written_once(self):
        self.assertEqual(self.apply({"live-restore": True}).returncode, 10)
        self.assertEqual(json.loads(self.file.read_text()), {"live-restore": True})
        self.assertEqual(self.apply({"live-restore": True}).returncode, 0)

    def test_what_dockerd_would_not_start_with_leaves_the_file_and_the_record(self):
        self.apply({"live-restore": True})
        before = self.file.read_text(), self.record.read_text()
        for check in (True, False):  # the preview says it too
            done = self.apply({"live-restore": True, "log-drver": "local"}, check=check)
            self.assertEqual(done.returncode, 1)
            self.assertIn("log-drver", done.stderr)
            self.assertIn("stays as it was", done.stderr)
            self.assertEqual((self.file.read_text(), self.record.read_text()), before)

    def test_where_docker_is_only_to_come_the_keys_are_shown(self):
        self.assertEqual(self.apply({"anything": 1}, dockerd=False, check=True).returncode, 10)
        self.assertFalse(self.file.exists())


if __name__ == "__main__":
    unittest.main()
