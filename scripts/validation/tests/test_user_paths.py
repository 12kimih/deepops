"""validate_user_paths.py: its safety properties and the logic of its steps, with fakes.

Fixtures (scripts/validation/tests/fixtures/user-paths): nodes.json and jobs_detail.json
are pruned real captures of `scontrol --json show nodes` and `scontrol -d --json show
jobs` from a Slurm 26.05.6 cluster, with host, user, QoS, partition and GPU type names replaced
(standby is the preemptable QoS, team* the teams'). Partition lines, job outputs and
credentials files below are written for the tests (invented), in the format the real
commands print.
"""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import validate_user_paths as vup  # noqa: E402

FIXTURES = HERE / "fixtures" / "user-paths"
NODES = vup.slurm.parse("nodes", (FIXTURES / "nodes.json").read_text())["nodes"]
JOBS = vup.slurm.parse("jobs_detail", (FIXTURES / "jobs_detail.json").read_text())["jobs"]
# `scontrol show partition -o`, the fields the GPU job's size comes from (invented values).
PARTITIONS = "\n".join(
    f"PartitionName={p} AllowGroups=ALL State=UP JobDefaults=DefCpuPerGPU=10 DefMemPerCPU=5504 MaxMemPerNode=UNLIMITED"
    for p in ("a100-1", "a100-2", "h100-1", "h100-2")
)
DEFAULTS = vup.partition_defaults(PARTITIONS)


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


class Submitting(unittest.TestCase):
    def ctx(self):
        return vup.Context(args(), Path(tempfile.gettempdir()))

    def test_a_timed_out_job_is_cancelled_by_its_name(self):
        calls = []

        def fake(argv, timeout, env=None):
            calls.append(argv)
            return (124, "", "timeout") if argv[0] == "sbatch" else (0, "", "")

        with mock.patch.object(vup.proc, "outcome", fake):
            rc, _, _ = vup.submit(self.ctx(), ["sbatch", "--wait", "--job-name=n1", "x"], "n1", 5, {})
        self.assertEqual(rc, 124)
        self.assertEqual(calls[-1][:3], ["scancel", "--name", "n1"])

    def test_an_interrupted_wait_cancels_the_job(self):
        calls = []

        def fake(argv, timeout, env=None):
            calls.append(argv)
            if argv[0] == "sbatch":
                raise KeyboardInterrupt
            return 0, "", ""

        with mock.patch.object(vup.proc, "outcome", fake), self.assertRaises(KeyboardInterrupt):
            vup.submit(self.ctx(), ["sbatch", "--wait", "--job-name=n2", "x"], "n2", 5, {})
        self.assertEqual(calls[-1][:3], ["scancel", "--name", "n2"])

    def test_never_more_jobs_queued_than_stated(self):
        with self.assertRaises(ValueError):
            vup.submit(self.ctx(), ["sbatch"], "n", 5, {}, jobs=vup.MAX_QUEUED + 1)

    def test_the_cpu_tier_waits_pins_and_never_polls(self):
        ctx = vup.Context(args("--tiers", "job-cpu", "--qos", "smoke"), Path(tempfile.gettempdir()))
        submitted, ran = [], []
        work = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(work, ignore_errors=True))

        def outcome(argv, timeout, env=None):
            submitted.append(argv)
            return (0, "123", "") if argv[0] == "sbatch" else (0, "gone=1", "")

        def run(argv, timeout=60, env=None, input=None):
            ran.append(argv)
            if argv[0] == "sacct":
                return 0, "123|COMPLETED|0:0\n123.1|OUT_OF_MEMORY|0:125", ""
            if argv[0] == "sbatch":
                return 0, "7", ""
            if argv[0] == "seff":
                return 0, "Job ID: 123", ""
            return (1, "", "refused") if argv[0] == "ssh" else (0, "TmpFS = /var/spool/x", "")

        with (
            mock.patch.object(vup, "read_cluster", return_value=(NODES, JOBS)),
            mock.patch.object(vup, "work_dir", return_value=work),
            mock.patch.object(vup.proc, "outcome", outcome),
            mock.patch.object(ctx, "run", run),
        ):
            vup.tier_job_cpu(ctx)
        jobs = [a for a in submitted + ran if a[0] in ("sbatch", "srun")]
        self.assertTrue(jobs)
        for argv in jobs:
            self.assertIn("--qos=smoke", argv)
            if argv[0] == "sbatch":
                self.assertTrue({"--wait", "--hold"} & set(argv), argv)
            if "--hold" not in argv:
                self.assertTrue(any(a.startswith("--nodelist=") for a in argv), argv)
        self.assertFalse([a for a in submitted + ran if a[0] in ("squeue", "sq")])
        self.assertEqual(ctx.results["job_ssh_refused"]["status"], "pass")
        self.assertEqual(ctx.results["job_scancel"]["status"], "pass")
        self.assertEqual([a[:2] for a in ran if a[0] == "scancel"], [["scancel", "7"], ["scancel", "7"]])

    def test_the_cpu_tier_queues_nothing_without_a_node(self):
        ctx = vup.Context(args("--tiers", "job-cpu"), Path(tempfile.gettempdir()))
        busy = [dict(n, alloc_cpus=n["effective_cpus"]) for n in NODES]
        with (
            mock.patch.object(vup, "read_cluster", return_value=(busy, JOBS)),
            mock.patch.object(vup, "work_dir", return_value=Path(tempfile.gettempdir())),
            mock.patch.object(vup.proc, "outcome", side_effect=AssertionError("submitted")),
        ):
            vup.tier_job_cpu(ctx)
        self.assertEqual({r["status"] for r in ctx.results.values()}, {"skip"})


class NodeChoice(unittest.TestCase):
    """Where a smoke job may run: idle resources, or only jobs of the QoS the operator
    lets it displace; never a node where a job of another QoS could be chosen."""

    def test_an_idle_gpu_is_chosen(self):
        node, how = vup.choose_node(NODES, JOBS, None, None, "a100", 1, defaults=DEFAULTS)
        self.assertEqual(node, "node1")
        self.assertTrue(how.startswith("idle"))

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
        # node5: no idle a100, held by standby AND team jobs: Slurm could pick a team job
        with self.assertRaisesRegex(vup.Skip, "node5 busy, held by teama, teamc jobs"):
            vup.choose_node(
                NODES, JOBS, None, None, "a100", 1, may_preempt=["standby"], only=["node5"], defaults=DEFAULTS
            )

    def test_cpu_jobs_need_free_cpus_and_memory(self):
        node, how = vup.choose_node(NODES, JOBS, 4, 8192)
        self.assertEqual(node, "node1")
        with self.assertRaisesRegex(vup.Skip, "no node"):
            vup.choose_node(NODES, JOBS, 64, 8192)

    def test_an_unschedulable_node_is_never_chosen(self):
        drained = [dict(n, state=["IDLE", "DRAIN"]) if n["name"] == "node1" else n for n in NODES]
        node, _ = vup.choose_node(drained, JOBS, None, None, "a100", 1, defaults=DEFAULTS)
        self.assertEqual(node, "node3")

    def test_the_gpu_job_size_comes_from_the_partition_defaults(self):
        node1 = next(n for n in NODES if n["name"] == "node1")
        self.assertEqual(vup.gpu_need(node1, DEFAULTS), (10, 55040))

    def test_the_gpu_tier_submits_nothing_without_a_node(self):
        ctx = vup.Context(args("--gpu-type", "h100"), Path(tempfile.gettempdir()))
        runs = []

        def fake_run(argv, timeout=60, env=None, input=None):
            runs.append(argv)
            return (
                (0, PARTITIONS, "") if argv[:3] == ["scontrol", "show", "partition"] else (1, "", "refused")
            )

        with (
            mock.patch.object(vup, "read_cluster", return_value=(NODES, JOBS)),
            mock.patch.object(ctx, "run", fake_run),
        ):
            vup.tier_job_gpu(ctx)
        self.assertFalse([r for r in runs if r[0] in ("sbatch", "srun") and "--test-only" not in r])
        self.assertEqual(ctx.results["gpu_job"]["status"], "skip")


class GpuTier(unittest.TestCase):
    def test_one_job_one_gpu_pinned_after_the_test_only_rules(self):
        ctx = vup.Context(args("--gpu-type", "a100", "--qos", "smoke"), Path(tempfile.gettempdir()))
        submitted, ran = [], []
        work = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(work, ignore_errors=True))
        lua = work / "job_submit.lua"
        lua.write_text(SubmitRules.LUA)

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
            submitted.append(argv)
            envs.append(env)
            return 0, "321", ""

        with (
            mock.patch.object(vup, "read_cluster", return_value=(NODES, JOBS)),
            mock.patch.object(vup, "slurm_conf_dir", return_value=work),
            mock.patch.object(vup, "work_dir", return_value=work),
            mock.patch.object(vup.proc, "outcome", outcome),
            mock.patch.object(ctx, "run", run),
        ):
            vup.tier_policy_rules(ctx)
            vup.tier_job_gpu(ctx)
        self.assertEqual(len(submitted), 1)
        job = submitted[0]
        self.assertIn("--gres=gpu:a100:1", job)
        self.assertIn("--nodelist=node1", job)
        self.assertIn("--qos=smoke", job)
        self.assertIn("--wait", job)
        rules = {n: r["status"] for n, r in ctx.results.items() if n.startswith("gpu_rule_")}
        self.assertEqual(set(rules.values()), {"pass"}, rules)
        self.assertFalse([a for a in submitted if a[0] == "srun"], "every job is a batch job")
        self.assertIn("did not build", envs[0]["CUDA_BUILD"], "the program is built here, before the job")
        self.assertEqual(
            ctx.results["gpu_rule_interactive_qos"]["status"], "pass", "refused on the smoke QoS"
        )

    def test_the_cuda_run_passes_only_when_the_kernel_ran(self):
        ok = "driver 13000 runtime 13000\nno error 42"
        self.assertIn("kernel ran", vup.judge_cuda_run(ok, 0))
        ptx = "driver 13000 runtime 13050\nthe provided PTX was compiled with an unsupported toolchain. 0"
        with self.assertRaisesRegex(vup.Fail, "unsupported toolchain"):
            vup.judge_cuda_run(ptx, 1)
        with self.assertRaises(vup.Fail):
            vup.judge_cuda_run("build: the default module did not build it", 1)


class SubmitRules(unittest.TestCase):
    LUA = """local CPU_PARTITIONS        = "cpu-a,cpu-b"
local DEFAULT_GPU_TYPE      = "a100"
local STRICT_GPU_TYPE       = true
local GPU_JOBS_USE_DEFAULTS = true
local GPUS_PER_NODE         = { 1, 2, 4, 8 }
local INTERACTIVE_GPU_QOS   = "^team"
local SUBMIT_HOLDS_MAX_AGE  = 1800
"""

    def test_the_policy_block_reads(self):
        policy = vup.submit_policy(self.LUA)
        self.assertEqual(policy["GPUS_PER_NODE"], [1, 2, 4, 8])
        self.assertIs(policy["STRICT_GPU_TYPE"], True)
        self.assertEqual(policy["INTERACTIVE_GPU_QOS"], "^team")

    def test_cases_follow_the_policy(self):
        cases = {c[0]: c for c in vup.refusal_cases(vup.submit_policy(self.LUA), "a100", ["a100", "h100"])}
        self.assertFalse(cases["gpu_rule_baseline"][2])
        self.assertFalse(cases["gpu_rule_untyped"][2], "a default type stamps an untyped request")
        self.assertEqual(cases["gpu_rule_count"][1], ["sbatch", "--gres=gpu:a100:3"])
        self.assertTrue(cases["gpu_rule_memory"][2])
        self.assertTrue(cases["gpu_rule_two_types"][2])
        self.assertTrue(cases["gpu_rule_interactive_qos"][2])
        strict = vup.submit_policy(self.LUA.replace('"a100"', '""'))
        self.assertTrue({c[0]: c for c in vup.refusal_cases(strict, "a100", ["a100"])}["gpu_rule_untyped"][2])

    def test_lua_patterns(self):
        import re

        self.assertTrue(re.search(vup.lua_pattern("^team"), "teama"))
        self.assertFalse(re.search(vup.lua_pattern("^team"), "xteam"))
        self.assertTrue(re.search(vup.lua_pattern("^team%_%w+$"), "team_v"))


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

    def test_a_step_the_job_never_reached_fails(self):
        ctx = vup.Context(args(), Path(tempfile.gettempdir()))
        vup.judge_job_steps(ctx, [vup.STEPS["job_tmp"]], "@@begin job_tmp\nfstype=xfs\n", "sbatch")
        self.assertEqual(ctx.results["job_tmp"]["status"], "fail")

    def test_an_nfs_tmp_fails(self):
        judge = vup.STEPS["job_tmp"].func
        with self.assertRaises(vup.Fail):
            judge(None, "fstype=nfs4\nown=1\nwritable=1", 0)

    def test_the_gpu_allocation_is_the_partition_default(self):
        text = "AllocTRES=cpu=10,mem=55040M,node=1,billing=1,gres/gpu=1\nDefCpuPerGPU=10\nDefMemPerCPU=5504"
        self.assertIn("cpu=10", vup.judge_gpu_allocation(text, 0))
        with self.assertRaisesRegex(vup.Fail, "DefCpuPerGPU=8"):
            vup.judge_gpu_allocation(text.replace("DefCpuPerGPU=10", "DefCpuPerGPU=8"), 0)


class Facts(unittest.TestCase):
    def test_the_driver_cuda_bound_comes_from_the_repository_table(self):
        self.assertEqual(vup.cuda_release_for_driver(580), (13, 0))
        self.assertEqual(vup.cuda_release_for_driver(575), (12, 9))

    def test_promised_names_read_the_profile_the_role_writes(self):
        with tempfile.NamedTemporaryFile("w", suffix=".sh") as f:
            f.write('[ -n "${A:-}" ] || export A=1\nif x; then\n    B=$C\n    export C B\nfi\n')
            f.flush()
            self.assertEqual(vup.promised_names(Path(f.name)), ["A", "B", "C"])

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


if __name__ == "__main__":
    unittest.main()
