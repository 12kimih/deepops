"""roles/enroot_defaults: where each person's enroot files go, by the kind of host and what
its root filesystem is (deepops_root_in_memory, roles/deepops_paths, from the kernel's mounts that
roles/facts reads). No host is contacted."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import render, role_defaults  # noqa: E402

DEFAULTS = role_defaults("enroot_defaults")


def values(root_fstype, groups=("slurm-cluster", "slurm-node")):
    """The kernel's mounts as roles/facts gives them (ansible_facts.mount_points), on a
    host of GROUPS."""
    mounts = {"/": {"fstype": root_fstype}, "/sw": {"fstype": "nfs"}}
    return {**DEFAULTS, "ansible_facts": {"mount_points": mounts}, "group_names": list(groups)}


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


class Standalone(unittest.TestCase):
    def test_a_standalone_servers_cache_and_containers_are_enroots_own(self):
        server = values("ext4", ("server-cluster",))
        self.assertEqual(render("{{ enroot_cache_path }}", server), "")
        self.assertEqual(render("{{ enroot_data_path }}", server), "")
        self.assertEqual(render("{{ enroot_user_dirs }}", server), ["/run/enroot/user-$(id -u)"])

    def test_its_configuration_names_only_the_runtime(self):
        conf = render(
            "{{ enroot_config }}", {**role_defaults("enroot"), **values("ext4", ("server-cluster",))}
        )
        self.assertIn("ENROOT_RUNTIME_PATH /run/enroot/user-$(id -u)\n", conf)
        self.assertNotIn("CACHE_PATH", conf)
        self.assertNotIn("DATA_PATH", conf)

    def test_a_cluster_node_names_all_three(self):
        conf = render("{{ enroot_config }}", {**role_defaults("enroot"), **values("ext4")})
        for line in ("ENROOT_RUNTIME_PATH /run/enroot/user-$(id -u)\n",
                     "ENROOT_CACHE_PATH /var/lib/enroot-cache/user-$(id -u)\n",
                     "ENROOT_DATA_PATH /tmp/enroot-data/user-$(id -u)\n",
                     "ENROOT_ROOTFS_WRITABLE y\nENROOT_RUNTIME"):  # fmt: skip
            self.assertIn(line, conf)


if __name__ == "__main__":
    unittest.main()
