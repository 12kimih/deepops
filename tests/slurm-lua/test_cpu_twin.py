"""A GPU partition CPU-only jobs may use too gets twins for them, whose MaxCPUsPerNode is
what the GPUs' jobs leave of a node (plugins/filter/slurm_conf.py slurm_cpu_partitions): from a site's
settings, which say only how many cores a GPU brings, through slurm.conf and the submit
policy to the partition a job goes to, and back to the one name people see.

2026-12-26, measured on Slurm 26.05.6 and 26.11.1: without a limit CPU jobs held cores the
GPUs needed; RestrictedCoresPerGPU set a node INVAL whose GPUs hang on one socket, and lost
cores where a job's GPUs hang on two."""

import copy
import json
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests" / "lib"), str(ROOT / "tests" / "slurm-lua")]
import in_tree  # noqa: E402
import test_job_share as share  # noqa: E402
from ansible_yaml import render  # noqa: E402

sc = in_tree.load("plugins/filter/slurm_conf.py")  # which finds cluster_tools
from cluster_tools import slurm  # noqa: E402

CONF = (ROOT / "roles/slurm/templates/etc/slurm/slurm.conf").read_text()


def server(cores=56, system=4, gpus=8, per_gpu=6, threads=2, node=None, partition=None, policy=None, **site):
    """One server, a whole cluster: what a site sets for it."""
    record = {"CPUs": cores * threads, "Boards": 1, "SocketsPerBoard": 2, "CoresPerSocket": cores // 2,
              "ThreadsPerCore": threads, "RealMemory": 488704, "MemSpecLimit": 32768, "CoreSpecCount": system,
              "Gres": f"gpu:a40:{gpus}", **(node or {})}  # fmt: skip
    return {
        **share.DEFAULTS,
        "groups": {"all": ["s1"], "slurm-master": ["s1"], "slurm-node": ["s1"]},
        "hostvars": {"s1": {"slurm_node_conf": record}},
        "slurm_partitions": [{"PartitionName": "batch", "Nodes": "s1", "Default": True, "DefCpuPerGPU": per_gpu,
                              **(partition or {})}],
        "slurm_job_submit_policy": {"cpu_partitions": "batch", "gpu_partitions": {"a40": ["batch"]},
                                    "default_gpu_type": "a40", "gpu_jobs_use_defaults": True,
                                    "cpu_jobs_use_default_memory": True, "gpu_nodes_shared": True, **(policy or {})},
        "job_submit_holds_max_age": 1800,
        "job_submit_holds_file": "",
        **site,
    }  # fmt: skip


def partitions(variables):
    """{partition: its line's fields} of the slurm.conf the role writes."""
    lines = json.loads(json.dumps(render("{{ _slurm_partitions }}", variables)))
    layers = [variables["slurm_partition_conf_defaults"], variables["slurm_partition_conf"]]
    records = sc.slurm_node_records(variables["hostvars"], ["s1"], complete=False)
    return {p["PartitionName"]: sc.slurm_partition_settings([*layers, p], records) for p in lines}


class TheTwin(unittest.TestCase):
    def test_its_limit_is_what_the_gpus_leave(self):
        for shape, limit in (
            ({"cores": 64, "gpus": 6, "per_gpu": 9}, 12),
            ({"cores": 56, "gpus": 8, "per_gpu": 6}, 8),
            ({"cores": 28, "gpus": 8, "per_gpu": 2}, 16),
            ({"cores": 96, "gpus": 8, "per_gpu": 10, "threads": 1}, 12),
            ({"cores": 80, "gpus": 6, "per_gpu": 8, "threads": 1}, 28),
            ({"cores": 28, "per_gpu": 2, "node": {"Gres": ["gpu:v100:4", "gpu:2080_ti:4"]}}, 16),
            ({"node": {"CoreSpecCount": None, "CPUSpecList": "0-7"}}, 8),
        ):
            with self.subTest(shape=shape):
                got = partitions(server(**shape))
                self.assertEqual(list(got), ["batch", "batch.cpu"])
                self.assertEqual(got["batch.cpu"]["MaxCPUsPerNode"], limit)
                self.assertNotIn("MaxCPUsPerNode", got["batch"])

    def test_every_other_setting_is_the_partitions_own(self):
        """A CPU job is charged, limited, timed and preempted as before: what a site sets on the
        partition or on all of them reaches the twin, whatever the key, but for the order of
        the queue (test_who_waits_for_whom_is_the_sites_to_say)."""
        own = {"TRESBillingWeights": "CPU=0,Mem=0,GRES/gpu=1.0", "QOS": "part", "AllowQos": "low,high", "MaxTime": "3-0",
               "PriorityTier": 5, "GraceTime": 60, "AllowGroups": "lab"}  # fmt: skip
        got = partitions(server(partition=own, slurm_partition_conf={"OverTimeLimit": 5, "DefCpuPerGPU": 9}))
        batch, twin = got["batch"], got["batch.cpu"]
        self.assertEqual(
            {k: v for k, v in twin.items() if k not in ("PartitionName", "MaxCPUsPerNode", "PriorityTier")},
            {
                k: v
                for k, v in batch.items()
                if k not in ("PartitionName", "Default", "DefCPUPerGPU", "PriorityTier")
            },
        )
        for key in own:
            self.assertIn(key, twin)
        self.assertEqual((twin["OverTimeLimit"], twin["DefMemPerCPU"]), (5, batch["DefMemPerCPU"]))

    def test_who_waits_for_whom_is_the_sites_to_say(self):
        def order(**site):
            variables = server(**site)
            conf = render("{{ slurm_conf_defaults.SchedulerParameters }}", variables)
            return [p.get("PriorityTier") for p in partitions(variables).values()], list(conf)

        tiers, scheduler = order()
        self.assertEqual(tiers, [None, 0], "Slurm's own is 1")
        self.assertFalse([x for x in scheduler if "reserve" in x])
        self.assertEqual(order(slurm_gpu_jobs_first=False)[0], [None, None])
        self.assertEqual(order(partition={"PriorityTier": 5})[0], [5, 4])
        self.assertEqual(order(slurm_queue_reserve_after=3600)[1], [*scheduler, "bf_min_age_reserve=3600"])
        with self.assertRaisesRegex(Exception, "PriorityTier 0 leaves none"):
            order(partition={"PriorityTier": 0})

    def test_every_node_gives_exactly_what_its_own_gpus_leave(self):
        """2026-12-29: one twin with the least of its nodes held a node of one GPU, with 82
        cores to spare, to the 12 of the nodes of eight it shared a partition with."""
        variables = server(threads=1, cores=96, per_gpu=10)
        full = variables["hostvars"]["s1"]["slurm_node_conf"]
        nodes = {"s1": full, "s2": {**full, "CPUs": 88, "CoresPerSocket": 44}, "s3": full, "s4": {**full, "Gres": "gpu:a40:1"}}  # fmt: skip
        records = sc.slurm_node_records(
            {n: {"slurm_node_conf": r} for n, r in nodes.items()}, list(nodes), complete=False
        )
        policy = {**render("{{ slurm_submit_policy }}", variables), "cpu_partitions": "shared", "gpu_partitions": {"a40": "shared"}}  # fmt: skip
        part = {"PartitionName": "shared", "Nodes": "s[1-4]", "DefCpuPerGPU": 10}
        got = sc.slurm_cpu_partitions(records, [part], policy=policy)["shared"]
        self.assertEqual([(t["PartitionName"], t["Nodes"], t["MaxCPUsPerNode"]) for t in got],
                         [("shared.cpu", "s2", 4), ("shared.cpu2", "s1,s3", 12), ("shared.cpu3", "s4", 82)])  # fmt: skip

    def test_unlike_nodes_share_memory_by_the_tightest(self):
        """2026-12-30: nodes of one GPU type stood in partitions of their own, since a node of
        more cores lowered every job's memory in a common one, and jobs were preempted in the
        first beside free GPUs of the second."""
        variables = server(cores=96, per_gpu=10)
        few = {**variables["hostvars"]["s1"]["slurm_node_conf"], "RealMemory": 515072, "MemSpecLimit": 49152}
        nodes = {
            "s1": few,
            "s2": {**few, "CPUs": 288, "CoresPerSocket": 72},
            "s3": {**few, "Gres": "gpu:a40:1"},
        }
        records = sc.slurm_node_records(
            {n: {"slurm_node_conf": r} for n, r in nodes.items()}, list(nodes), complete=False
        )
        policy = {**render("{{ slurm_submit_policy }}", variables), "cpu_partitions": "one", "gpu_partitions": {"a40": "one"}}  # fmt: skip
        part = {"PartitionName": "one", "Nodes": "s[1-3]", "DefCpuPerGPU": 20}
        layers = [variables["slurm_partition_conf_defaults"]]
        twins = sc.slurm_cpu_partitions(records, [part], layers, policy=policy)
        self.assertEqual([(t["Nodes"], t["MaxCPUsPerNode"], t["DefMemPerCPU"]) for t in twins["one"]],
                         [("s1,s2", 24, 2528), ("s3", 164, 2528)])  # fmt: skip
        joined = sc.slurm_partitions_joined([part], twins)
        self.assertEqual([p["DefMemPerCPU"] for p in joined], [2528] * 3)
        for node, gpus, room in (("s1", 8, 24), ("s2", 8, 24), ("s3", 1, 164)):
            self.assertLessEqual((gpus * 20 + room) * 2528, 515072 - 49152, node)
        # Memory the site says itself stays; where it is enough, the rooms are the cores'.
        own = sc.slurm_cpu_partitions(records, [{**part, "DefMemPerCPU": 1000}], layers, policy=policy)["one"]
        self.assertEqual([t["MaxCPUsPerNode"] for t in own], [24, 120, 164])
        self.assertEqual({t["DefMemPerCPU"] for t in own}, {1000})

    def test_a_sites_own_memory_leaves_the_gpus_theirs(self):
        # 8 cores and 48 GiB a GPU on nodes of 503 GiB, 48 of them the system's: what 455 GiB
        # hold beside the GPUs' jobs, not the cores left, is the CPU jobs' limit.
        node = {"RealMemory": 515072, "MemSpecLimit": 49152}
        for cores, gpus, limit in ((96, 8, 22), (144, 8, 22), (80, 6, 54), (96, 1, 134)):
            for site in ({"partition": {"DefMemPerCPU": 3072}},
                         {"slurm_partition_conf": {"DefMemPerCPU": 3072}}):  # fmt: skip
                with self.subTest(cores=cores, gpus=gpus, site=site):
                    got = partitions(server(cores=cores, gpus=gpus, per_gpu=8, node=node, **site))
                    self.assertEqual(got["batch.cpu"]["MaxCPUsPerNode"], limit)
                    self.assertEqual({p["DefMemPerCPU"] for p in got.values()}, {3072})
                    self.assertLessEqual((gpus * 16 + limit) * 3072, 515072 - 49152)
        with self.assertRaisesRegex(sc.Error, "gives the jobs of s1's GPUs 524288 MiB of its 465920"):
            sc.slurm_cpu_partitions(
                [{"NodeName": "s1", **server(cores=96, node=node)["hostvars"]["s1"]["slurm_node_conf"]}],
                [{"PartitionName": "batch", "Nodes": "s1", "DefCpuPerGPU": 16, "DefMemPerCPU": 4096}],
                policy=server()["slurm_job_submit_policy"],
            )

    def test_a_partition_being_replaced_keeps_its_twins_closed(self):
        """Slurm ends every job of a partition that goes, a twin's too."""
        variables = server()
        old = {**variables["slurm_partitions"][0], "PartitionName": "old", "State": "DRAIN", "Default": None}
        got = partitions({**variables, "slurm_partitions": [*variables["slurm_partitions"], old]})
        self.assertEqual({n: p.get("State") for n, p in got.items()},
                         {"batch": None, "old": "DRAIN", "batch.cpu": None, "old.cpu": "DRAIN"})  # fmt: skip

    def test_a_partition_comes_as_early_as_its_first_node(self):
        records = [{"NodeName": "s1", "Weight": 30}, {"NodeName": "s2", "Weight": 10}, {"NodeName": "s3"}]
        parts = [{"PartitionName": "a", "Nodes": "s[1-2]"}, {"PartitionName": "b", "Nodes": "s1"}, {"PartitionName": "c", "Nodes": "s3"}]  # fmt: skip
        self.assertEqual(sc.slurm_partition_weights(records, parts), {"a": 10, "b": 30, "c": 1})

    def test_a_renamed_partition_names_one_of_todays(self):
        parts = [{"PartitionName": "a"}, {"PartitionName": "b"}]
        self.assertEqual(
            sc.slurm_partitions_renamed({"a-1": "a", "a-2": "a"}, parts), {"a-1": "a", "a-2": "a"}
        )
        for renamed in ({"a-1": "c"}, {"a-1": "a-2", "a-2": "a"}, {"a": "b", "x": "a"}):
            with self.assertRaisesRegex(sc.Error, "slurm_partitions_renamed"):
                sc.slurm_partitions_renamed(renamed, parts)

    def test_a_site_that_says_otherwise_has_none(self):
        for what in (
            {"node": {"RestrictedCoresPerGPU": 6}, "threads": 1},
            {"partition": {"MaxCPUsPerNode": 20}},
            {"policy": {"gpu_nodes_shared": False}},
            {"policy": {"gpu_nodes_gpu_only": True}, "per_gpu": 6},
            {"policy": {"gpu_jobs_use_defaults": False}},
            {"node": {"Gres": None}},
        ):
            with self.subTest(what=what):
                self.assertEqual(list(partitions(server(**what))), ["batch"])

    def test_what_cannot_hold_is_refused(self):
        for what, why in (
            ({"cores": 28, "per_gpu": 3}, "leaves no core for the CPU jobs"),
            ({"cores": 28, "per_gpu": 4}, "asks for 8 more cores than it has beside the system's"),
            ({"partition": {"PartitionName": "x.cpu"}}, "rename it"),
            ({"partition": {"PartitionName": "x.cpu2"}}, "rename it"),
        ):
            with self.subTest(what=what), self.assertRaisesRegex(Exception, why):
                partitions(server(**what))
        # No CPU job there: nothing need be left, but no more asked than there is.
        gpu_only = {"policy": {"gpu_nodes_gpu_only": True}}
        self.assertEqual(list(partitions(server(cores=28, per_gpu=3, **gpu_only))), ["batch"])
        with self.assertRaisesRegex(Exception, "more cores"):
            partitions(server(cores=28, per_gpu=4, **gpu_only))


@unittest.skipUnless(share.LUA, "no Lua here (scripts/check.sh asks for it)")
class TheirWay(unittest.TestCase):
    def submit(self, variables, desc, batch=True, twin=3):
        """TWIN: the twin's state as slurmctld holds it (slurm.h PARTITION_UP 3, DRAIN 2), or
        None where it has no such partition."""
        driver = share.DRIVER.replace(
            "local rc = slurm_job_submit(",
            ("" if twin is None else f'parts["batch.cpu"] = {{state_up = {twin}}}\n')
            + "local rc = slurm_job_submit(",
        )
        with mock.patch.object(share, "DRIVER", driver):
            return share.Share.submit(self, variables, desc, batch)

    def test_a_job_goes_where_it_belongs_whatever_partition_it_names(self):
        variables = server()
        gpu = {"tres_per_node": "gres/gpu:a40:2"}
        for named in (None, "batch", "batch.cpu", "batch,batch.cpu"):
            for batch in (True, False):
                part = {"partition": named} if named else {}
                with self.subTest(named=named, batch=batch):
                    got = self.submit(variables, {"cpus_per_task": 4, **part}, batch)
                    self.assertEqual((got["rc"], got["partition"]), (0, "batch.cpu"))
                    got = self.submit(variables, {**gpu, **part}, batch)
                    self.assertEqual((got["rc"], got["partition"]), (0, "batch"))
        # Neither takes the server to itself, nor more than the GPUs leave.
        for desc in ({"shared": 0}, {"min_mem_per_node": 0}, {"cpus_per_task": 10}):
            self.assertNotEqual(self.submit(variables, {**desc, "partition": "batch.cpu"})["rc"], 0, desc)

    def test_a_job_the_partition_could_never_hold_is_refused(self):
        """2026-12-26, 26.11.1: on a server of one node -n 3 of a core each, where CPU jobs have
        two, waited for ever (PartitionCpuLimit); -n 3 -N 1 was refused with the reason."""
        variables = server(cores=28, system=2, per_gpu=3)
        for desc, taken in (
            ({"num_tasks": 2}, True),
            ({"num_tasks": 3}, False),
            ({"num_tasks": 3, "min_cpus": 1}, True),
            ({"num_tasks": 2, "cpus_per_task": 3}, False),
        ):
            with self.subTest(desc=desc):
                self.assertEqual(self.submit(variables, desc)["rc"] == 0, taken)

    def test_a_partition_no_cpu_job_is_sent_to_has_its_limit_too(self):
        """A CPU job may name a GPU partition cpu_partitions leaves out, or, where that is
        empty, land in Slurm's default one: it had every core there, those of free GPUs too."""
        for elsewhere, desc, goes in (
            ("other", {"partition": "batch"}, "batch.cpu"),
            ("other", {}, "other"),
            ("", {}, "batch.cpu"),
            ("", {"partition": "batch"}, "batch.cpu"),
        ):
            with self.subTest(cpu_partitions=elsewhere, desc=desc):
                variables = server(policy={"cpu_partitions": elsewhere})
                self.assertEqual(list(partitions(variables)), ["batch", "batch.cpu"])
                got = self.submit(variables, {"cpus_per_task": 4, "default_partition": "batch", **desc})
                self.assertEqual((got["rc"], got["partition"]), (0, goes))

    def test_a_slurm_conf_without_the_twin_sends_no_job_to_it(self):
        """The policy goes alone where Slurm is held back: by the slurm.conf that runs."""
        variables = {**server(), "_slurm_conf_partitions": ["batch"]}
        got = self.submit(variables, {"cpus_per_task": 4})
        self.assertEqual((got["rc"], got["partition"]), (0, "batch"))

    def test_only_a_twin_slurmctld_takes_jobs_in_gets_any(self):
        """The policy is read at the next submission, minutes before slurmctld restarts on the
        slurm.conf that has the twin: every CPU job was refused till then ("Invalid partition").
        And a twin on its way out is drained first, as its removal ends the jobs in it."""
        for twin, goes in ((None, "batch"), (2, "batch"), (0, "batch"), (3, "batch.cpu"), (1, "batch.cpu")):
            with self.subTest(twin=twin):
                got = self.submit(server(), {"cpus_per_task": 4}, twin=twin)
                self.assertEqual((got["rc"], got["partition"]), (0, goes))
                got = self.submit(server(), {"cpus_per_task": 10}, twin=twin)
                self.assertEqual(got["rc"] == 0, goes == "batch", "its limit with it")


@unittest.skipUnless(share.LUA, "no Lua here (scripts/check.sh asks for it)")
class SeveralTwins(unittest.TestCase):
    """Two partitions of one GPU type, "batch" of nodes that leave 12 CPUs and one that leaves
    82, and "far": the lists of a job, in the order of the nodes' Weight."""

    def submit(self, desc, weights=None, part_list=("batch.cpu", "batch.cpu2", "far.cpu")):
        cores = lambda one, total: {"cpu_job_cpus": one, "cpu_jobs_cpus": total, "restricted": False, "core_cpus": 1, "cpu_memory": 100}  # noqa: E731  # fmt: skip
        variables = {
            **server(threads=1, policy={"cpu_partitions": "far,batch", "gpu_partitions": {"a40": ["far", "batch"]}}),
            "_slurm_cpu_twins": {"batch": ["batch.cpu", "batch.cpu2"], "far": ["far.cpu"]},
            "_slurm_partition_weights": weights or {},
            "_slurm_partition_cores": {"batch": cores(92, 276), "far": cores(92, 184), "batch.cpu": cores(12, 24),
                                       "batch.cpu2": cores(82, 82), "far.cpu": cores(28, 56)},
        }  # fmt: skip
        known = "".join(f'parts["{name}"] = {{state_up = 3}}\n' for name in part_list)
        driver = share.DRIVER.replace("local rc = slurm_job_submit(", known + "local rc = slurm_job_submit(")
        with mock.patch.object(share, "DRIVER", driver):
            got = share.Share.submit(self, variables, desc, True)
        return got["partition"] if got["rc"] == 0 else None

    WEIGHTS = {"batch": 10, "batch.cpu2": 10, "far": 20, "far.cpu": 20, "batch.cpu": 40}

    def test_a_cpu_job_is_offered_every_twin_that_holds_it(self):
        for desc, goes in (
            ({"cpus_per_task": 4}, "far.cpu,batch.cpu,batch.cpu2"),
            ({"cpus_per_task": 28}, "far.cpu,batch.cpu2"),
            ({"cpus_per_task": 82}, "batch.cpu2"),
            ({"cpus_per_task": 83}, None),
            ({"num_tasks": 40}, "far.cpu,batch.cpu2"),
            ({"num_tasks": 3, "cpus_per_task": 28}, None),  # 84 CPUs, which no twin has together
            ({"num_tasks": 2, "cpus_per_task": 28, "partition": "batch"}, "batch.cpu2"),
        ):
            with self.subTest(desc=desc):
                self.assertEqual(self.submit(desc), goes)
        self.assertEqual(
            self.submit({"cpus_per_task": 4}, part_list=("batch.cpu2", "far.cpu")), "far.cpu,batch.cpu2"
        )

    def test_the_lowest_weight_comes_first_whatever_the_partition(self):
        gpu = {"tres_per_node": "gres/gpu:a40:1"}
        self.assertEqual(self.submit({"cpus_per_task": 4}, self.WEIGHTS), "batch.cpu2,far.cpu,batch.cpu")
        self.assertEqual(self.submit(gpu, self.WEIGHTS), "batch,far")
        self.assertEqual(self.submit(gpu), "far,batch", "one weight: as the policy lists them")


class OneName(unittest.TestCase):
    PARTS = [
        {"name": "shared", "partition": {}, "nodes": {}, "qos": {}, "maximums": {"cpus_per_node": {"set": False}}},
        {"name": "shared.cpu", "partition": {}, "nodes": {"configured": "s[1-2]", "total": 2}, "qos": {},
         "maximums": {"cpus_per_node": {"set": True, "infinite": False, "number": 12}}},
        {"name": "shared.cpu2", "partition": {}, "nodes": {"configured": "s3", "total": 1}, "qos": {},
         "maximums": {"cpus_per_node": {"set": True, "infinite": False, "number": 82}}},
        {"name": "lone.cpu", "partition": {}, "nodes": {}, "qos": {}, "maximums": {}},
    ]  # fmt: skip

    def parsed(self, kind, records):
        blank = dict.fromkeys(slurm.FIELDS[kind])
        records = [{**blank, **r} for r in copy.deepcopy(records)]
        return slurm.parse(kind, json.dumps({slurm.QUERIES[kind][1]: records}))[slurm.QUERIES[kind][1]]

    def test_every_tool_reads_the_twin_as_its_partition(self):
        parts = self.parsed("partitions", self.PARTS)
        self.assertEqual([p["name"] for p in parts], ["shared", "lone.cpu"])
        self.assertEqual(slurm.cpu_jobs_limits(parts), {"s1": 12, "s2": 12, "s3": 82})
        self.assertEqual([t["partition"] for t in slurm.cpu_twins(parts[0])], ["shared.cpu", "shared.cpu2"])
        for kind in ("jobs", "jobs_detail", "accounting", "usage"):
            for name, own in (
                ("shared.cpu", "shared"),
                ("shared.cpu2,shared.cpu12", "shared"),
                ("shared.cpux", "shared.cpux"),
                ("a,shared,shared.cpu", "a,shared"),
                ("cpu", "cpu"),
                ("", ""),
            ):
                self.assertEqual(self.parsed(kind, [{"partition": name}])[0]["partition"], own, (kind, name))
        nodes = self.parsed("nodes", [{"partitions": ["shared", "shared.cpu", "x"]}])
        self.assertEqual(nodes[0]["partitions"], ["shared", "x"])

    def test_the_messages_of_the_policy_never_name_it(self):
        text = render(share.TEMPLATE, server())
        self.assertIn('["batch"] = { "batch.cpu" }', text)
        said = re.findall(r"log_user\((.*?)\)\n", text, re.S)
        self.assertGreater(len(said), 30)
        self.assertFalse([s for s in said if "TWIN" in s])


if __name__ == "__main__":
    unittest.main()
