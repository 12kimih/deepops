"""The same GPUs bring a job the same CPUs and memory, however it is written: from a site's
settings (roles/slurm's own variables and filters) through the submit policy to what Slurm
then allocates.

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
print(string.format('{"rc": %d, "max_nodes": %s, "cpus_per_task": %s, "mem_per_cpu": %s, "gres": %s}', rc,
      out(d.max_nodes), out(d.cpus_per_task), out(d.min_mem_per_cpu), out(d.tres_per_node)))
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
MEMORY = {"--mem": {"min_mem_per_node": 1000}, "--mem-per-cpu": {"min_mem_per_cpu": 1000},
          "--mem-per-gpu": {"mem_per_tres": "gres/gpu:1000"}}  # fmt: skip


def site(threads, per_gpu, memory, whole_cores=True):
    """One GPU partition and one of CPUs, on nodes of THREADS a core; PER_GPU: DefCpuPerGPU."""
    node = {"CPUs": 112 * threads, "Boards": 1, "SocketsPerBoard": 2, "CoresPerSocket": 56, "ThreadsPerCore": threads,
            "RealMemory": 2063360, "CoreSpecCount": 8, "MemSpecLimit": 131072, "Gres": "gpu:h100:8"}  # fmt: skip
    flags = ["CR_Core_Memory"] + (["CR_ONE_TASK_PER_CORE"] if whole_cores else [])
    return {
        **DEFAULTS,
        "groups": {"all": ["n1", "n2", "c1"], "slurm-master": ["n1"], "slurm-node": ["n1", "n2", "c1"]},
        "hostvars": {n: {"slurm_node_conf": node if n != "c1" else {k: v for k, v in node.items() if k != "Gres"}}
                     for n in ("n1", "n2", "c1")},
        "slurm_conf": {"SelectTypeParameters": ",".join(flags)},
        "slurm_partitions": [
            {"PartitionName": "gpu", "Nodes": "n[1-2]", "DefCpuPerGPU": per_gpu, "DefMemPerCPU": memory},
            {"PartitionName": "cpu", "Nodes": "c1", "DefMemPerCPU": 4320},
        ],
        "slurm_job_submit_policy": {
            **DEFAULTS["slurm_job_submit_policy"], "cpu_partitions": "cpu", "gpu_partitions": {"h100": ["gpu"]},
            "default_gpu_type": "h100", "gpu_jobs_use_defaults": True, "cpu_jobs_use_default_memory": True,
        },
        "job_submit_holds_max_age": 1800,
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
            **DEFAULTS["slurm_job_submit_policy"], "cpu_partitions": "batch",
            "gpu_partitions": {gtype: ["batch"] for gtype in gpus},
            "default_gpu_type": next(iter(gpus)) if len(gpus) == 1 else "",
            "gpu_jobs_use_defaults": True, "cpu_jobs_use_default_memory": True,
        },
        "job_submit_holds_max_age": 1800,
    }  # fmt: skip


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
                "policy.lua": render(TEMPLATE, variables),
                "driver.lua": DRIVER,
                "job.lua": "return " + lua(desc),
            }.items():
                Path(tmp, name).write_text(text)
            done = subprocess.run([LUA, "driver.lua", "policy.lua", "job.lua"], cwd=tmp, capture_output=True,
                                  text=True, env={"PATH": os.environ["PATH"]})  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def allocated(self, got, nodes, tasks, threads, per_gpu, memory):
        """(CPUs, MiB) a GPU as Slurm gives them: --cpus-per-task for each task, and only a
        job without one DefCpuPerGPU, in whole cores while it names no tasks."""
        gpus = GPUS * nodes
        if got["cpus_per_task"] not in (None, NO_VAL16):
            cpus = (tasks or nodes) * -(-got["cpus_per_task"] // threads) * threads
        else:
            cpus = gpus * per_gpu * (threads if tasks is None else 1)
        return cpus / gpus, cpus * (got["mem_per_cpu"] or memory) / gpus

    def test_the_same_gpus_bring_the_same_cpus_and_memory_however_asked(self):
        for threads, per_gpu, memory in ((2, 12, 9280), (1, 10, 5056)):
            variables = site(threads, per_gpu, memory, whole_cores=threads > 1)
            want = (per_gpu * threads, per_gpu * threads * memory)
            for shape, (desc, nodes, tasks) in SHAPES.items():
                with self.subTest(threads=threads, shape=shape):
                    got = self.submit(variables, desc)
                    self.assertEqual(got["rc"], 0)
                    if "tres_per_node" in desc:  # on more nodes they would be more GPUs
                        self.assertEqual(got["max_nodes"], nodes)
                    self.assertEqual(self.allocated(got, nodes, tasks, threads, per_gpu, memory), want)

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
