"""scripts/deepops/go_tool.py: the checks' Go, by version and digest, on any host."""

import hashlib
import io
import os
import re
import subprocess
import sys
import tarfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts/deepops"), str(ROOT / "tests/lib")]
import go_tool  # noqa: E402
import image_tool  # noqa: E402
import local_scratch  # noqa: E402
import upstream  # noqa: E402

EXPORTER = ROOT / "roles/prometheus-slurm-exporter/files"


def release(says):
    """An archive as go.dev's, whose go prints SAYS."""
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:gz") as tar:
        program = f"#!/bin/sh\necho {says} $GOTOOLCHAIN $*\n".encode()
        entry = tarfile.TarInfo("go/bin/go")
        entry.size, entry.mode = len(program), 0o755
        tar.addfile(entry, io.BytesIO(program))
    return packed.getvalue()


class GoTool(unittest.TestCase):
    def setUp(self):
        self.base = local_scratch.directory("go-tool")
        self.addCleanup(local_scratch.remove, self.base)
        self.content, self.fetched = release("this one"), []
        sums = dict.fromkeys(go_tool.SHA256, hashlib.sha256(self.content).hexdigest())
        for patch in (
            mock.patch.object(image_tool, "home", lambda: self.base / "kept"),
            mock.patch.object(go_tool, "SHA256", sums),
            mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.base / "cache"), "GOTOOLCHAIN": "any"}),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def fetch(self, url, timeout):
        self.fetched.append(url)
        return io.BytesIO(self.content)

    def test_it_is_fetched_once_for_every_host(self):
        first = go_tool.directory(self.fetch)
        self.assertEqual(go_tool.directory(self.fetch), first)
        with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.base / "another host")}):
            other = go_tool.directory(self.fetch)
        self.assertNotEqual(other, first)
        self.assertEqual(len(self.fetched), 1)
        self.assertRegex(self.fetched[0], rf"^https://go\.dev/dl/go{re.escape(go_tool.GO_VERSION)}\.linux-")
        said = subprocess.run([other / "go", "version"], capture_output=True, text=True, check=True).stdout
        self.assertEqual(said.split(), ["this", "one", "any", "version"])

    def test_another_archive_than_the_pinned_one_is_refused(self):
        good, self.content = self.content, release("another")
        with self.assertRaisesRegex(RuntimeError, "digest"):
            go_tool.directory(self.fetch)
        self.assertEqual(list((self.base / "kept").iterdir()), [], "not kept")
        self.content = good
        go_tool.directory(self.fetch)
        next((self.base / "kept").iterdir()).write_bytes(release("changed since"))
        with (
            mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.base / "another host")}),
            self.assertRaisesRegex(RuntimeError, "digest"),
        ):
            go_tool.directory(self.fetch)

    def test_the_steps_go_is_this_one_and_fetches_no_other(self):
        program = go_tool.directory(self.fetch)
        stand_in = self.base / "bin"
        stand_in.mkdir()
        (stand_in / "python3").write_text(f"#!/bin/sh\necho {program}\n")
        (stand_in / "python3").chmod(0o755)
        env = {**os.environ, "PATH": f"{stand_in}:{os.environ['PATH']}", "GOTOOLCHAIN": "auto"}
        said = subprocess.run(
            [ROOT / "scripts/deepops/go/go", "a b"], capture_output=True, text=True, env=env, check=True
        ).stdout
        self.assertEqual(said, "this one local a b\n")


class Pin(unittest.TestCase):
    def test_it_is_the_release_the_image_is_built_with(self):
        image = re.search(r"golang:([\d.]+)", (EXPORTER / "docker/Dockerfile").read_text())[1]
        self.assertEqual(go_tool.GO_VERSION.split(".")[:2], image.split(".")[:2])
        asked = re.search(r"^go ([\d.]+)$", (EXPORTER / "exporter/go.mod").read_text(), re.M)[1]
        self.assertLessEqual(upstream.numbers(asked), upstream.numbers(go_tool.GO_VERSION))

    def test_upstream_reports_it(self):
        found = {
            name: (value, kind) for name, value, kind, _, _ in upstream.annotated_pins(where=upstream.TOOLS)
        }
        self.assertEqual(found, {"GO_VERSION": (go_tool.GO_VERSION, "git")})


if __name__ == "__main__":
    unittest.main()
