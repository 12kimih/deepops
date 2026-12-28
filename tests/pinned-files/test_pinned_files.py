"""tests/lib/pinned_files.py: a pinned file is fetched once for every host that sees the clone,
by a program of its own, and only the pinned bytes are ever given or kept."""

import hashlib
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/lib"))
import containers  # noqa: E402
import pinned_files  # noqa: E402

URL = "https://example.org/tool.deb"
DATA = b"the pinned bytes"
PIN = "sha256:" + hashlib.sha256(DATA).hexdigest()


class Pinned(unittest.TestCase):
    def setUp(self):
        held = tempfile.TemporaryDirectory()
        self.addCleanup(held.cleanup)
        self.dir = Path(held.name)
        self.kept = self.dir / "git/deepops-files"
        (self.dir / "git").mkdir()
        self.asked = self.dir / "asked"
        for patch in (
            mock.patch.object(containers, "kept", lambda image: self.dir / "git/deepops-images/x.tar"),
            mock.patch.dict(os.environ, PATH=f"{self.dir}:{os.environ['PATH']}"),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def network(self, data):
        """A curl that writes DATA to its --output, or fails where DATA is None."""
        curl = self.dir / "curl"
        source = self.dir / "source"
        source.write_bytes(data or b"")
        curl.write_text(f"""#!/bin/sh
echo "$*" >> '{self.asked}'
while [ "$1" != --output ]; do shift; done
{"echo 'no route' >&2; exit 7" if data is None else f"cat '{source}' > " + '"$2"'}
""")
        curl.chmod(curl.stat().st_mode | stat.S_IXUSR)

    def get(self):
        return pinned_files.pinned(URL, PIN, self.dir / "got").read_bytes()

    def test_it_is_fetched_once_and_kept(self):
        self.network(DATA)
        self.assertEqual([self.get(), self.get()], [DATA, DATA])
        asked = self.asked.read_text().splitlines()
        self.assertEqual(len(asked), 1)
        self.assertTrue(asked[0].endswith(URL))
        self.assertEqual([p.read_bytes() for p in self.kept.iterdir()], [DATA])

    def test_other_bytes_are_neither_given_nor_kept(self):
        self.network(b"something else")
        with self.assertRaisesRegex(AssertionError, "not the pinned sha256"):
            self.get()
        self.assertFalse(self.kept.exists() or (self.dir / "got").exists())

    def test_a_kept_file_that_spoiled_is_fetched_again(self):
        self.network(DATA)
        self.get()
        next(self.kept.iterdir()).write_bytes(b"cut sho")
        self.assertEqual(self.get(), DATA)
        self.assertEqual(next(self.kept.iterdir()).read_bytes(), DATA)

    def test_a_network_that_does_not_answer_is_said(self):
        self.network(None)
        with self.assertRaisesRegex(containers.NotHere, "no route"):
            self.get()


if __name__ == "__main__":
    unittest.main()
