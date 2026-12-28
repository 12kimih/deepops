"""plugins/filter/mounts.py: the mount point a path lives on."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests" / "lib"))
import in_tree  # noqa: E402

# One file loaded as a module: plugins/filter on sys.path would shadow other
# modules of the same name, such as accounts.py (tests/python-rules/test_filter_path).
_mounts = in_tree.load("plugins/filter/mounts.py")
fstab_entries, mount_point = _mounts.fstab_entries, _mounts.mount_point

MOUNTS = {m: {"mount": m} for m in ("/", "/var", "/var/tmp", "/boot/efi", "/raid")}


class MountPoint(unittest.TestCase):
    def test_the_deepest_mount_above(self):
        self.assertEqual(mount_point("/var/spool/slurmd-private", MOUNTS), "/var")
        self.assertEqual(mount_point("/var/tmp/x", MOUNTS), "/var/tmp")
        self.assertEqual(mount_point("/raid", MOUNTS), "/raid")
        self.assertEqual(mount_point("/srv/data", MOUNTS), "/")

    def test_whole_components_only(self):
        self.assertEqual(mount_point("/var/tmpfoo", MOUNTS), "/var")
        self.assertEqual(mount_point("/raidx/a", MOUNTS), "/")

    def test_a_relative_path_or_no_root_is_refused(self):
        with self.assertRaises(ValueError):
            mount_point("var/tmp", MOUNTS)
        with self.assertRaises(ValueError):
            mount_point("/srv", {"/var": {"mount": "/var"}})

    def test_ansible_s_own_mount_list_is_refused(self):
        """ansible_facts.mounts leaves out a tmpfs root and Storage Scale's mounts."""
        with self.assertRaisesRegex(ValueError, "ansible_facts.mount_points"):
            mount_point("/var", [{"mount": "/"}])
        with self.assertRaisesRegex(ValueError, "ansible_facts.mount_points"):
            _mounts.mount_options_pending({"/": "noatime"}, [])


FSTAB = """# /etc/fstab: static file system information.
UUID=7fd8 / ext4 defaults,noatime,errors=remount-ro 0 1
UUID=731f none swap sw 0 0
/dev/sdb1 /home ext4 defaults
server:/scratch /scratch nfs rw,hard,_netdev
/dev/sdc1 /data\\040set xfs noatime 0 2
  # an indented comment
/dev/sdd1 /hash xfs noatime,a#b 0 2
/dev/sde1 /noted xfs noatime 0 2  # libmount ignores this line (parse error)
"""


class FstabEntries(unittest.TestCase):
    def test_each_entry_in_order_with_mounts_defaults(self):
        entries = fstab_entries(FSTAB)
        self.assertEqual(
            [e["path"] for e in entries], ["/", "none", "/home", "/scratch", "/data\\040set", "/hash"]
        )
        self.assertEqual(entries[0]["opts"], "defaults,noatime,errors=remount-ro")
        self.assertEqual((entries[2]["dump"], entries[2]["passno"]), ("0", "0"), "mount(8) reads 0")
        self.assertEqual(entries[3]["opts"], "rw,hard,_netdev")
        self.assertEqual(
            entries[5]["opts"], "noatime,a#b", "a '#' inside a field is data, as libmount reads it"
        )

    def test_a_filesystem_another_host_serves_is_marked(self):
        self.assertEqual([e["path"] for e in fstab_entries(FSTAB) if e["network"]], ["/scratch"])


class ProjectFilesystems(unittest.TestCase):
    def test_each_project_gets_the_mount_it_lives_on(self):
        project_filesystems = _mounts.project_filesystems

        got = project_filesystems({"/var/tmp/x": {"id": 7}, "/srv/d": {"id": 8}}, MOUNTS)
        self.assertEqual(
            got, {"/var/tmp/x": {"id": 7, "filesystem": "/var/tmp"}, "/srv/d": {"id": 8, "filesystem": "/"}}
        )
        self.assertEqual(project_filesystems({}, MOUNTS), {})


class MountOptionsPending(unittest.TestCase):
    """XFS accepts a quota option on a remount and leaves it off (gpu8's /scratch,
    2026-11-23): what the kernel has mounted decides whether a reboot is needed."""

    pending = staticmethod(_mounts.mount_options_pending)
    DECLARED = {
        "/scratch": "defaults,relatime,usrquota",
        "/home": "defaults,usrjquota=aquota.user,jqfmt=vfsv1",
    }

    def test_an_xfs_quota_the_remount_left_off(self):
        mounts = {"/scratch": {"mount": "/scratch", "fstype": "xfs", "options": "rw,relatime,attr2,inode64,noquota"},
                  "/home": {"mount": "/home", "fstype": "ext4", "options": "rw,usrjquota=aquota.user,jqfmt=vfsv1"}}  # fmt: skip
        self.assertEqual(self.pending(self.DECLARED, mounts), ["/scratch"])

    def test_on_once_mounted_with_it_in_any_spelling(self):
        mounts = {"/scratch": {"mount": "/scratch", "fstype": "xfs", "options": "rw,relatime,usrquota"}}
        self.assertEqual(self.pending({"/scratch": "uquota"}, mounts), [])
        self.assertEqual(self.pending(self.DECLARED, mounts), [])

    def test_ext4_and_unmounted_are_not_its_concern(self):
        self.assertEqual(
            self.pending(self.DECLARED, {"/home": {"mount": "/home", "fstype": "ext4", "options": "rw"}}), []
        )
        self.assertEqual(self.pending(self.DECLARED, {}), [])


class QuotaTimeout(unittest.TestCase):
    ENTRIES = [
        {"path": "/data", "fstype": "xfs"},
        {"path": "/scratch", "fstype": "ext4"},
        {"path": "/fast", "fstype": "xfs"},
    ]

    def test_an_xfs_quota_waits_for_its_quotacheck(self):
        got = _mounts.mount_quota_timeout(
            {"/data": "defaults,uqnoenforce", "/scratch": "defaults,usrquota", "/fast": "defaults,noatime"},
            self.ENTRIES,
        )
        self.assertEqual(got["/data"], "defaults,uqnoenforce,x-systemd.mount-timeout=infinity")
        self.assertEqual(got["/scratch"], "defaults,usrquota")  # ext4: quota tools count, not the mount
        self.assertEqual(got["/fast"], "defaults,noatime")

    def test_a_timeout_given_is_kept(self):
        got = _mounts.mount_quota_timeout({"/data": "prjquota,x-systemd.mount-timeout=30min"}, self.ENTRIES)
        self.assertEqual(got["/data"], "prjquota,x-systemd.mount-timeout=30min")


class AccessTime(unittest.TestCase):
    """mount_atime: a site's access-time policy sets only that option, whatever else an
    entry was installed with (system disks relatime, data noatime)."""

    FSTAB = (
        "UUID=a / ext4 defaults,noatime,errors=remount-ro,usrjquota=aquota.user,jqfmt=vfsv1 0 1\n"
        "UUID=b /boot/efi vfat umask=0077 0 1\n"
        "UUID=c /data xfs defaults,logbufs=8 0 0\n"
        "UUID=d /plain ext4 errors=remount-ro\n"
        "server:/home /home nfs rw,hard 0 0\n"
    )

    def atime(self, policy, declared=None):
        return _mounts.mount_atime(fstab_entries(self.FSTAB), policy, declared)

    def test_only_the_access_time_option_changes(self):
        self.assertEqual(
            self.atime({"/": "relatime", "/data": "noatime"}),
            {"/": "defaults,errors=remount-ro,usrjquota=aquota.user,jqfmt=vfsv1,relatime",
             "/data": "defaults,logbufs=8,noatime"},
        )  # fmt: skip

    def test_an_entry_without_one_gains_it(self):
        self.assertEqual(self.atime({"/plain": "noatime"}), {"/plain": "errors=remount-ro,noatime"})

    def test_full_options_and_network_mounts_are_left_alone(self):
        self.assertEqual(self.atime({"/": "relatime"}, {"/": "defaults"}), {})
        self.assertEqual(self.atime({"/home": "noatime"}), {})

    def test_only_the_three_modes(self):
        with self.assertRaises(ValueError):
            self.atime({"/": "lazytime"})


class MountsOfAHost(unittest.TestCase):
    """One nfs_mounts for a cluster whose servers mount each other's exports."""

    MOUNTS = [{"mountpoint": "/home", "server": "a", "path": "/home"},
              {"mountpoint": "/projects/x", "server": "b", "path": "/projects/x", "required": False}]  # fmt: skip

    def at(self, host, **kw):
        return [m["mountpoint"] for m in _mounts.nfs_mounts_of(self.MOUNTS, host, **kw)]

    def test_a_host_never_mounts_what_it_serves(self):
        self.assertEqual(self.at("a"), ["/projects/x"])
        self.assertEqual(self.at("b"), ["/home"])
        self.assertEqual(self.at("c"), ["/home", "/projects/x"])

    def test_a_node_may_work_without_a_share_few_use(self):
        self.assertEqual(self.at("c", required=True), ["/home"])
        with self.assertRaises(ValueError):
            _mounts.nfs_mounts_of([{**self.MOUNTS[0], "required": "no"}], "c")


if __name__ == "__main__":
    unittest.main()
