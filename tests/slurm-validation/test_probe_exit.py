"""validate_user_paths: a probe whose last test finds nothing still exits 0, so the
judge reads what it said (a cluster without CR_ONE_TASK_PER_CORE failed gpu_allocation
on exit 1 with a right allocation; a shell without `module` failed shell_env)."""

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "validation"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
import host_guard  # noqa: E402
import validate_user_paths as vup  # noqa: E402

SYSTEM = host_guard.path("/usr/bin:/bin")

SCONTROL = """#!/bin/sh
case "$2" in
  job) echo "JobId=1 AllocTRES=cpu=10,mem=52480M,node=1,billing=1,gres/gpu=1" ;;
  partition) echo "DefCpuPerGPU=10 DefMemPerCPU=5248" ;;
  node) echo "ThreadsPerCore=2" ;;
  config) echo "SelectTypeParameters = $SELECT" ;;
esac
"""


def run(probe, select):
    with tempfile.TemporaryDirectory() as d:
        tool = Path(d) / "scontrol"
        tool.write_text(SCONTROL)
        tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
        env = dict(os.environ, PATH=f"{d}:{SYSTEM}", SELECT=select, SLURM_GPUS_ON_NODE="1",
                   SLURM_JOB_ID="1", SLURM_JOB_PARTITION="p", SLURMD_NODENAME="n")  # fmt: skip
        done = subprocess.run(
            ["bash", "-c", probe], env=env, capture_output=True, text=True, timeout=bounds.CHILD
        )
        return done.stdout, done.returncode


class GpuAllocation(unittest.TestCase):
    probe = vup.STEPS["gpu_allocation"].probe

    def test_without_whole_core_tasks(self):
        text, rc = run(self.probe, "CR_CORE_MEMORY")
        self.assertEqual(rc, 0)
        self.assertEqual(vup.judge_gpu_allocation(text, rc), "cpu=10 mem=52480M for 1 GPUs")

    def test_with_whole_core_tasks_the_cores_count(self):
        text, rc = run(self.probe, "CR_CORE_MEMORY,CR_ONE_TASK_PER_CORE")
        self.assertEqual(rc, 0)
        self.assertIn("whole_cores=1", text)
        with self.assertRaisesRegex(vup.Fail, "in cores of 2 CPUs"):
            vup.judge_gpu_allocation(text, rc)


class SshAdopt(unittest.TestCase):
    """The step passes when the ssh session is in the batch script's own job, whatever Slurm
    names the job's directory (it looked for job_<id>, which 26.05 does not write)."""

    cases = json.loads((ROOT / "tests/lib/slurm_cgroups.json").read_text())["cases"]

    def said(self, batch, session):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "batch").write_text(batch + "\n")
            (Path(d) / "session").write_text(session + "\n")
            ssh = Path(d) / "ssh"
            ssh.write_text(f"#!/bin/sh\ncat {d}/session\n")
            ssh.chmod(0o755)
            probe = vup.STEPS["job_ssh_adopt"].probe
            self.assertIn("mine=$(job_dir </proc/self/cgroup)", probe)
            done = subprocess.run(
                ["bash", "-c", probe.replace("</proc/self/cgroup", f"<{d}/batch")],
                env=dict(os.environ, PATH=f"{d}:{SYSTEM}", SLURMD_NODENAME="n", SLURM_JOB_ID="1000"),
                capture_output=True, text=True, timeout=bounds.CHILD,
            )  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def test_each_kind_of_directory(self):
        unified = [c for c in self.cases if c["cgroup"].startswith("0::")]
        jobs = [c for c in unified if c["kind"] == "job"]
        self.assertGreater(len(jobs), 5)
        for c in unified:
            with self.subTest(c["name"]):
                adopted = "adopted=1" if c["kind"] == "job" else "adopted=0"
                self.assertEqual(self.said(c["cgroup"], c["cgroup"]), adopted)

    def test_another_job_or_none_is_not_adopted(self):
        batch = "0::/system.slice/slurmstepd.scope/s5K1KKYAYG5D00/step_batch/user/task_0"
        extern = "0::/system.slice/slurmstepd.scope/s5K1KKYAYG5D00/step_extern/user/task_0"
        self.assertEqual(self.said(batch, extern), "adopted=1")
        self.assertEqual(self.said(batch, extern.replace("s5K1", "s6K1")), "adopted=0")
        self.assertEqual(self.said(batch, "0::/user.slice/user-1001.slice/session-3.scope"), "adopted=0")
        self.assertEqual(self.said(batch, "Access denied by pam_slurm_adopt"), "adopted=0")


class Ctx:
    def clean_env(self, **kw):
        return dict(kw)

    def run(self, argv, timeout, env):
        done = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=timeout)
        return done.returncode, done.stdout, done.stderr


class ShellEnv(unittest.TestCase):
    def test_a_shell_without_module(self):
        env, module = vup.shell_env(
            Ctx(),
            "bash", ["--norc", "-c"], env={"PATH": SYSTEM},
        )  # fmt: skip
        self.assertFalse(module)
        self.assertEqual(env["PATH"], SYSTEM)

    def test_a_shell_with_module(self):
        env, module = vup.shell_env(
            Ctx(),
            "bash", ["--norc", "-c", "module() { :; }; eval \"$1\"", "-"], env={"PATH": SYSTEM},
        )  # fmt: skip
        self.assertTrue(module)


if __name__ == "__main__":
    unittest.main()
