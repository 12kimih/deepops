#!/usr/bin/env python3
"""One rule sizes every node: the cores kept for the system and the cores a GPU brings its job
(plugins/filter/slurm_conf.py, CoreSpecCount: auto and DefCpuPerGPU: auto), through the role's
slurm.conf. The table of docs/slurm-cluster/slurm-conf.md, Sizes, is held here too.

2026-12-26: two servers of 28 cores and 8 GPUs kept 4 for the system, as one of 64 does, and
gave a GPU 2, a number each server's settings repeated."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402
from ansible_yaml import render, role_variables  # noqa: E402

sc = in_tree.load("plugins/filter/slurm_conf.py")
DEFAULTS = role_variables("slurm")
TOOLS = role_variables("cluster_tools")
CONF = (ROOT / "roles/slurm/templates/etc/slurm/slurm.conf").read_text()
DOCS = (ROOT / "docs/slurm-cluster/slurm-conf.md").read_text()
# cores, threads, GPUs -> the system's cores, a GPU's, those left for CPU jobs.
SHAPES = (
    (24, 1, 1, 2, 20, 2),
    (24, 2, 1, 2, 20, 2),
    (28, 2, 8, 2, 3, 2),
    (28, 1, 10, 2, 2, 6),
    (56, 2, 8, 4, 6, 4),
    (64, 2, 6, 4, 9, 6),
    (64, 1, 10, 4, 5, 10),
    (80, 1, 6, 5, 11, 9),
    (96, 1, 8, 6, 10, 10),
    (112, 2, 8, 8, 12, 8),
    (144, 1, 8, 10, 15, 14),
)


def node(cores, threads=2, gpus=0, memory=512, **own):
    """A node's variables: what the role measures there, and its slurm_node_conf."""
    topology = {"logical_cpus": cores * threads, "sockets": 2, "cores_per_socket": cores // 2,
                "threads_per_core": threads}  # fmt: skip
    local = {
        "topology": {"cpu_topology": topology},
        "memory": {"total_mb": memory * 1024},
        "gpus": {"count": gpus},
    }
    return {"ansible_facts": {"ansible_local": local}, "slurm_node_conf": own}


def conf(nodes, partitions=None, servers=(), **site):
    """The slurm.conf the role writes."""
    variables = {
        **DEFAULTS,
        "groups": {"slurm-master": ["n1"], "slurm-node": list(nodes), "server-cluster": list(servers)},
        "hostvars": nodes,
        "job_submit_holds_max_age": 1800,
        "job_submit_holds_file": "",
        **({"slurm_partitions": partitions} if partitions else {}),
        **site,
    }
    return render(CONF, variables)


def written(*args, **site):
    """({node: its line's fields}, {partition: its line's}) of it."""
    records = sc.slurm_conf_parse(conf(*args, **site), "slurm.conf")["records"]
    return tuple({n: f for (kind, n), f in records.items() if kind == part} for part in ("node", "partition"))


SHARED = {
    "cpu_partitions": "batch", "gpu_partitions": {"a": ["batch"]}, "default_gpu_type": "a",
    "gpu_jobs_use_defaults": True, "cpu_jobs_use_default_memory": True, "gpu_nodes_shared": True,
}  # fmt: skip


class TheRule(unittest.TestCase):
    def test_every_shape(self):
        for cores, threads, gpus, system, gpu, left in SHAPES:
            with self.subTest(cores=cores, threads=threads, gpus=gpus):
                nodes, parts = written(
                    {"n1": node(cores, threads, gpus)}, slurm_job_submit_policy=SHARED, slurm_job_submit_plugins="lua"
                )  # fmt: skip
                self.assertEqual(nodes["n1"]["corespeccount"], str(system))
                self.assertEqual(parts["batch"]["defcpupergpu"], str(gpu * threads))
                self.assertEqual(parts["batch.cpu"]["maxcpuspernode"], str(left * threads))
                self.assertEqual(system + gpu * gpus + left, cores)
                self.assertNotIn("restrictedcorespergpu", nodes["n1"])

    def test_the_numbers_nodes_had_by_hand(self):
        """(cores, threads, GPUs, the system's where the site says it) -> cores a GPU."""
        for cores, threads, gpus, own, gpu in (
            (56, 2, 8, None, 6),
            (64, 2, 6, None, 9),
            (112, 2, 8, None, 12),
            (96, 1, 8, 4, 10),
            (144, 1, 8, 4, 16),
        ):
            with self.subTest(cores=cores):
                policy = {"slurm_node_policy": {"CoreSpecCount": own}} if own else {}
                nodes, parts = written({"n1": {**node(cores, threads, gpus), **policy}})
                self.assertEqual(parts["batch"]["defcpupergpu"], str(gpu * threads))
                self.assertEqual(nodes["n1"]["corespeccount"], str(own or {56: 4, 64: 4, 112: 8}[cores]))

    def test_the_docs_say_the_same(self):
        rows = re.findall(r"^\| (\d+) \| (\d+) \| (\d+) \| (\d+) \| (\d+) \|$", DOCS, re.M)
        self.assertEqual(
            sorted(tuple(map(int, r)) for r in rows), sorted({(c, g, s, p, x) for c, _, g, s, p, x in SHAPES})
        )

    def test_a_standalone_server_keeps_the_same_from_its_logins_and_its_jobs(self):
        for reserve, want in (({}, "2"), ({"cpus": 8}, "4"), ({"cpus": 0}, None)):
            with self.subTest(reserve=reserve):
                server = {**node(28, 2, 8), "cluster_tools_system_reserve": reserve}
                nodes, _ = written({"n1": server}, servers=["n1"])
                self.assertEqual(nodes["n1"].get("corespeccount"), want)
                self.assertEqual(nodes["n1"]["memspeclimit"], "32768")
                facts = {"processor_count": 2, "processor_cores": 14, "processor_threads_per_core": 2}
                here = {**TOOLS, "ansible_facts": facts, "is_login_node": False, "group_names": ["server-cluster"],
                        "cluster_tools_system_reserve": reserve}  # fmt: skip
                self.assertEqual(int(render("{{ _cluster_tools_reserve_cpus }}", here)), 2 * int(want or 0))
                login = {**here, "is_login_node": True, "group_names": ["slurm-login"]}
                self.assertEqual(
                    int(render("{{ _cluster_tools_reserve_cpus }}", login)), reserve.get("cpus", 8)
                )

    def test_the_settings_count_cores_and_slurm_conf_their_threads(self):
        """A site's number stays as it is when Hyper-Threading is turned on, but where every task
        takes a core of its own, as Slurm then counts DefCpuPerGPU in cores."""
        gpu = {"PartitionName": "batch", "Nodes": "ALL", "DefCpuPerGPU": 5}
        flag = {"slurm_conf": {"SelectTypeParameters": "CR_Core_Memory,CR_ONE_TASK_PER_CORE"}}
        for threads, site, want, left in ((1, {}, "5", "12"), (2, {}, "10", "24"), (2, flag, "5", "24")):
            with self.subTest(threads=threads, site=site):
                off = {"slurm_job_submit_policy": SHARED, "slurm_job_submit_plugins": "lua", **site}
                nodes = {"n1": node(56, threads, 8)}
                _, parts = written(nodes, [gpu], **off)
                self.assertEqual(
                    (parts["batch"]["defcpupergpu"], parts["batch.cpu"]["maxcpuspernode"]), (want, left)
                )
                self.assertIn("8 GPUs of 5 cores", sc.slurm_sizes_shown(conf(nodes, [gpu], **off), 7)[0])

    def test_the_share(self):
        got = {n: sc.system_cores(n, 14, 2) for n in (1, 3, 4, 24, 28, 41, 42, 56, 64, 80, 96, 112, 144)}
        self.assertEqual(
            got, {1: 0, 3: 0, 4: 2, 24: 2, 28: 2, 41: 2, 42: 3, 56: 4, 64: 4, 80: 5, 96: 6, 112: 8, 144: 10}
        )

    def test_a_small_node_is_not_taken_over(self):
        for cores, system in ((2, None), (4, "2")):
            nodes, _ = written({"n1": node(cores, 1)})
            self.assertEqual(nodes["n1"].get("corespeccount"), system)


class WhatASiteSays(unittest.TestCase):
    def test_its_number_goes_over_the_rule(self):
        gpu = {"PartitionName": "gpu", "Nodes": "ALL"}
        for site, want in (
            ({"partitions": [{**gpu, "DefCpuPerGPU": 8}]}, "8"),
            ({"partitions": [gpu], "slurm_partition_conf": {"defcpupergpu": 7}}, "7"),
            ({"partitions": [{**gpu, "DefCpuPerGPU": None}]}, None),
            ({"partitions": [gpu], "slurm_conf": {"DefCpuPerGPU": 5}}, "5"),
            ({"partitions": [{**gpu, "DefCpuPerGPU": "auto"}], "slurm_conf": {"DefCpuPerGPU": 5}}, "11"),
            ({"partitions": [gpu], "slurm_cpu_jobs_cores_percent": 20}, "10"),
        ):
            with self.subTest(site=site):
                _, parts = written({"n1": node(80, 1, 6)}, **site)
                self.assertEqual(parts["gpu"].get("defcpupergpu"), want)

    def test_the_systems_cores(self):
        for own, count, cpus in (
            ({"CoreSpecCount": 4}, "4", None),
            ({"CoreSpecCount": None}, None, None),
            ({"CpuSpecList": "0-3"}, None, "0-3"),
        ):
            with self.subTest(own=own):
                nodes, _ = written({"n1": node(28, 2, 8, **own)})
                self.assertEqual(
                    (nodes["n1"].get("corespeccount"), nodes["n1"].get("cpuspeclist")), (count, cpus)
                )

    def test_no_gpus_no_size(self):
        _, parts = written(
            {"n1": node(56, 2, 8), "n2": node(56, 2)},
            [{"PartitionName": "gpu", "Nodes": "n1"}, {"PartitionName": "cpu", "Nodes": "n2"}],
        )
        self.assertEqual([parts[p].get("defcpupergpu") for p in ("gpu", "cpu")], ["12", None])
        _, parts = written({"n1": node(56, 2, 8)}, slurm_manage_gpus=False)
        self.assertNotIn("defcpupergpu", parts["batch"])

    def test_the_least_of_a_partitions_nodes_and_what_it_leaves(self):
        nodes = {"n1": node(56, 2, 8), "n2": node(28, 2, 8), "n3": node(56, 2)}
        self.assertEqual(written(nodes)[1]["batch"]["defcpupergpu"], "6")
        lines = sc.slurm_sizes_shown(conf(nodes), 7)
        self.assertEqual(len(lines), 2, lines)
        self.assertRegex(lines[0], r"^batch: n1: 56 cores, 4 of them the system's; 8 GPUs of 3 cores and .* GiB each; 28 cores"
                                   r" left \(by the rule a GPU could have 6 here\)$")  # fmt: skip
        self.assertRegex(lines[1], r"^batch: n2: 28 cores, 2 .* 2 cores left$")

    def test_the_fewest_gpus_fill_first(self):
        nodes = {"n1": node(56, 2, 8), "n2": node(56, 2, 6), "n3": node(56, 2, 1), "n4": node(56, 2),
                 "n5": node(56, 2, 8, Weight=3)}  # fmt: skip
        got = written(nodes)[0]
        self.assertEqual({n: f.get("weight") for n, f in got.items()},
                         {"n1": "8", "n2": "6", "n3": None, "n4": None, "n5": "3"})  # fmt: skip

    def test_a_gpu_type_divided_over_partitions_is_said(self):
        """1080 jobs of a month were preempted while the type's other partition had
        room for the one that took their place."""
        nodes = {"n1": node(56, 2, Gres="gpu:a:8"), "n2": node(56, 2, Gres="gpu:a:6")}
        divided = [{"PartitionName": "a-1", "Nodes": "n1"}, {"PartitionName": "a-2", "Nodes": "n2"}]
        one = [{"PartitionName": "a", "Nodes": "n[1-2]"}, {"PartitionName": "debug", "Nodes": "n1"}]
        on, off = {"PreemptType": "preempt/qos"}, {"PreemptType": None}

        def said(parts, own):
            return [x for x in sc.slurm_sizes_shown(conf(nodes, parts, slurm_conf=own), 7) if "divided" in x]

        self.assertRegex(said(divided, on)[0], "^GPU type a is divided over the partitions a-1, a-2:")
        self.assertEqual((said(one, on), said(divided, off)), ([], []))

    def test_a_gpu_without_a_core_is_refused_with_what_to_change(self):
        nodes = {"n1": node(8, 1, Gres="gpu:slice:16")}
        with self.assertRaisesRegex(
            Exception, "partition batch.*n1's 16 GPUs no core each: 8 cores, 2 of them the system's and 7 %"
        ) as said:
            written(nodes)
        for key in ("DefCpuPerGPU of its own", "CoreSpecCount", "slurm_cpu_jobs_cores_percent"):
            self.assertIn(key, str(said.exception))
        none = [{"PartitionName": "batch", "Nodes": "ALL", "DefCpuPerGPU": None}]
        self.assertNotIn("defcpupergpu", written(nodes, none)[1]["batch"])
        with self.assertRaisesRegex(Exception, "100 is no share"):
            written({"n1": node(56, 2, 8)}, slurm_cpu_jobs_cores_percent=100)


class CoresNamedForTheGpus(unittest.TestCase):
    """RestrictedCoresPerGPU: auto, where a site keeps cores beside each GPU."""

    def test_it_is_the_partitions_number(self):
        gpu = {"PartitionName": "gpu", "Nodes": "n1"}
        for partition, settings, want in (
            (gpu, {}, "12"),
            ({**gpu, "DefCpuPerGPU": 8}, {}, "8"),
            (gpu, {"SelectTypeParameters": "CR_Core_Memory"}, "12"),
            ({**gpu, "DefCpuPerGPU": None}, {}, "12"),
        ):
            with self.subTest(partition=partition, conf=settings):
                nodes, parts = written(
                    {"n1": node(112, 2, 8, RestrictedCoresPerGPU="auto"), "n2": node(112, 2)},
                    [partition, {"PartitionName": "cpu", "Nodes": "n2"}],
                    slurm_conf=settings,
                )
                self.assertEqual(nodes["n1"]["restrictedcorespergpu"], want)
                self.assertNotIn("restrictedcorespergpu", nodes["n2"])

    def test_a_node_without_gpus_keeps_none(self):
        nodes, _ = written({"n1": node(112, 2, RestrictedCoresPerGPU="auto")})
        self.assertNotIn("restrictedcorespergpu", nodes["n1"])


def gres(**types):
    return [{"Name": "gpu", "Type": t, "Count": n} for t, n in types.items()]


class APartitionForEachGpuType(unittest.TestCase):
    """slurm_partition_per_gpu_type: the partitions and the policy off the nodes' own settings."""

    NODES = {
        "n1": {**node(56), "slurm_cluster_name": "one", "slurm_gres": gres(a=4, b=4)},
        "m1": {**node(56), "slurm_cluster_name": "two", "slurm_gres": gres(c=8)},
    }

    def settings(self, host, text, **site):
        return render(text, {
            **DEFAULTS, "groups": {"slurm-master": list(self.NODES), "slurm-node": list(self.NODES)},
            "hostvars": self.NODES, "inventory_hostname": host, "slurm_partition_per_gpu_type": True, **site,
        })  # fmt: skip

    def test_each_cluster_has_its_own_and_every_list_all(self):
        names = "{{ slurm_partitions_in_order | slurm_partition_names }}"
        self.assertEqual(self.settings("n1", names), ["cpu", "a", "b"])
        self.assertEqual(self.settings("m1", names), ["cpu", "c"])
        for host in self.NODES:
            self.assertEqual(self.settings(host, "{{ slurm_partition_names_shown }}"), ["cpu", "a", "b", "c"])

    def test_servers_of_like_gpus_stand_as_the_inventory_lists_them(self):
        """And not as they take over from one another: the primary, first of [failover], stood
        before its like in every list."""
        hosts = {n: {**node(56), "slurm_cluster_name": n, "slurm_gres": gres(**{t: 8})}
                 for n, t in (("old", "a100"), ("second", "h100"), ("primary", "h100"))}  # fmt: skip
        groups = {g: list(hosts) for g in ("all", "slurm-master", "slurm-node")}
        shown = render("{{ slurm_hosts_shown }}", {
            **DEFAULTS, "hostvars": hosts, "inventory_hostname": "primary",
            "groups": {**groups, "failover": ["primary", "second", "old"]},
        })  # fmt: skip
        self.assertEqual(shown, ["old", "second", "primary"])

    def test_the_types_of_one_node_stand_by_generation(self):
        """As in the list of the types themselves, however the node names them."""
        host = {**node(56), "slurm_cluster_name": "one", "slurm_gres": gres(h100=4, a100=4)}
        given = {**DEFAULTS, "groups": {"slurm-master": ["n1"], "slurm-node": ["n1"]}, "hostvars": {"n1": host},
                 "inventory_hostname": "n1", "slurm_partition_per_gpu_type": True}  # fmt: skip
        self.assertEqual(render("{{ slurm_gpu_types_shown }}", given), ["a100", "h100"])
        self.assertEqual(render("{{ slurm_partition_names_shown }}", given), ["cpu", "a100", "h100"])

    def test_the_sites_policy_goes_over_what_follows(self):
        policy = self.settings(
            "n1", "{{ slurm_submit_policy }}", slurm_job_submit_policy={"default_gpu_type": "b"}
        )
        self.assertEqual(policy["gpu_partitions"], {"a": "a", "b": "b"})
        self.assertEqual((policy["default_gpu_type"], policy["force_gpu_partition"]), ("b", True))
        self.assertEqual(self.settings("m1", "{{ slurm_submit_policy.default_gpu_type }}"), "c")

    def test_both_types_of_a_node_get_the_same_share(self):
        """A GPU brings its job the node's share, whichever of the node's partitions it is in."""
        own = {**self.NODES["n1"], "slurm_cluster_name": ""}
        nodes, parts = written({"n1": own}, slurm_partition_per_gpu_type=True)
        self.assertEqual(sorted(parts), ["a", "b", "cpu"])
        self.assertEqual({parts[p]["nodes"] for p in ("a", "b")}, {"n1"})
        self.assertEqual(parts["cpu"]["prioritytier"], "0")
        shares = {parts[p].get("defcpupergpu") or nodes["n1"].get("defcpupergpu") for p in ("a", "b")}
        self.assertEqual(shares, {"12"}, "6 cores of 2 threads")


if __name__ == "__main__":
    unittest.main()
