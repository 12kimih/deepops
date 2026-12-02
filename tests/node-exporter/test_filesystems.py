"""roles/prometheus-node-exporter: the filesystem collector leaves network filesystems
out. statfs on an NFS mount blocks while its server stalls, and the whole scrape timed
out on every NFS client at once (2026-12-01 17:27, 2026-12-02 14:54: all nine hosts);
the alerts on those hosts' series resolved and fired again, each a new Slack message.

The flag replaces node_exporter's own exclusion list, so the role's list starts with
that default: checked against the pinned image's --help where Docker has it."""

import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load, role_defaults  # noqa: E402
from bounds import CHILD  # noqa: E402

DEFAULTS = role_defaults("prometheus-node-exporter")
TYPES = DEFAULTS["node_exporter_fs_types_exclude"]
PATTERN = re.compile("^(" + "|".join(TYPES) + ")$")


class Filesystems(unittest.TestCase):
    def test_network_filesystems_are_left_out_local_ones_kept(self):
        for fstype in (
            "nfs",
            "nfs4",
            "cifs",
            "smb3",
            "fuse",
            "fuse.sshfs",
            "fuse.rclone",
            "autofs",
            "overlay",
        ):
            self.assertRegex(fstype, PATTERN)
        for fstype in ("ext4", "xfs", "btrfs", "zfs", "vfat", "tmpfs", "ramfs", "fuseblk2"):
            self.assertNotRegex(fstype, PATTERN, fstype)

    def test_the_flag_is_passed_from_the_list(self):
        task = next(
            t for t in load("roles/prometheus-node-exporter/tasks/present.yml")
            if "container_service" in str(t.get("include_role", "")) or "container_service" in t.get("vars", {})
        )  # fmt: skip
        args = task["vars"]["container_service"]["args"]
        self.assertIn(
            "'--collector.filesystem.fs-types-exclude=^(' ~ node_exporter_fs_types_exclude | join('|') ~ ')$'",
            args,
        )
        self.assertNotIn('~ "\'"', args, "no hand quoting: container_service escapes each argument")

    def test_the_list_holds_node_exporters_own_default(self):
        image = DEFAULTS["node_exporter_container"]
        if not shutil.which("docker"):
            self.skipTest("docker not found")
        if subprocess.run(["docker", "image", "inspect", image], capture_output=True).returncode:
            self.skipTest(f"{image} not pulled here")
        done = subprocess.run(["docker", "run", "--rm", "--entrypoint", "/bin/node_exporter", image, "--help"],
                              capture_output=True, text=True, timeout=CHILD)  # fmt: skip
        default = re.search(
            r'--collector\.filesystem\.fs-types-exclude="\^\((.*?)\)\$"', done.stdout + done.stderr
        )
        self.assertIsNotNone(default, "no default printed")
        upstream = default.group(1).split("|")
        self.assertEqual(TYPES[: len(upstream)], upstream)


if __name__ == "__main__":
    unittest.main()
