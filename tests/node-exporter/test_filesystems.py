"""roles/prometheus-node-exporter: the filesystem collector leaves network filesystems
out. statfs on an NFS mount blocks while its server stalls, and the whole scrape timed
out on every NFS client at once (2026-12-01 17:27, 2026-12-02 14:54: all nine hosts);
the alerts on those hosts' series resolved and fired again, each a new Slack message.

The flag replaces node_exporter's own exclusion list, so the role's list starts with
that default: checked against the pinned image's --help where Docker has it."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import containers  # noqa: E402
import in_tree  # noqa: E402
from ansible_yaml import load, render, role_defaults  # noqa: E402
from bounds import CHILD  # noqa: E402

DEFAULTS = role_defaults("prometheus-node-exporter")
TYPES = render(DEFAULTS["node_exporter_fs_types_exclude"], DEFAULTS)
fstypes = in_tree.load("plugins/module_utils/fstypes.py")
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

    def test_parallel_filesystems_are_collected_and_the_served_kinds_come_from_the_one_list(self):
        """A GPFS, Lustre, BeeGFS or CephFS filesystem has no server of the cluster's to
        report its space: only its clients do, judged once per filesystem (rules host.yml
        SharedFilesystem*). The served kinds are the one list's (fstypes.py)."""
        for fstype in fstypes.PARALLEL_FSTYPES:
            self.assertNotRegex(fstype, PATTERN, fstype)
        for fstype in fstypes.SERVED_FSTYPES + ("fuse", "fuseblk", "fuse.sshfs"):
            self.assertRegex(fstype, PATTERN, fstype)
        self.assertEqual(
            TYPES[-len(fstypes.SERVED_FSTYPES) - 1 :], [*fstypes.SERVED_FSTYPES, fstypes.FUSE_PATTERN]
        )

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
        if not containers.available():
            self.skipTest("docker not found")
        if containers.docker("image", "inspect", image, capture_output=True).returncode:
            self.skipTest(f"{image} not pulled here")
        done = containers.docker("run", "--rm", "--entrypoint", "/bin/node_exporter", image, "--help",
                              capture_output=True, text=True, timeout=CHILD)  # fmt: skip
        default = re.search(
            r'--collector\.filesystem\.fs-types-exclude="\^\((.*?)\)\$"', done.stdout + done.stderr
        )
        self.assertIsNotNone(default, "no default printed")
        upstream = default.group(1).split("|")
        self.assertEqual(TYPES[: len(upstream)], upstream)
        self.assertEqual(DEFAULTS["node_exporter_fs_types_exclude_default"], upstream)
        mounts = re.search(
            r'--collector\.filesystem\.mount-points-exclude="\^/\((.*?)\)\(\$\|/\)"',
            done.stdout + done.stderr,
        )
        self.assertIsNotNone(mounts, "no default printed")
        self.assertEqual(DEFAULTS["node_exporter_mounts_exclude_default"], mounts.group(1).split("|"))

    @staticmethod
    def left_out(mount, storage=""):
        names = {**DEFAULTS, "sm_prefix": "/sw", "sm_storage": storage}
        mounts = "|".join(render(DEFAULTS["node_exporter_mounts_exclude"], names))
        return re.match(f"^/({mounts})($|/)", mount) is not None

    def test_a_jobs_own_directory_is_no_disk_of_its_own(self):
        """2026-12-26: a server's full disk fired once more for each job it ran."""
        base = DEFAULTS["slurm_job_private_base"]
        self.assertTrue(self.left_out(f"{base}/42"))
        self.assertTrue(self.left_out(f"{base}/42/.ns/mnt"))
        self.assertFalse(self.left_out(base), "the filesystem the jobs' directories are on")
        self.assertFalse(self.left_out(f"{base}2"))

    def test_a_software_tree_on_a_data_disk_is_that_disk_once(self):
        """2026-12-22: its bind mount showed the same filesystem twice, and a full disk
        fired two alerts."""
        left_out = self.left_out
        self.assertTrue(left_out("/sw", "/media/data/sw"))
        self.assertFalse(left_out("/sw", ""), "a filesystem of its own")
        for mount in ("/", "/swap", "/media/data"):
            self.assertFalse(left_out(mount, "/media/data/sw"), mount)


if __name__ == "__main__":
    unittest.main()
