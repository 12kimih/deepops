"""roles/prometheus: the GPU counts a job may hold on a node, published for the alert on
allocations outside them (rules/slurm.yml GpuJobPerNodeCount), are the tables the
submit filter holds requests to. Both render slurm_job_submit_policy: the Lua's
GPUS_PER_NODE, GPUS_PER_NODE_BY_PARTITION and GPUS_PER_NODE_BY_QOS, and here one
sample each, as a bitmask. A partition's empty list allows any count there (0), a QoS's
leaves its jobs to their partition's (no sample), as the filter's allowed_gpus reads
them; the rules' own cases are in tests/monitoring."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
sys.path.insert(0, str(ROOT / "roles" / "slurm" / "tests"))
from ansible_yaml import load, render, role_defaults  # noqa: E402
from render_job_submit import render as render_lua  # noqa: E402

TASK = next(t for t in load("roles/prometheus/tasks/present.yml")
            if t.get("name") == "Publish the GPU counts a job may hold on a node")  # fmt: skip
SAMPLE = re.compile(r'^deepops_slurm_gpus_per_node_allowed_mask(?:\{(\w+)="([^"]*)"\})? (\d+)$')


def policy(**overrides):
    return {**role_defaults("slurm_paths")["slurm_job_submit_policy_defaults"], **overrides}


def published(p):
    """{(label, name): mask} of the textfile for policy P; ("", "") is the cluster's."""
    variables = {"slurm_submit_policy": p}
    variables["_prometheus_gpu_counts"] = render(TASK["vars"]["_prometheus_gpu_counts"], variables)
    text = render(TASK["vars"]["textfile_keep_content"], variables)
    out = {}
    for line in text.splitlines():
        if line.startswith("#") or not line.strip():
            continue
        found = SAMPLE.match(line)
        if not found:
            raise AssertionError(f"not a sample: {line!r}")
        out[(found[1] or "", found[2] or "")] = int(found[3])
    return out


def lua_tables(p):
    """The filter's three tables as the rendered job_submit.lua holds them."""
    lua = render_lua(p)

    def counts(text):
        return [int(n) for n in re.findall(r"\d+", text)]

    def table(name):
        body = re.search(rf"^local {name}\s*=\s*\{{\n(.*?)^\}}", lua, re.M | re.S)[1]
        return {m[1]: counts(m[2]) for m in re.finditer(r'\["([^"]+)"\] = \{([^}]*)\}', body)}

    cluster = counts(re.search(r"^local GPUS_PER_NODE\s*=\s*\{([^}]*)\}", lua, re.M)[1])
    return cluster, table("GPUS_PER_NODE_BY_PARTITION"), table("GPUS_PER_NODE_BY_QOS")


def mask(counts):
    return sum(2**n for n in set(counts))


class GpuCountsTests(unittest.TestCase):
    def assert_same_as_filter(self, p):
        cluster, partitions, qos = lua_tables(p)
        expected = {("", ""): mask(cluster)} if cluster else {}
        expected |= {("partition", name): mask(c) for name, c in partitions.items()}
        expected |= {("qos", name): mask(c) for name, c in qos.items() if c}
        self.assertEqual(published(p), expected)
        return expected

    def test_each_table_of_the_filter_is_published(self):
        got = self.assert_same_as_filter(policy(
            gpus_per_node=[1, 2, 4, 8],
            gpus_per_node_by_partition={"whole": [8], "open": []},
            gpus_per_node_by_qos={"lab": [1, 2, 4, 8], "plain": []},
        ))  # fmt: skip
        self.assertEqual(got, {("", ""): 278, ("partition", "whole"): 256, ("partition", "open"): 0,
                               ("qos", "lab"): 278})  # fmt: skip

    def test_counts_of_partitions_and_qos_alone_need_no_cluster_counts(self):
        got = self.assert_same_as_filter(policy(
            gpus_per_node_by_partition={"four": [4], "eight": [8], "both": [4, 8]},
            gpus_per_node_by_qos={"lab": [1, 2, 4, 8]},
        ))  # fmt: skip
        self.assertNotIn(("", ""), got)
        self.assertEqual(got[("partition", "both")], 2**4 + 2**8)

    def test_a_count_given_as_text_or_twice_is_one_bit(self):
        self.assertEqual(published(policy(gpus_per_node=["2", 2, 4])), {("", ""): 2**2 + 2**4})

    def test_no_counts_no_sample(self):
        self.assertEqual(self.assert_same_as_filter(policy()), {})


if __name__ == "__main__":
    unittest.main()
