"""roles/enroot_defaults: where each person's enroot files go, by what the host's root
filesystem is (deepops_root_in_memory, roles/deepops_paths, from the kernel's mounts that
roles/facts reads). No host is contacted."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import render, role_defaults  # noqa: E402

DEFAULTS = role_defaults("enroot_defaults")


def values(root_fstype):
    """The kernel's mounts as roles/facts gives them (ansible_facts.mount_points)."""
    mounts = {"/": {"fstype": root_fstype}, "/sw": {"fstype": "nfs"}}
    return {**DEFAULTS, "ansible_facts": {"mount_points": mounts}}


class RootInMemory(unittest.TestCase):
    def test_a_root_in_memory_is_known_by_its_filesystem(self):
        for fstype, in_memory in (
            ("tmpfs", True),
            ("rootfs", True),
            ("ramfs", True),
            ("xfs", False),
            ("ext4", False),
            ("", False),
        ):
            with self.subTest(fstype=fstype):
                self.assertIs(render("{{ deepops_root_in_memory | bool }}", values(fstype)), in_memory)

    def test_the_layer_cache_is_each_jobs_where_the_root_is_memory(self):
        on_disk = render("{{ enroot_cache_path }}", values("xfs"))
        in_memory = render("{{ enroot_cache_path }}", values("tmpfs"))
        self.assertEqual(on_disk, "/var/lib/enroot-cache/user-$(id -u)")
        self.assertEqual(in_memory, "/tmp/enroot-cache/user-$(id -u)")

    def test_each_path_still_gets_its_persons_directory(self):
        for fstype in ("xfs", "tmpfs"):
            dirs = render("{{ enroot_user_dirs }}", values(fstype))
            self.assertIn(render("{{ enroot_cache_path }}", values(fstype)), dirs)
            self.assertEqual(len(dirs), 3)


if __name__ == "__main__":
    unittest.main()
