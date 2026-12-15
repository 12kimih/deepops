"""cluster_tools.accounting: which runs were the administrators' maintenance, the one
rule every usage count (the usage bill, the energy ledger) leaves them out by."""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import accounting as acc  # noqa: E402


def partition(name, flags=(), groups=""):
    return {"name": name, "flags": list(flags), "groups": {"allowed": groups}, "partition": {"state": ["UP"]},
            "nodes": {"configured": "n[1-2]"}, "qos": {"allowed": ""}, "maximums": {}}  # fmt: skip


def job(partition="batch", reservation=""):
    return {
        "job_id": 1,
        "partition": partition,
        "reservation": {"id": 0, "name": reservation, "requested": ""},
    }


class Reservations(unittest.TestCase):
    def test_the_maint_flag_marks_a_reservation(self):
        text = "maintenance|MAINT,IGNORE_JOBS,SPEC_NODES,ALL_NODES\nlab-demo|SPEC_NODES\ndiag|MAINT\n\n"
        self.assertEqual(acc.maint_reservations(text), {"maintenance", "diag"})
        self.assertEqual(acc.maint_reservations("x|MAINTENANCE_LIKE\n"), set())


class Partitions(unittest.TestCase):
    def test_root_only_or_only_administrators_groups(self):
        parts = [partition("batch", ["DEFAULT"]), partition("maint", ["HIDDEN"], "wheel"),
                 partition("rootonly", ["ROOT_ONLY"]), partition("lab", groups="lab-a"),
                 partition("mixed", groups="wheel,lab-a"), partition("admins", groups="wheel,ops")]  # fmt: skip
        self.assertEqual(acc.admin_partitions(parts, ["wheel", "ops"]), {"maint", "rootonly", "admins"})
        self.assertEqual(acc.admin_partitions(parts, []), {"rootonly"})


class Jobs(unittest.TestCase):
    found = acc.Maintenance(reservations=frozenset({"maintenance"}), partitions=frozenset({"maint"}))

    def test_a_run_in_a_maintenance_reservation_or_partition(self):
        self.assertTrue(acc.is_maintenance(job(reservation="maintenance"), self.found))
        self.assertTrue(acc.is_maintenance(job(partition="maint"), self.found))
        self.assertFalse(acc.is_maintenance(job(), self.found))
        self.assertFalse(acc.is_maintenance(job(reservation="lab-demo"), self.found))
        self.assertFalse(acc.is_maintenance({"job_id": 2}, self.found))
        self.assertFalse(acc.is_maintenance(job(reservation="maintenance"), acc.Maintenance()))

    def test_read_from_slurm(self):
        calls = []

        def run(*cmd):
            calls.append(cmd)
            if cmd[0] == "sacctmgr":
                return "maintenance|MAINT,IGNORE_JOBS\nother|FLEX\n"
            return json.dumps({"partitions": [partition("batch"), partition("maint", ["HIDDEN"], "wheel")],
                               "meta": {"slurm": {"release": "26.05.0"}}, "errors": []})  # fmt: skip

        found = acc.maintenance("2026-10-10", "2026-12-10", ["wheel"], reservations=["named"], run=run)
        self.assertEqual(found, acc.Maintenance(frozenset({"maintenance", "named"}), frozenset({"maint"})))
        self.assertIn("start=2026-10-10", calls[0])
        self.assertIn("end=2026-12-10", calls[0])


if __name__ == "__main__":
    unittest.main()
