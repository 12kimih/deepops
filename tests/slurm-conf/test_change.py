#!/usr/bin/env python3
"""A deploy that changes Slurm's config files on a running controller is held to what
the change says (roles/slurm tasks/conf-change.yml, tasks/controller_restart.yml,
library/slurm_conf_guard.py, plugins/module_utils/slurm_effective.py, and the filters of
plugins/filter/slurm_conf.py).

slurmctld starts on any file it can parse. Nothing in a started unit or an answered
ping says that the nodes registered as configured, that the partitions are as they
were, or that the jobs it knew are still there; and Slurm's manual names changes
(SelectType, a node's GRES count) that lose jobs however cleanly the daemon starts.
Three things hold: the files' differences are worked out before anything is written and
the costly ones refused unless the operator lists them; Slurm's own parser reads the new
slurm.conf before it replaces the old; and what slurmctld holds after the restart may
differ from before only where the files do, else the previous files come back.
"""

import hashlib
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(os.environ.get("DEEPOPS_TEST_ROOT", Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import in_tree  # noqa: E402
import unrecorded  # noqa: E402
from ansible_yaml import condition, load, render, same_name  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
spec = importlib.util.spec_from_file_location("slurm_conf", ROOT / "plugins/filter/slurm_conf.py")
sc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sc)
guard = in_tree.load("roles/slurm/library/slurm_conf_guard.py")
se = sys.modules["ansible.module_utils.slurm_effective"]

SHOW = """Configuration data as of 2026-01-01T00:00:00
BOOT_TIME               = 2026-01-01T00:00:00
MinJobAge               = 120 sec
NEXT_JOB_ID             = 100
Prolog[0]               = /etc/slurm/a.sh
Prolog[1]               = /etc/slurm/b.sh
PropagateResourceLimits = NONE
PropagateResourceLimitsExcept = (null)
SLURM_VERSION           = 26.05.6
TaskPlugin              = task/cgroup,task/affinity

Cgroup Support Configuration:
AllowedRAMSpace         = 100.0%

Slurmctld(primary) at ctl01 is UP
"""


def node(name="n1", state=("IDLE",), **fields):
    return {"name": name, "state": list(state), "reason": "", "cpus": 8, "real_memory": 1024, "gres": "gpu:2",
            "weight": 1, "partitions": ["p"], "alloc_cpus": 3, "cpu_load": 0.5, **fields}  # fmt: skip


def partition(name="p", **fields):
    return {"name": name, "nodes": {"configured": "n1", "total": 1}, "tres": {"configured": "cpu=8"},
            "cpus": {"total": 8}, "maximums": {"time": {"set": True, "number": 60}}, **fields}  # fmt: skip


def snapshot(show=SHOW, nodes=None, partitions=None, jobs=None, associations=(3, "abc")):
    settings = se.config(show)
    return {
        "version": settings.pop("slurm_version", ""),
        "config": settings,
        "associations": list(associations),
        "nodes": se.records({"nodes": nodes or [node()]}, "nodes"),
        "partitions": se.records({"partitions": partitions or [partition()]}, "partitions"),
        "jobs": se.jobs({"jobs": jobs or [{"job_id": 7, "job_state": ["RUNNING"]}]}),
    }


def diff(old, new, conf="slurm.conf"):
    return sc.slurm_conf_diff(old, new, conf)


class Reads(unittest.TestCase):
    def test_the_settings_of_every_section_without_what_moves_by_itself(self):
        got = se.config(SHOW)
        self.assertEqual(got["minjobage"], "120 sec")
        self.assertEqual(got["prolog"], "/etc/slurm/a.sh | /etc/slurm/b.sh")
        self.assertEqual(got["allowedramspace"], "100.0%")
        self.assertFalse({"boot_time", "next_job_id", "configuration data as of"} & set(got))

    def test_a_nodes_configured_fields_and_state_not_its_load(self):
        got = se.records({"nodes": [node(state=("MIXED", "DRAIN"))]}, "nodes")["n1"]
        self.assertEqual((got["cpus"], got["partitions"], got["state"]), (8, "p", ["DRAIN", "MIXED"]))
        self.assertFalse({"alloc_cpus", "cpu_load"} & set(got))

    def test_an_include_is_a_setting_of_its_own(self):
        """slurm.conf(5) Include <file>: the parse keeps the name, so adding or moving one
        is a difference, not a key with no value."""
        got = sc.slurm_conf_parse("ClusterName=c\nInclude a.conf\n", "slurm.conf")
        self.assertEqual(got["global"]["include"], ["a.conf"])
        changed = diff("ClusterName=c\nInclude a.conf\n", "ClusterName=c\nInclude b.conf\n")
        self.assertEqual([(d["key"], d["old"], d["new"]) for d in changed], [("include", "a.conf", "b.conf")])

    def test_a_partitions_every_field_flat(self):
        got = se.records({"partitions": [partition()]}, "partitions")["p"]
        self.assertEqual((got["nodes.configured"], got["maximums.time.number"]), ("n1", 60))


class Undeclared(unittest.TestCase):
    def test_the_same_twice_is_nothing(self):
        self.assertEqual(se.undeclared(snapshot(), snapshot(), []), [])

    def test_a_setting_that_moved_without_a_file_saying_so(self):
        after = snapshot(SHOW.replace("120 sec", "300 sec"))
        self.assertEqual(se.undeclared(snapshot(), after, []), ["setting minjobage: 120 sec -> 300 sec"])

    def test_a_setting_the_files_changed_is_explained(self):
        after = snapshot(SHOW.replace("120 sec", "300 sec"))
        declared = diff("MinJobAge=120\n", "MinJobAge=300\n")
        self.assertEqual(se.undeclared(snapshot(), after, declared), [])
        self.assertEqual(se.undeclared(snapshot(), after, [], accepted=["MinJobAge"]), [])

    def test_a_setting_that_follows_the_one_the_files_changed(self):
        after = snapshot(SHOW.replace("= NONE", "= ALL").replace("Except = (null)", "Except = MEMLOCK"))
        declared = diff("PropagateResourceLimits=NONE\n", "PropagateResourceLimitsExcept=MEMLOCK\n")
        self.assertEqual(se.undeclared(snapshot(), after, declared), [])

    def test_a_default_computed_from_another_setting_follows_it(self):
        """MaxDBDMsgs is MaxJobCount * 2 + nodes * 4: the ninth node moved it, and a good
        change was put back."""
        nodes = "NodeName=n1 CPUs=4\n"
        for key, conf_old, conf_new in (
            ("MaxDBDMsgs", nodes, nodes + "NodeName=n2 CPUs=4\n"),
            ("MaxDBDMsgs", "MaxJobCount=10000\n", "MaxJobCount=20000\n"),
            ("PrologTimeout", "", "PrologEpilogTimeout=60\n"),
            ("EpilogTimeout", "", "PrologEpilogTimeout=60\n"),
            ("TrackWCKey", "", "AccountingStorageEnforce=wckeys\n"),
            ("UnkillableStepTimeout", "MessageTimeout=10\n", "MessageTimeout=30\n"),
        ):
            old = snapshot(SHOW + f"{key:<23} = 20032\n")
            new = snapshot(SHOW + f"{key:<23} = 20036\n")
            with self.subTest(key, new=conf_new):
                self.assertEqual(len(se.undeclared(old, new, [])), 1)
                self.assertEqual(se.undeclared(old, new, diff(conf_old, conf_new)), [])

    def test_the_job_completion_file_follows_its_plugin(self):
        before = snapshot(SHOW + "JobCompLoc = /var/log/slurm_jobcomp.log\nJobCompType = jobcomp/filetxt\n")
        after = snapshot(SHOW + "JobCompLoc = (null)\nJobCompType = (null)\n")
        declared = diff("JobCompType=jobcomp/filetxt\n", "")
        self.assertEqual(se.undeclared(before, after, declared), [])
        self.assertEqual(len(se.undeclared(before, after, [])), 2)

    def test_a_nodes_field_needs_a_difference_on_its_line_or_its_gres_lines(self):
        after = snapshot(nodes=[node(real_memory=512, gres="gpu:1")])
        self.assertEqual(
            se.undeclared(snapshot(), after, []),
            ["node n1: gres: gpu:2 -> gpu:1", "node n1: real_memory: 1024 -> 512"],
        )
        on_line = diff("NodeName=n1 RealMemory=1024\n", "NodeName=n1 RealMemory=512\n")
        self.assertEqual(se.undeclared(snapshot(), after, on_line), [])
        gres = diff(
            "NodeName=n1 Name=gpu File=/dev/nvidia[0-1]\n",
            "NodeName=n1 Name=gpu File=/dev/nvidia0\n",
            "gres.conf",
        )
        self.assertEqual(se.undeclared(snapshot(), after, gres), [])
        other = diff("NodeName=n2 RealMemory=1024\n", "NodeName=n2 RealMemory=512\n")
        self.assertEqual(len(se.undeclared(snapshot(), after, other)), 2)

    def test_a_node_gone_or_new(self):
        after = snapshot(nodes=[node("n2")])
        self.assertEqual(se.undeclared(snapshot(), after, []), ["node n1: gone", "node n2: new"])

    def test_a_partition_needs_a_difference_on_its_line(self):
        after = snapshot(partitions=[partition(maximums={"time": {"set": True, "number": 30}})])
        self.assertEqual(
            se.undeclared(snapshot(), after, []), ["partition p: maximums.time.number: 60 -> 30"]
        )
        declared = diff("PartitionName=p MaxTime=60\n", "PartitionName=p MaxTime=30\n")
        self.assertEqual(se.undeclared(snapshot(), after, declared), [])

    def test_a_partitions_totals_follow_a_nodes_line(self):
        after = snapshot(
            nodes=[node(cpus=4)], partitions=[partition(cpus={"total": 4}, tres={"configured": "cpu=4"})]
        )
        declared = diff("NodeName=n1 CPUs=8\n", "NodeName=n1 CPUs=4\n")
        self.assertEqual(se.undeclared(snapshot(), after, declared), [])
        self.assertEqual(len(se.undeclared(snapshot(), after, [])), 3)

    def test_a_licenses_change_explains_the_license_tres_of_every_partition(self):
        # slurmctld lists the cluster's licenses in each partition's configured TRES.
        after = snapshot(partitions=[partition(tres={"configured": "cpu=8,license/high=10"})])
        declared = diff("Licenses=low:1\n", "Licenses=high:10\n")
        self.assertEqual(se.undeclared(snapshot(), after, declared), [])
        self.assertEqual(len(se.undeclared(snapshot(), after, [])), 1)
        # Only the license entries: another change of the totals is still unexplained.
        other = snapshot(partitions=[partition(tres={"configured": "cpu=4,license/high=10"})])
        self.assertEqual(len(se.undeclared(snapshot(), other, declared)), 1)

    def test_settings_are_not_compared_across_an_upgrade(self):
        after = snapshot(SHOW.replace("26.05.6", "26.05.7").replace("120 sec", "120 seconds"))
        self.assertEqual(se.undeclared(snapshot(), after, []), [])

    def test_another_accounting_database(self):
        after = snapshot(associations=(0, "e3b"))
        self.assertIn("accounting: 3 associations before, 0 now", se.accounting(snapshot(), after)[0])
        self.assertIn("does not now", se.accounting(snapshot(), snapshot(associations=()))[0])
        self.assertEqual(
            se.accounting(snapshot(associations=()), after), [], "slurmdbd did not answer before"
        )
        self.assertEqual(se.accounting(snapshot(), snapshot()), [])

    def test_associations_are_not_the_restarts_business(self):
        # The role adds accounts and users between the snapshot and slurmctld's restart
        # (controller.yml); counted there they would fail a sound change and revert it.
        self.assertEqual(se.undeclared(snapshot(), snapshot(associations=(5, "fff")), []), [])


class NodesAndJobs(unittest.TestCase):
    def test_a_node_in_service_before_and_out_after(self):
        after = snapshot(
            nodes=[node(state=("IDLE", "DRAIN", "INVALID_REG"), reason="gres/gpu count reported lower")]
        )
        self.assertEqual(
            se.unwell(snapshot(), after),
            ["node n1: IDLE -> DRAIN+IDLE+INVALID_REG (gres/gpu count reported lower)"],
        )

    def test_a_node_whose_own_lines_change_is_judged_after_it_fetched_them(self):
        # Until it fetches the files it registers its old GRES, which the new ones call
        # invalid (typing a server's GPUs drained all five and was put back).
        after = snapshot(
            nodes=[node(state=("IDLE", "DRAIN", "INVALID_REG"), reason="gres/gpu:a40 count too low")]
        )
        self.assertEqual(se.unwell(snapshot(), after, pending=["n1"]), [])
        self.assertEqual(se.in_service(snapshot(), ["n1", "gone"]), ["n1"])
        self.assertEqual(se.in_service(snapshot(nodes=[node(state=("IDLE", "DRAIN"))]), ["n1"]), [])

    def test_a_node_already_out_is_the_operators(self):
        before = snapshot(nodes=[node(state=("DOWN", "DRAIN"))])
        self.assertEqual(
            se.unwell(before, snapshot(nodes=[node(state=("DOWN", "DRAIN", "NOT_RESPONDING"))])), []
        )

    def test_a_node_not_heard_from_yet_is_waited_for(self):
        after = snapshot(nodes=[node(state=("IDLE", "NOT_RESPONDING"))])
        self.assertEqual(se.unsettled(snapshot(), after), ["n1"])
        self.assertEqual(se.unsettled(snapshot(), snapshot()), [])

    def test_the_jobs_slurmctld_no_longer_lists(self):
        before = snapshot(jobs=[{"job_id": 7, "job_state": ["RUNNING"]}, {"job_id": 8, "job_state": ["PENDING"]},
                                {"job_id": 9, "job_state": ["COMPLETED"]}])  # fmt: skip
        after = snapshot(jobs=[{"job_id": 7, "job_state": ["COMPLETED"]}])
        self.assertEqual(se.missing(before, after), ["8"], "9 had ended; 7 is still listed")


class Risky(unittest.TestCase):
    def changes(self, old, new, conf="slurm.conf", accepted=None):
        return [r["change"] for r in sc.slurm_conf_risky(diff(old, new, conf), accepted)]

    def test_what_the_manual_says_loses_jobs_or_state(self):
        old = "SelectType=select/cons_tres\nStateSaveLocation=/var/spool/a\nMinJobAge=120\n"
        new = "SelectType=select/linear\nStateSaveLocation=/var/spool/b\nMinJobAge=300\n"
        self.assertEqual(
            self.changes(old, new),
            ["slurm.conf: SelectType=select/linear", "slurm.conf: StateSaveLocation=/var/spool/b"],
        )
        why = sc.slurm_conf_risky(diff(old, new))[0]["why"]
        self.assertIn("all job information (running and pending) will be lost", why)

    def test_an_accepted_change_is_that_value_only(self):
        old, new = "SelectType=select/cons_tres\n", "SelectType=select/linear\n"
        self.assertEqual(self.changes(old, new, accepted=["slurm.conf: SelectType=select/linear"]), [])
        self.assertEqual(len(self.changes(old, new, accepted=["slurm.conf: SelectType=select/cons_res"])), 1)

    def test_another_spelling_of_the_same_task_plugins_is_no_change(self):
        self.assertEqual(
            self.changes("TaskPlugin=task/affinity,task/cgroup\n", "TaskPlugin=cgroup,affinity\n"), []
        )
        self.assertEqual(
            len(self.changes("TaskPlugin=task/affinity,task/cgroup\n", "TaskPlugin=task/cgroup\n")), 1
        )

    def test_one_more_resource_recorded_costs_no_job_one_less_does(self):
        """The licenses a new quota counts by stopped the deploy that brought it."""
        old, more = "AccountingStorageTRES=gres/gpu\n", "AccountingStorageTRES=license/cpu,gres/gpu\n"
        self.assertEqual(self.changes(old, more), [])
        self.assertEqual(self.changes("", more), [], "Slurm's own are counted beside any list")
        self.assertEqual(self.changes(more, old), ["slurm.conf: AccountingStorageTRES=gres/gpu"])
        self.assertEqual(self.changes(more, ""), ["slurm.conf: AccountingStorageTRES=(unset)"])

    def test_a_nodes_registered_fields_not_its_weight(self):
        old = "NodeName=n1 CPUs=8 RealMemory=1024 Weight=1\n"
        self.assertEqual(self.changes(old, "NodeName=n1 CPUs=8 RealMemory=1024 Weight=5\n"), [])
        self.assertEqual(
            self.changes(old, "NodeName=n1 CPUs=8 RealMemory=2048 Weight=1\n"), ["node n1: RealMemory=2048"]
        )

    def test_a_new_node_with_its_gres_lines_costs_nothing_a_node_that_goes_does(self):
        old, new = "NodeName=n1 CPUs=8\n", "NodeName=n1 CPUs=8\nNodeName=n2 CPUs=8 Gres=gpu:1\n"
        added = diff(old, new) + diff("", "NodeName=n2 Name=gpu File=/dev/nvidia0\n", "gres.conf")
        self.assertEqual(sc.slurm_conf_risky(added), [])
        self.assertEqual(
            self.changes(new, old),
            ["node n2: CPUs=(unset)", "node n2: Gres=(unset)", "node n2: NodeName=(unset)"],
        )

    def test_a_gres_line_of_a_node_in_service(self):
        got = self.changes(
            "NodeName=n1 Name=gpu File=/dev/nvidia[0-1]\n",
            "NodeName=n1 Name=gpu File=/dev/nvidia0\n",
            "gres.conf",
        )
        self.assertEqual(len(got), 6, got)  # the old line's three fields gone, the new line's three new
        self.assertEqual(self.changes("", "AutoDetect=nvml\n", "gres.conf"), ["gres.conf: AutoDetect=nvml"])

    def test_the_accounting_database_and_the_cgroup_plugin(self):
        self.assertEqual(
            self.changes("StorageLoc=a\n", "StorageLoc=b\n", "slurmdbd.conf"), ["slurmdbd.conf: StorageLoc=b"]
        )
        self.assertEqual(
            self.changes("CgroupPlugin=cgroup/v2\n", "", "cgroup.conf"), ["cgroup.conf: CgroupPlugin=(unset)"]
        )

    def test_every_risky_key_is_one_slurm_reads(self):
        for conf, keys in sc.RISKY.items():
            known = {k.lower() for k in sc.PARAMETERS["files"][conf]["global"]}
            self.assertEqual(set(keys) - known, set(), conf)
        self.assertEqual(
            sc.RISKY_NODE - {k.lower() for k in sc.PARAMETERS["files"]["slurm.conf"]["node"]}, set()
        )

    def test_a_secret_is_never_in_a_difference(self):
        got = diff("StoragePass=first\n", "StoragePass=second\n", "slurmdbd.conf")
        self.assertNotIn("first", json.dumps(got))
        self.assertNotIn("second", json.dumps(got))
        self.assertEqual(len(got), 1)


class Cluster(unittest.TestCase):
    """The docs read the cluster from the settings as from a site's file."""

    def test_the_settings_say_what_the_sites_file_says(self):
        settings = yaml.safe_load((FIXTURES / "settings.yml").read_text())
        group = settings["group_vars"]
        hosts = {name: {**group, **own} for name, own in settings["hosts"].items()}
        got = sc.slurm_cluster(hosts, list(hosts), group["slurm_partitions"], group["slurm_partition_conf"])
        want = sc.slurm_conf_cluster((FIXTURES / "slurm.conf").read_text())
        self.assertEqual(got["partitions"], want["partitions"])
        self.assertEqual(
            [(n["name"], n["memory_mb"], n["gres"]) for n in got["nodes"]],
            [(n["name"], n["memory_mb"], n["gres"]) for n in want["nodes"]],
        )
        self.assertEqual([n["cpus"] for n in got["nodes"]], [0, 0], "not measured here and not declared")

    def test_a_partition_on_every_node_names_them(self):
        """Shown as ALL, a page's table said nothing of its nodes or GPUs."""
        hosts = {f"n{i}": {"slurm_node_conf": {"CPUs": 8}} for i in (1, 2, 3)}
        got = sc.slurm_cluster(hosts, list(hosts), [{"PartitionName": "cpu", "Nodes": "ALL"}])
        conf = sc.slurm_conf_cluster("NodeName=n[1-3] CPUs=8\nPartitionName=cpu Nodes=ALL\n")
        for cluster in (got, conf):
            self.assertEqual([p["nodes"] for p in cluster["partitions"]], ["n[1-3]"])

    def test_declared_cpus_need_no_facts(self):
        hosts = {"n1": {"slurm_node_conf": {"CPUs": 8, "RealMemory": 1024}}}
        self.assertEqual(
            sc.slurm_cluster(hosts, ["n1"], [])["nodes"],
            [{"name": "n1", "cpus": 8, "memory_mb": 1024, "gres": ""}],
        )
        self.assertEqual(sc.slurm_node_settings(hosts["n1"], "n1")["CPUs"], 8)

    def test_a_gpu_job_s_default_memory_is_per_gpu_on_every_partition(self):
        """A job whose --cpus-per-task the submit policy set from the least
        DefCpuPerGPU of its partitions got DefMemPerCPU for each of those CPUs, about a
        third less than its GPU's default on a partition giving a GPU more CPUs, each
        with less memory; the policy is rendered each partition's memory per GPU to set
        the job's memory by."""
        shape = {"Sockets": 2, "CoresPerSocket": 48, "ThreadsPerCore": 1, "MemSpecLimit": 32768}
        hosts = {
            "a1": {"slurm_node_conf": {**shape, "CPUs": 96, "RealMemory": 512000, "CoreSpecCount": 4}},
            "b1": {"slurm_node_conf": {**shape, "CPUs": 144, "CoresPerSocket": 72, "RealMemory": 512000,
                                       "CoreSpecCount": 4}},
        }  # fmt: skip
        records = sc.slurm_node_records(hosts, list(hosts), complete=False)
        shared = [{"DefMemPerCPU": "auto"}]
        partitions = [
            {"PartitionName": "a", "Nodes": "a1", "DefCpuPerGPU": 10},
            {"PartitionName": "b", "Nodes": "b1", "DefCpuPerGPU": 16},
            {"PartitionName": "own", "Nodes": "b1", "DefCpuPerGPU": 16, "DefMemPerGPU": 60000},
            {"PartitionName": "node", "Nodes": "b1", "DefCpuPerGPU": 16, "DefMemPerNode": 1000},
            {"PartitionName": "unknown", "Nodes": "z9", "DefCpuPerGPU": 4},
            {"PartitionName": "cpu", "Nodes": "a1"},
        ]
        got = sc.slurm_partition_gpu_defaults(records, partitions, shared, {}, core_cpus=1)
        a, b = ((512000 - 32768) // cpus // 32 * 32 for cpus in (96 - 4, 144 - 4))
        one = {"core_cpus": 1, "mixed": False}
        self.assertEqual(got["a"], {"cpus": 10, "memory": 10 * a, **one})
        self.assertEqual(got["b"], {"cpus": 16, "memory": 16 * b, **one})
        self.assertEqual(got["own"], {"cpus": 16, "memory": 60000, **one}, "DefMemPerGPU as given")
        self.assertEqual(got["node"], {"cpus": 16, "memory": 0, **one}, "per node: unknown per GPU")
        self.assertEqual(got["unknown"], {"cpus": 4, "memory": 0, **one}, "no record of its node")
        self.assertNotIn("cpu", got, "no DefCpuPerGPU")
        # Two threads a core: DefCpuPerGPU counts CPUs, but cores with CR_ONE_TASK_PER_CORE:
        # memory for every CPU, DefMemPerGPU as it is.
        two = {n: {"slurm_node_conf": {**h["slurm_node_conf"], "CoresPerSocket": h["slurm_node_conf"]["CPUs"] // 4,
                                       "ThreadsPerCore": 2, "CoreSpecCount": 2}} for n, h in hosts.items()}  # fmt: skip
        whole = sc.slurm_partition_gpu_defaults(
            sc.slurm_node_records(two, list(two), complete=False), partitions, shared, {}, core_cpus=2
        )
        self.assertEqual(whole["a"], {"cpus": 10, "memory": 10 * a, "core_cpus": 2, "mixed": False})
        cores = sc.slurm_partition_gpu_defaults(
            sc.slurm_node_records(two, list(two), complete=False), partitions, shared,
            {"SelectTypeParameters": "CR_Core_Memory,CR_ONE_TASK_PER_CORE"}, core_cpus=2,
        )  # fmt: skip
        self.assertEqual(cores["a"]["memory"], 20 * a)
        self.assertEqual(whole["own"], {**got["own"], "core_cpus": 2})
        cluster = sc.slurm_partition_gpu_defaults(
            records,
            [{"PartitionName": "c", "Nodes": "a1"}],
            [],
            {"DefCPUPerGPU": 8, "DefMemPerGPU": 4096},
            core_cpus=2,
        )
        self.assertEqual(
            cluster, {"c": {"cpus": 8, "memory": 4096, **one}}, "slurm.conf's own, for every partition"
        )

    def test_a_partition_of_one_thread_a_core_beside_one_of_two(self):
        """The most threads of any node were taken for every partition's, so a GPU of a
        partition of one thread a core was given twice its CPUs and memory (Slurm 26.05.6 and
        26.11.1: 80 CPUs for four GPUs of 10)."""
        node = {"CPUs": 96, "Sockets": 2, "RealMemory": 512000, "Gres": "gpu:4"}
        hosts = {
            "t1": {"slurm_node_conf": {**node, "CoresPerSocket": 24, "ThreadsPerCore": 2}},
            "u1": {"slurm_node_conf": {**node, "CoresPerSocket": 48, "ThreadsPerCore": 1}},
            "v1": {"slurm_node_conf": {**node, "CoresPerSocket": 48}},  # none said: one
        }
        records = sc.slurm_node_records(hosts, list(hosts), complete=False)
        partitions = [
            {"PartitionName": p, "Nodes": n, "DefCpuPerGPU": 10, "DefMemPerCPU": 1000}
            for p, n in (
                ("two", "t1"),
                ("one", "u1"),
                ("unsaid", "v1"),
                ("both", "t1,u1"),
                ("elsewhere", "z9"),
            )
        ]
        got = sc.slurm_partition_gpu_defaults(records, partitions, core_cpus=2)
        self.assertEqual(
            {p: (d["core_cpus"], d["memory"], d["mixed"]) for p, d in got.items()},
            {"two": (2, 10000, False), "one": (1, 10000, False), "unsaid": (1, 10000, False),
             "both": (2, 10000, True), "elsewhere": (2, 10000, False)},
        )  # fmt: skip
        cores = sc.slurm_partition_cores(records, partitions, core_cpus=2)
        self.assertEqual(
            {p: c["core_cpus"] for p, c in cores.items()}, {"two": 2, "one": 1, "unsaid": 1, "both": 2}
        )
        self.assertEqual({c["cpu_memory"] for c in cores.values()}, {1000})
        # Where jobs are given single CPUs, a core is one CPU everywhere.
        got = sc.slurm_partition_gpu_defaults(records, partitions, core_cpus=1)
        self.assertEqual({(d["core_cpus"], d["mixed"]) for d in got.values()}, {(1, False)})

    def test_a_cpu_job_gets_the_cores_neither_the_system_nor_the_gpus_keep(self):
        """A CPU job of 17 CPUs on a GPU node with 16 left over got only
        "Requested node configuration is not available"; job_submit.lua is rendered the
        limit to refuse it by."""
        shape = {"CPUs": 208, "RealMemory": 1024, "Sockets": 2, "CoresPerSocket": 56, "ThreadsPerCore": 2}
        hosts = {
            "g1": {"slurm_node_conf": {**shape, "CoreSpecCount": 8, "RestrictedCoresPerGPU": 12, "Gres": "gpu:x:8"}},
            "g2": {"slurm_node_conf": {**shape, "CPUSpecList": "0-3", "RestrictedCoresPerGPU": 12, "Gres": "gpu:x:4"}},
            "c1": {"slurm_node_conf": {"CPUs": 104, "RealMemory": 1024, "Sockets": 2, "CoresPerSocket": 26,
                                       "ThreadsPerCore": 2, "CoreSpecCount": 0}},
            "u1": {"slurm_node_conf": {"CPUs": 8, "RealMemory": 1024}},
        }  # fmt: skip
        partitions = [
            {"PartitionName": "gpu8", "Nodes": "g1"},
            {"PartitionName": "gpu", "Nodes": "g[1-2]"},
            {"PartitionName": "cpu", "Nodes": "c1"},
            {"PartitionName": "any", "Nodes": "c1,u1"},
            {"PartitionName": "all", "Nodes": "ALL"},
        ]
        got = sc.slurm_partition_cores(
            sc.slurm_node_records(hosts, list(hosts), complete=False), partitions, core_cpus=2
        )
        rest = {"core_cpus": 2, "cpu_memory": 0}
        self.assertEqual(got["gpu8"], {"cpu_job_cpus": 16, "cpu_jobs_cpus": 16, "restricted": True, **rest})
        self.assertEqual(
            got["gpu"]["cpu_job_cpus"], (112 - 2 - 48) * 2, "the largest node's; 4 CPUs are 2 cores"
        )
        self.assertEqual(got["gpu"]["cpu_jobs_cpus"], (112 - 2 - 48) * 2 + 16, "the nodes together")
        self.assertEqual(got["cpu"], {"cpu_job_cpus": 104, "cpu_jobs_cpus": 104, "restricted": False, **rest})
        self.assertNotIn("any", got, "a node of unknown shape: no limit")
        self.assertNotIn("all", got)

    def test_a_record_for_slurmctld_needs_cpus_and_memory(self):
        with self.assertRaisesRegex(sc.Error, "node n1 has no CPUs or RealMemory"):
            sc.slurm_node_settings({}, "n1")


class Failed(Exception):
    pass


class Done(Exception):
    pass


class FakeModule:
    def __init__(self, **params):
        self.params, self.check_mode = params, False

    def fail_json(self, **result):
        raise Failed(result["msg"])

    def exit_json(self, **result):
        raise Done(result)


# One run of the role on a controller, cut down to what keeps a run's notes: the role's
# own files and handlers, with a stand-in scontrol. The daemons' own tasks stay out (this
# host may be a controller): "Restart slurmctld" and "Reconfigure slurmd" only set a fact.
TWICE = """
- hosts: localhost
  connection: local
  gather_facts: false
  tasks:
    - ansible.builtin.include_role: {name: slurm, tasks_from: run-notes, handlers_from: main, public: true}
    - ansible.builtin.slurp: {src: "{{ slurm_config_dir }}/{{ item }}"}
      loop: [slurm.conf, mpi.conf]
      register: slurm_conf_before
      failed_when: false
    - ansible.builtin.include_role: {name: slurm, tasks_from: conf-change}
    - ansible.builtin.copy: {src: "{{ slurm_conf_template }}", dest: "{{ slurm_config_dir }}/slurm.conf"}
      notify: [Restart slurmctld, Reconfigure slurmd]
    - ansible.builtin.template: {src: "{{ slurm_mpi_conf_template }}", dest: "{{ slurm_config_dir }}/mpi.conf"}
    - ansible.builtin.meta: flush_handlers
    - ansible.builtin.debug:
        msg: >-
          SAW {{ slurm_conf_declared | length }} {{ slurm_ctld_restart_pending | bool }}
          {{ slurm_reconfigure_pending | bool }} {{ slurm_nodes_told is changed }} END
    - ansible.builtin.command: "true"
      register: slurm_nodes_told
"""


def task_of(path, name):
    """The task NAME of the role's file PATH, as the role has it, without its tags."""
    found = next(t for t in load(f"roles/slurm/tasks/{path}") if t.get("name") == name)
    return {k: v for k, v in found.items() if k != "tags"}


def one_run(applies):
    """A run of the role as TWICE's, with the role's own tasks that remember what it began to
    apply; it stops before anything is restarted unless it APPLIES."""
    own = task_of("controller.yml", "Read the controller configuration this run may change")
    keep = load("roles/slurm/tasks/conf-keep.yml")[0]
    for args in (v for v in keep.values() if isinstance(v, dict)):  # root's, which the test is not
        args.pop("owner", None), args.pop("group", None)
    said = ("SAW {{ slurm_conf_declared | length }} {{ slurm_ctld_restart_pending | bool }} {{ slurm_reconfigure_pending | bool }}"
            " {{ (slurm_conf_before.results | first).content | b64decode | trim | hash('sha256') }} END")  # fmt: skip
    end = next(t for t in load("roles/slurm/tasks/controller_restart.yml")[0]["block"] if t["name"] == "Note that this run's files are applied")  # fmt: skip
    role = {"name": "slurm", "tasks_from": "run-notes", "handlers_from": "main", "public": True}
    return [{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": [
        {"include_role": role}, own, {"include_role": {"name": "slurm", "tasks_from": "conf-change"}},
        keep,
        {"copy": {"src": "{{ slurm_conf_template }}", "dest": "{{ slurm_config_dir }}/slurm.conf"}},
        {"debug": {"msg": said}}, *([end] if applies else [{"fail": {"msg": "cut"}}])]}]  # fmt: skip


class Guard(unittest.TestCase):
    """slurm_conf_guard against a scontrol, sacctmgr and sacct that answer from files."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.root)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.fake("scontrol", f"""
case "$*" in
  ping) [ ! -e {self.root}/down ] ;;
  "show config") cat {self.root}/config ;;
  "--json show nodes") cat {self.root}/nodes ;;
  "--json show partitions") cat {self.root}/partitions ;;
  "--json show jobs") cat {self.root}/jobs ;;
  *) exit 2 ;;
esac
""")  # fmt: skip
        self.fake("sacctmgr", "printf 'c|a|u|\\nc|a|v|\\n'\n")
        self.fake("sacct", f"cat {self.root}/sacct 2>/dev/null || true\n")
        self.say()

    def fake(self, name, body):
        path = self.bin / name
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def say(self, show=SHOW, nodes=None, jobs=None):
        (self.root / "config").write_text(show)
        (self.root / "nodes").write_text(json.dumps({"nodes": nodes or [node()]}))
        (self.root / "partitions").write_text(json.dumps({"partitions": [partition()]}))
        (self.root / "jobs").write_text(
            json.dumps({"jobs": jobs or [{"job_id": 7, "job_state": ["RUNNING"]}]})
        )

    def module(self, **params):
        return FakeModule(
            **{
                "bin": str(self.bin),
                "before": {},
                "declared": [],
                "accepted": [],
                "settle": 0,
                "calm": 0,
                "pending": [],
                **params,
            }
        )

    def before(self):
        return guard.effective(self.module())

    def verify(self, before, **params):
        with self.assertRaises((Failed, Done)) as ended:
            guard.verify(self.module(before=before, **params))
        return ended.exception

    def test_the_snapshot_is_what_the_library_reads(self):
        got = self.before()
        self.assertEqual(
            (got["version"], got["associations"][0], sorted(got["nodes"])), ("26.05.6", 2, ["n1"])
        )
        self.assertEqual(got["jobs"], {"7": ["RUNNING"]})

    def test_no_slurmctld_is_nothing_to_hold_a_change_to(self):
        (self.root / "down").write_text("")
        self.assertEqual(self.before(), {})
        self.assertIsInstance(self.verify({}), Done)

    def test_nothing_changed_passes(self):
        self.assertIsInstance(self.verify(self.before()), Done)

    def test_a_setting_no_file_changed_fails_and_names_it(self):
        before = self.before()
        self.say(SHOW.replace("120 sec", "300 sec"))
        ended = self.verify(before)
        self.assertIsInstance(ended, Failed)
        self.assertIn("setting minjobage: 120 sec -> 300 sec", str(ended))
        self.assertIn("What the files said would differ: nothing", str(ended))
        self.assertIsInstance(self.verify(before, declared=diff("MinJobAge=120\n", "MinJobAge=300\n")), Done)

    def test_a_node_that_no_longer_registers_fails(self):
        before = self.before()
        self.say(nodes=[node(state=("IDLE", "DRAIN", "INVALID_REG"), reason="Low RealMemory")])
        self.assertIn("node n1: IDLE -> DRAIN+IDLE+INVALID_REG (Low RealMemory)", str(self.verify(before)))

    def test_a_node_whose_own_lines_change_is_returned_for_the_role_to_resume(self):
        before = self.before()
        self.say(nodes=[node(state=("IDLE", "DRAIN", "INVALID_REG"), reason="gres/gpu:a40 count too low")])
        ended = self.verify(before, pending=["n1"])
        self.assertIsInstance(ended, Done)
        self.assertEqual(ended.args[0]["pending"], ["n1"])

    def test_a_job_gone_is_asked_of_the_accounting_database(self):
        before = self.before()
        self.say(jobs=[{"job_id": 99, "job_state": ["PENDING"]}])
        self.assertIn(
            "job 7: no longer known to slurmctld; accounting says nothing", str(self.verify(before))
        )
        (self.root / "sacct").write_text("7|RUNNING\n")
        self.assertIn("accounting says RUNNING", str(self.verify(before)))
        (self.root / "sacct").write_text("7|CANCELLED by 1000\n")
        self.assertIsInstance(self.verify(before), Done)

    def test_a_slurmctld_that_stopped_answering_fails(self):
        before = self.before()
        (self.root / "down").write_text("")
        self.assertIn("does not now", str(self.verify(before)))

    def accounting(self, before):
        with self.assertRaises((Failed, Done)) as ended:
            guard.accounting(self.module(before=before))
        return ended.exception

    def test_the_accounting_database_is_held_to_its_associations(self):
        before = self.before()
        self.assertIsInstance(self.accounting(before), Done)
        self.fake("sacctmgr", "printf 'c|a|u|\\n'\n")
        ended = self.accounting(before)
        self.assertIsInstance(ended, Failed)
        self.assertIn("2 associations before, 1 now", str(ended))
        self.fake("sacctmgr", "exit 1\n")
        self.assertIn("does not now", str(self.accounting(before)))
        self.assertIsInstance(self.accounting({}), Done, "a first install has nothing to hold")

    def test_verify_does_not_count_associations(self):
        before = self.before()
        self.fake("sacctmgr", "printf 'c|a|u|\\nc|a|v|\\nc|a|w|\\n'\n")
        self.assertIsInstance(self.verify(before), Done)

    def test_the_second_run_starts_with_nothing_of_the_firsts(self):
        etc = self.root / "etc"
        etc.mkdir()
        (etc / "slurm.conf").write_text("ClusterName=c\nMinJobAge=120\n")
        new = self.root / "new.conf"
        new.write_text("ClusterName=c\nMinJobAge=300\n")
        play = self.root / "play.yml"
        play.write_text(TWICE)
        install = self.root / "usr"
        install.mkdir()
        (install / "bin").symlink_to(self.bin)
        settings = {"slurm_config_dir": str(etc), "slurm_install_prefix": str(install), "is_controller": True,
                    "is_compute": False, "facts_ready": True, "slurm_conf_template": str(new),
                    "cluster_tools_lib_published": True,  # the role's dependency: not this host's package
                    "slurm_mpi_conf_template": str(ROOT / "roles/slurm/templates/etc/slurm/mpi.conf")}  # fmt: skip
        done = subprocess.run(
            [str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,", str(play), str(play),
             "-e", json.dumps(settings)],
            cwd=ROOT, capture_output=True, text=True, env=unrecorded.env(), timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stdout[-4000:] + done.stderr[-2000:])
        self.assertEqual(re.findall(r"SAW (.*?) END", " ".join(done.stdout.split())),
                         ["2 True True False", "0 False False False"],
                         "slurm.conf's change and the first mpi.conf, which had no file before")  # fmt: skip

    def test_a_run_that_stopped_is_finished_by_the_next(self):
        """The files were right for the next run, which restarted nothing: slurmctld went on
        with the old configuration, and a restart for any other reason was refused, since the
        files it was held to had not changed."""
        etc, old = self.root / "etc", "ClusterName=c\nMinJobAge=120"
        (self.root / "usr").mkdir()
        (self.root / "usr/bin").symlink_to(self.bin)
        etc.mkdir()
        (etc / "slurm.conf").write_text(old + "\n")
        (self.root / "new.conf").write_text("ClusterName=c\nMinJobAge=300\n")
        journal = self.root / "under-way.json"
        settings = {"slurm_config_dir": str(etc), "slurm_install_prefix": str(self.root / "usr"), "is_controller": True,
                    "is_compute": False, "facts_ready": True, "slurm_conf_template": str(self.root / "new.conf"),
                    "cluster_tools_lib_published": True, "_slurm_conf_journal": str(journal),
                    "slurm_mpi_conf_template": str(ROOT / "roles/slurm/templates/etc/slurm/mpi.conf")}  # fmt: skip
        was = hashlib.sha256(old.encode()).hexdigest()
        for applies, saw in (
            (False, "2 False False"),
            (False, "2 True True"),
            (True, "2 True True"),
            (True, "1 False False"),
        ):
            play = self.root / "play.yml"
            play.write_text(yaml.safe_dump(one_run(applies)))
            done = subprocess.run(
                [str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,", str(play), "-e", json.dumps(settings)],
                cwd=ROOT, capture_output=True, text=True, env=unrecorded.env(), timeout=unrecorded.TIMEOUT,
            )  # fmt: skip
            said = re.findall(r"SAW (.*?) (\w+) END", " ".join(done.stdout.split()))
            self.assertEqual([words for words, _ in said], [saw], done.stdout[-3000:])
            self.assertEqual(said[0][1] == was, saw[0] == "2", "what slurmctld ran on, not what lies there")
            self.assertEqual(journal.exists(), not applies)
            if journal.exists():
                self.assertEqual(journal.stat().st_mode & 0o777, 0o600)


class Role(unittest.TestCase):
    def restart(self):
        block = next(t for t in load("roles/slurm/tasks/controller_restart.yml") if "block" in t)
        return block["block"], block["rescue"]

    def test_the_change_is_worked_out_and_refused_before_any_file_is_written(self):
        names = [t.get("name") for t in load("roles/slurm/tasks/controller.yml")]
        held = names.index("Hold this run's configuration change to what it says")
        self.assertGreater(held, names.index("Read the controller configuration this run may change"))
        for write in (
            "Configure slurm.conf",
            "Configure slurmdbd.conf",
            "Configure cgroup.conf",
            "Configure gres.conf",
            "Configure mpi.conf",
        ):
            self.assertLess(held, names.index(write), write)
        steps = [t.get("name") for t in load("roles/slurm/tasks/conf-change.yml")]
        self.assertLess(
            steps.index("Refuse a change that costs running jobs or the controller's state"),
            steps.index("Read what slurmctld holds before the change"),
        )

    def test_an_upgrade_judges_it_before_anything_stops(self):
        """A CoreSpecCount the old settings did not have was refused with the controllers stopped and
        on the new packages, and the scheduler stayed down."""
        plays = load("playbooks/slurm-cluster/slurm-upgrade.yml")
        at = {
            t.get("name"): (n, i, t) for n, p in enumerate(plays) for i, t in enumerate(p.get("tasks") or [])
        }
        judged = at["Judge the new configuration while everything still runs"]
        self.assertLess(judged[:2], at["Stop and back up the controllers behind slurm_version"][:2])
        self.assertGreater(judged[:2], at["Note the cgroup hierarchy of the nodes"][:2])
        self.assertEqual(judged[2]["include_role"]["tasks_from"], "conf-foresee")
        foresee = load("roles/slurm/tasks/conf-foresee.yml")
        self.assertIn("conf-change.yml", str(foresee[-1]), "the same judgment, not another")
        read = task_of("conf-change.yml", "Read what slurmctld holds before the change")
        for installed, asks in (("26.05.6", False), ("26.11.1", True), (None, True)):
            values = {
                "slurm_version": "26.11.1",
                **({"slurm_installed_version": installed} if installed else {}),
            }
            self.assertEqual(condition(read["when"], values), asks, "with the new release's commands")

    def test_the_files_are_compared_as_the_site_comparison_compares_them(self):
        def files(path, name):
            task = next(t for t in load(path) if same_name(t.get("name"), name))
            return sorted(i["conf"] for i in task["loop"])

        self.assertEqual(
            files(
                "roles/slurm/tasks/conf-change.yml",
                "Work out what this run changes in the Slurm config files",
            ),
            files("roles/slurm/tasks/conf-compare.yml", "Compare each site file with the role's rendering"),
        )

    def test_slurmdbd_is_held_to_its_database_before_accounts_are_added(self):
        names = [t.get("name") for t in load("roles/slurm/tasks/controller.yml")]
        block = next(
            t
            for t in load("roles/slurm/tasks/dbd_run.yml")
            if same_name(t.get("name"), "Run slurmdbd on its configuration")
        )
        steps = [t.get("name") for t in block["block"]]
        self.assertGreater(
            steps.index("Hold slurmdbd to the accounting database it had"),
            steps.index("Wait for slurmdbd to be available"),
        )
        held = next(t for t in block["block"] if "slurm_conf_guard" in t)
        self.assertEqual(held["slurm_conf_guard"]["state"], "accounting")
        self.assertIn(
            "slurm_dbd_conf_written is changed or slurm_conf_left | default(false) | bool", held["when"]
        )
        run = names.index("Run slurmdbd on its configuration")
        for add in ("Create cluster", "Create account", "Create users", "Converge Slurm accounting"):
            self.assertLess(run, names.index(add), add)

    def test_secrets_are_never_shown(self):
        d = sc.slurm_conf_diff(
            "AccountingStoragePass=/run/a\n", "AccountingStoragePass=/run/b\n", "slurm.conf"
        )
        self.assertEqual((d[0]["old"], d[0]["new"]), ("(secret)", "(another secret)"))
        self.assertTrue(sc.slurm_conf_risky(d))

    def test_the_database_password_is_read_and_put_back_unseen(self):
        read = next(
            t for t in load("roles/slurm/tasks/conf-change.yml") if "slurmdbd.conf" in str(t.get("slurp"))
        )
        self.assertIs(read["no_log"], True)
        block = next(
            t
            for t in load("roles/slurm/tasks/dbd_run.yml")
            if same_name(t.get("name"), "Run slurmdbd on its configuration")
        )
        back = next(t for t in block["rescue"] if "copy" in t)
        self.assertIs(back["no_log"], True)
        self.assertEqual(back["copy"]["mode"], "0600")

    def test_slurms_parser_reads_slurm_conf_before_it_replaces_the_one_in_use(self):
        task = next(
            t
            for t in load("roles/slurm/tasks/controller.yml")
            if same_name(t.get("name"), "Configure slurm.conf")
        )
        validate = task["template"]["validate"]
        # The copy Ansible made (%s, the script's $0) is what Slurm's parser reads; the
        # files slurm.conf includes are linked beside it (slurm_conf_includes).
        self.assertIn("conf=$0;", validate)
        self.assertIn("SLURM_CONF=$conf exec", validate)
        self.assertIn("' %s ", validate)

    def test_the_restart_and_the_nodes_fetch_are_each_verified(self):
        block, _rescue = self.restart()
        names = [t.get("name") for t in block]
        order = [names.index(n) for n in (
            "Start slurmctld, or restart it for a changed configuration or package", "Check slurmctld answers",
            "Hold the restart to what the files said", "Tell the nodes to fetch the configuration",
            "Hold the nodes' configuration to what the files said")]  # fmt: skip
        self.assertEqual(order, sorted(order))
        for task in block:
            if "slurm_conf_guard" in task:
                self.assertEqual(task["slurm_conf_guard"]["state"], "verify")
                self.assertIn("slurm_conf_declared", task["slurm_conf_guard"]["declared"])

    def test_a_node_added_to_a_running_cluster_takes_no_job_before_it_is_tested(self):
        """One took a user's job in the middle of its first deploy, before the reboot its settings
        needed."""
        block, _rescue = self.restart()
        names = [t.get("name") for t in block]
        drain = block[names.index("Keep jobs off the nodes this run adds until they are tested")]
        self.assertEqual(names.index(drain["name"]), names.index("Check slurmctld answers") + 1)
        new = load("roles/slurm/vars/main.yml")["_slurm_new_nodes"]
        old = "ClusterName=c\nNodeName=n1 CPUs=2\n"
        for before, after, drained in (
            (old, old + "NodeName=n2 CPUs=2\nNodeName=n3 CPUs=2\nPartitionName=p Nodes=n[1-3]\n", ["n2", "n3"]),
            (old, "ClusterName=c\nNodeName=n1 CPUs=4\n", []),
            (old + "NodeName=n2 CPUs=2\n", old, []),
            (old, old, []),
        ):  # fmt: skip
            values = {"slurm_conf_declared": sc.slurm_conf_diff(before, after, "slurm.conf")}
            self.assertEqual(render(new, values), drained)
            self.assertEqual(
                condition(drain["when"], {**values, "_slurm_new_nodes": drained, "slurm_new_nodes_drained": True}), bool(drained))  # fmt: skip
        self.assertFalse(
            condition(drain["when"], {"_slurm_new_nodes": ["n2"], "slurm_new_nodes_drained": False}))  # fmt: skip

    def test_a_failure_puts_the_files_back_for_the_controller_and_the_nodes(self):
        _block, rescue = self.restart()
        names = [t.get("name") for t in rescue]
        order = [names.index(n) for n in (
            "Put the previous controller configuration back", "Restart slurmctld on the previous configuration",
            "Tell the nodes to fetch the previous configuration", "Report the refused configuration")]  # fmt: skip
        self.assertEqual(order, sorted(order))
        self.assertIn("fail", rescue[-1])


if __name__ == "__main__":
    unittest.main()
