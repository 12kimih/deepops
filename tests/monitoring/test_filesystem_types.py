"""Shared or a host's own: every fstype matcher of the alert rules and the dashboards
deepops builds is the one list's (plugins/module_utils/fstypes.py), as node_exporter's
exclusion is (tests/node-exporter). The host disk alerts knew NFS and FUSE only, so on a
cluster whose home was GPFS every host fired for the same /home at once; a shared
filesystem is judged once, by SharedFilesystem*."""

import re
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402
from repo_scan import tracked  # noqa: E402

fstypes = in_tree.load("plugins/module_utils/fstypes.py")
# A matcher in a rule's expression, a comment or an annotation (quotes escaped there).
MATCHER = re.compile(r'fstype\s*(=~|!~)\s*\\?"([^"\\]*)')
# The upstream dashboard, kept as is (docs/slurm-cluster/slurm-monitor.md).
UPSTREAM = {"node-exporter-hosts.json"}
RULES = "roles/prometheus/files/rules"


def matchers(text):
    return [(m.group(1), m.group(2)) for m in MATCHER.finditer(text)]


class OneList(unittest.TestCase):
    def test_every_matcher_is_the_one_lists(self):
        allowed = {("=~", fstypes.SHARED_PROMQL), ("!~", fstypes.NOT_OWN_PROMQL)}
        found = 0
        for path in tracked(f"{RULES}/*.yml") + tracked("src/dashboards/*.json"):
            if path.name in UPSTREAM:
                continue
            for matcher in matchers(path.read_text()):
                found += 1
                with self.subTest(path=path.name, matcher=matcher):
                    self.assertIn(matcher, allowed, "write fstypes.SHARED_PROMQL or NOT_OWN_PROMQL")
        self.assertGreater(found, 5)

    def test_the_two_forms(self):
        shared, own = re.compile(fstypes.SHARED_PROMQL), re.compile(fstypes.NOT_OWN_PROMQL)
        for fstype in ("gpfs", "lustre", "beegfs", "ceph", "nfs", "nfs4", "cifs", "fuse.sshfs", "fuseblk"):
            self.assertTrue(shared.fullmatch(fstype), fstype)
            self.assertTrue(own.fullmatch(fstype), fstype)
            self.assertTrue(fstypes.network_fstype(fstype), fstype)
        for fstype in ("ext4", "xfs", "btrfs", "zfs", "vfat", "fusectl"):
            self.assertFalse(shared.fullmatch(fstype), fstype)
            self.assertFalse(own.fullmatch(fstype), fstype)
        for fstype in fstypes.VIRTUAL_FSTYPES:
            self.assertFalse(shared.fullmatch(fstype), fstype)
            self.assertTrue(own.fullmatch(fstype), fstype)
        self.assertNotIn("\\", fstypes.NOT_OWN_PROMQL, "a backslash each string would escape again")

    def test_the_host_alerts_leave_shared_ones_out_and_the_shared_ones_have_no_host(self):
        rules = {
            r.get("alert") or r.get("record"): r
            for g in yaml.safe_load((ROOT / RULES / "host.yml").read_text())["groups"]
            for r in g["rules"]
        }
        for name in ("HostDiskAlmostFull", "HostDiskFull", "HostDiskFillingUp", "HostInodesAlmostExhausted"):
            self.assertIn(("!~", fstypes.NOT_OWN_PROMQL), matchers(rules[name]["expr"]), name)
        for name, rule in rules.items():
            if name.startswith("mount:shared_"):
                self.assertEqual(matchers(rule["expr"]), [("=~", fstypes.SHARED_PROMQL)], name)
                self.assertIn("by (fstype, device, mountpoint)", rule["expr"], name)
        shared = [n for n in rules if n.startswith("SharedFilesystem")]
        self.assertEqual(len(shared), 4)
        for name in shared:
            self.assertNotIn("host", rules[name]["annotations"]["summary"], name)


if __name__ == "__main__":
    unittest.main()
