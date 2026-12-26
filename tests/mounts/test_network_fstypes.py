"""One list of network and shared filesystem types (plugins/module_utils/fstypes.py),
read by the roles through plugins/filter/mounts.py network_fstype and by cluster_tools
(cleanup's remote types). people-purge knew only nfs, so on GPFS, Lustre or BeeGFS
every client ran du and rm -rf on the same shared home."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
import in_tree  # noqa: E402
from ansible_yaml import condition, load, same_name  # noqa: E402
from repo_scan import tracked  # noqa: E402
from cluster_tools import cleanup  # noqa: E402

mounts = in_tree.load("plugins/filter/mounts.py")
fstypes = in_tree.load("plugins/module_utils/fstypes.py")
SHARED = (
    "nfs",
    "nfs4",
    "cifs",
    "smb3",
    "gpfs",
    "lustre",
    "beegfs",
    "ceph",
    "glusterfs",
    "fuse.sshfs",
    "fuseblk",
)


class OneList(unittest.TestCase):
    def test_network_and_shared_filesystems(self):
        for fstype in SHARED:
            self.assertTrue(mounts.network_fstype(fstype), fstype)
            self.assertTrue(mounts.network_fstype(f" {fstype}\n"), fstype)
        for fstype in ("ext4", "xfs", "btrfs", "tmpfs", "zfs", "", None):
            self.assertFalse(mounts.network_fstype(fstype), fstype)

    def test_the_filter_fstab_and_cluster_tools_read_the_same_list(self):
        self.assertEqual(mounts.NETWORK_FSTYPES, fstypes.NETWORK_FSTYPES)
        self.assertEqual(cleanup.REMOTE_TYPES, fstypes.NETWORK_FSTYPES)
        self.assertIn("network_fstype", mounts.FilterModule().filters())
        entries = mounts.fstab_entries(
            "srv:/home /home nfs4 defaults 0 0\n/dev/x /gpfs gpfs rw 0 0\n/dev/y / xfs rw 0 0\n"
        )
        self.assertEqual([e["network"] for e in entries], [True, True, False])

    def test_one_host_purges_a_home_many_share(self):
        [block] = load("roles/people/tasks/purge_local.yml")
        task = next(t for t in block["block"] if same_name(t.get("name"), "Look at each local directory"))
        for fstype, host, acts in (
            ("gpfs", "node1", False),
            ("lustre", "node1", False),
            ("gpfs", "head", True),
            ("nfs4", "head", False),
            ("fuse.sshfs", "head", False),
            ("xfs", "node1", True),
        ):
            names = {
                "item": {"path": "/home/someone"},
                "_at": {"mount": "/", "fstype": fstype, "network": mounts.network_fstype(fstype)},
                "inventory_hostname": host,
                "people_purge_parallel_host": "head",
            }
            self.assertEqual(all(condition(c, names) for c in task["when"]), acts, f"{fstype} on {host}")

    def test_no_role_asks_findmnt_about_a_path_that_may_be_a_share(self):
        """findmnt --target looks at each step of the path: below a dead hard mount it waits
        for the server (plugins/action/path_filesystem.py). Left are paths the same role has
        just written or looked at, or that are this host's own by what they are."""
        left = {"roles/job_scratch", "roles/nfs", "roles/podman", "roles/slurm", "roles/ssh_rate"}
        found = {"/".join(f.relative_to(ROOT).parts[:2]) for f in tracked("roles/*/tasks/*.yml")
                 if re.search(r"findmnt.*--target", f.read_text())}  # fmt: skip
        self.assertEqual(found - left, set())

    def test_no_role_keeps_a_list_of_its_own(self):
        own = re.compile(r"\b(nfs4\?|nfs\|nfs4|lustre\|gpfs|gpfs\|beegfs|match\('nfs'\))")
        found = []
        for path in ("roles/people", "roles/break_glass", "roles/ssh_rate", "roles/podman"):
            for file in tracked(f"{path}/tasks/*.yml"):
                found += [f"{file.relative_to(ROOT)}:{n}" for n, line in enumerate(file.read_text().splitlines(), 1)
                          if own.search(line)]  # fmt: skip
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
