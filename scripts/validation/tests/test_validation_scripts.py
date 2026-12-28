"""Unit tests for the validation script parsers (standard library only).

Run with: python3 -m unittest discover scripts/validation/tests
"""

import contextlib
import http.server
import importlib.util
import io
import json
import os
import re
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SCRIPTS_DIR)  # their shared modules (role_defaults), as when run as scripts


def load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(SCRIPTS_DIR, name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


validate_slurm = load("validate_slurm")
validate_k8s = load("validate_k8s")
deepops_doctor = load("deepops_doctor")
validate_runai = load("validate_runai")


def node(name, state, gres=""):
    """A node record as scontrol --json gives it, the fields validate_slurm reads."""
    return {"name": name, "state": state, "gres": gres}


class TestSlurmNodes(unittest.TestCase):
    def test_a_healthy_cluster_is_all_available(self):
        nodes = [node("n1", ["IDLE"]), node("n2", ["MIXED"]), node("n3", ["ALLOCATED"])]
        _, states, unavailable = validate_slurm.summarize_nodes(nodes)
        self.assertEqual(unavailable, [])
        self.assertEqual(states, {"idle": 1, "mixed": 1, "allocated": 1})

    def test_a_node_no_job_can_start_on_is_unavailable(self):
        # The cluster tools' one definition (cluster_tools.vocab.node_schedulable):
        # down, not responding, drained, draining or in maintenance is out; powered
        # down (Slurm powers it up for a job) and reserved are in.
        nodes = [
            node("n1", ["IDLE", "NOT_RESPONDING"]),
            node("n2", ["DOWN"]),
            node("n3", ["MIXED", "DRAIN"]),
            node("n4", ["IDLE", "POWERED_DOWN"]),
            node("n5", ["IDLE", "RESERVED"]),
            node("n6", ["IDLE", "MAINTENANCE", "RESERVED"]),
        ]
        _, states, unavailable = validate_slurm.summarize_nodes(nodes)
        self.assertEqual(unavailable, ["n1", "n2", "n3", "n6"])
        self.assertEqual(states["mixed+drain"], 1)

    def test_details_are_sorted_with_each_nodes_gpus(self):
        nodes = [node("node-b", ["DOWN"], "gpu:h100:8(S:0-1)"), node("node-a", ["IDLE"], "gpu:2,gpu:t4:1")]
        details, _, _ = validate_slurm.summarize_nodes(nodes)
        self.assertEqual(
            details,
            [
                {"name": "node-a", "state": "idle", "gpus_configured": 3},
                {"name": "node-b", "state": "down", "gpus_configured": 8},
            ],
        )

    def test_the_fixture_of_every_slurm_release_reads(self):
        # The same replies the cluster tools are tested on, one per Slurm release.
        root = os.path.dirname(os.path.dirname(SCRIPTS_DIR))
        fixtures = os.path.join(root, "tests", "cluster-tools", "fixtures")
        releases = sorted(
            d for d in os.listdir(fixtures) if os.path.isfile(os.path.join(fixtures, d, "nodes.json"))
        )
        self.assertTrue(releases)
        for release in releases:
            with self.subTest(release=release), open(os.path.join(fixtures, release, "nodes.json")) as f:
                nodes = validate_slurm.slurm.check("nodes", json.load(f))["nodes"]
                details, states, _ = validate_slurm.summarize_nodes(nodes)
                self.assertEqual(len(details), len(nodes))
                self.assertEqual(sum(states.values()), len(nodes))


class TestK8sSmokeAskedFor(unittest.TestCase):
    def test_one_that_could_not_run_is_no_pass(self):
        # --allow-no-gpus --cuda-smoke on a cluster without GPUs said ok: true, unrun.
        node = {"metadata": {"name": "n"}, "status": {"conditions": [{"type": "Ready", "status": "True"}]}}

        def run(argv, **_):
            return 0, json.dumps({"items": [node] if "nodes" in argv else []}), ""

        for argv, ok in ((["--allow-no-gpus"], True), (["--allow-no-gpus", "--cuda-smoke"], False)):
            out = io.StringIO()
            with (
                self.subTest(argv=argv),
                mock.patch.object(validate_k8s, "run", run),
                mock.patch.object(validate_k8s.shutil, "which", return_value="kubectl"),
                mock.patch.object(sys, "argv", ["validate_k8s", "--json", *argv]),
                contextlib.redirect_stdout(out),
            ):
                self.assertEqual(validate_k8s.main(), 0 if ok else 1)
                said = json.loads(out.getvalue())
                self.assertEqual((said["ok"], said["cuda_smoke_ran"]), (ok, False))
                # What nobody looked at is said: without a GPU ok is of the cluster alone.
                self.assertEqual(len(said["not_judged"]), 3)
                self.assertIn("no node offers a GPU", said["not_judged"][0])

    def test_with_a_gpu_and_its_smoke_pod_nothing_is_left(self):
        seen = {"api_reachable": True, "gpus_allocatable": 8, "cuda_smoke_ran": True, "registry_ran": True}
        self.assertEqual(validate_k8s.not_judged(seen), [])


class TestK8sRegistry(unittest.TestCase):
    """--registry pushes an image, pulls it back and deletes it, against a registry that keeps
    what it is given (the distribution API's few calls)."""

    def registry(self, spoil=False, refuse="", by_a_node=None):
        kept, asked = {}, []

        class Registry(http.server.BaseHTTPRequestHandler):
            def answer(self, code, body=b"", **headers):
                self.send_response(code)
                for name, value in {"Content-Length": len(body), **headers}.items():
                    self.send_header(name, str(value))
                self.end_headers()
                self.wfile.write(body)

            def handle_any(self):
                asked.append(self.command)
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                path, _, query = self.path.partition("?")
                if self.command == refuse:
                    self.answer(405)
                elif self.command == "POST":
                    self.answer(202, Location=path + "one?_state=s")
                elif self.command == "PUT":
                    kept[query.rpartition("digest=")[2] or "manifest"] = body
                    self.answer(201)
                elif self.command == "DELETE":
                    self.answer(202)
                elif path == "/v2/":
                    self.answer(200)
                else:
                    body = kept["manifest" if "/manifests/" in path else path.rpartition("/")[2]]
                    self.answer(200, body + b" " if spoil else body)

            do_GET = do_POST = do_PUT = do_DELETE = handle_any

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Registry)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return validate_k8s.registry_round("127.0.0.1:%d" % server.server_port, by_a_node), asked

    def test_what_was_pushed_comes_back_and_goes(self):
        wrong, asked = self.registry()
        self.assertEqual(wrong, "")
        self.assertEqual(asked, ["GET", "POST", "PUT", "POST", "PUT", "PUT", "GET", "GET", "DELETE"])

    def node_says(self, *events):
        """pulled_by_a_node's word, kubectl answering with EVENTS; what kubectl was asked."""
        asked = []

        def run(argv, input=None, timeout=60):
            asked.append((argv, input))
            return 0, json.dumps({"items": [dict(zip(("reason", "message"), e)) for e in events]}), ""

        with (
            mock.patch.object(validate_k8s, "run", run),
            mock.patch.object(validate_k8s.time, "sleep", lambda _: None),
        ):
            return validate_k8s.pulled_by_a_node("registry.local:31500", "t1", timeout=0.2), asked

    def test_a_node_pulls_it_by_the_name_people_use(self):
        wrong, asked = self.node_says(
            ("Pulling", "x"), ("Pulled", "Successfully pulled image"), ("Failed", "no program")
        )
        self.assertEqual(wrong, "")
        (pod,) = [json.loads(given) for _, given in asked if given]
        (container,) = pod["spec"]["containers"]
        self.assertEqual(container["image"], "registry.local:31500/deepops-validate/push:t1")
        self.assertEqual(container["imagePullPolicy"], "Always")
        self.assertIn("delete", asked[-1][0], "the namespace goes")

    def test_a_node_that_cannot_says_why(self):
        self.assertIn("not found", self.node_says(("Failed", "Failed to pull image: not found"))[0])
        self.assertIn("no word", self.node_says()[0])

    def test_the_nodes_word_is_the_rounds(self):
        self.assertEqual(self.registry(by_a_node=lambda tag: "no: " + tag[0])[0], "no: t")

    def test_each_failure_is_named(self):
        self.assertIn("not what was pushed", self.registry(spoil=True)[0])
        self.assertIn("could not push a layer", self.registry(refuse="POST")[0])
        self.assertIn("could not delete the image", self.registry(refuse="DELETE")[0])
        self.assertIn("could not reach it", validate_k8s.registry_round("127.0.0.1:1"))


class TestK8sParsers(unittest.TestCase):
    def test_summarize_nodes(self):
        doc = {
            "items": [
                {
                    "metadata": {"name": "node-a"},
                    "status": {
                        "conditions": [{"type": "Ready", "status": "True"}],
                        "allocatable": {"nvidia.com/gpu": "8"},
                    },
                },
                {
                    "metadata": {"name": "node-b"},
                    "status": {
                        "conditions": [{"type": "Ready", "status": "False"}],
                        "allocatable": {},
                    },
                },
            ]
        }
        total, ready, gpus, nodes = validate_k8s.summarize_nodes(doc)
        self.assertEqual((total, ready, gpus), (2, 1, 8))
        self.assertEqual(
            nodes,
            [
                {"name": "node-a", "ready": True, "gpus_allocatable": 8},
                {"name": "node-b", "ready": False, "gpus_allocatable": 0},
            ],
        )

    def test_summarize_nodes_details_are_sorted_and_malformed_gpus_are_zero(self):
        doc = {
            "items": [
                {
                    "metadata": {"name": "node-b"},
                    "status": {
                        "conditions": [{"type": "Ready", "status": "False"}],
                        "allocatable": {"nvidia.com/gpu": None},
                    },
                },
                {
                    "metadata": {"name": "node-a"},
                    "status": {
                        "conditions": [{"type": "Ready", "status": "True"}],
                        "allocatable": {"nvidia.com/gpu": "not-a-count"},
                    },
                },
                {
                    "metadata": {"name": "node-c"},
                    "status": {
                        "conditions": [{"type": "Ready", "status": "True"}],
                        "allocatable": {"nvidia.com/gpu": "4"},
                    },
                },
            ]
        }
        total, ready, gpus, nodes = validate_k8s.summarize_nodes(doc)
        self.assertEqual((total, ready, gpus), (3, 2, 4))
        self.assertEqual(
            nodes,
            [
                {"name": "node-a", "ready": True, "gpus_allocatable": 0},
                {"name": "node-b", "ready": False, "gpus_allocatable": 0},
                {"name": "node-c", "ready": True, "gpus_allocatable": 4},
            ],
        )

    def test_parse_gpu_count_rejects_other_malformed_values(self):
        for value in (True, -1, "-2", 1.5, [], {}):
            with self.subTest(value=value):
                self.assertEqual(validate_k8s.parse_gpu_count(value), 0)

    def test_summarize_gpu_pods(self):
        doc = {
            "items": [
                {
                    "status": {
                        "phase": "Running",
                        "containerStatuses": [{"ready": True}],
                    }
                },
                {
                    "status": {
                        "phase": "Running",
                        "containerStatuses": [{"ready": False}],
                    }
                },
                {"status": {"phase": "Succeeded"}},
                {"status": {"phase": "Pending"}},
            ]
        }
        total, ready = validate_k8s.summarize_gpu_pods(doc)
        self.assertEqual((total, ready), (4, 2))

    def test_smoke_pod_manifest_requests_one_gpu(self):
        pod = validate_k8s.smoke_pod_manifest("example/image:tag")
        limits = pod["spec"]["containers"][0]["resources"]["limits"]
        self.assertEqual(limits["nvidia.com/gpu"], 1)


class TestDoctorParsers(unittest.TestCase):
    def test_count_inventory_hosts(self):
        doc = {
            "_meta": {"hostvars": {"n1": {}, "n2": {}}},
            "all": {"children": ["slurm-master"]},
            "slurm-master": {"hosts": ["n1"]},
            "slurm-node": {"hosts": ["n2"]},
        }
        hosts, groups = deepops_doctor.count_inventory_hosts(doc)
        self.assertEqual(hosts, 2)
        self.assertIn("slurm-node", groups)

    def test_count_gpu_hosts(self):
        results = {
            "n1": {"stdout": '{"count": 8, "device_ids": []}'},
            "n2": {"stdout": '{"count": 0, "device_ids": []}'},
            "n3": {"stdout": "lspci not installed"},
            "n4": {"stdout": "[]"},
            "n5": {"unreachable": True},
        }
        self.assertEqual(deepops_doctor.count_gpu_hosts(results), 1)
        self.assertTrue(deepops_doctor.GPUS_FACT.is_file())

    def test_count_positive_stdout_hosts(self):
        results = {"n1": {"stdout": "2"}, "n2": {"stdout": "0"}, "n3": {"stdout": "not-a-number"}, "n4": {}}
        self.assertEqual(deepops_doctor.count_positive_stdout_hosts(results), 1)

    def test_reached_hosts(self):
        results = {"n1": {"ping": "pong"}, "n2": {"unreachable": True}, "n3": {"failed": True}}
        self.assertEqual(deepops_doctor.reached(results), ["n1"])


class TestDoctorLocalChecks(unittest.TestCase):
    """What a new administrator's first run stops on, said before a playbook stops on it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_the_vault_password_file_ansible_needs_to_start(self):
        (self.root / "ansible.cfg").write_text(
            "[defaults]\nvault_password_file = ./config/.vault-pass\n[ssh_connection]\ncontrol_path = %%r\n"
        )
        found = deepops_doctor.vault_password_file(str(self.root), {})
        self.assertEqual(os.path.normpath(found), str(self.root / "config/.vault-pass"))
        other = {"ANSIBLE_VAULT_PASSWORD_FILE": "/x/pass"}
        self.assertEqual(deepops_doctor.vault_password_file(str(self.root), other), "/x/pass")
        (self.root / "ansible.cfg").write_text("[defaults]\n")
        self.assertEqual(deepops_doctor.vault_password_file(str(self.root), {}), "")

    def test_ansible_in_the_environment_but_on_no_path(self):
        self.assertIn("setup.sh", deepops_doctor.missing_ansible(str(self.root)))
        (self.root / ".venv/bin").mkdir(parents=True)
        (self.root / ".venv/bin/ansible").touch()
        self.assertIn("uv run python", deepops_doctor.missing_ansible(str(self.root)))

    def test_a_kubespray_left_at_the_commit_before_a_bump(self):
        self.assertFalse(deepops_doctor.kubespray(str(self.root))[0])
        (self.root / "submodules/kubespray").mkdir(parents=True)
        (self.root / "submodules/kubespray/cluster.yml").touch()
        for said, ok in (
            (" 1111 submodules/kubespray (v1)", True),
            ("+1111 submodules/kubespray (v1)", False),
        ):
            with mock.patch.object(deepops_doctor, "run", return_value=(0, said, "")):
                self.assertEqual(deepops_doctor.kubespray(str(self.root))[0], ok, said)
        with mock.patch.object(deepops_doctor, "run", return_value=(128, "", "not a git repository")):
            self.assertTrue(deepops_doctor.kubespray(str(self.root))[0], "an exported tree has no git")

    def test_a_look_is_not_recorded(self):
        """The recorder's lines stood before Ansible's JSON on a machine without the run
        history's server, as every one is before its first deploy: no answer could be read."""
        seen = {}

        def run(argv, env=None, **_):
            seen.update(env)
            return 0, '{"plays": [{"tasks": [{"hosts": {"n1": {}}}]}]}', ""

        with mock.patch.object(deepops_doctor, "run", run):
            self.assertEqual(deepops_doctor.ad_hoc("inventory", "ping"), (0, {"n1": {}}))
        self.assertEqual(os.listdir(seen["ANSIBLE_CALLBACK_PLUGINS"]), [], "a callback plugin is loaded")

    def test_every_failure_is_listed_and_no_host_answering_is_one(self):
        (self.root / "playbooks").mkdir()
        (self.root / "config").mkdir()
        (self.root / "config/inventory").write_text("n1\n")
        (self.root / "ansible.cfg").write_text("[defaults]\nvault_password_file = ./config/.vault-pass\n")
        inventory = json.dumps({"all": {"hosts": ["n1"]}})

        def run(argv, **_):
            return (0, inventory if argv[0] == "ansible-inventory" else "ansible 2", "")

        out = io.StringIO()
        with (
            mock.patch.object(deepops_doctor, "run", run),
            mock.patch.object(deepops_doctor.os, "getcwd", return_value=str(self.root)),
            mock.patch.dict(os.environ, {"DEEPOPS_CONFIG_DIR": str(self.root / "config")}),
            mock.patch.object(sys, "argv", ["doctor", "--json", "--remote"]),
            contextlib.redirect_stdout(out),
        ):
            os.environ.pop("ANSIBLE_VAULT_PASSWORD_FILE", None)
            self.assertEqual(deepops_doctor.main(), 1)
        said = json.loads(out.getvalue())
        failed = {f.split(":")[0] for f in said["failures"]}
        self.assertEqual(failed, {c["name"] for c in said["checks"] if not c["ok"]})
        # An answer Ansible's exit code calls a success, with no host in it, reaches none.
        self.assertLessEqual({"vault_password_file", "hosts_reachable"}, failed)


class TestRunDecodes(unittest.TestCase):
    def test_undecodable_output_is_replaced_not_raised(self):
        # A command printing bytes that are not UTF-8 must not turn --json into a traceback.
        cmd = [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'ok \\xff')"]
        for module in (validate_slurm, validate_k8s, deepops_doctor, validate_runai):
            with self.subTest(module=module.__name__):
                rc, out, _ = module.run(cmd)
                self.assertEqual((rc, out), (0, "ok \ufffd"))


class TestSlurmGpuJob(unittest.TestCase):
    NODES = [
        node("n1", ["IDLE"], "gpu:a100:4(S:0-1)"),
        node("n2", ["IDLE"], "gpu:h100:8"),
        node("n3", ["IDLE"], "gpu:h100:8"),
        node("n4", ["IDLE"], "(null)"),
    ]

    def test_gpu_types_add_up_over_the_nodes(self):
        self.assertEqual(validate_slurm.gpu_types(self.NODES), {"a100": 4, "h100": 16})

    def test_the_type_with_the_most_gpus_is_picked(self):
        self.assertEqual(validate_slurm.pick_gpu_type(self.NODES), "h100")
        self.assertEqual(
            validate_slurm.pick_gpu_type([node("n1", ["IDLE"], "gpu:b:2"), node("n2", ["IDLE"], "gpu:a:2")]),
            "a",
        )
        self.assertEqual(validate_slurm.pick_gpu_type([node("n1", ["IDLE"], "gpu:4")]), "")

    def test_the_job_is_a_named_batch_job_on_one_node(self):
        cmd = validate_slurm.gpu_job_command("deepops-validate-1", "/home/u/out", "batch")
        self.assertEqual(cmd[:3], ["sbatch", "--wait", "--parsable"])
        for arg in (
            "--job-name=deepops-validate-1",
            "--output=/home/u/out",
            "--chdir=/home/u",
            "--nodes=1",
            "--partition=batch",
        ):
            self.assertIn(arg, cmd)
        self.assertEqual(cmd[-2], "--wrap")
        self.assertNotIn("--qos", " ".join(cmd))
        self.assertIn("--qos=team_a", validate_slurm.gpu_job_command("x", "o", "", "team_a"))
        self.assertIn("--reservation=maint", validate_slurm.gpu_job_command("x", "o", "", "", "maint"))

    def main(
        self,
        argv,
        job_rc,
        job_out="gpu=NVIDIA H100, 580.95\nprivate_tmp=1\nvulkan=1\negl=1",
        config="",
        login=(False, None),
        takes=(1,),
        nodes=None,
        env=None,
        uid=1000,
    ):
        """validate_slurm.main() by UID against a fake Slurm: --test-only takes a job of the
        GPU counts TAKES, and the job writes JOB_OUT to its --output (srun: to stdout) and
        ends with JOB_RC (124: sbatch --wait ran out of time)."""
        calls = []

        def fake_run(cmd, timeout=60):
            calls.append(cmd)
            if cmd[1] == "--test-only":
                gres = next(a for a in cmd if a.startswith("--gres="))
                if int(gres.rsplit(":", 1)[1]) in takes:
                    return (
                        0,
                        "",
                        "sbatch: Job 7 to start at 2026-12-15T07:49:52 using 96 processors on nodes n2",
                    )
                return (
                    1,
                    "",
                    "sbatch: error: 1 GPUs per node is not taken. Partition x8 takes 8 GPUs per node.",
                )
            if cmd[0] == "srun":
                return job_rc, job_out, ""
            if cmd[0] == "sbatch":
                if job_rc == 124:
                    return 124, "", "timeout after 1s"
                out = next(a for a in cmd if a.startswith("--output="))[len("--output=") :]
                Path(out).write_text(job_out)
                return job_rc, "8\n", ""
            if cmd[:3] == ["scontrol", "show", "config"]:
                return 0, config, ""
            return 0, "", ""

        out = io.StringIO()
        with (
            tempfile.TemporaryDirectory() as home,
            mock.patch.object(validate_slurm, "run", fake_run),
            mock.patch.object(validate_slurm.slurm, "load", return_value={"nodes": nodes or self.NODES}),
            mock.patch.object(validate_slurm.shutil, "which", return_value="/usr/bin/scontrol"),
            mock.patch.object(validate_slurm, "login_private_tmp", return_value=login),
            mock.patch.object(validate_slurm.Path, "home", return_value=Path(home)),
            mock.patch.object(validate_slurm.os, "geteuid", return_value=uid),
            mock.patch.dict(os.environ, env or {}),
            mock.patch.object(sys, "argv", ["validate_slurm.py", "--json"] + argv),
            contextlib.redirect_stdout(out),
        ):
            rc = validate_slurm.main()
            self.assertEqual(list(Path(home).glob(".cache/deepops-validate/*")), [], "its output is removed")
        return rc, json.loads(out.getvalue()), calls

    def test_a_timed_out_job_is_cancelled_by_its_name(self):
        rc, result, calls = self.main(["--gpu-type", "a100"], job_rc=124)
        self.assertEqual(rc, 1)
        self.assertFalse(result["gpu_job_ok"])
        job = next(c for c in calls if c[:2] == ["sbatch", "--gres=gpu:a100:1"])
        name = next(a for a in job if a.startswith("--job-name="))[len("--job-name=") :]
        scancel = next(c for c in calls if c[0] == "scancel")
        self.assertEqual(scancel[:3], ["scancel", "--name", name])

    def test_a_job_that_ran_is_not_cancelled(self):
        rc, result, calls = self.main([], job_rc=0)
        self.assertEqual(rc, 0)
        self.assertTrue(result["gpu_job_ok"])
        self.assertTrue([c for c in calls if c[:3] == ["sbatch", "--gres=gpu:h100:1", "--wait"]])
        self.assertFalse([c for c in calls if c[0] == "scancel"])

    def test_gpus_in_use_are_no_fault_of_the_cluster(self):
        """2026-12-24: an upgrade ended failed because people held every GPU and the test
        job waited its whole bound. A job without a GPU then proves jobs run; the verdict
        passes only where the caller allows busy GPUs, and never where that job fails too
        or the wait had another reason."""

        def started(gpu, cpu):
            asked = []

            def run_started(run, argv, name, timeout, within, state):
                asked.append(argv)
                return gpu if any(a.startswith("--gres=") for a in argv) else cpu

            return asked, mock.patch.object(validate_slurm.slurm_job, "run_started", run_started)

        waits, ran = (1, "", "", "Resources"), (0, "", "", "")
        for uid in (0, 1000):
            asked, patch = started(waits, ran)
            with patch:
                rc, result, _ = self.main(["--allow-busy-gpus"], job_rc=0, uid=uid)
            self.assertEqual((rc, result["failures"], result["gpu_job_ok"]), (0, [], False))
            self.assertEqual((result["cpu_job_ok"], result["gpu_job_waiting"]), (True, "Resources"))
            self.assertEqual(asked[1][-1], "true")
            self.assertNotIn("nvidia-smi", " ".join(asked[1]))
        with started(waits, ran)[1]:
            rc, result, _ = self.main([], job_rc=0)
        self.assertEqual(rc, 1)
        self.assertIn("no GPU was free", result["failures"][0])
        for gpu, cpu in ((waits, (1, "", "refused", "")), ((1, "", "", "PartitionDown"), ran)):
            with started(gpu, cpu)[1]:
                rc, result, _ = self.main(["--allow-busy-gpus"], job_rc=0)
            self.assertEqual(rc, 1)
            self.assertEqual(len(result["failures"]), 1)

    def test_a_cluster_without_gpus_runs_a_job_without_one_where_the_caller_says_so(self):
        """2026-12-28: an upgrade of one ended failed, everything upgraded and no job run. Said by
        nobody it stays a failure (GPUs a cluster lost), and never is it a GPU job that ran."""
        cpu = [node("n1", ["IDLE"], ""), node("n2", ["IDLE"], "")]
        for uid, submits in ((0, "srun"), (1000, "sbatch")):
            rc, result, calls = self.main(["--allow-no-gpus"], job_rc=0, nodes=cpu, uid=uid)
            self.assertEqual((rc, result["failures"], result["cpu_job_ok"]), (0, [], True))
            self.assertEqual(
                (result["no_gpus"], result["gpu_job_ran"], result["gpu_job_ok"]), (True, False, False)
            )
            jobs = [c for c in calls if c[0] in ("srun", "sbatch")]
            self.assertEqual([(c[0], c[-1]) for c in jobs], [(submits, "true")])
            self.assertNotIn("--gres", " ".join(jobs[0]))
        rc, result, _ = self.main(["--allow-no-gpus"], job_rc=1, nodes=cpu, uid=0)
        self.assertEqual((rc, result["cpu_job_ok"]), (1, False))
        self.assertIn("the test job without a GPU failed", result["failures"][0])
        rc, result, calls = self.main([], job_rc=0, nodes=cpu)
        self.assertEqual((rc, result["no_gpus"], result["cpu_job_ok"]), (1, True, None))
        self.assertIn("no GPUs", result["failures"][0])
        self.assertFalse([c for c in calls if c[0] in ("srun", "sbatch")])
        rc, result, _ = self.main(["--allow-no-gpus"], job_rc=0)
        self.assertEqual(
            (rc, result["no_gpus"], result["gpu_job_ok"]), (0, False, True), "GPUs there are tested"
        )

    def test_roots_job_needs_no_home_the_nodes_share(self):
        """2026-12-24: slurm-upgrade.yml runs this as root on the controller; the job ran on
        another node, wrote its output into that node's /root and was called failed."""
        rc, result, calls = self.main([], job_rc=0, uid=0)
        self.assertEqual((rc, result["failures"]), (0, []))
        job = next(c for c in calls if c[:2] == ["srun", "--gres=gpu:h100:1"])
        self.assertIn("--chdir=/", job)
        self.assertFalse([a for c in calls for a in c if a.startswith("--output=")])
        self.assertFalse([c for c in calls if c[0] == "sbatch"])

    def test_a_job_whose_output_never_came_is_not_called_failed(self):
        rc, result, _ = self.main([], job_rc=0, job_out="")
        self.assertEqual(rc, 1)
        self.assertEqual(result["failures"], ["the GPU test job ran, but reported no GPU: 8"])

    def test_the_job_takes_a_gpu_count_the_site_takes(self):
        """2026-12-15: a site taking only whole nodes and halves (4 or 8 GPUs) refused the
        one-GPU test job."""
        eight = "\n".join(["gpu=NVIDIA H100, 580.95"] * 4 + ["private_tmp=1", "vulkan=1", "egl=1"])
        rc, result, calls = self.main([], job_rc=0, takes=(4, 8), job_out=eight)
        self.assertEqual((rc, result["gpus_in_job"], result["gpus_visible_in_job"]), (0, 4, 4))
        asked = [
            next(a for a in c if a.startswith("--gres=")) for c in calls if c[:2] == ["sbatch", "--test-only"]
        ]
        self.assertEqual(asked, ["--gres=gpu:h100:%d" % n for n in (1, 2, 3, 4)])
        rc, result, _ = self.main([], job_rc=0, takes=(4,))
        self.assertEqual(rc, 1)
        self.assertIn("saw 1 GPUs of the 4", " ".join(result["failures"]))
        rc, result, calls = self.main([], job_rc=0, takes=())
        self.assertEqual(rc, 1)
        self.assertIn("Slurm takes no GPU test job of 1 to 8 h100 GPUs", " ".join(result["failures"]))
        self.assertFalse([c for c in calls if c[:2] == ["sbatch", "--gres=gpu:h100:1"]])

    def test_a_reservation_s_maintenance_nodes_are_available_to_it(self):
        nodes = [dict(node("n2", ["IDLE", "RESERVED", "MAINTENANCE"], "gpu:h100:8"), reservation="maint")]
        rc, result, _ = self.main([], job_rc=0, nodes=nodes)
        self.assertEqual((rc, result["nodes_unavailable"]), (1, 1))
        for argv, env in ((["--reservation", "maint"], {}), ([], {"SLURM_RESERVATION": "maint"})):
            with self.subTest(argv=argv, env=env):
                rc, result, calls = self.main(argv, job_rc=0, nodes=nodes, env=env)
                self.assertEqual((rc, result["nodes_unavailable"], result["reservation"]), (0, 0, "maint"))
                self.assertIn(
                    "--reservation=maint", next(c for c in calls if c[:2] == ["sbatch", "--gres=gpu:h100:1"])
                )
        other = [dict(nodes[0], reservation="other")]
        self.assertEqual(
            self.main(["--reservation", "maint"], job_rc=0, nodes=other)[1]["nodes_unavailable"], 1
        )
        drained = [dict(nodes[0], state=["IDLE", "DRAIN", "MAINTENANCE"])]
        self.assertEqual(
            self.main(["--reservation", "maint"], job_rc=0, nodes=drained)[1]["nodes_unavailable"], 1
        )

    def test_the_job_reports_whether_its_tmp_was_its_own(self):
        ns = "NamespaceType           = namespace/linux\n"
        rc, result, _ = self.main([], 0, config=ns)
        self.assertEqual((rc, result["private_tmp_expected"], result["private_tmp_in_job"]), (0, True, True))
        self.assertEqual(result["gpus_visible_in_job"], 1)
        rc, result, _ = self.main(
            [], 0, job_out="gpu=NVIDIA H100, 580.95\nprivate_tmp=0\nvulkan=1\negl=1", config=ns
        )
        self.assertEqual(rc, 1)
        self.assertIn("/tmp was not its own", " ".join(result["failures"]))
        rc, result, _ = self.main(
            [],
            0,
            job_out="gpu=NVIDIA H100, 580.95\nprivate_tmp=0\nvulkan=1\negl=1",
            config="NamespaceType = (null)\n",
        )
        self.assertEqual(
            (rc, result["private_tmp_expected"], result["private_tmp_in_job"]), (0, False, False)
        )

    def test_the_job_must_see_the_gpu_graphics_driver_unless_headless(self):
        # The R580 switch to the headless driver took GPU Vulkan from every node and
        # nothing noticed: rendering fell back to the CPU without an error.
        headless = "gpu=NVIDIA H100, 580.95\nprivate_tmp=1\nvulkan=0\negl=0"
        rc, result, _ = self.main([], 0, job_out=headless)
        self.assertEqual((rc, result["graphics_expected"], result["graphics_in_job"]), (1, True, False))
        self.assertIn("no NVIDIA Vulkan driver", " ".join(result["failures"]))
        rc, result, _ = self.main(["--headless"], 0, job_out=headless)
        self.assertEqual((rc, result["graphics_expected"]), (0, False))
        rc, result, _ = self.main([], 0, job_out="gpu=NVIDIA H100, 580.95\nprivate_tmp=1\nvulkan=1\negl=0")
        self.assertEqual((rc, result["graphics_in_job"]), (1, False), "Vulkan without EGL is not enough")
        self.assertEqual(self.main([], 0)[1]["gpus_visible_in_job"], 1, "probe lines are not GPUs")
        noisy = "slurmstepd: error: couldn't chdir\ngpu=NVIDIA H100, 580.95\nprivate_tmp=1\nvulkan=1\negl=1"
        self.assertEqual(self.main([], 0, job_out=noisy)[1]["gpus_visible_in_job"], 1, "nor are Slurm's")

    def test_a_login_whose_tmp_should_be_its_own_and_is_not_fails(self):
        self.assertEqual(self.main([], 0, login=(True, True))[0], 0)
        rc, result, _ = self.main([], 0, login=(True, False))
        self.assertEqual(
            (rc, result["private_tmp_login_expected"], result["private_tmp_in_login"]), (1, True, False)
        )
        self.assertIn("this login's /tmp is the shared one", " ".join(result["failures"]))

    def test_the_job_checks_its_tmp_after_its_gpus(self):
        script = validate_slurm.gpu_job_command("x", "o")[-1]
        self.assertTrue(script.startswith("gpus=$(nvidia-smi "))
        self.assertIn("findmnt -n -o FSROOT --mountpoint /tmp", script)
        self.assertIn('"/$SLURM_JOB_ID/"', script)
        for key in validate_slurm.PROBES:
            self.assertIn('printf "%s=%%s' % key, script)


class TestValidatorsStartProcessesOneWay(unittest.TestCase):
    """A validator's one-shot command goes through cluster_tools.proc (bounded, its whole
    session killed on a timeout, undecodable bytes replaced, never raising): six copies of
    a run() helper had drifted, one without errors="replace" and one without a timeout
    message. Popen stays for what must outlive a call (a port-forward, a stream)."""

    def test_no_validator_runs_a_command_itself(self):
        one_shot = re.compile(
            r"\bsubprocess\.(run|call|check_call|check_output|getoutput|getstatusoutput)\b|\bos\.(system|popen)\b"
        )
        offenders = [
            f"{name}:{n}"
            for name in sorted(os.listdir(SCRIPTS_DIR))
            if name.endswith(".py")
            for n, line in enumerate(Path(SCRIPTS_DIR, name).read_text().splitlines(), 1)
            if one_shot.search(line)
        ]
        self.assertEqual(offenders, [], "run commands with cluster_tools.proc (outcome or run)")


class TestLoginPrivateTmp(unittest.TestCase):
    """pam_namespace's settings and this session's mounts, as roles/login_private_dirs
    leaves them on a login node."""

    MOUNTS = "22 1 8:2 / / rw,relatime shared:1 - ext4 /dev/sda2 rw\n"
    OWN = MOUNTS + "530 22 8:2 /tmp-inst/alice /tmp rw,relatime master:1 - ext4 /dev/sda2 rw\n"

    def check(self, conf, mounts, user="alice"):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp)
            (settings / "namespace.d").mkdir()
            (settings / "namespace.conf").write_text(
                "# the distribution's, all commented\n#/tmp /tmp-inst/ level root,adm\n"
            )
            (settings / "namespace.d" / "deepops.conf").write_text(conf)
            (settings / "mountinfo").write_text(mounts)
            return validate_slurm.login_private_tmp(user, settings, settings / "mountinfo")

    def test_a_login_with_its_own_tmp(self):
        conf = "/tmp  /tmp-inst/  user  root,slurm\n/var/tmp  /var/tmp-inst/  user  root,slurm\n"
        self.assertEqual(self.check(conf, self.OWN), (True, True))
        self.assertEqual(self.check(conf, self.MOUNTS), (True, False), "the shared /tmp")
        self.assertEqual(self.check(conf, self.OWN, user="bob"), (True, False), "someone else's")

    def test_an_instance_on_a_filesystem_of_its_own(self):
        """The mount's root is relative to its filesystem (here one mounted at /data)."""
        data = self.MOUNTS + "40 22 8:3 / /data rw - xfs /dev/sdb1 rw\n"
        conf = "/tmp /data/tmp-inst/ user root\n"
        self.assertEqual(
            self.check(conf, data + "530 22 8:3 /tmp-inst/alice /tmp rw - xfs /dev/sdb1 rw\n"), (True, True)
        )
        self.assertEqual(
            self.check(conf, data + "530 22 8:3 /alice /tmp rw - xfs /dev/sdb1 rw\n"), (True, False)
        )
        self.assertEqual(
            self.check(conf, data + "530 22 8:2 /tmp-inst/alice /tmp rw - ext4 /dev/sda2 rw\n"), (True, False)
        )

    def test_who_keeps_the_shared_tmp(self):
        self.assertEqual(self.check("/tmp /tmp-inst/ user root,alice\n", self.MOUNTS), (False, None))
        self.assertEqual(
            self.check("/tmp /tmp-inst/ user ~bob\n", self.MOUNTS), (False, None), "~: only those listed"
        )
        self.assertEqual(self.check("/tmp /tmp-inst/ user ~bob,alice\n", self.OWN), (True, True))
        self.assertEqual(self.check("/tmp /tmp-inst/ user\n", self.OWN), (True, True), "no list: everyone")

    def test_no_setting_for_tmp_expects_nothing(self):
        self.assertEqual(self.check("/var/tmp /var/tmp-inst/ user root\n", self.OWN), (False, None))
        self.assertEqual(
            self.check("/tmp /tmp-inst/ level root\n", self.OWN), (False, None), "SELinux levels"
        )


if __name__ == "__main__":
    unittest.main()
