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
            "memory": {"total_mb": 4096},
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
        """Slurm 26.05 has Exclusive=NODE in place of OverSubscribe=EXCLUSIVE; State=UP and
        OverSubscribe=NO are Slurm's own."""
        for manage_gpus, expected in ((True, None), (False, "NODE")):
            with self.subTest(slurm_manage_gpus=manage_gpus):
                partition = self.partition(slurm_manage_gpus=manage_gpus)
                self.assertEqual(partition.get("Exclusive"), expected)
                self.assertFalse({"OverSubscribe", "State"} & set(partition))

    def test_no_job_runs_longer_than_seven_days_unless_the_site_says(self):
        """deepops' ceiling, the backfill's window."""
        self.assertEqual(self.partition()["MaxTime"], "7-00:00:00")
        self.assertEqual(
            self.partition(slurm_partition_conf={"MaxTime": "UNLIMITED"})["MaxTime"], "UNLIMITED"
        )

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

    def test_auto_memory_is_a_full_nodes_share_and_follows_the_reserve(self):
        """(RealMemory - MemSpecLimit) // (CPUs - CoreSpecCount x ThreadsPerCore), the
        least over the partition's nodes, down to a multiple of 32 MiB as a site sets one
        by hand (until 2026-12-26 it was any figure the division gave); an explicit one is kept as written."""
        policy = {"RealMemory": 515616, "CoreSpecCount": 4, "ThreadsPerCore": 1, "MemSpecLimit": 32768}
        hostvars = {
            "small": {"slurm_node_policy": policy, "slurm_node_conf": {"CPUs": 80}},
            "big": {"slurm_node_policy": policy, "slurm_node_conf": {"CPUs": 96}},
        }
        groups = {"slurm-master": ["login01"], "slurm-node": ["small", "big"]}

        def memory(nodes, value="auto", big=None, **policy_change):
            for host in hostvars.values():
                host["slurm_node_policy"] = {**policy, **policy_change}
            hostvars["big"]["slurm_node_conf"] = big or {"CPUs": 96}
            partitions = [{"PartitionName": "gpu", "Nodes": nodes, "DefMemPerCPU": value}]
            return self.partition(groups=groups, hostvars=hostvars, slurm_partitions=partitions)[
                "DefMemPerCPU"
            ]

        self.assertEqual(memory("small"), str(6336))
        self.assertEqual(memory("big"), str(5248))
        self.assertEqual(memory("small,big"), str(5248), "the least of its nodes")
        self.assertEqual(memory("ALL"), str(5248))
        self.assertEqual(memory("big", MemSpecLimit=8192), str(5504), "the reserve moves it")
        self.assertEqual(
            memory("big", ThreadsPerCore=2, big={"CPUs": 192}), str(2624), "reserved cores' threads"
        )
        self.assertEqual(memory("big", value=5504), "5504")
        reserved = {"CPUs": 96, "CoreSpecCount": None, "CPUSpecList": "0-5"}
        self.assertEqual(memory("big", big=reserved), str(5344), "CPUSpecList, in whole cores")

    def test_a_node_people_log_in_to_keeps_the_same_from_its_jobs(self):
        """Its logins were held off the system's share and its jobs were not
        (2026-12-26): one figure (cluster_tools_system_reserve) for both."""
        local = {"topology": {"cpu_topology": {"logical_cpus": 128, "sockets": 2, "cores_per_socket": 32,
                                               "threads_per_core": 2}}, "memory": {"total_mb": 489500}}  # fmt: skip

        def node(server=True, **own):
            hostvars = {"node01": {"ansible_facts": {"ansible_local": local}, **own}}
            groups = {
                "slurm-master": ["node01"],
                "slurm-node": ["node01"],
                "server-cluster": ["node01"] * server,
            }
            rendered = render(TEMPLATE, {**DEFAULTS, "groups": groups, "hostvars": hostvars})
            lines = {line.split("=")[0]: line for line in rendered.splitlines() if "=" in line}
            fields = dict(f.split("=", 1) for f in lines["NodeName"].split() + lines["PartitionName"].split())
            return [fields.get(k) for k in ("CoreSpecCount", "CPUSpecList", "MemSpecLimit", "DefMemPerCPU")]

        self.assertEqual(node(), ["4", None, "32768", str((489472 - 32768) // 120 // 32 * 32)])
        self.assertEqual(node(server=False)[:3], ["4", None, None], "a node people reach through jobs alone")
        self.assertEqual(node(cluster_tools_system_reserve={"memory": "48G"})[:3], ["4", None, "49152"])
        self.assertEqual(node(slurm_node_policy={"MemSpecLimit": 8192})[:3], ["4", None, "8192"])
        self.assertEqual(node(slurm_node_conf={"CpuSpecList": "0-3"})[:3], [None, "0-3", "32768"])
        self.assertEqual(node(cluster_tools_system_reserve={"memory": "300G"})[:3], [None] * 3, "over half")

    def test_auto_memory_refused_where_it_cannot_be_worked_out(self):
        groups = {"slurm-master": ["login01"], "slurm-node": ["node01"]}
        for nodes, conf in (
            ("node02", {}),
            ("node01", {"MemSpecLimit": 4096}),
        ):
            with self.subTest(nodes=nodes, conf=conf):
                hostvars = {"node01": {**FACTS, "slurm_node_conf": conf}}
                partitions = [{"PartitionName": "gpu", "Nodes": nodes, "DefMemPerCPU": "auto"}]
                with self.assertRaisesRegex(Exception, "partition gpu"):
                    self.partition(groups=groups, hostvars=hostvars, slurm_partitions=partitions)

    def test_every_partition_gets_auto_unless_the_site_names_another_default(self):
        """slurm.conf(5): DefMemPerCPU, DefMemPerGPU and DefMemPerNode are mutually
        exclusive; the last layer setting one decides, the defaults yield to slurm.conf's."""
        trio = ("DefMemPerCPU", "DefMemPerGPU", "DefMemPerNode")
        gpu = [{"PartitionName": "gpu", "Nodes": "node01"}]

        def memory(**overrides):
            line = self.partition(slurm_partitions=overrides.pop("partitions", gpu), **overrides)
            return {k: line[k] for k in trio if k in line}

        share = {"DefMemPerCPU": str(4096 // 4)}  # 2 of the 4 cores are the system's
        self.assertEqual(memory(), share, "auto, of the defaults")
        self.assertEqual(memory(partitions=DEFAULTS["slurm_partitions"]), share)
        own = [{**gpu[0], "DefMemPerGPU": 2048}]
        self.assertEqual(memory(partitions=own), {"DefMemPerGPU": "2048"})
        self.assertEqual(memory(slurm_partition_conf={"DefMemPerNode": 1024}), {"DefMemPerNode": "1024"})
        self.assertEqual(
            memory(slurm_partition_conf={"DefMemPerNode": 1024}, partitions=own), {"DefMemPerGPU": "2048"}
        )
        self.assertEqual(
            memory(slurm_conf={"DefMemPerGPU": 2048}), {}, "slurm.conf's own, for every partition"
        )
        self.assertEqual(memory(slurm_conf={"DefMemPerGPU": 2048}, slurm_partition_conf={"DefMemPerCPU": 256}),
                         {"DefMemPerCPU": "256"})  # fmt: skip
        self.assertEqual(memory(slurm_partition_conf={"DefMemPerCPU": None}), {}, "null leaves it out")
        with self.assertRaisesRegex(Exception, "DefMemPerCPU and DefMemPerGPU in one layer"):
            memory(partitions=[{**own[0], "DefMemPerCPU": 256}])

    def test_a_partition_of_nodes_without_records_is_no_refusal(self):
        """The submit policy's defaults per GPU read a partition whose nodes the run has no
        record of: its CPUs per GPU stand, its memory per GPU is unknown (0), nothing is
        refused."""
        variables = {
            **DEFAULTS,
            "hostvars": {},
            "groups": {"all": [], "slurm-node": []},
            "slurm_partitions": [{"PartitionName": "gpu", "Nodes": "node09", "DefCpuPerGPU": 8}],
        }
        self.assertEqual(
            render("{{ _slurm_gpu_defaults }}", variables),
            {"gpu": {"cpus": 8, "memory": 0, "core_cpus": 1, "mixed": False}},
        )


if __name__ == "__main__":
    unittest.main()
