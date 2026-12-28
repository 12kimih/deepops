"""roles/warewulf files/warewulf-image-metrics: the image each node boots (its own, else its
profiles' last), the fingerprint of each image a node boots and of none else, and an image
open for a build keeping the fingerprint it had (none when first seen open); and what each
image lacks (--updates)."""

import importlib.machinery
import importlib.util
import json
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
        # --digest ROOT, or --sources RECORD NODE: a line of the record, and one of the node's own
        self.answers = """#!/bin/sh
[ "$1" = --sources ] && { echo "slurm $(cat "$2")"; echo "bmc of-$3"; exit; }
basename "$(dirname "$2")" | sha256sum | cut -c1-16
"""
        self.digest.write_text(self.answers)
        for image in ("nodes", "logins"):
            self.whole(image)
        self.record("nodes", "aaaa")
        self.digest.chmod(self.digest.stat().st_mode | stat.S_IXUSR)
        self.textfile = self.dir / "prom/warewulf-images.prom"

    def whole(self, image):
        path = self.dir / "chroots" / image / "rootfs/etc/os-release"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("ID=rocky\n")

    def record(self, image, source):
        path = self.dir / "chroots" / image / "rootfs/etc/facts/record"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)

    def run_once(self, opened=(), command=None):
        listed = {("node", "list", "--json"): NODES, ("profile", "list", "--json"): PROFILES}
        with mock.patch.object(M, "wwctl", lambda *a: listed[a]), \
                mock.patch.object(M, "mounted_under", lambda root: any(f"/{i}/" in root for i in opened)):  # fmt: skip
            return M.main(
                [
                    str(self.textfile),
                    str(self.digest) if command is None else command,
                    str(self.dir / "chroots"),
                    "/etc/facts/record",
                ]
            )

    def test_what_each_image_was_deployed_from_for_each_node_that_boots_it(self):
        """2026-12-23: no image said it, so none could be known to be behind the checkouts."""
        self.assertEqual(self.run_once(), 0)
        text = self.textfile.read_text()
        self.assertEqual(
            M.kept_sources(str(self.textfile)),
            {"nodes": {("node01", "slurm"): "aaaa", ("node01", "bmc"): "of-node01"}},
        )
        self.assertIn('warewulf_image_recorded{image="nodes"} 1\n', text)
        self.assertIn('warewulf_image_recorded{image="logins"} 0\n', text, "one without a record says so")
        self.record("nodes", "bbbb")  # half way through a build
        self.assertEqual(self.run_once(opened=("nodes",)), 0)
        self.assertEqual(
            M.kept_sources(str(self.textfile))["nodes"]["node01", "slurm"], "aaaa", "kept while open"
        )
        self.assertEqual(self.run_once(), 0)
        self.assertEqual(M.kept_sources(str(self.textfile))["nodes"]["node01", "slurm"], "bbbb")

    def test_each_node_its_image_and_each_booted_image_its_fingerprint(self):
        self.assertEqual(M.node_images(NODES, PROFILES), {"login01": "logins", "node01": "nodes"})
        self.assertEqual(self.run_once(), 0)
        text = self.textfile.read_text()
        self.assertIn('warewulf_node_image_info{node="node01",image="nodes"} 1\n', text)
        self.assertNotIn('node="node02"', text, "a node with no image boots none")
        self.assertEqual(sorted(M.kept(str(self.textfile))), ["logins", "nodes"])
        self.assertEqual(os.stat(self.textfile).st_mode & 0o777, 0o644)

    def test_without_the_command_each_node_its_image_alone(self):
        """2026-12-26: os_updates_metrics off, and every deploy of the server failed here."""
        self.assertEqual(self.run_once(command=""), 0)
        series = [line for line in self.textfile.read_text().splitlines() if not line.startswith("#")]
        self.assertEqual(
            series,
            [
                'warewulf_node_image_info{node="login01",image="logins"} 1',
                'warewulf_node_image_info{node="node01",image="nodes"} 1',
            ],
        )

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

    def test_an_image_that_is_not_whole_is_never_asked(self):
        """2026-12-26: the registry named an image whose import took an hour, rpm --root made its
        directory, and the import took that for the image."""
        root = self.dir / "chroots/logins/rootfs"
        (root / "etc/os-release").unlink()
        (root / "etc").rmdir()
        root.rmdir()
        self.digest.write_text(self.answers + 'mkdir -p "$2/var/lib/rpm"\n')
        self.assertEqual(self.run_once(), 0)
        self.assertFalse(root.exists())
        self.assertEqual(sorted(M.kept(str(self.textfile))), ["nodes"])
        self.whole("logins")
        note = self.dir / "chroots/logins.under-way"
        note.touch()
        self.run_once()
        self.assertEqual(sorted(M.kept(str(self.textfile))), ["nodes"], "half of its files are there")
        note.unlink()
        self.run_once()
        self.assertEqual(sorted(M.kept(str(self.textfile))), ["logins", "nodes"])

    # --updates: what each image lacks. enter() itself, the namespace and the overlay, is the
    # molecule scenario's: it takes root.
    def updates_once(self, answers, opened=(), now=1000):
        """One look, ANSWERS {image: its packages, or an error}; (exit status, the textfile)."""
        cfg = self.dir / "updates.json"
        out = self.dir / "prom/warewulf-image-updates.prom"
        cfg.write_text(json.dumps({"textfile": str(out), "state": str(self.dir / "state/updates.json"),
                                   "metrics_command": "/x", "chroot_dir": str(self.dir / "chroots"),
                                   "cache_dir": str(self.dir / "cache"), "mounts": []}))  # fmt: skip
        listed = {("node", "list", "--json"): NODES, ("profile", "list", "--json"): PROFILES}

        def look(image, _cfg):
            if isinstance(answers[image], Exception):
                raise answers[image]
            return answers[image]

        with mock.patch.object(M, "wwctl", lambda *a: listed[a]), mock.patch.object(M, "look", look), \
                mock.patch.object(M, "mounted_under", lambda root: any(f"/{i}/" in root for i in opened)), \
                mock.patch.object(M.time, "time", lambda: now), mock.patch("sys.stderr"):  # fmt: skip
            rc = M.main(["--updates", str(cfg)])
        return rc, out.read_text()

    def test_an_image_is_named_once_with_what_it_lacks_and_since_when(self):
        lacks = {"all": {"bash", "kernel"}, "security": {"kernel"}}
        whole = {"all": set(), "security": set()}
        rc, text = self.updates_once({"nodes": lacks, "logins": whole})
        self.assertEqual(rc, 0)
        for line in (
            'pending_packages{image="nodes",kind="all"} 2',
            'pending_packages{image="nodes",kind="security"} 1',
            'pending_packages{image="logins",kind="security"} 0',
            'pending_package_info{image="nodes",package="bash",security="no"} 1',
            'pending_package_info{image="nodes",package="kernel",security="yes"} 1',
            'pending_since_seconds{image="nodes",kind="security"} 1000',
            'pending_since_seconds{image="logins",kind="security"} 0',
            'ok{image="nodes"} 1',
        ):
            self.assertIn(f"warewulf_image_updates_{line}\n", text)
        self.assertNotIn("node=", text, "never once for each node")
        # A build took the kernel and another fix came out: the new one's clock is its own.
        lacks = {"all": {"bash", "openssl"}, "security": {"openssl"}}
        _, text = self.updates_once({"nodes": lacks, "logins": whole}, now=5000)
        self.assertIn('pending_since_seconds{image="nodes",kind="security"} 5000\n', text)
        self.assertIn('pending_since_seconds{image="nodes",kind="all"} 1000\n', text)

    def test_what_was_known_stands_where_an_image_cannot_be_asked(self):
        lacks = {"all": {"kernel"}, "security": {"kernel"}}
        self.updates_once({"nodes": lacks, "logins": lacks})
        rc, text = self.updates_once(
            {"nodes": RuntimeError("no mirror"), "logins": {}}, ("logins",), now=9000
        )
        self.assertEqual(rc, 1, "the unit fails, with why in the journal")
        self.assertIn('ok{image="nodes"} 0\n', text)
        self.assertIn('ok{image="logins"} 1\n', text, "open for a build: not asked, no failure")
        for image in ("nodes", "logins"):
            self.assertIn(f'pending_since_seconds{{image="{image}",kind="security"}} 1000\n', text)
            self.assertIn(f'timestamp_seconds{{image="{image}"}} 1000\n', text)

    def test_a_build_begun_during_the_look_voids_its_answer(self):
        lacks, whole = {"all": {"kernel"}, "security": {"kernel"}}, {"all": set(), "security": set()}
        self.updates_once({"nodes": lacks, "logins": whole})
        opened = []

        class Opening(dict):
            def __getitem__(self, image):
                opened.append(image)
                return whole

        _, text = self.updates_once(Opening(), opened, now=9000)
        self.assertIn('pending_packages{image="nodes",kind="security"} 1\n', text)
        self.assertIn('timestamp_seconds{image="nodes"} 1000\n', text)

    def test_an_image_never_known_says_that_and_no_count(self):
        error = RuntimeError("no mirror")
        _, text = self.updates_once({"nodes": error, "logins": error})
        self.assertIn('ok{image="nodes"} 0\n', text)
        self.assertNotIn('pending_packages{image="nodes"', text, "0 would pass for up to date")

    def test_a_mount_under_the_root_is_an_open_image(self):
        info = self.dir / "mountinfo"
        info.write_text("36 35 0:5 / /var/lib/ww/chroots/nodes/rootfs/proc rw - proc proc rw\n")
        self.assertTrue(M.mounted_under("/var/lib/ww/chroots/nodes/rootfs", str(info)))
        self.assertFalse(M.mounted_under("/var/lib/ww/chroots/nodes-old/rootfs", str(info)))


if __name__ == "__main__":
    unittest.main()
