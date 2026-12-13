#!/usr/bin/env python3
"""Inert slurm.conf partition regressions; run with Ansible's Python.

The role template is rendered in memory with fixture facts. No host is
contacted and nothing is written.
"""

import os
from pathlib import Path
import unittest

import sys


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import render, role_variables  # noqa: E402

ROOT = Path(os.environ.get("DEEPOPS_TEST_ROOT", Path(__file__).resolve().parents[2]))
ROLE = ROOT / "roles/slurm"
DEFAULTS = role_variables("slurm")
TEMPLATE = (ROLE / "templates" / DEFAULTS["slurm_conf_template"]).read_text()
FACTS = {
    "ansible_facts": {
        "ansible_local": {
            "memory": {"total_mb": 1000},
            "topology": {
                "cpu_topology": {
                    "sockets": "1",
                    "cores_per_socket": "4",
                    "threads_per_core": "2",
                    "logical_cpus": "8",
                },
            },
            "gpus": {"count": 1, "device_ids": ["0x0000"]},
        }
    }
}


class Partition(unittest.TestCase):
    def partition(self, **overrides):
        variables = {
            **DEFAULTS,
            "groups": {"slurm-master": ["login01"], "slurm-node": ["node01"]},
            "hostvars": {"node01": FACTS},
            **overrides,
        }
        rendered = render(TEMPLATE, variables)
        lines = [line for line in rendered.splitlines() if line.startswith("PartitionName=")]
        self.assertEqual(len(lines), 1, rendered)
        return dict(field.split("=", 1) for field in lines[0].split())

    def test_whole_nodes_without_gpus_and_slurms_defaults_left_out(self):
        """Slurm 26.05 has Exclusive=NODE in place of OverSubscribe=EXCLUSIVE; State=UP,
        OverSubscribe=NO and MaxTime=UNLIMITED are Slurm's own (owner 2026-12-10)."""
        for manage_gpus, expected in ((True, None), (False, "NODE")):
            with self.subTest(slurm_manage_gpus=manage_gpus):
                partition = self.partition(slurm_manage_gpus=manage_gpus)
                self.assertEqual(partition.get("Exclusive"), expected)
                self.assertFalse({"OverSubscribe", "State", "MaxTime"} & set(partition))

    def test_a_job_without_time_gets_twelve_hours_unless_the_site_says(self):
        self.assertEqual(self.partition()["DefaultTime"], "12:00:00")
        self.assertEqual(
            self.partition(slurm_partition_conf={"DefaultTime": "1-00:00:00"})["DefaultTime"], "1-00:00:00"
        )
        self.assertNotIn("DefaultTime", self.partition(slurm_partition_conf={"DefaultTime": None}))

    def test_what_every_partition_shares_reaches_the_default_partition_and_the_sites(self):
        shared = {"DefaultTime": "1-00:00:00", "MaxTime": "7-00:00:00", "OverSubscribe": "YES"}
        for partitions in (DEFAULTS["slurm_partitions"], [{"PartitionName": "gpu", "Nodes": "node01"}]):
            with self.subTest(partitions=partitions[0]["PartitionName"]):
                partition = self.partition(slurm_partition_conf=shared, slurm_partitions=partitions)
                self.assertEqual({k: partition[k] for k in shared}, shared)


if __name__ == "__main__":
    unittest.main()
