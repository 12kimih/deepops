"""validate_user_paths.py: its safety properties and the logic of its steps, with fakes.

Fixtures (scripts/validation/tests/fixtures/user-paths): nodes.json and jobs_detail.json
are pruned real captures of `scontrol --json show nodes` and `scontrol -d --json show
jobs` (the core layout and each job's cores kept) from a Slurm 26.05.6 cluster, with
host, user, QoS, partition and GPU type names replaced (standby is the preemptable QoS,
team* the teams'). node1 is the state in which a smoke job sat pending: 40 CPUs idle,
all restricted to GPU jobs. Partition lines, job outputs and
credentials files below are written for the tests (invented), in the format the real
commands print.
"""

import io
import json
import os
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parents[2] / "tests" / "lib"))
import bounds  # noqa: E402
import host_guard  # noqa: E402
import role_defaults  # noqa: E402
import validate_user_paths as vup  # noqa: E402

from cluster_tools import banner  # noqa: E402

FIXTURES = HERE / "fixtures" / "user-paths"
NODES = vup.slurm.parse("nodes", (FIXTURES / "nodes.json").read_text())["nodes"]
JOBS = vup.slurm.parse("jobs_detail", (FIXTURES / "jobs_detail.json").read_text())["jobs"]
# `scontrol show partition -o`, the fields the GPU job's size comes from (invented values).
PARTITIONS = "\n".join(
    f"PartitionName={p} AllowGroups=ALL State=UP JobDefaults=DefCpuPerGPU=10 DefMemPerCPU=5504 MaxMemPerNode=UNLIMITED"
    for p in ("a100-1", "a100-2", "h100-1", "h100-2")
)
DEFAULTS = vup.slurm.partition_defaults(PARTITIONS)


def args(*argv):
    return vup.parse_args(list(argv))


class Safety(unittest.TestCase):
    def test_refuses_root(self):
        err = io.StringIO()
        with mock.patch.object(vup.os, "geteuid", return_value=0), mock.patch("sys.stderr", err):
            self.assertEqual(vup.main(["--json"]), 2)
        self.assertIn("not root", err.getvalue())

    def run_main(self, argv):
        calls = []
        with (
            mock.patch.object(vup, "run_step", lambda ctx, s: calls.append(s.name)),
            mock.patch.object(vup, "tier_job_cpu", lambda ctx: calls.append("job-cpu")),
            mock.patch.object(vup, "tier_job_gpu", lambda ctx: calls.append("job-gpu")),
            mock.patch.object(vup.slurm, "load", side_effect=vup.slurm.Error("no Slurm here")),
            redirect_stdout(io.StringIO()),
        ):
            rc = vup.main(argv)
        return rc, calls

    def test_job_tiers_run_only_when_named(self):
        _, calls = self.run_main([])
        self.assertNotIn("job-cpu", calls)
        self.assertNotIn("job-gpu", calls)
        self.assertIn("tool_sq", calls)
        self.assertFalse([c for c in calls if vup.STEPS.get(c) and vup.STEPS[c].tier != "local"])
        _, calls = self.run_main(["--tiers", "job-cpu"])
        self.assertEqual(calls, ["job-cpu"])
        _, calls = self.run_main(["--tiers", "policy,job-gpu"])
        self.assertIn("job-gpu", calls)
        self.assertNotIn("job-cpu", calls)
        self.assertNotIn("tool_sq", calls)

    def test_an_unknown_tier_is_a_usage_error(self):
        with self.assertRaises(SystemExit), mock.patch("sys.stderr", io.StringIO()):
            vup.parse_args(["--tiers", "everything"])

    def test_a_run_that_would_check_nothing_is_a_usage_error(self):
        # A misspelt step (or one of a tier not asked for) ran nothing and said ok.
        for argv in (["--tiers", ","], ["--only", "tool_sqq"], ["--only", "gpu_job"]):
            with self.subTest(argv), self.assertRaises(SystemExit), mock.patch("sys.stderr", io.StringIO()):
                vup.parse_args(argv)
        self.assertEqual(vup.parse_args(["--only", "tool_sq"]).only, ["tool_sq"])

    def test_a_tier_whose_every_step_was_skipped_is_no_pass(self):
        ctx = vup.Context(args(), Path(tempfile.gettempdir()))
        vup.record(ctx, vup.STEPS["tool_sq"], "pass", "ok", "", "")
        vup.record(ctx, vup.STEPS["tool_qos"], "skip", "no qos here", "", "")
        vup.record(ctx, vup.STEPS["gpu_job"], "skip", "no idle node", "", "")
        self.assertTrue(vup.summary(ctx, ["local"])["ok"])
        both = vup.summary(ctx, ["local", "job-gpu"])
        self.assertEqual((both["ok"], both["failed"], both["unproven"]), (False, [], ["job-gpu"]))

    def test_the_temporary_directory_and_containers_go_even_on_an_interrupt(self):
        seen, cleaned = {}, []

        def interrupted(ctx, s):
            seen["tmp"] = ctx.tmp
            ctx.cleanups.append(["enroot", "remove", "-f", "x"])
            raise KeyboardInterrupt

        with (
            mock.patch.object(vup, "run_step", interrupted),
            mock.patch.object(vup.proc, "outcome", lambda argv, timeout: cleaned.append(argv) or (0, "", "")),
            self.assertRaises(KeyboardInterrupt),
        ):
            vup.main([])
        self.assertFalse(seen["tmp"].exists())
        self.assertEqual(cleaned, [["enroot", "remove", "-f", "x"]])

    def test_local_work_is_under_the_temporary_directory(self):
        base = Path(tempfile.gettempdir()).resolve()
        with mock.patch.object(
            vup, "run_step", lambda ctx, s: self.assertTrue(ctx.tmp.resolve().is_relative_to(base))
        ):
            with redirect_stdout(io.StringIO()):
                vup.main([])

    def test_every_command_has_a_bound(self):
        ctx = vup.Context(args(), Path(tempfile.gettempdir()))
        with mock.patch.object(vup.proc, "outcome", return_value=(0, "", "")) as outcome:
            ctx.run(["true"])
        self.assertGreater(outcome.call_args.kwargs["timeout"], 0)


class FakeSlurm:
    """sbatch, squeue and scancel as a test sees them: sbatch --test-only answers in the
    words of Slurm 26.05's src/api/allocate.c ("Job N to start at TIME ... Preempts:");
    sbatch --wait blocks until the job ends or is cancelled."""

    def __init__(self, start_in=0, preempts=(), state="RUNNING|None", wait_rc=0, refuse=False):
        import threading

        self.start_in, self.preempts, self.state, self.wait_rc, self.refuse = (
            start_in,
            preempts,
            state,
            wait_rc,
            refuse,
        )
        self.calls, self.cancelled, self.envs = [], threading.Event(), []

    def __call__(self, argv, timeout, env=None, input=None):
        import datetime
        import time

        self.calls.append(argv)
        self.envs.append(env)
        if argv[:2] == ["sbatch", "--test-only"]:
            if self.refuse:
                return (
                    1,
                    "",
                    "sbatch: error: Batch job submission failed: Requested node configuration is not available",
                )
            at = datetime.datetime.fromtimestamp(time.time() + self.start_in).strftime("%Y-%m-%dT%H:%M:%S")
            text = f"sbatch: Job 99 to start at {at} on cluster c a using 4 processors on nodes node4 in partition p"
            if self.preempts:
                text += "\nsbatch:   Preempts: " + ",".join(map(str, self.preempts))
            return 0, "", text
        if argv[0] == "sbatch" and "--wait" in argv:
            if self.state.startswith("PENDING"):
                self.cancelled.wait(5)
                return 1, "", "sbatch: error: Job 321 was cancelled"
            return self.wait_rc, "321", ""
        if argv[0] == "squeue":
            return 0, self.state, ""
        if argv[0] == "scancel":
            self.cancelled.set()
        return 0, "", ""

    def submitted(self):
        return [a for a in self.calls if a[0] == "sbatch" and "--test-only" not in a]


class Submitting(unittest.TestCase):
    ARGV = ["sbatch", "--wait", "--parsable", "--job-name=n1", "--nodelist=node4", "x.sh"]

    def submit(self, fake, *flags):
        ctx = vup.Context(args("--start-within", "0", *flags), Path(tempfile.gettempdir()))
        ctx.jobs = JOBS
        with mock.patch.object(vup.proc, "outcome", fake):
            return vup.submit(ctx, list(self.ARGV), "n1", 5, {})

    def test_the_dry_run_asks_the_same_request(self):
        fake = FakeSlurm()
        self.assertEqual(self.submit(fake)[3], "")
        self.assertEqual(
            fake.calls[0], ["sbatch", "--test-only", "--job-name=n1", "--nodelist=node4", "x.sh"]
        )
        self.assertEqual(fake.submitted(), [self.ARGV])

    def test_a_job_that_would_preempt_another_qos_is_never_submitted(self):
        team = next(j["job_id"] for j in JOBS if j["qos"].startswith("team"))
        fake = FakeSlurm(preempts=[team])
        skipped = self.submit(fake, "--may-preempt", "standby")[3]
        self.assertIn(f"would preempt {team} (team", skipped)
        self.assertEqual(fake.submitted(), [])
        standby = next(j["job_id"] for j in JOBS if j["qos"] == "standby")
        self.assertEqual(self.submit(FakeSlurm(preempts=[standby]), "--may-preempt", "standby")[3], "")
        self.assertIn(
            "would preempt", self.submit(FakeSlurm(preempts=[standby]))[3], "none allowed by default"
        )

    def test_a_job_in_a_reservation_goes_to_its_nodes_alone(self):
        """The first idle node was one outside it, and Slurm refused every job (2026-12-28)."""
        free = [
            dict(n, name=name, reservation="") for n in NODES if n["name"] == "node4" for name in ("a1", "a2")
        ]
        self.assertEqual(vup.choose_node(free, [], 4, 8192)[0], "a1")
        free[1]["reservation"] = "other,tests"
        self.assertEqual(vup.choose_node(free, [], 4, 8192, reservation="tests")[0], "a2")
        with self.assertRaisesRegex(vup.Skip, "a1 not in the reservation gone"):
            vup.choose_node(free, [], 4, 8192, reservation="gone")

    def test_a_job_that_would_not_start_now_is_never_submitted(self):
        fake = FakeSlurm(start_in=3600)
        self.assertIn("would not start it now", self.submit(fake)[3])
        self.assertEqual(fake.submitted(), [])
        self.assertEqual(self.submit(FakeSlurm(start_in=3600), "--reservation", "window")[3], "")
        fake = FakeSlurm(refuse=True)
        self.assertIn("would not take it", self.submit(fake)[3])
        self.assertEqual(fake.submitted(), [])

    def test_a_refused_request_fails_the_job_and_skips_what_it_would_prove(self):
        """2026-12-16: a site's policy refused the suite's memory option, every step of the
        tier was skipped, and the suite said ok."""
        ctx = vup.Context(args(), Path(tempfile.gettempdir()))
        job, probe = vup.STEPS["job_batch"], vup.STEPS["job_podman"]
        skipped = self.submit(FakeSlurm(refuse=True))[3]
        vup.unsubmitted(ctx, job, [probe, job], "node4", skipped, self.ARGV, "")
        self.assertEqual(
            {k: v["status"] for k, v in ctx.results.items()}, {"job_batch": "fail", "job_podman": "skip"}
        )
        vup.unsubmitted(ctx, job, [probe, job], "node4", "Slurm would not start it now", self.ARGV, "")
        self.assertEqual({v["status"] for v in ctx.results.values()}, {"skip"}, "a busy node is no failure")

    def test_a_job_still_pending_after_the_bound_is_cancelled_with_slurms_reason(self):
        fake = FakeSlurm(state="PENDING|Resources")
        skipped = self.submit(fake)[3]
        self.assertIn("not started within 0 s (Resources): cancelled", skipped)
        self.assertIn(["scancel", "--name", "n1"], [a[:3] for a in fake.calls])
        self.assertEqual(len([a for a in fake.calls if a[0] == "squeue"]), 1, "one read, no polling")

    def test_an_array_with_one_task_running_has_started(self):
        fake = FakeSlurm(state="RUNNING|None\nPENDING|JobArrayTaskLimit")
        self.assertEqual(self.submit(fake)[3], "")
        self.assertNotIn("scancel", [a[0] for a in fake.calls])

    def test_a_timed_out_job_is_cancelled_by_its_name(self):
        fake = FakeSlurm(wait_rc=124)
        rc = self.submit(fake)[0]
        self.assertEqual(rc, 124)
        self.assertEqual([a[:3] for a in fake.calls if a[0] == "scancel"], [["scancel", "--name", "n1"]])

    def test_an_interrupted_wait_cancels_the_job(self):
        fake = FakeSlurm(state="PENDING|Priority")

        def interrupted(argv, timeout, env=None):
            if argv[0] == "squeue":
                raise KeyboardInterrupt
            return fake(argv, timeout, env)

        with self.assertRaises(KeyboardInterrupt):
            self.submit(interrupted)
        self.assertIn(["scancel", "--name", "n1"], [a[:3] for a in fake.calls])

    def test_never_more_jobs_queued_than_stated(self):
        ctx = vup.Context(args(), Path(tempfile.gettempdir()))
        with self.assertRaises(ValueError):
            vup.submit(ctx, ["sbatch"], "n", 5, {}, jobs=vup.MAX_QUEUED + 1)

    def cpu_tier(self, *flags):
        """tier_job_cpu against the fakes: (ctx, every sbatch/srun, ran by ctx.run, work)."""
        ctx = vup.Context(
            args("--tiers", "job-cpu", "--qos", "smoke", "--start-within", "0", *flags),
            Path(tempfile.gettempdir()),
        )
        fake, ran = FakeSlurm(), []
        work = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(work, ignore_errors=True))
        # what slurmd writes into an output it cannot chdir for, around the task's own line
        noise = "error: couldn't chdir to `/nowhere': No such file or directory: going to /tmp instead\n"
        for i in (0, 1):
            (work / f"array-{i}.out").write_text(f"{noise}{noise}task={i}\n")

        def run(argv, timeout=60, env=None, input=None):
            ran.append(argv)
            if argv[0] == "sacct":
                return 0, "321|COMPLETED|0:0\n321.1|OUT_OF_MEMORY|0:125", ""
            if argv[0] == "sbatch":
                return 0, "7", ""
            if argv[0] == "seff":
                return 0, "Job ID: 321", ""
            if argv[0] == "squeue":
                return 0, "", ""  # no job still COMPLETING
            if argv[0] == "ssh":
                return (
                    255,
                    "",
                    f"{vup.ADOPT_REFUSED}: you have no active jobs on this node\nConnection closed",
                )
            return 0, "TmpFS = /var/spool/x", ""

        def read(c):
            c.jobs = JOBS
            return NODES, JOBS

        with (
            mock.patch.object(vup, "read_cluster", read),
            mock.patch.object(vup, "work_dir", return_value=work),
            mock.patch.object(vup.proc, "outcome", fake),
            mock.patch.object(ctx, "run", run),
            mock.patch.dict(os.environ, {"UV_CACHE_DIR": "/home/me/uv"}),
        ):
            vup.tier_job_cpu(ctx)
        return ctx, fake, ran, work

    def test_the_cpu_tier_waits_pins_and_never_polls(self):
        ctx, fake, ran, work = self.cpu_tier("--no-operator")
        jobs = [a for a in fake.calls + ran if a[0] in ("sbatch", "srun")]
        self.assertTrue(fake.submitted())
        for argv in jobs:
            self.assertIn("--qos=smoke", argv)
            self.assertIn("--chdir=" + str(work), argv, "a node has no copy of the submitting directory")
            self.assertNotEqual(argv[0], "srun", "every job is a batch job")
            self.assertTrue({"--wait", "--hold", "--test-only"} & set(argv), argv)
            if "--hold" not in argv:
                self.assertIn("--nodelist=node4", argv, "the only node with free unrestricted cores")
        for real in fake.submitted():
            dry = [real[0], "--test-only", *(a for a in real[1:] if a not in ("--wait", "--parsable"))]
            self.assertIn(dry, fake.calls, "each job is asked with --test-only first")
        self.assertFalse([a for a in fake.calls + ran if a[0] == "sq"])
        self.assertEqual(ctx.results["job_ssh_refused"]["status"], "pass")
        self.assertEqual(ctx.results["job_scancel"]["status"], "pass")
        self.assertEqual(ctx.results["job_array"]["status"], "pass", "slurmd's own lines are not the tasks'")
        self.assertEqual(ctx.results["job_next_on_node"]["status"], "pass")
        self.assertEqual(ctx.results["job_nodes_in_service"]["status"], "pass")
        self.assertIn("node4", ctx.results["job_nodes_in_service"]["reason"])
        for env in [e for a, e in zip(fake.calls, fake.envs) if a[0] == "sbatch"]:
            self.assertNotIn("UV_CACHE_DIR", env, "the caller's own value is not the cluster's")
            self.assertIn("REGISTRY_AUTH_FILE", env)
        squeue = [a for a in ran if a[0] == "squeue"]
        self.assertTrue(
            squeue and all("COMPLETING" in a for a in squeue), "the node is judged after the epilogs"
        )
        script = (work / "job-cpu.sh").read_text()
        self.assertIn("@@begin job_ssh_adopt", script)

    def test_only_pam_slurm_adopts_own_refusal_proves_that_ssh_is_refused(self):
        """2026-12-26: any failure to connect passed for a refusal."""
        refused = f"{vup.ADOPT_REFUSED}: you have no active jobs on this node\nConnection closed by node1"
        self.assertEqual(vup.judge_ssh_refused("node1", 255, refused)[0], "pass")
        self.assertEqual(vup.judge_ssh_refused("node1", 0, "")[0], "fail")
        for said in ("Host key verification failed.", "ssh: connect to host node1 port 22: Connection refused",
                     "node1: Permission denied (publickey)."):  # fmt: skip
            self.assertEqual(vup.judge_ssh_refused("node1", 255, said)[0], "skip", said)

    def test_an_operator_makes_no_ssh_connection_and_proves_nothing_about_it(self):
        ctx, fake, ran, work = self.cpu_tier("--operator")
        self.assertFalse([a for a in fake.calls + ran if a[0] == "ssh"])
        self.assertNotIn("job_ssh_adopt", (work / "job-cpu.sh").read_text(), "not in the job either")
        for name in vup.SSH_STEPS:
            self.assertEqual(ctx.results[name]["status"], "skip")
            self.assertIn("an operator bypasses pam_slurm_adopt", ctx.results[name]["reason"])
            self.assertIn("(--operator)", ctx.results[name]["reason"])

    def test_operators_are_found_by_their_groups(self):
        import grp

        group = mock.Mock(gr_name="sudo")
        with (
            mock.patch.object(vup.os, "getgroups", return_value=[27]),
            mock.patch.object(grp, "getgrgid", return_value=group),
        ):
            self.assertEqual(vup.operator(args()), (True, "member of sudo"))
            self.assertEqual(vup.operator(args("--no-operator")), (False, "--no-operator"))
        group.gr_name = "users"
        with (
            mock.patch.object(vup.os, "getgroups", return_value=[100]),
            mock.patch.object(grp, "getgrgid", return_value=group),
        ):
            self.assertEqual(vup.operator(args()), (False, "in no operator group"))

    def test_the_cpu_tier_queues_nothing_without_a_node(self):
        # node1 as it was when a smoke job sat pending on it: 40 CPUs idle, but every
        # one restricted to GPU jobs; the 12 a CPU job may use held by a CPU job
        ctx = vup.Context(
            args("--tiers", "job-cpu"), Path(tempfile.gettempdir()), whole_cores=False, policy=(None,)
        )
        node1 = [n for n in NODES if n["name"] == "node1"]
        with (
            mock.patch.object(vup, "read_cluster", return_value=(node1, JOBS)),
            mock.patch.object(vup, "work_dir", return_value=Path(tempfile.gettempdir())),
            mock.patch.object(vup.proc, "outcome", side_effect=AssertionError("submitted")),
        ):
            vup.tier_job_cpu(ctx)
        self.assertEqual({r["status"] for r in ctx.results.values()}, {"skip"})


class EnvironmentProbe(unittest.TestCase):
    """job_environment's probe run by bash: the knobs against cluster_tools.cpus' answer
    (per_worker, per_node), else Slurm's figures. A job of 2 tasks x 2 CPUs: threads 2,
    builds 4 (the first real run's figures)."""

    def probe(self, cpus_command, **env):
        import subprocess

        env = {"PATH": host_guard.path("/usr/bin:/bin"), "CPUS_COMMAND": cpus_command, "UV_CACHE_DIR": "/tmp/uv-cache",
               "PIP_CACHE_DIR": "/tmp/pip-cache", "SHARED_HF_HUB_CACHE": "/h", "HUB_AT_LOGIN": "/h", **env}  # fmt: skip
        out = subprocess.run(
            ["bash", "-c", vup.STEPS["job_environment"].probe],
            env=env,
            capture_output=True,
            text=True,
            timeout=bounds.CHILD,
        ).stdout
        return vup.STEPS["job_environment"].func(None, out, 0)

    def test_the_deployed_command_decides(self):
        with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as f:
            f.write('#!/bin/sh\n[ "$1" = --job ] && echo "2 4"\n')
        self.addCleanup(os.unlink, f.name)
        os.chmod(f.name, 0o755)
        self.assertIn("knobs=match", self.probe(f.name, OMP_NUM_THREADS="2", MAX_JOBS="4"))
        with self.assertRaises(vup.Fail):
            self.probe(f.name, OMP_NUM_THREADS="4", MAX_JOBS="4")

    def test_the_job_names_the_logins_model_cache_or_none_where_it_has_none(self):
        env = {"SLURM_CPUS_PER_TASK": "2", "SLURM_CPUS_ON_NODE": "4", "MAX_JOBS": "4", "OMP_NUM_THREADS": "2"}
        self.assertIn("hub=match", self.probe("/no", SHARED_HF_HUB_CACHE="", HUB_AT_LOGIN="", **env))
        with self.assertRaises(vup.Fail):
            self.probe("/no", SHARED_HF_HUB_CACHE="", **env)

    def test_without_it_slurms_figures_stand_in(self):
        env = {"SLURM_CPUS_PER_TASK": "2", "SLURM_CPUS_ON_NODE": "4", "MAX_JOBS": "4"}
        self.assertIn("knobs=match", self.probe("/nonexistent", OMP_NUM_THREADS="2", **env))
        with self.assertRaises(vup.Fail):
            self.probe("/nonexistent", OMP_NUM_THREADS="4", **env)


class JobEnvironment(unittest.TestCase):
    """The jobs carry neither the caller's own values of what the cluster sets in a job
    nor the caller's stored registry logins."""

    def test_the_names_are_the_deploys_own(self):
        import importlib.util

        import yaml

        root = HERE.parents[2]
        spec = importlib.util.spec_from_file_location("ue", root / "plugins/filter/user_environment.py")
        ue = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ue)
        table = yaml.safe_load(vup.ENVIRONMENT_TABLE.read_text())
        want = {e["name"] for e in ue.user_environment(table["user_environment_defaults"]) if e["job"]}
        want |= {k["name"] for k in ue.cpu_knobs(table["user_environment_cpu_knobs"])}
        want |= set(ue.KINDS.values())
        self.assertEqual(vup.job_set_names(), want)
        self.assertIn("UV_CACHE_DIR", want)
        self.assertNotIn("SHARED_HF_HUB_CACHE", want, "a login value the job inherits stays")

    def test_both_forms_of_a_job_value_are_read(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yml", delete=False) as f:
            f.write("user_environment_defaults:\n  A: {job: /tmp/a}\n  B:\n    login: x\n    job: /tmp/b\n"
                    "  C: same\n  D: {login: y}\nuser_environment_cpu_knobs:\n  - name: K\n    kind: threads\n")  # fmt: skip
        self.addCleanup(os.unlink, f.name)
        self.assertEqual(vup.job_set_names(Path(f.name)), {"A", "B", "K", *role_defaults.KNOB_NUMBERS})

    def test_the_job_environment_leaves_the_callers_values_out(self):
        ctx = vup.Context(args(), Path(tempfile.gettempdir()))
        work = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(work, ignore_errors=True))
        mine = {
            "UV_CACHE_DIR": "/home/me/uv",
            "OMP_NUM_THREADS": "64",
            "CLUSTER_CPUS": "8",
            "SHARED_HF_HUB_CACHE": "/h",
        }
        with mock.patch.dict(os.environ, mine):
            env = vup.job_env(ctx, work, "n")
        for name in ("UV_CACHE_DIR", "OMP_NUM_THREADS", "CLUSTER_CPUS"):
            self.assertNotIn(name, env)
        self.assertEqual(env["SHARED_HF_HUB_CACHE"], "/h")
        auth = Path(env["REGISTRY_AUTH_FILE"])
        self.assertEqual(json.loads(auth.read_text()), {"auths": {}})
        self.assertEqual(auth.parent, work, "on the shared work directory the node sees")


class CudaDefault(unittest.TestCase):
    """The default CUDA module is what `module load cuda` loads (2026-12-15: a .modulerc
    named 13.0, `module -t avail` marked nothing, and the step judged 13.5)."""

    AVAIL = "/sw/modules/all:\ncuda/12.9\ncuda/13.0.3(@cuda/13.0)\ncuda/13.0\ncuda/13.5\n"

    def check(self, loads, branch=580):
        ctx = vup.Context(args(), Path(tempfile.gettempdir()))

        def run(argv, timeout=60, env=None, input=None):
            script = argv[-1]
            if "module -t avail" in script:
                return 0, self.AVAIL, ""
            if "module load cuda" in script:
                return (0, f"{loads}\n", "") if loads else (1, "", "")
            return 1, "", ""

        prom = mock.Mock()
        with (
            mock.patch.object(ctx, "run", run),
            mock.patch.object(vup, "prometheus", return_value=prom),
            mock.patch.object(vup, "driver_branches", return_value={"node1": branch}),
        ):
            return vup.STEPS["cuda_default_vs_driver"].func(ctx)  # as the run calls it

    def test_the_loaded_default_is_judged_not_the_highest(self):
        self.assertIn("cuda/13.0", self.check("cuda/13.0"))
        with self.assertRaises(vup.Fail):
            self.check("cuda/13.5")
        with self.assertRaises(vup.Fail):
            self.check("")


class NodesInService(unittest.TestCase):
    """A tier fails when a node its jobs ran on no longer takes jobs once their epilogs
    are done, and judges only after them."""

    def ctx(self, completing=0):
        ctx = vup.Context(args(), Path(tempfile.gettempdir()))
        answers = ["123"] * completing + [""]

        def run(argv, timeout=60, env=None, input=None):
            ctx.command = argv
            return 0, answers.pop(0) if argv[0] == "squeue" and len(answers) > 1 else "", ""

        return ctx, run

    def check(self, nodes, completing=0, wait=vup.EPILOG_WAIT):
        ctx, run = self.ctx(completing)
        with (
            mock.patch.object(ctx, "run", run),
            mock.patch.object(vup, "read_cluster", return_value=(nodes, JOBS)),
            mock.patch.object(vup.time, "sleep") as sleep,
            mock.patch.object(vup, "EPILOG_WAIT", wait),
        ):
            vup.nodes_in_service(ctx, vup.STEPS["job_nodes_in_service"], "n", {"node4"})
        return ctx.results["job_nodes_in_service"], sleep.call_count

    def drained(self):
        nodes = json.loads(json.dumps(NODES))
        node = next(n for n in nodes if n["name"] == "node4")
        node["state"], node["reason"] = ["IDLE", "DRAIN"], "Epilog error"
        return nodes

    def test_a_node_in_service_passes(self):
        result, slept = self.check(NODES)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(slept, 0, "no wait once no epilog runs")

    def test_a_node_drained_by_the_tier_fails_with_its_reason(self):
        result, _ = self.check(self.drained())
        self.assertEqual(result["status"], "fail")
        self.assertIn("node4 IDLE+DRAIN: Epilog error", result["reason"])

    def test_it_waits_for_the_epilogs_first(self):
        result, slept = self.check(self.drained(), completing=2)
        self.assertEqual(slept, 2)
        self.assertEqual(result["status"], "fail")

    def test_an_epilog_that_never_ends_fails(self):
        result, _ = self.check(NODES, completing=5, wait=0)
        self.assertEqual(result["status"], "fail")
        self.assertIn("epilog still runs", result["reason"])

    def test_no_job_no_judgement(self):
        ctx = vup.Context(args(), Path(tempfile.gettempdir()))
        vup.nodes_in_service(ctx, vup.STEPS["job_nodes_in_service"], "", set())
        self.assertEqual(ctx.results["job_nodes_in_service"]["status"], "skip")


class NodeChoice(unittest.TestCase):
    """Where a smoke job may run: free cores, memory and GPUs of the kind it may use, or
    only jobs of the QoS the operator lets it displace; never a node where a job of
    another QoS could be chosen."""

    def node(self, name):
        return next(n for n in NODES if n["name"] == name)

    def test_cores_restricted_to_gpus_are_not_free_for_a_cpu_job(self):
        node1 = self.node("node1")
        self.assertEqual(node1["alloc_cpus"], 52)  # 40 of its 92 CPUs look idle
        self.assertEqual(vup.node_free(node1, JOBS)[0], 0, "but all 40 are restricted to GPU jobs")
        with self.assertRaisesRegex(vup.Skip, "node1 busy, held by standby jobs"):
            vup.choose_node(NODES, JOBS, 4, 8192, only=["node1"])
        node, how = vup.choose_node(NODES, JOBS, 4, 8192)
        self.assertEqual(node, "node4")
        self.assertIn("unrestricted CPUs", how)

    def test_named_nodes_only_and_never_another(self):
        self.assertEqual(args("--node", "node1,node4", "--node", "node8").node, ["node1", "node4", "node8"])
        self.assertEqual(vup.choose_node(NODES, JOBS, 4, 8192, only=["node4"])[0], "node4")
        with self.assertRaisesRegex(vup.Skip, "node1 busy"):
            vup.choose_node(NODES, JOBS, 4, 8192, only=["node1"])  # node4 fits, but was not named
        with self.assertRaisesRegex(vup.Skip, "Slurm has no node node9"):
            vup.choose_node(NODES, JOBS, 4, 8192, only=["node4", "node9"])
        node, _ = vup.choose_node(NODES, JOBS, None, None, "a100", 1, only=["node3"], defaults=DEFAULTS)
        self.assertEqual(node, "node3", "the canary, not the first idle node by name")

    def test_a_named_node_that_does_not_fit_queues_nothing(self):
        ctx = vup.Context(
            args("--tiers", "job-cpu", "--node", "node1"),
            Path(tempfile.gettempdir()),
            whole_cores=False,
            policy=(None,),
        )
        with (
            mock.patch.object(vup, "read_cluster", return_value=(NODES, JOBS)),
            mock.patch.object(vup, "work_dir", return_value=Path(tempfile.gettempdir())),
            mock.patch.object(vup.proc, "outcome", side_effect=AssertionError("submitted")),
        ):
            vup.tier_job_cpu(ctx)
        self.assertEqual({r["status"] for r in ctx.results.values()}, {"skip"})
        self.assertIn("node1 busy", ctx.results["job_batch"]["reason"])

    def test_an_idle_gpu_with_free_restricted_cores_is_chosen(self):
        node, how = vup.choose_node(NODES, JOBS, None, None, "a100", 1, defaults=DEFAULTS)
        self.assertEqual(node, "node1")
        self.assertTrue(how.startswith("idle: 40 GPU-restricted CPUs"))

    def test_where_no_core_is_restricted_a_gpu_job_counts_every_free_one(self):
        """2026-12-26: only restricted cores were counted, so on nodes that keep none for their
        GPUs the GPU tier found no node to run on, and skipped, on any cluster of such."""
        plain = [{**n, "gpu_spec": ""} for n in NODES]
        node, how = vup.choose_node(plain, JOBS, None, None, "a100", 1, defaults=DEFAULTS)
        self.assertEqual(node, "node1")
        self.assertIn("40", how)

    def test_a_cpu_job_fits_what_its_partition_leaves_such_jobs(self):
        """The limit of a partition's CPU jobs a node (slurm._one_pool), less what they hold."""
        free = vup.node_free(self.node("node4"), JOBS)[0]
        self.assertGreater(free, 6)
        part = self.node("node4")["partitions"][0]
        mine = {"job_id": 1, "job_state": ["RUNNING"], "nodes": "node4", "tres_alloc_str": "cpu=4,mem=1G",
                "job_resources": {"nodes": {"allocation": [{"name": "node4", "cpus": {"count": 4}}]}}}  # fmt: skip
        gpus = {**mine, "job_id": 2, "tres_alloc_str": "cpu=20,mem=1G,gres/gpu=2"}
        replies = {
            "nodes": {"nodes": [dict(n) for n in NODES]},
            "jobs_detail": {"jobs": [mine, gpus]},
            "partitions": {"partitions": [{"name": part, "maximums": {"cpu_jobs": [
                {"partition": "a", "nodes": "node4", "total": 1, "per_node": 10},
                {"partition": "b", "nodes": "elsewhere", "total": 1, "per_node": 2}]}}, {"name": "x", "maximums": {}}]},
        }  # fmt: skip
        with mock.patch.object(vup.slurm, "load", side_effect=lambda kind: replies[kind]):
            nodes, _ = vup.read_cluster(mock.Mock())
        node4 = next(n for n in nodes if n["name"] == "node4")
        self.assertEqual(node4["cpu_jobs_room"], 6)
        self.assertEqual(vup.node_free(node4, [])[0], 6)
        self.assertEqual([n["name"] for n in nodes if "cpu_jobs_room" in n], ["node4"])

    def test_without_may_preempt_a_full_type_is_skipped(self):
        with self.assertRaisesRegex(vup.Skip, "no node with idle resources"):
            vup.choose_node(NODES, JOBS, None, None, "h100", 1, defaults=DEFAULTS)

    def test_a_node_held_only_by_allowed_jobs_is_chosen_and_named(self):
        node, how = vup.choose_node(
            NODES, JOBS, None, None, "h100", 1, may_preempt=["standby"], defaults=DEFAULTS
        )
        self.assertEqual(node, "node7")
        self.assertIn("would displace only standby jobs", how)

    def test_a_full_node_with_team_jobs_is_refused(self):
        # node6: no idle h100, held by standby AND team jobs: Slurm could pick a team job
        with self.assertRaisesRegex(vup.Skip, "node6 busy, held by teamb jobs"):
            vup.choose_node(
                NODES, JOBS, None, None, "h100", 1, may_preempt=["standby"], only=["node6"], defaults=DEFAULTS
            )

    def test_a_node_whose_cores_cannot_be_read_is_refused(self):
        bare = [{k: v for k, v in n.items() if k != "gpu_spec" or n["name"] != "node4"} for n in NODES]
        self.assertIsNotNone(vup.node_free(bare[3], JOBS), "no gpu_spec: no restricted cores")
        no_layout = [{k: v for k, v in n.items() if k != "cores"} for n in NODES]
        with self.assertRaisesRegex(vup.Skip, "not in Slurm's reply"):
            vup.choose_node(no_layout, JOBS, 4, 8192)
        no_list = [dict(n, specialized_cpus="") for n in NODES]
        with self.assertRaisesRegex(vup.Skip, "not in Slurm's reply"):
            vup.choose_node(no_list, JOBS, 4, 8192)
        hidden = [dict(j, job_resources={}) if j["nodes"] == "node4" else j for j in JOBS]
        with self.assertRaisesRegex(vup.Skip, "not in Slurm's reply"):
            vup.choose_node(NODES, hidden, 4, 8192, only=["node4"])

    def test_an_unschedulable_node_is_never_chosen(self):
        drained = [dict(n, state=["IDLE", "DRAIN"]) if n["name"] == "node1" else n for n in NODES]
        node, _ = vup.choose_node(drained, JOBS, None, None, "a100", 1, defaults=DEFAULTS)
        self.assertEqual(node, "node3")

    def test_the_gpu_job_size_comes_from_the_partition_defaults(self):
        self.assertEqual(vup.gpu_need(self.node("node1"), DEFAULTS), (10, 55040))

    def test_the_gpu_tier_submits_nothing_without_a_node(self):
        ctx = vup.Context(args("--gpu-type", "h100"), Path(tempfile.gettempdir()), whole_cores=False)
        runs = []

        def fake_run(argv, timeout=60, env=None, input=None):
            runs.append(argv)
            return (
                (0, PARTITIONS, "") if argv[:3] == ["scontrol", "show", "partition"] else (1, "", "refused")
            )

        with (
            mock.patch.object(vup, "read_cluster", return_value=(NODES, JOBS)),
            mock.patch.object(vup, "published_policy", return_value=SubmitRules.POLICY),
            mock.patch.object(ctx, "run", fake_run),
        ):
            vup.tier_job_gpu(ctx)
        self.assertFalse([r for r in runs if r[0] in ("sbatch", "srun") and "--test-only" not in r])
        self.assertEqual(ctx.results["gpu_job"]["status"], "skip")


class GpuTier(unittest.TestCase):
    def test_one_job_one_gpu_pinned_after_the_test_only_rules(self):
        ctx = vup.Context(
            args("--gpu-type", "a100", "--qos", "smoke", "--start-within", "0"), Path(tempfile.gettempdir())
        )
        ran, fake = [], FakeSlurm()
        work = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(work, ignore_errors=True))

        def run(argv, timeout=60, env=None, input=None):
            ran.append(argv)
            if argv[:3] == ["scontrol", "show", "partition"]:
                return 0, PARTITIONS, ""
            if "--test-only" in argv:
                refused = any(
                    a in argv for a in ("--gres=gpu:no-such-type:1", "--gres=gpu:a100:3", "--mem=1G")
                )
                refused = refused or argv[0] == "srun" or "gpu:h100" in " ".join(argv)
                return (1, "", "sbatch: error: refused") if refused else (0, "", "would start")
            return 0, "", ""

        envs = []

        def outcome(argv, timeout, env=None):
            if env is not None:  # the job's; a slow host is asked for the job meanwhile, without
                envs.append(env)
            return fake(argv, timeout, env)

        with (
            mock.patch.object(vup, "read_cluster", return_value=(NODES, JOBS)),
            mock.patch.object(vup, "published_policy", return_value=SubmitRules.POLICY),
            mock.patch.object(vup, "work_dir", return_value=work),
            mock.patch.object(vup.proc, "outcome", outcome),
            mock.patch.object(ctx, "run", run),
        ):
            vup.tier_policy_rules(ctx)
            vup.tier_job_gpu(ctx)
        self.assertEqual(len(fake.submitted()), 1)
        job = fake.submitted()[0]
        for flag in (
            "--gres=gpu:a100:1",
            "--nodelist=node1",
            "--qos=smoke",
            "--wait",
            "--chdir=" + str(work),
        ):
            self.assertIn(flag, job)
        rules = {n: r["status"] for n, r in ctx.results.items() if n.startswith("gpu_rule_")}
        self.assertEqual(set(rules.values()), {"pass"}, rules)
        self.assertIn("did not build", envs[-1]["CUDA_BUILD"], "the program is built here, before the job")
        self.assertEqual(envs[-1]["SLURM_TIME_FORMAT"], "standard")
        self.assertEqual(
            ctx.results["gpu_rule_interactive_qos"]["status"], "pass", "refused on the smoke QoS"
        )

    def rules(self, answer):
        """{gpu_rule: status} where Slurm answers every --test-only as ANSWER does."""
        ctx = vup.Context(args("--gpu-type", "a100"), Path(tempfile.gettempdir()))
        with (
            mock.patch.object(vup, "read_cluster", return_value=(NODES, JOBS)),
            mock.patch.object(vup, "published_policy", return_value=SubmitRules.POLICY),
            mock.patch.object(ctx, "run", lambda argv, timeout=60, env=None, input=None: answer(argv)),
        ):
            vup.tier_policy_rules(ctx)
        return {n: r["status"] for n, r in ctx.results.items() if n.startswith("gpu_rule_")}

    def test_a_refusal_proves_a_rule_only_where_the_plain_job_is_taken(self):
        """2026-12-26: with every job refused (no account), each rule passed but the plain one."""
        rules = self.rules(lambda argv: (1, "", "sbatch: error: Invalid account"))
        self.assertEqual(rules.pop("gpu_rule_baseline"), "fail")
        self.assertNotIn("pass", rules.values(), rules)

    def test_no_answer_is_no_refusal(self):
        lost = (
            1,
            "",
            "sbatch: error: Batch job submission failed: Unable to contact slurm controller (connect failure)",
        )
        rules = self.rules(
            lambda argv: (0, "", "") if "--gres=gpu:a100:1" in argv and "--mem=1G" not in argv else lost
        )
        self.assertEqual(rules["gpu_rule_baseline"], "pass")
        self.assertEqual({rules[n] for n in ("gpu_rule_unknown_type", "gpu_rule_memory")}, {"skip"}, rules)

    def test_the_cuda_run_passes_only_when_the_kernel_ran(self):
        ok = "driver 13000 runtime 13000\nno error 42"
        self.assertIn("kernel ran", vup.judge_cuda_run(ok, 0))
        ptx = "driver 13000 runtime 13050\nthe provided PTX was compiled with an unsupported toolchain. 0"
        with self.assertRaisesRegex(vup.Fail, "unsupported toolchain"):
            vup.judge_cuda_run(ptx, 1)
        with self.assertRaises(vup.Fail):
            vup.judge_cuda_run("build: the default module did not build it", 1)


class SubmitRules(unittest.TestCase):
    # slurm_job_submit_policy as cluster.json publishes it (submit_policy).
    POLICY = {
        "cpu_partitions": "cpu-a,cpu-b",
        "gpu_partitions": {"a100": ["a100-1", "a100-2"], "h100": "h100-1"},
        "default_gpu_type": "a100",
        "strict_gpu_type": True,
        "gpu_jobs_use_defaults": True,
        "cpu_jobs_use_default_memory": True,
        "gpus_per_node": [1, 2, 4, 8],
        "interactive_gpu_qos": ["^team", "^urgent$"],
        "named_partitions": [],
        "partition_access": [],
    }

    def policy(self, **changes):
        return {**self.POLICY, **changes}

    def test_an_interactive_job_runs_on_a_qos_some_pattern_matches(self):
        for qos, runs in (
            ("team_a", True),
            ("urgent", True),
            ("urgent2", False),
            ("low", False),
            (None, False),
        ):
            with self.subTest(qos=qos):
                self.assertIs(vup.interactive_qos(self.POLICY, qos), runs)
        self.assertIs(vup.interactive_qos({"interactive_gpu_qos": "^team"}, "team_a"), True)

    def test_cases_follow_the_policy(self):
        cases = {c[0]: c for c in vup.refusal_cases(self.POLICY, "a100", ["a100", "h100"])}
        self.assertFalse(cases["gpu_rule_baseline"][2])
        self.assertFalse(cases["gpu_rule_untyped"][2], "a default type stamps an untyped request")
        self.assertEqual(cases["gpu_rule_count"][1], ["sbatch", "--gres=gpu:a100:3"])
        self.assertTrue(cases["gpu_rule_memory"][2])
        self.assertTrue(cases["gpu_rule_two_types"][2])
        self.assertTrue(cases["gpu_rule_interactive_qos"][2])
        self.assertFalse(cases["cpu_rule_cpus"][2], "a CPU-only job chooses its CPUs")
        self.assertEqual(cases["cpu_rule_memory"][1:3], (["sbatch", "--mem=1G"], True))
        only_cpu = {c[0] for c in vup.refusal_cases(self.POLICY, None, [])}
        self.assertEqual(only_cpu, {"cpu_rule_cpus", "cpu_rule_memory"}, "no GPU type: the CPU rules alone")
        off = self.policy(cpu_jobs_use_default_memory=False)
        self.assertNotIn("cpu_rule_memory", {c[0] for c in vup.refusal_cases(off, "a100", ["a100"])})
        strict = self.policy(default_gpu_type="")
        self.assertTrue({c[0]: c for c in vup.refusal_cases(strict, "a100", ["a100"])}["gpu_rule_untyped"][2])

    def test_a_partition_of_several_types_refuses_an_untyped_request(self):
        both = self.policy(
            gpu_partitions={"a100": ["batch"], "a40": "batch"}, default_gpu_type="", strict_gpu_type=False
        )
        case = {c[0]: c for c in vup.refusal_cases(both, "a100", ["a100", "a40"])}["gpu_rule_untyped"]
        self.assertEqual((case[1][:3], case[2]), (["sbatch", "-p", "batch"], True))
        one = self.policy(gpu_partitions={"a100": ["batch"]}, default_gpu_type="", strict_gpu_type=False)
        case = {c[0]: c for c in vup.refusal_cases(one, "a100", ["a100"])}["gpu_rule_untyped"]
        self.assertNotIn("-p", case[1])
        self.assertFalse(case[2])

    def test_gpu_jobs_ask_for_a_count_the_partitions_take(self):
        """2026-12-15: a site whose GPU partitions take whole nodes and halves (8 or 4)
        failed gpu_rule_baseline and gpu_rule_untyped, which asked for one GPU."""
        halves = self.policy(gpus_per_node=[], gpus_per_node_by_partition={"a100-1": [8], "a100-2": [4]})
        cases = {c[0]: c for c in vup.refusal_cases(halves, "a100", ["a100", "h100"])}
        self.assertEqual(cases["gpu_rule_baseline"][1], ["sbatch", "--gres=gpu:a100:4"])
        self.assertEqual(cases["gpu_rule_untyped"][1], ["sbatch", "--gres=gpu:4"])
        self.assertEqual(cases["gpu_rule_count"][1], ["sbatch", "--gres=gpu:a100:1"])
        self.assertEqual(cases["gpu_rule_two_types"][1], ["sbatch", "--gres=gpu:a100:4,gpu:h100:4"])
        self.assertEqual(vup.gpu_counts(halves, "a100"), [4, 8])
        self.assertIsNone(vup.gpu_counts(halves, "h100"), "a partition with no rule takes any count")
        lab = self.policy(gpus_per_node_by_qos={"lab": [2, 4]}, gpus_per_node_by_partition={"a100-1": [8]})
        self.assertEqual(vup.gpu_counts(lab, "a100", "lab"), [2, 4], "a QoS's own counts win")
        self.assertEqual(vup.gpu_job_count(lab, "a100", "lab"), 2)
        named = self.policy(
            gpus_per_node=[], gpus_per_node_by_partition={"a100-1": [8]}, named_partitions=["a100-2"]
        )
        self.assertEqual(
            vup.gpu_counts(named, "a100"), [8], "a partition reached by name only is not routed to"
        )
        self.assertEqual(vup.gpu_job_count(None, "a100"), 1)

    def test_the_policy_is_the_published_one_where_slurmctld_runs_it(self):
        """2026-12-15: a configless login has no job_submit.lua, and the policy tier
        skipped every rule there."""
        config = "JobSubmitPlugins        = lua\n"
        with (
            mock.patch.object(vup.proc, "outcome", return_value=(0, config, "")),
            mock.patch.object(vup.site, "info", return_value={"submit_policy": self.POLICY}),
        ):
            self.assertEqual(vup.published_policy(), self.POLICY)
        with mock.patch.object(vup.proc, "outcome", return_value=(0, "JobSubmitPlugins = (null)\n", "")):
            self.assertIsNone(vup.published_policy())
        with (
            mock.patch.object(vup.proc, "outcome", return_value=(0, config, "")),
            mock.patch.object(vup.site, "info", return_value={}),
            self.assertRaisesRegex(vup.Skip, "deploy the cluster tools"),
        ):
            vup.published_policy()

    def test_lua_patterns(self):
        import re

        self.assertTrue(re.search(vup.lua_pattern("^team"), "teama"))
        self.assertFalse(re.search(vup.lua_pattern("^team"), "xteam"))
        self.assertTrue(re.search(vup.lua_pattern("^team%_%w+$"), "team_v"))

    def test_lua_sets(self):
        """A set read as literal brackets: "^[%w_]+$" matched no QoS at all."""
        import re

        for pattern, qos, matches in (
            ("^[%w_]+$", "team_a1", True),
            ("^[%w_]+$", "team-a", False),
            ("^[^%d]", "low", True),
            ("^[^%d]", "1low", False),
            ("^gpu[a-c]$", "gpub", True),
            ("^gpu[a-c]$", "gpud", False),
            ("^[]x]$", "]", True),
            ("^q[-_]%d+$", "q-12", True),
            ("^%S+$", "a b", False),
            ("^%u%l+$", "Urgent", True),
            ("^a.-b$", "axxb", True),
            ("^(team)_", "team_a", True),
        ):
            with self.subTest(pattern=pattern, qos=qos):
                self.assertIs(bool(re.search(vup.lua_pattern(pattern), qos)), matches)
        for untranslated in ("%b()", "%f[%w]x", "(a)%1", "[%W]", "[abc"):
            with self.subTest(pattern=untranslated), self.assertRaises(ValueError):
                vup.lua_pattern(untranslated)


class JobsByThePolicy(unittest.TestCase):
    """The suite's own jobs go by the site's submit policy."""

    POLICY = {
        "cpu_jobs_use_default_memory": True,
        "cpu_partitions": "cpu",
        "gpu_partitions": {"a100": ["whole", "half", "team"]},
        "named_partitions": ["team"],
        "gpus_per_node_by_partition": {"whole": [8], "half": [4]},
        "gpus_per_node_by_qos": {"lab": [1]},
    }

    def context(self, policy):
        ctx = vup.Context(args(), Path(tempfile.gettempdir()))
        ctx.policy = (policy,)
        return ctx

    def test_no_memory_option_where_the_policy_refuses_one(self):
        self.assertEqual(vup.memory(self.context(self.POLICY), "8G"), [])
        self.assertEqual(vup.memory(self.context({}), "8G"), ["--mem=8G"])
        self.assertEqual(vup.memory(self.context(None), "8G"), ["--mem=8G"])

    def test_a_job_lands_where_the_policy_sends_it(self):
        self.assertEqual(vup.job_partitions(self.POLICY), ["cpu"])
        self.assertEqual(vup.job_partitions(self.POLICY, "a100", 4), ["half"])
        self.assertEqual(vup.job_partitions(self.POLICY, "a100", 8), ["whole"])
        self.assertEqual(vup.job_partitions(self.POLICY, "a100", 1, "lab"), ["whole", "half"])
        self.assertEqual(vup.job_partitions(None, "a100", 1), [], "no policy: any")

    def test_a_node_outside_those_partitions_is_not_chosen(self):
        with self.assertRaisesRegex(vup.Skip, "not in nowhere"):
            vup.choose_node(NODES, JOBS, 1, 1024, partitions=["nowhere"])

    def test_the_home_serves_a_cluster_without_a_scratch_space(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.object(vup, "scratch_root", return_value=None):
            ctx = vup.Context(args(), Path(home))
            with mock.patch.object(vup.Path, "home", return_value=Path(home)):
                self.assertEqual(vup.work_dir(ctx).parent, Path(home))


class Credentials(unittest.TestCase):
    REALMS = {
        "nvcr.io": "authn.nvidia.com",
        "registry-1.docker.io": "auth.docker.io",
        "auth.docker.io": None,
        "authn.nvidia.com": None,
    }

    def problems(self, text):
        return vup.credential_problems(vup.netrc(text), realm_of=self.REALMS.get)

    def test_the_lines_that_select_no_user_or_send_no_password_are_named(self):
        text = "machine nvcr.io login $oauthtoken password K\nmachine auth.docker.io login u password T\n"
        problems = " ".join(self.problems(text))
        self.assertIn("authn.nvidia.com has no line", problems)
        self.assertIn("auth.docker.io is a token host", problems)

    def test_both_lines_per_registry_log_in(self):
        text = (
            "machine nvcr.io login $oauthtoken password K\nmachine authn.nvidia.com login $oauthtoken password K\n"
            "machine registry-1.docker.io login u password T\nmachine auth.docker.io login u password T\n"
        )
        self.assertEqual(self.problems(text), [])

    def test_no_password_is_kept(self):
        self.assertEqual(vup.netrc("machine r login u password secret"), [("r", "u")])


class JobOutput(unittest.TestCase):
    def test_probes_are_split_and_judged(self):
        steps = [vup.STEPS["job_tmp"], vup.STEPS["job_tools"]]
        script = vup.job_script(steps, [])
        self.assertIn("@@begin job_tmp", script)
        self.assertIn("timeout 600 bash -c", script)
        output = "@@begin job_tmp\nfstype=xfs\nown=1\nwritable=1\n@@end job_tmp rc=0\n@@begin job_tools\nhtop=1\nnvtop=0\n@@end job_tools rc=0\n"
        ctx = vup.Context(args(), Path(tempfile.gettempdir()))
        vup.judge_job_steps(ctx, steps, output, "sbatch")
        self.assertEqual(ctx.results["job_tmp"]["status"], "pass")
        self.assertEqual(ctx.results["job_tools"]["status"], "fail")
        self.assertIn("nvtop=0", ctx.results["job_tools"]["reason"])

    def test_a_core_dump_proves_nothing_for_who_reads_every_journal(self):
        def judged(said):
            ctx = vup.Context(args(), Path(tempfile.gettempdir()))
            output = f"@@begin job_core_dump\n{said}@@end job_core_dump rc=0\n"
            vup.judge_job_steps(ctx, [vup.STEPS["job_core_dump"]], output, "sbatch")
            return ctx.results["job_core_dump"]

        self.assertEqual(judged("limit=unlimited\nlisted=1\nread=1\n")["status"], "pass")
        self.assertEqual(judged("limit=unlimited\nlisted=1\n")["status"], "fail")
        reader = judged("reads_all=wheel\n")
        self.assertEqual(reader["status"], "skip")
        self.assertIn("(wheel)", reader["reason"])

    def test_a_step_the_job_never_reached_fails(self):
        ctx = vup.Context(args(), Path(tempfile.gettempdir()))
        vup.judge_job_steps(ctx, [vup.STEPS["job_tmp"]], "@@begin job_tmp\nfstype=xfs\n", "sbatch")
        self.assertEqual(ctx.results["job_tmp"]["status"], "fail")

    def test_the_jobs_only_doors_of_an_excepted_account_are_skipped(self):
        judge = vup.STEPS["job_jobs_only_doors"].func
        opened = "exempt={}\ncron=open\nat=absent\nlinger={}\nmanager=none\n"
        with self.assertRaisesRegex(vup.Skip, "as an ordinary user"):
            judge(None, opened.format(1, "refused"), 0)
        with self.assertRaisesRegex(vup.Fail, "cron=open"):
            judge(None, opened.format(0, "refused"), 0)
        with self.assertRaisesRegex(vup.Fail, "linger=allowed"):  # no door of the exception
            judge(None, opened.format(1, "allowed"), 0)

    def test_the_nodes_rule_says_who_is_excepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            rule = Path(tmp) / "jobs-only.json"
            rule.write_text(json.dumps({"managed_by": "x", "exempt": ["alice"]}))
            for login, rc in (("alice", 0), ("ali", 1), ("x", 1)):
                done = subprocess.run(
                    [sys.executable, "-I", "-c", vup.JOBS_ONLY_EXEMPT, str(rule), login], check=False
                )
                self.assertEqual(done.returncode, rc, login)

    def test_a_shared_tmp_fails(self):
        """Any shared filesystem of the one list (fstypes.py), not NFS alone: a job's /tmp
        on GPFS is every node's."""
        judge = vup.STEPS["job_tmp"].func
        for fstype in ("nfs4", "nfs", "gpfs", "lustre", "fuse.sshfs"):
            with self.subTest(fstype=fstype), self.assertRaises(vup.Fail):
                judge(None, f"fstype={fstype}\nown=1\nwritable=1", 0)
        for fstype in ("xfs", "ext4", "tmpfs"):
            with self.subTest(fstype=fstype):
                judge(None, f"fstype={fstype}\nown=1\nwritable=1", 0)

    def test_the_gpu_allocation_is_the_partition_default(self):
        text = "AllocTRES=cpu=10,mem=55040M,node=1,billing=1,gres/gpu=1\nDefCpuPerGPU=10\nDefMemPerCPU=5504\ngpus=1"
        self.assertIn("cpu=10", vup.judge_gpu_allocation(text, 0))
        with self.assertRaisesRegex(vup.Fail, "DefCpuPerGPU=8"):
            vup.judge_gpu_allocation(text.replace("DefCpuPerGPU=10", "DefCpuPerGPU=8"), 0)

    def test_the_gpu_allocation_counts_each_gpu_in_whole_cores(self):
        """2026-12-15: where every task takes whole cores (CR_ONE_TASK_PER_CORE, two
        threads a core) a 4-GPU job naming no tasks got DefCpuPerGPU=12 x 4 x 2 = 96
        CPUs and DefMemPerCPU for each."""
        text = (
            "AllocTRES=cpu=96,mem=870G,node=1,billing=96,gres/gpu=4\nDefCpuPerGPU=12\nDefMemPerCPU=9280\n"
            "gpus=4\nThreadsPerCore=2\nwhole_cores=1"
        )
        self.assertEqual(vup.judge_gpu_allocation(text, 0), "cpu=96 mem=870G for 4 GPUs")
        with self.assertRaisesRegex(vup.Fail, "cpu=96 for 4 GPUs.*in cores of 1 CPUs|cpu=96 for 4 GPUs"):
            vup.judge_gpu_allocation(text.replace("whole_cores=1", ""), 0)
        with self.assertRaisesRegex(vup.Fail, "could not read"):
            vup.judge_gpu_allocation(text.replace("gpus=4", "gpus="), 0)

    def test_the_gpu_steps_see_the_gpus_the_job_holds(self):
        judge = vup.judge_gpus()
        ctx = None
        self.assertEqual(judge(ctx, "given=4\ngpus=4", 0), "")
        with self.assertRaisesRegex(vup.Fail, "gpus=1, the job holds 4"):
            judge(ctx, "given=4\ngpus=1", 0)
        with self.assertRaisesRegex(vup.Fail, "unknown count"):
            judge(ctx, "gpus=1", 0)

    def test_a_tool_the_node_does_not_have_proves_nothing(self):
        """2026-12-26: "apptainer=absent" with exit status 0 passed the Apptainer steps."""
        ctx = vup.Context(args(), Path(tempfile.gettempdir()))
        steps = [vup.STEPS[n] for n in ("job_apptainer", "gpu_apptainer", "job_bwrap")]
        output = "".join(
            f"@@begin {s.name}\n{said}\n@@end {s.name} rc={rc}\n"
            for s, said, rc in zip(steps, ("apptainer=absent", "apptainer=absent", "bwrap=absent"), (0, 0, 1))
        )
        vup.judge_job_steps(ctx, steps, output, "sbatch")
        self.assertEqual(
            {k: v["status"] for k, v in ctx.results.items()},
            {"job_apptainer": "skip", "gpu_apptainer": "skip", "job_bwrap": "fail"},
        )


class Facts(unittest.TestCase):
    def test_the_driver_cuda_bound_comes_from_the_repository_table(self):
        self.assertEqual(vup.cuda_release_for_driver(580), (13, 0))
        self.assertEqual(vup.cuda_release_for_driver(575), (12, 9))

    def test_promised_names_read_the_profile_the_role_writes(self):
        with tempfile.NamedTemporaryFile("w", suffix=".sh") as f:
            f.write('[ -n "${A:-}" ] || export A=1\nif x; then\n    B=$C\n    export C B\nfi\n')
            f.flush()
            self.assertEqual(vup.promised_names(Path(f.name)), ["A", "B", "C"])

    def test_a_long_name_set_in_place_is_read_at_once(self):
        """2026-12-15: a 31-letter name with `=` after it took the old pattern 2**30 tries."""
        line = (
            '[ -n "${COPILOT_CUSTOM_INSTRUCTIONS_DIRS:-}" ] || export COPILOT_CUSTOM_INSTRUCTIONS_DIRS=/x\n'
        )
        with tempfile.NamedTemporaryFile("w", suffix=".sh") as f:
            f.write(line * 3 + "export A_VERY_LONG_NAME_OF_FORTY_LETTERS_AND_MORE B \n")
            f.flush()
            started = time.monotonic()
            names = vup.promised_names(Path(f.name))
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(
            names, ["A_VERY_LONG_NAME_OF_FORTY_LETTERS_AND_MORE", "B", "COPILOT_CUSTOM_INSTRUCTIONS_DIRS"]
        )

    def test_the_small_image_is_pinned_by_digest(self):
        self.assertRegex(args().image, r"^[\w./-]+:[\w.-]+@sha256:[0-9a-f]{64}$")
        self.assertEqual(vup.enroot_uri("alpine:3.20@sha256:ab"), "docker://library/alpine:3.20@sha256:ab")

    def test_every_step_says_what_it_proves(self):
        self.assertEqual([n for n, s in vup.STEPS.items() if not s.doc], [])

    def test_the_listing_prints(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(vup.main(["--list"]), 0)
        self.assertIn("enroot_import", out.getvalue())
        json.dumps([s.name for s in vup.STEPS.values()])


class Web(unittest.TestCase):
    """A step's surprise is that step's failure, and a site reached by its address is judged
    on what its certificate can say (2026-12-16: the whole run ended in a traceback)."""

    def test_a_host_given_by_its_address_has_no_name_to_check(self):
        for url, named in (
            ("https://dashboards.example.org:8443", True),
            ("https://192.0.2.10:8443", False),
            ("https://[2001:db8::1]/login", False),
        ):
            context = vup.tls_context(url)
            self.assertEqual(context.check_hostname, named, url)
            # who signed it and its dates are checked either way
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED, url)

    def test_anothers_site_that_does_not_answer_is_no_fault_of_the_cluster(self):
        """The distribution's own login message names its help pages: a 503 there raised the alert."""
        text = Path(self.enterContext(tempfile.TemporaryDirectory()), "motd")
        text.write_text("https://docs.example.org/a https://help.example.net/b\n")
        info = {"docs_url": "https://docs.example.org/"}
        for ours, theirs, fails in ((200, 503, None), (200, None, None), (200, 404, "help"), (503, 200, "docs"),
                                    (None, 200, "docs"), (403, 200, None)):  # fmt: skip
            answers = lambda url, ours=ours, theirs=theirs: ours if "docs." in url else theirs  # noqa: E731
            with (
                self.subTest(ours=ours, theirs=theirs),
                mock.patch.object(vup, "MOTD", [text]),
                mock.patch.object(vup.site, "info", lambda: info),
                mock.patch.object(vup, "http_status", answers),
            ):
                if fails is None:
                    self.assertIn("links", vup.docs_links(mock.Mock()))
                else:
                    with self.assertRaisesRegex(vup.Fail, fails):
                        vup.docs_links(mock.Mock())

    def test_the_banner_is_read_at_its_widest(self):
        """The login shell prints it (2026-12-31), each width its own: a narrow one breaks a path."""
        self.assertIn(
            f"_cluster_tools_banner_hook: {vup.BANNER}\n",
            (HERE.parents[2] / "roles/cluster_tools/vars/main.yml").read_text(),
        )
        top = Path(self.enterContext(tempfile.TemporaryDirectory()))
        links = [{"name": "Examples", "text": "job scripts to copy, in /home/shared/examples/of-jobs"}]
        (top / "banner").write_text(banner.script("A cluster", links=links))
        (top / "motd").write_text("Welcome\n")
        with mock.patch.multiple(vup, MOTD=[top / "motd", top / "gone"], BANNER=top / "banner"):
            said = vup.login_message()
        self.assertEqual(said.count("Examples"), 1)
        self.assertIn("/home/shared/examples/of-jobs\n", said)
        self.assertTrue(said.startswith("Welcome\n"))

    def web(self, left):
        """The web step's answer with a certificate valid for LEFT more days."""
        ends = time.strftime("%b %d %H:%M:%S %Y GMT", time.gmtime(time.time() + left * 86400 + 60))
        context = mock.MagicMock()
        tls = context.wrap_socket.return_value.__enter__.return_value
        tls.getpeercert.return_value = {"notAfter": ends}
        with (
            mock.patch.object(vup, "tls_context", lambda url: context),
            mock.patch.object(vup.socket, "create_connection", mock.MagicMock()),
            mock.patch.object(vup, "http_status", lambda url: 200 if url.endswith("/login") else 401),
        ):
            return vup.web(mock.Mock(args=mock.Mock(web_url="https://dash.example.org")))

    def test_a_certificate_near_its_end_still_serves_people(self):
        # 2026-12-27: "a command people use does not work" while every page answered.
        self.assertIn("certificate valid 4 days", self.web(4))
        self.assertIn("certificate valid 0 days", self.web(0))
        # One that has ended the handshake refuses: test_what_a_step_did_not_expect_is_its_failure.
        self.assertEqual(vup.tls_context("https://dash.example.org").verify_mode, ssl.CERT_REQUIRED)

    def test_every_local_step_says_what_people_cannot_use(self):
        for step in (s for s in vup.STEPS.values() if s.tier == "local"):
            with self.subTest(step=step.name):
                self.assertRegex(step.what, r"^[A-Za-z][^.:{}]{1,40}$")
        with self.assertRaisesRegex(ValueError, "does not say what people cannot use"):
            vup.step("nameless", "local")(lambda ctx: None)

    def test_what_a_step_did_not_expect_is_its_failure(self):
        def broken(ctx):
            raise ssl.SSLCertVerificationError("certificate has expired")

        ctx = mock.Mock(results={})
        ctx.passed = lambda name: False
        step = mock.Mock(needs=[], func=broken, tier="local")
        step.name = "web"
        vup.run_step(ctx, step)
        self.assertEqual(ctx.results["web"]["status"], "fail")
        self.assertIn("certificate has expired", ctx.results["web"]["reason"])


class SshCommand(unittest.TestCase):
    """env_ssh_command with a fake ssh (a script on PATH answering as sshd would, after the
    login shell's startup files ran): every promised variable and nothing printed beside
    the command's output passes; a byte more or a variable missing fails; no ssh without a
    password skips; an operator skips."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.profile = self.dir / "z10.sh"
        self.profile.write_text('[ -n "${A:-}" ] || export A=1\n')
        self.lmod = self.dir / "z00_lmod.sh"

    def run_step(self, startup, rc=0, operator=False):
        ssh = self.dir / "ssh"
        # sshd runs the command (the last argument) with the user's shell after its startup files.
        ssh.write_text(
            f'#!/bin/sh\n{startup}\nfor a; do last=$a; done\nexec env -i A="${{A:-}}" sh -c "$last"; exit {rc}\n'
        )
        if rc:
            ssh.write_text(f"#!/bin/sh\necho 'Permission denied (publickey).' >&2\nexit {rc}\n")
        ssh.chmod(0o755)
        ctx = vup.Context(args("--operator" if operator else "--no-operator"), self.dir)
        with (
            mock.patch.object(vup, "PROFILE", self.profile),
            mock.patch.object(vup, "LMOD_INIT", self.lmod),
            mock.patch.dict(os.environ, {"PATH": f"{self.dir}:{os.environ['PATH']}"}),
        ):
            try:
                return "pass", vup.env_ssh_command(ctx)
            except vup.Skip as e:
                return "skip", str(e)
            except vup.Fail as e:
                return "fail", str(e)

    def test_the_environment_and_nothing_else_passes(self):
        self.assertEqual(self.run_step("export A=1")[0], "pass")

    def test_a_byte_from_a_startup_file_fails(self):
        status, why = self.run_step("export A=1; echo noise")
        self.assertEqual(status, "fail")
        self.assertIn("6 characters", why)
        self.assertEqual(self.run_step("export A=1; echo noise >&2")[0], "fail")

    def test_a_missing_variable_fails(self):
        self.assertEqual(self.run_step(":"), ("fail", "unset: A"))

    def test_module_missing_fails_where_lmod_is(self):
        self.lmod.write_text("")
        self.assertEqual(self.run_step("export A=1"), ("fail", "`module` is not defined"))

    def test_no_ssh_without_a_password_skips(self):
        self.assertEqual(self.run_step("", rc=255)[0], "skip")

    def test_an_operator_skips(self):
        self.assertEqual(self.run_step("export A=1", operator=True)[0], "skip")


if __name__ == "__main__":
    unittest.main()
