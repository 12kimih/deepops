"""The same GPUs bring a job the same CPUs and memory, however it is written: from a site's
settings (roles/slurm's own variables and filters) through the submit policy to what Slurm
then allocates.

A GPU type may have several partitions that bring its GPUs different CPUs and memory, and a
job is offered to them all: each has to give its own share, whatever tasks the job names.
Where a core holds one CPU Slurm does that itself for a job that sets none, and the task
prolog gives each srun rank its part; where it holds two the policy sizes the job.

Each part had its tests and the join had none. In 2026-12 it failed twice, each time only
where a core has two threads: DefCpuPerGPU, which counts cores there, was taken for CPUs
(half the CPUs), then multiplied by DefMemPerCPU, which counts CPUs (half the memory). The
Lua tests gave the policy its numbers by hand, so nothing saw that they were wrong."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import render, role_variables  # noqa: E402

DEFAULTS = role_variables("slurm")
TEMPLATE = (ROOT / "roles/slurm/templates/etc/slurm/job_submit.lua.j2").read_text()
LUA = shutil.which("lua5.4") or shutil.which("lua")

DRIVER = """
slurm = {SUCCESS = 0, ERROR = -1, NO_VAL = 4294967294, NO_VAL16 = 65534,
         log_error = function() end, log_user = function() end, log_info = function() end,
         log_debug = function() end}
dofile(arg[1])
local d = dofile(arg[2])
local parts = {}
if d.default_partition then parts[d.default_partition], d.default_partition = {flag_default = 1}, nil end
local rc = slurm_job_submit(d, parts, 1000)
local function out(v) return v == nil and "null" or type(v) == "string" and string.format("%q", v) or tostring(v) end
local env = d.environment or {}
print(string.format('{"rc": %d, "partition": %s, "max_nodes": %s, "cpus_per_task": %s, "mem_per_cpu": %s, "gres": %s, ' ..
      '"on_node": %s, "per_gpu": %s, "cpus_per_gpu": %s, "per_task": %s, "in_all": %s, "rank": %s, "env_cpus": %s}', rc,
      out(d.partition), out(d.max_nodes), out(d.cpus_per_task), out(d.min_mem_per_cpu), out(d.tres_per_node),
      out(d.ntasks_per_node), out(d.ntasks_per_tres), out(d.cpus_per_tres), out(d.tres_per_task), out(d.tres_per_job),
      out(env.CLUSTER_RANK_CPUS), out(env.SLURM_CPUS_PER_TASK)))
"""

# How a person may ask for four GPUs a node: job_desc's fields as sbatch fills them, the
# nodes and the tasks.
GPUS = 4
NO_VAL16 = 65534  # what the policy writes over a --cpus-per-task it takes away
SHAPES = {
    "--gres=gpu:4": ({"tres_per_node": "gres/gpu:4"}, 1, None),
    "-n 1": ({"tres_per_node": "gres/gpu:4", "num_tasks": 1}, 1, 1),
    "-n 4": ({"tres_per_node": "gres/gpu:4", "num_tasks": 4}, 1, 4),
    "-n 2": ({"tres_per_node": "gres/gpu:4", "num_tasks": 2}, 1, 2),
    "--ntasks-per-node=4": ({"tres_per_node": "gres/gpu:4", "ntasks_per_node": 4}, 1, 4),
    "--gpus=4": ({"tres_per_job": "gres/gpu:4"}, 1, None),
    "--gpus=4 -n 4": ({"tres_per_job": "gres/gpu:4", "num_tasks": 4}, 1, 4),
    "--gpus-per-task=1 -n 4": ({"tres_per_task": "gres/gpu:1", "num_tasks": 4}, 1, 4),
    "--ntasks-per-gpu=1": ({"tres_per_job": "gres/gpu:4", "ntasks_per_tres": 1, "num_tasks": 4}, 1, 4),
    "-N 2 --ntasks-per-node=1": ({"tres_per_node": "gres/gpu:4", "ntasks_per_node": 1, "min_nodes": 2}, 2, 2),
    "-N 2 --ntasks-per-node=4": ({"tres_per_node": "gres/gpu:4", "ntasks_per_node": 4, "min_nodes": 2}, 2, 8),
    "-N 1-2 -n 4": ({"tres_per_node": "gres/gpu:4", "num_tasks": 4, "min_nodes": 1, "max_nodes": 2}, 1, 4),
    "-c 6": ({"tres_per_node": "gres/gpu:4", "num_tasks": 1, "cpus_per_task": 6}, 1, 1),
    "-c 6 alone": ({"tres_per_node": "gres/gpu:4", "cpus_per_task": 6}, 1, None),
    "--cpus-per-gpu=2": ({"tres_per_node": "gres/gpu:4", "cpus_per_tres": "gres/gpu:2"}, 1, None),
    "SLURM_CPUS_PER_TASK=8 inherited": (
        {"tres_per_node": "gres/gpu:4", "environment": {"SLURM_CPUS_PER_TASK": "8"}}, 1, None,
    ),
    "-n 1 with it inherited": (
        {"tres_per_node": "gres/gpu:4", "num_tasks": 1, "environment": {"SLURM_CPUS_PER_TASK": "8"}}, 1, 1,
    ),
}  # fmt: skip
PROLOG = (ROOT / "roles/slurm/templates/etc/slurm/task-prolog.d/40-rank-cpus").read_text()
SHELL = [shutil.which("busybox"), "sh"] if shutil.which("busybox") else ["sh"]
MEMORY = {"--mem": {"min_mem_per_node": 1000}, "--mem-per-cpu": {"min_mem_per_cpu": 1000},
          "--mem-per-gpu": {"mem_per_tres": "gres/gpu:1000"}}  # fmt: skip


NODES = ["n1", "n2", "n3", "n4", "c1"]


def site(threads, per_gpu, memory, whole_cores=True, other=None):
    """A GPU partition and one of CPUs, on nodes of THREADS a core; PER_GPU: DefCpuPerGPU.
    OTHER: (DefCpuPerGPU, DefMemPerCPU) of a second partition of the same GPU type."""
    node = {"CPUs": 112 * threads, "Boards": 1, "SocketsPerBoard": 2, "CoresPerSocket": 56, "ThreadsPerCore": threads,
            "RealMemory": 2063360, "CoreSpecCount": 8, "MemSpecLimit": 131072, "Gres": "gpu:h100:8"}  # fmt: skip
    flags = ["CR_Core_Memory"] + (["CR_ONE_TASK_PER_CORE"] if whole_cores else [])
    return {
        **DEFAULTS,
        "groups": {"all": NODES, "slurm-master": ["n1"], "slurm-node": NODES},
        "hostvars": {n: {"slurm_node_conf": node if n != "c1" else {k: v for k, v in node.items() if k != "Gres"}}
                     for n in NODES},
        "slurm_conf": {"SelectTypeParameters": ",".join(flags)},
        "slurm_partitions": [
            {"PartitionName": "gpu", "Nodes": "n[1-2]", "DefCpuPerGPU": per_gpu, "DefMemPerCPU": memory},
            *([{"PartitionName": "gpu2", "Nodes": "n[3-4]", "DefCpuPerGPU": other[0], "DefMemPerCPU": other[1]}]
              if other else []),
            {"PartitionName": "cpu", "Nodes": "c1", "DefMemPerCPU": 4320},
        ],
        "slurm_job_submit_policy": {
            "cpu_partitions": "cpu", "gpu_partitions": {"h100": ["gpu", "gpu2"] if other else ["gpu"]},
            "default_gpu_type": "h100", "gpu_jobs_use_defaults": True, "cpu_jobs_use_default_memory": True,
        },
        "job_submit_holds_max_age": 1800,
        "job_submit_holds_file": "",
    }  # fmt: skip


def server(per_gpu, gpus):
    """A server that is a cluster of its own: one partition over its one node of two threads a
    core, PER_GPU cores a GPU, its memory shared out by DefMemPerCPU=auto; GPUS: {type: count}."""
    gres = ",".join(f"gpu:{gtype}:{count}" for gtype, count in gpus.items())
    node = {"CPUs": 176, "Boards": 1, "SocketsPerBoard": 2, "CoresPerSocket": 44, "ThreadsPerCore": 2,
            "RealMemory": 1031000, "CoreSpecCount": 4, "MemSpecLimit": 65536, "Gres": gres}  # fmt: skip
    return {
        **DEFAULTS,
        "groups": {"all": ["s1"], "slurm-master": ["s1"], "slurm-node": ["s1"]},
        "hostvars": {"s1": {"slurm_node_conf": node}},
        "slurm_conf": {"SelectTypeParameters": "CR_Core_Memory,CR_ONE_TASK_PER_CORE"},
        "slurm_partitions": [{"PartitionName": "batch", "Nodes": "s1", "Default": True, "DefCpuPerGPU": per_gpu}],
        "slurm_job_submit_policy": {
            "cpu_partitions": "batch",
            "gpu_partitions": {gtype: ["batch"] for gtype in gpus},
            "default_gpu_type": next(iter(gpus)) if len(gpus) == 1 else "",
            "gpu_jobs_use_defaults": True, "cpu_jobs_use_default_memory": True,
        },
        "job_submit_holds_max_age": 1800,
        "job_submit_holds_file": "",
    }  # fmt: skip


POLICIES = {}  # the variables, as text -> job_submit.lua over them


def policy(variables):
    """job_submit.lua over VARIABLES, rendered once for all the jobs a test gives it: a render
    is half a second, a job a hundredth."""
    key = repr(variables)
    if key not in POLICIES:
        POLICIES[key] = render(TEMPLATE, variables)
    return POLICIES[key]


def lua(value):
    if isinstance(value, dict):
        return "{" + ", ".join(f'["{k}"] = {lua(v)}' for k, v in value.items()) + "}"
    return json.dumps(value)


@unittest.skipUnless(LUA, "no Lua here (scripts/check.sh asks for it)")
class Share(unittest.TestCase):
    def submit(self, variables, desc, batch=True):
        """What the policy makes of DESC, a batch job's or (BATCH false) a session's, which has
        neither a script nor an environment."""
        desc = {"script": "#!/bin/sh\n", "environment": {}, **desc} if batch else desc
        with tempfile.TemporaryDirectory() as tmp:
            for name, text in {
                "policy.lua": policy(variables),
                "driver.lua": DRIVER,
                "job.lua": "return " + lua(desc),
            }.items():
                Path(tmp, name).write_text(text)
            done = subprocess.run([LUA, "driver.lua", "policy.lua", "job.lua"], cwd=tmp, capture_output=True,
                                  text=True, env={"PATH": os.environ["PATH"]})  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def allocated(self, got, nodes, tasks, threads, per_gpu, memory):
        """(CPUs, MiB) a GPU as Slurm gives them in a partition of PER_GPU (DefCpuPerGPU) and
        MEMORY (DefMemPerCPU): --cpus-per-task for each task, and only a job without one
        DefCpuPerGPU, in whole cores while it names no tasks; nothing else asked for."""
        gpus = GPUS * nodes
        if got["cpus_per_task"] not in (None, NO_VAL16):
            cpus = (tasks or nodes) * -(-got["cpus_per_task"] // threads) * threads
        else:
            # What takes DefCpuPerGPU's place, or raises the job's CPUs for good.
            self.assertIn(got["per_gpu"], (None, NO_VAL16))
            self.assertIn(got["cpus_per_gpu"], (None, ""))
            self.assertNotIn("gpu", got["per_task"] or "")
            cpus = gpus * per_gpu * (threads if got["on_node"] is None and tasks is None else 1)
        return cpus / gpus, cpus * (got["mem_per_cpu"] or memory) / gpus

    def ranks(self, got, cpus, tasks):
        """SLURM_CPUS_PER_TASK, which srun reads as -c, once the task prolog ran in the batch
        step of a job of TASKS a node that was given CPUS there."""
        env = {"SLURM_CPUS_ON_NODE": cpus, "SLURM_TASKS_PER_NODE": f"{tasks}(x2)", "SLURM_CPUS_PER_GPU": 2,
               "SLURM_THREADS_PER_CORE": 1, "SLURM_TRES_PER_TASK": "cpu=6,gres/gpu:1",
               "CLUSTER_RANK_CPUS": got["rank"],
               **({"SLURM_CPUS_PER_TASK": 1 if got["cpus_per_task"] in (None, NO_VAL16) else got["cpus_per_task"]}
                  if got["env_cpus"] else {})}  # fmt: skip  # slurmd's: the job's, 1 when unset
        with tempfile.TemporaryDirectory() as tmp:
            part = Path(tmp, "part")
            part.write_text(render(PROLOG, DEFAULTS))
            done = subprocess.run([*SHELL, str(part)], env={k: str(v) for k, v in env.items()} | {"PATH": os.environ["PATH"]},
                                  capture_output=True, text=True, check=True)  # fmt: skip
        self.assertEqual(done.stderr, "")
        after = {k: str(v) for k, v in env.items()}
        for line in done.stdout.splitlines():
            verb, _, rest = line.partition(" ")
            name, _, value = rest.partition("=")
            after = {k: v for k, v in after.items() if k != name} | (
                {name: value} if verb == "export" else {}
            )
        for gone in ("CLUSTER_RANK_CPUS", "SLURM_CPUS_PER_GPU", "SLURM_THREADS_PER_CORE"):
            self.assertNotIn(gone, after)
        self.assertEqual(after["SLURM_TRES_PER_TASK"], "gres/gpu:1")
        return int(after.get("SLURM_CPUS_PER_TASK", 0))

    def test_the_same_gpus_bring_the_same_cpus_and_memory_however_asked(self):
        """In whichever partition of its type the job starts, that partition's."""
        for threads, shares in (
            (2, ((12, 9280), (12, 9280))),
            (1, ((10, 5056), (8, 6112))),
            (1, ((13, 5504), (10, 5248))),
        ):
            variables = site(threads, *shares[0], whole_cores=threads > 1, other=shares[1])
            for shape, (desc, nodes, tasks) in SHAPES.items():
                got = self.submit(variables, desc)
                for per_gpu, memory in shares:
                    with self.subTest(threads=threads, shape=shape, per_gpu=per_gpu):
                        self.assertEqual((got["rc"], got["partition"]), (0, "gpu,gpu2"))
                        if "tres_per_node" in desc:  # on more nodes they would be more GPUs
                            self.assertEqual(got["max_nodes"], nodes)
                        want = (per_gpu * threads, per_gpu * threads * memory)
                        self.assertEqual(self.allocated(got, nodes, tasks, threads, per_gpu, memory), want)

    def test_each_rank_gets_its_share_of_the_partition_the_job_runs_in(self):
        for threads, per_gpus in ((2, (12, 12)), (1, (10, 8)), (1, (13, 10))):
            variables = site(threads, per_gpus[0], 5056, whole_cores=threads > 1, other=(per_gpus[1], 5056))
            for shape, (desc, nodes, tasks) in SHAPES.items():
                got = self.submit(variables, desc)
                on_node = (tasks or nodes) // nodes
                for per_gpu in per_gpus:
                    with self.subTest(threads=threads, shape=shape, per_gpu=per_gpu):
                        cpus = GPUS * per_gpu * threads
                        if threads == 1 and "tres_per_node" in desc:
                            self.assertEqual(got["on_node"], on_node)
                        rank = self.ranks(got, cpus, on_node)
                        told = "SLURM_CPUS_PER_TASK" in desc.get("environment", {}) or (threads > 1 and tasks)
                        # None: a srun in the job may lay out any tasks.
                        self.assertEqual(rank, cpus // on_node if on_node > 1 or told else 0)

    def test_a_partition_of_one_thread_a_core_beside_one_of_two(self):
        """2026-12-26: there the cluster's most threads were taken for every partition's, and each
        GPU of the other got twice its CPUs and memory."""
        variables = site(2, 12, 9280, other=(10, 5056))
        two = variables["hostvars"]["n3"]["slurm_node_conf"]
        one = {**two, "CPUs": 112, "ThreadsPerCore": 1, "Gres": "gpu:h200:8"}
        variables["hostvars"].update({n: {"slurm_node_conf": one} for n in ("n3", "n4")})
        variables["slurm_job_submit_policy"]["gpu_partitions"] = {"h100": ["gpu"], "h200": ["gpu2"]}
        for shape, (desc, nodes, tasks) in SHAPES.items():
            for gtype, part, threads, per_gpu, memory in (
                ("h100", "gpu", 2, 12, 9280),
                ("h200", "gpu2", 1, 10, 5056),
            ):
                typed = {k: v.replace("gres/gpu:", f"gres/gpu:{gtype}:") if k.startswith("tres_") else v
                         for k, v in desc.items()}  # fmt: skip
                with self.subTest(shape=shape, partition=part):
                    got = self.submit(variables, typed)
                    self.assertEqual((got["rc"], got["partition"]), (0, part))
                    want = (per_gpu * threads, per_gpu * threads * memory)
                    self.assertEqual(self.allocated(got, nodes, tasks, threads, per_gpu, memory), want)
        # A CPU job there takes the CPUs it asks for, not whole cores of another's.
        for part, cpus in (("gpu", 6), ("gpu2", 5), ("gpu,gpu2", 6)):
            got = self.submit(variables, {"cpus_per_task": 5, "partition": part})
            self.assertEqual((got["rc"], got["cpus_per_task"]), (0, cpus), part)

    def test_a_part_of_a_heterogeneous_job_is_offered_one_memory(self):
        """2026-12-26, measured on 26.05.6 and 26.11.1: each part held the DefMemPerCPU of the last
        partition it was tried in, 5056 MiB a CPU where its own gives 6112."""
        gres, part = {"tres_per_node": "gres/gpu:4"}, {"het_job_offset": 1}
        for other, force, desc, want in (
            ((10, 5056), False, {**gres, **part}, "gpu"),
            ((10, 5056), False, {**gres, "het_job_offset": 0}, "gpu"),
            ((10, 5056), True, {**gres, **part, "partition": "gpu2"}, "gpu2"),
            ((10, 5056), False, {**gres, **part, "partition": "gpu2,gpu"}, "gpu2"),
            ((10, 5056), False, gres, "gpu,gpu2"),  # any other job: Slurm gives it each one's
            ((10, 5056), False, {**gres, "het_job_offset": 4294967294}, "gpu,gpu2"),
            ((10, 6112), False, {**gres, **part}, "gpu,gpu2"),
            ((10, 5056), False, {"cpus_per_task": 4, **part, "partition": "gpu,gpu2"}, "gpu"),
            ((10, 5056), False, {"cpus_per_task": 4, "partition": "gpu,gpu2"}, "gpu,gpu2"),
        ):
            variables = site(1, 8, 6112, whole_cores=False, other=other)
            variables["slurm_job_submit_policy"]["force_gpu_partition"] = force
            with self.subTest(other=other, force=force, desc=desc):
                got = self.submit(variables, desc)
                self.assertEqual((got["rc"], got["partition"]), (0, want))

    def test_overcommit_leaves_no_gpu_job_a_part_of_its_share(self):
        """2026-12-26, measured on 26.05.6 and 26.11.1: -O -n 4 with four GPUs got the CPUs and the
        memory of one. The CPUs sbatch fills in are all the policy sees of it."""
        gres = {"tres_per_node": "gres/gpu:4"}
        for threads in (1, 2):
            variables = site(threads, 12, 9280, whole_cores=threads > 1)
            for shape, desc, over in (
                ("-n 4 -O", {**gres, "num_tasks": 4, "min_cpus": 1}, True),
                ("-N 2 -n 8 -O", {**gres, "num_tasks": 8, "min_nodes": 2, "max_nodes": 2, "min_cpus": 2}, True),
                ("--ntasks-per-node=4 -O", {**gres, "ntasks_per_node": 4, "min_cpus": 1}, True),
                ("-O", {**gres, "min_cpus": 1}, False),
                ("-n 1 -O", {**gres, "num_tasks": 1, "min_cpus": 1}, False),
                ("-n 4", {**gres, "num_tasks": 4, "min_cpus": 4}, False),
                ("--ntasks-per-gpu=1", {**gres, "ntasks_per_tres": 1, "num_tasks": 4, "min_cpus": 1}, False),
                ("-n 4 -c 2", {**gres, "num_tasks": 4, "cpus_per_task": 2, "min_cpus": 8}, False),
                ("-N 2 --ntasks-per-node=4", {**gres, "ntasks_per_node": 4, "min_nodes": 2, "max_nodes": 2, "min_cpus": 8}, False),
                ("-N 1-2 --ntasks-per-node=4", {**gres, "ntasks_per_node": 4, "min_nodes": 1, "max_nodes": 2, "min_cpus": 1}, False),
            ):  # fmt: skip
                with self.subTest(threads=threads, shape=shape):
                    # One CPU a core: Slurm sizes the job itself, right with -O too.
                    self.assertEqual(self.submit(variables, desc)["rc"] != 0, over and threads > 1)

    def test_a_cpu_jobs_memory_is_its_cpus_whatever_threads_it_uses(self):
        """2026-12-26: Slurm gives DefMemPerCPU for each thread a task uses, so a job of one thread
        a core held its cores whole and half their memory."""
        for threads in (1, 2):
            variables = site(threads, 12, 9280, other=(12, 6000))
            for used, part, memory in (
                (None, "cpu", None), (1, "cpu", 4320), (2, "cpu", 4320), (1, "gpu", 9280), (1, "gpu,cpu", "refused")
            ):  # fmt: skip
                got = self.submit(
                    variables,
                    {"cpus_per_task": 4, "partition": part, **({"threads_per_core": used} if used else {})},
                )
                with self.subTest(threads=threads, used=used, partition=part):
                    if threads == 1 or used in (None, 2):
                        self.assertEqual((got["rc"], got["mem_per_cpu"]), (0, None))
                    elif memory == "refused":
                        self.assertNotEqual(got["rc"], 0)
                    else:
                        self.assertEqual((got["rc"], got["mem_per_cpu"]), (0, memory * threads // used))

    def test_partitions_named_together_bring_the_same_where_a_job_is_sized_once(self):
        for threads, second, good in (
            (2, (12, 9280), True),
            (2, (12, 9000), False),
            (2, (10, 9280), False),
            (1, (10, 5056), True),
        ):
            variables = site(threads, 12, 9280, other=second)
            got = self.submit(variables, {"tres_per_node": "gres/gpu:4", "partition": "gpu,gpu2"})
            self.assertEqual(got["rc"] == 0, good, (threads, second))

    def test_tasks_that_do_not_divide_the_cpus_share_them_evenly(self):
        got = self.submit(site(1, 10, 5056, whole_cores=False, other=(8, 6112)),
                          {"tres_per_node": "gres/gpu:4", "num_tasks": 3})  # fmt: skip
        self.assertEqual([self.ranks(got, cpus, 3) for cpus in (40, 32)], [13, 10])

    def test_a_layout_whose_nodes_would_differ_is_refused(self):
        gres = {"tres_per_node": "gres/gpu:4"}
        for shape, desc in {
            "-N 2 -n 3": {**gres, "min_nodes": 2, "num_tasks": 3},
            "-N 2 --ntasks-per-node=4 -n 4": {**gres, "min_nodes": 2, "num_tasks": 4, "ntasks_per_node": 4},
            "--gres=gpu:4 --gpus-per-task=1 -n 1": {**gres, "tres_per_task": "gres/gpu:1", "num_tasks": 1},
        }.items():
            with self.subTest(shape=shape):
                self.assertNotEqual(self.submit(site(2, 12, 9280), desc)["rc"], 0)

    def test_a_server_of_its_own_with_one_gpu_type_or_two(self):
        for per_gpu, gpus in ((9, {"a40": 4, "a100": 4}), (6, {"a40": 8}), (3, {"a40": 8})):
            variables = server(per_gpu, gpus)
            share = render("{{ _slurm_gpu_defaults }}", variables)["batch"]["memory"]
            memory = share / (per_gpu * 2)  # DefMemPerCPU, worked out from the node
            self.assertGreater(memory, 0)
            for name, (desc, nodes, tasks) in SHAPES.items():
                if nodes > 1:
                    continue
                for batch in (True, False) if "environment" not in desc else (True,):
                    where = {"per_gpu": per_gpu, "types": len(gpus), "shape": name, "batch": batch}
                    untyped = {**desc, "default_partition": "batch"}
                    with self.subTest(**where):
                        if len(gpus) > 1:
                            for one in (untyped, {**untyped, "partition": "batch"}):
                                self.assertNotEqual(self.submit(variables, one, batch)["rc"], 0)
                        for gtype in gpus:
                            typed = {k: v.replace("gres/gpu:", f"gres/gpu:{gtype}:") if k.startswith("tres_") else v
                                     for k, v in untyped.items()}  # fmt: skip
                            for one in [typed] + ([untyped] if len(gpus) == 1 else []):
                                got = self.submit(variables, one, batch)
                                self.assertEqual(got["rc"], 0)
                                if "tres_per_node" in desc:
                                    self.assertEqual(got["gres"], f"gres/gpu:{gtype}:4")
                                self.assertEqual(
                                    self.allocated(got, nodes, tasks, 2, per_gpu, memory),
                                    (per_gpu * 2, share),
                                )

    def test_nobody_sets_a_jobs_memory(self):
        variables = site(2, 12, 9280)
        for option, field in MEMORY.items():
            for kind, desc in {
                "GPU": {"tres_per_node": "gres/gpu:4"},
                "CPU": {"num_tasks": 1, "cpus_per_task": 4},
            }.items():
                with self.subTest(option=option, job=kind):
                    self.assertNotEqual(self.submit(variables, {**desc, **field})["rc"], 0)

    def test_what_the_policy_is_given_is_what_slurm_gives(self):
        """Memory per GPU over its CPUs is the partition's DefMemPerCPU, by either road."""
        for threads in (1, 2):
            variables = site(threads, 12, 9280)
            share = render("{{ _slurm_gpu_defaults }}", variables)["gpu"]
            core = int(render("{{ _slurm_core_cpus }}", variables))
            self.assertEqual((core, share["memory"] / (share["cpus"] * core)), (threads, 9280))


if __name__ == "__main__":
    unittest.main()
