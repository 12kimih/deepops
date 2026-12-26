"""scripts/deepops/image_tool.py: a program copied out of its image once, whole."""

import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import image_tool  # noqa: E402

IMAGE = "registry.example/some/tool:v1@sha256:ab"


class ImageTool(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)
        self.patch = patch = unittest.mock.patch.object(image_tool, "home", lambda: self.cache)
        patch.start()
        self.addCleanup(patch.stop)
        self.calls = []

    def docker(self, code=0):
        def run(*args, stdout, stderr):
            self.calls.append(args)
            stdout.write(b"#!/bin/sh\necho it runs\n")
            return subprocess.CompletedProcess(args, code, None, b"no such file")

        return run

    def test_it_is_copied_once_and_runs(self):
        for _ in range(2):
            tool = image_tool.kept(IMAGE, "/bin/tool", self.docker())
        self.assertEqual(subprocess.run([tool], capture_output=True, text=True).stdout, "it runs\n")
        self.assertEqual(self.calls, [("run", "--rm", "--entrypoint", "cat", IMAGE, "/bin/tool")])
        self.assertNotEqual(tool, str(image_tool.place(IMAGE.replace("v1", "v2"), "/bin/tool")))

    def test_every_checkout_of_the_clone_has_the_same(self):
        common = ["git", "-C", ROOT, "rev-parse", "--path-format=absolute", "--git-common-dir"]
        said = subprocess.run(common, capture_output=True, text=True, check=True).stdout.strip()
        self.patch.stop()
        self.addCleanup(self.patch.start)
        self.assertEqual(image_tool.home().parent, Path(said))

    def test_a_copy_that_fails_leaves_nothing(self):
        with self.assertRaisesRegex(RuntimeError, "no such file"):
            image_tool.kept(IMAGE, "/bin/tool", self.docker(code=1))
        self.assertEqual([p for p in self.cache.rglob("*") if p.is_file()], [])


if __name__ == "__main__":
    unittest.main()
