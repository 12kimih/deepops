"""roles/warewulf files/warewulf-image-metrics: the image each node boots (its own, else its
profiles' last), the fingerprint of each image a node boots and of none else, and an image
open for a build keeping the fingerprint it had (none when first seen open)."""

import importlib.machinery
import importlib.util
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[2] / "roles/warewulf/files/warewulf-image-metrics"


def load():
    loader = importlib.machinery.SourceFileLoader("warewulf_image_metrics", str(SCRIPT))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


M = load()
NODES = {
    "login01": {"image name": "logins", "profiles": ["default", "logins"]},
    "node01": {"image name": "", "profiles": ["default", "nodes"]},
    "node02": {"profiles": ["default"]},
}
PROFILES = {
    "default": {"image name": ""},
    "logins": {"image name": "logins"},
    "nodes": {"image name": "nodes"},
}


class ImageMetricsTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)
        self.digest = self.dir / "os-updates-metrics"
        self.digest.write_text('#!/bin/sh\nbasename "$(dirname "$2")" | sha256sum | cut -c1-16\n')
        self.digest.chmod(self.digest.stat().st_mode | stat.S_IXUSR)
        self.textfile = self.dir / "prom/warewulf-images.prom"

    def run_once(self, opened=()):
        listed = {("node", "list", "--json"): NODES, ("profile", "list", "--json"): PROFILES}
        with mock.patch.object(M, "wwctl", lambda *a: listed[a]), \
                mock.patch.object(M, "mounted_under", lambda root: any(f"/{i}/" in root for i in opened)):  # fmt: skip
            return M.main([str(self.textfile), str(self.digest), str(self.dir / "chroots")])

    def test_each_node_its_image_and_each_booted_image_its_fingerprint(self):
        self.assertEqual(M.node_images(NODES, PROFILES), {"login01": "logins", "node01": "nodes"})
        self.assertEqual(self.run_once(), 0)
        text = self.textfile.read_text()
        self.assertIn('warewulf_node_image_info{node="node01",image="nodes"} 1\n', text)
        self.assertNotIn('node="node02"', text, "a node with no image boots none")
        self.assertEqual(sorted(M.kept(str(self.textfile))), ["logins", "nodes"])
        self.assertEqual(os.stat(self.textfile).st_mode & 0o777, 0o644)

    def test_an_image_open_for_a_build_keeps_its_fingerprint(self):
        self.run_once()
        before = M.kept(str(self.textfile))
        self.digest.write_text("#!/bin/sh\necho 00000000\n")  # what a half-built root would give
        self.assertEqual(self.run_once(opened=("nodes",)), 0)
        after = M.kept(str(self.textfile))
        self.assertEqual(after["nodes"], before["nodes"], "kept while open")
        self.assertEqual(after["logins"], "00000000", "the closed one measured again")

    def test_an_image_first_seen_open_has_none_and_a_bad_answer_fails(self):
        self.assertEqual(self.run_once(opened=("nodes",)), 0)
        self.assertEqual(sorted(M.kept(str(self.textfile))), ["logins"])
        self.digest.write_text("#!/bin/sh\necho no\n")
        with mock.patch("sys.stderr"):
            self.assertEqual(self.run_once(), 1)

    def test_a_mount_under_the_root_is_an_open_image(self):
        info = self.dir / "mountinfo"
        info.write_text("36 35 0:5 / /var/lib/ww/chroots/nodes/rootfs/proc rw - proc proc rw\n")
        self.assertTrue(M.mounted_under("/var/lib/ww/chroots/nodes/rootfs", str(info)))
        self.assertFalse(M.mounted_under("/var/lib/ww/chroots/nodes-old/rootfs", str(info)))


if __name__ == "__main__":
    unittest.main()
