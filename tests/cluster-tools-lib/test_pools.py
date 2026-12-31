"""cluster_tools.pools: one order of the pools of nodes and of the GPU types in every list,
the site's choice (slurm_pool_order), and what a deploy publishes of it."""

import importlib.util
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import pools, qos, site, vocab  # noqa: E402

spec = importlib.util.spec_from_file_location("slurm_conf", ROOT / "plugins/filter/slurm_conf.py")
slurm_conf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(slurm_conf)

# Partitions as slurm.conf lists them; the nodes count up through big, old, cpu, new.
NODES = {"n1": "gpu:h100:8", "n2": "gpu:a100:4", "n3": "", "n10": "gpu:h200:8"}
# One spans them all, for maintenance: last in every list.
ON = {"maint": "n[1-3,10]", "new": "n10", "cpu": "n3", "big": "n1", "old": "n2"}
# Without GPUs first either way.
BY_GPUS, BY_NODES = ["cpu", "old", "big", "new", "maint"], ["cpu", "big", "old", "new", "maint"]


def answers(order=None):
    """What scontrol would give of them, and the site facts a deploy in ORDER publishes."""
    parts = {"partitions": [{"name": p, "nodes": {"configured": n}, "partition": {"state": ["UP"]}, "flags": [],
                             "qos": {}, "maximums": {}} for p, n in ON.items()]}  # fmt: skip
    nodes = {"nodes": [{"name": n, "gres": g, "partitions": []} for n, g in NODES.items()]}
    facts = {"pool_order": order, "gpu_order": published(order)} if order else {}
    return parts, nodes, mock.patch.object(site, "info", lambda path=None: facts)


def hostvars():
    lines = {n: g.split(":") for n, g in NODES.items() if g}
    return {n: {"slurm_gres": [{"Name": "gpu", "Type": lines[n][1], "Count": lines[n][2]}] if n in lines else []}
            for n in NODES}  # fmt: skip


def published(order):
    return slurm_conf.slurm_gpu_types(hostvars(), list(NODES), order)


class Order(unittest.TestCase):
    def test_the_partitions_go_by_their_gpus_or_by_their_nodes(self):
        for order, names in ((None, BY_GPUS), ("gpus", BY_GPUS), ("nodes", BY_NODES), ("no such", BY_GPUS)):
            parts, nodes, facts = answers(order if order != "no such" else None)
            with self.subTest(order), facts:
                self.assertEqual(pools.partitions(parts, nodes), names)
        self.assertEqual(pools.partitions(parts, None), list(ON), "no nodes read: slurm.conf's")

    def test_the_gpu_types_follow_the_pools(self):
        self.assertEqual(published("gpus"), ["a100", "h100", "h200"])
        self.assertEqual(published("nodes"), ["h100", "a100", "h200"])
        with self.assertRaises(slurm_conf.Error):
            published("size")
        for order, want in (("nodes", ["h100", "a100", "h200", "b200", "zz", ""]),
                            ("gpus", ["a100", "h100", "h200", "b200", "zz", ""]),
                            (None, ["a100", "h100", "h200", "b200", "zz", ""])):  # fmt: skip
            with self.subTest(order), answers(order)[2]:  # a type of no node after those of some
                self.assertEqual(
                    sorted(["", "zz", "h100", "b200", "a100", "h200"], key=vocab.gpu_order), want
                )

    def test_qos_names_the_partitions_so(self):
        for order, names in (("gpus", BY_GPUS), ("nodes", BY_NODES)):
            parts, nodes, facts = answers(order)
            with self.subTest(order), facts:
                model = qos.build(
                    {"qos": [{"name": "q"}]}, {}, None, "kim", False, parts_data=parts, nodes_data=nodes
                )
                self.assertEqual(model["qos"][0]["partitions"], names)

    def test_the_partitions_a_deploy_publishes(self):
        settings = [{"PartitionName": p, "Nodes": "ALL" if p == "maint" else n} for p, n in ON.items()]
        for order, names in (("gpus", BY_GPUS), ("nodes", BY_NODES)):
            shown = slurm_conf.slurm_partitions_shown(hostvars(), list(NODES), settings, order, {})
            self.assertEqual([p["PartitionName"] for p in shown], names)

    def test_a_partition_given_as_one_name_is_no_list_of_letters(self):
        """A cluster whose one partition takes every job had its GPU types' partition
        written as a text, and stood in every list as a partition of the jobs without GPUs."""
        for gpu, alone in (("batch", set()), (["batch"], set()), ("x, batch", set()), ("other", {"batch"})):
            policy = {"cpu_partitions": "batch", "gpu_partitions": {"a": gpu}}
            self.assertEqual(pools.without_gpus(policy), alone, gpu)

    def test_a_partition_whose_jobs_get_no_gpu_is_first_on_gpu_nodes_too(self):
        """The CPU partition of a cluster of GPU nodes alone spans every GPU partition; the one
        partition of a small cluster takes both kinds of jobs and stands by its GPUs."""
        on = {"new": "n10", "old": "n[1-2]", "maint": "ALL", "cpu": "n[1-2,10]"}
        settings = [{"PartitionName": p, "Nodes": n} for p, n in on.items()]
        policy = {"cpu_partitions": "cpu, old", "gpu_partitions": {"h200": ["new"], "h100": ["old"]}}
        self.assertEqual(pools.without_gpus(policy), {"cpu"})
        for order in pools.ORDERS:
            shown = slurm_conf.slurm_partitions_shown(hostvars(), list(NODES), settings, order, policy)
            self.assertEqual([p["PartitionName"] for p in shown], ["cpu", "old", "new", "maint"])
        parts, nodes, _ = answers()
        parts["partitions"] = [{**parts["partitions"][0], "name": p, "nodes": {"configured": n.replace("ALL", "n[1-3,10]")}} for p, n in on.items()]  # fmt: skip
        with mock.patch.object(site, "info", lambda path=None: {"submit_policy": policy}):
            self.assertEqual(pools.partitions(parts, nodes), ["cpu", "old", "new", "maint"])

    def test_a_partition_for_each_gpu_type_follows_from_the_nodes(self):
        """A node named once, by its GPUs: it stands in the partition of each type it has, and
        the submit policy sends every job to its own."""
        hosts = {
            **hostvars(),
            "n2": {"slurm_gres": [{"Name": "gpu", "Type": t, "Count": 4} for t in ("a100", "h100")]},
        }
        parts = slurm_conf.slurm_partitions_by_gpu_type(hosts, {"slurm-node": list(NODES)})
        self.assertEqual(
            {p["PartitionName"]: p["Nodes"] for p in parts},
            {"cpu": "ALL", "h100": "n[1-2]", "a100": "n2", "h200": "n10"},
        )
        self.assertEqual([p.get("PriorityTier") for p in parts], [0, None, None, None])
        policy = slurm_conf.slurm_policy_by_gpu_type(parts)
        self.assertEqual(policy["gpu_partitions"], {t: t for t in ("h100", "a100", "h200")})
        self.assertEqual((policy["cpu_partitions"], policy["default_gpu_type"]), ("cpu", ""))
        one = slurm_conf.slurm_policy_by_gpu_type(
            slurm_conf.slurm_partitions_by_gpu_type(hosts, {"slurm-node": ["n1", "n3"]})
        )
        self.assertEqual(one["default_gpu_type"], "h100", "one type: a job need not name it")
        none = slurm_conf.slurm_policy_by_gpu_type(
            slurm_conf.slurm_partitions_by_gpu_type(hosts, {"slurm-node": ["n3"]})
        )
        self.assertEqual((none["gpu_partitions"], none["default_gpu_type"]), ({}, ""))

    def test_gpus_no_partition_can_be_named_after_are_refused(self):
        """Slurm ends the jobs of a partition that goes, so none is left out in silence."""
        for line in ({"Name": "gpu", "Count": 2}, {"Name": "gpu", "Type": "cpu", "Count": 2}):
            with self.subTest(line), self.assertRaisesRegex(slurm_conf.Error, "n1 has GPUs"):
                slurm_conf.slurm_partitions_by_gpu_type(
                    {"n1": {"slurm_gres": [line]}}, {"slurm-node": ["n1"]}
                )


if __name__ == "__main__":
    unittest.main()
