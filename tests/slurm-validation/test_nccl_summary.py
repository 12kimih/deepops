"""playbooks/slurm-cluster/slurm-validation.yml: the NCCL allreduce summary was echoed
through a shell (its quotes and $ the shell's) and its out-of-bounds count only printed,
"should be 0 otherwise FAIL": a run with wrong results passed. A run between nodes over
sockets, or without GPUDirect RDMA, passed too, at a fraction of the adapters' rate.
Ansible runs the playbook's own tasks on sample output."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

PLAYBOOK = ROOT / "playbooks/slurm-cluster/slurm-validation.yml"
NAMES = ['Extract "Out of bounds values" and "Avg bus bandwidth"', "Read the transport between nodes",
         "Print the results", "Require no out-of-bounds values", "Require RDMA between nodes"]  # fmt: skip
GOOD = """#  Rank  0 Group  0 Pid  1234 on node1 device  0 [0x07] NVIDIA "$(rm -rf ~)" GPU
#       size         count      type   redop    root     time   algbw   busbw #wrong
     8388608       2097152     float     sum      -1    123.4   67.98  118.97      0
# Out of bounds values : 0 OK
# Avg bus bandwidth    : 118.97
"""
# Two nodes, as NCCL_DEBUG=INFO prints the connections (an NGC image's HPC-X plugin).
NET = """# deepops: active RDMA ports: 4
node1:1:1 [0] NCCL INFO Channel 00/0 : 8[0] -> 0[0] [receive] via NET/SPCX/0/GDRDMA/flush=None
node1:1:1 [0] NCCL INFO Channel 01/0 : 0[0] -> 8[0] [send] via NET/SPCX/1/GDRDMA
node1:1:1 [0] NCCL INFO Channel 02/0 : 0[0] -> 9[1] [send] via NET/SPCX/2(5)/GDRDMA/Shared
node1:1:1 [0] NCCL INFO Channel 02/0 : 0[0] -> 1[1] via P2P/CUMEM
"""


def tasks():
    for play in yaml.safe_load(PLAYBOOK.read_text()):
        for task in play.get("tasks") or []:
            if task.get("name") in NAMES:
                yield task


def run(stdout, **extra):
    with tempfile.TemporaryDirectory() as d:
        play = [{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": list(tasks())}]
        (Path(d) / "play.yml").write_text(yaml.safe_dump(play))
        result = {"stdout": stdout, "stdout_lines": stdout.splitlines(), "stderr": ""}
        done = subprocess.run(
            [str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,",
             "-e", json.dumps({"result": result, "nccl_tests_expected": 1, "require_gpudirect_rdma": True, **extra}),
             str(Path(d) / "play.yml")],
            cwd=ROOT, capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
            env=unrecorded.env(ANSIBLE_LOCALHOST_WARNING="false", ANSIBLE_INVENTORY_UNPARSED_WARNING="false"),
        )  # fmt: skip
    # The callback wraps long messages: compare them as words.
    return done.returncode, " ".join((done.stdout + done.stderr).split())


class NcclSummary(unittest.TestCase):
    def test_the_three_tasks_are_there(self):
        self.assertEqual([t["name"] for t in tasks()], NAMES)

    def test_no_out_of_bounds_passes_and_prints_the_summary(self):
        code, out = run(GOOD)
        self.assertEqual(code, 0, out)
        self.assertIn("Avg bus bandwidth : 118.97", out)

    def test_out_of_bounds_values_fail(self):
        code, out = run(GOOD.replace("Out of bounds values : 0 OK", "Out of bounds values : 3 FAILED"))
        self.assertNotEqual(code, 0, out)
        self.assertIn("returned 3 out-of-bounds values", out)

    def test_no_summary_line_fails(self):
        code, out = run("NCCL WARN something went wrong\n")
        self.assertNotEqual(code, 0, out)
        self.assertIn('printed no "Out of bounds values" line', out)

    def test_a_test_without_its_summary_fails(self):
        code, out = run(GOOD, nccl_tests_expected=2)
        self.assertNotEqual(code, 0, out)
        self.assertIn('printed 1 "Out of bounds values" lines for 2 tests', out)

    def test_rdma_with_gpudirect_passes_and_prints_the_transport(self):
        code, out = run(NET + GOOD)
        self.assertEqual(code, 0, out)
        self.assertIn("4 active RDMA ports on the first node): NET/SPCX/GDRDMA on 3 of 3 connections", out)

    def test_sockets_beside_an_active_rdma_port_fail(self):
        code, out = run(NET.replace("NET/SPCX/0/GDRDMA/flush=None", "NET/Socket/0") + GOOD)
        self.assertNotEqual(code, 0, out)
        self.assertIn(
            "NCCL connected nodes over sockets although the first node has 4 active RDMA ports", out
        )

    def test_no_gpudirect_rdma_fails_unless_waived(self):
        stdout = NET.replace("/GDRDMA", "") + GOOD
        code, out = run(stdout)
        self.assertNotEqual(code, 0, out)
        self.assertIn("No NCCL connection between nodes used GPUDirect RDMA", out)
        code, out = run(stdout, require_gpudirect_rdma=False)
        self.assertEqual(code, 0, out)

    def test_sockets_without_rdma_ports_pass(self):
        stdout = NET.replace("ports: 4", "ports: 0").replace("SPCX/0/GDRDMA/flush=None", "Socket/0")
        code, out = run(stdout.replace("SPCX/1/GDRDMA", "Socket/1") + GOOD)
        self.assertEqual(code, 0, out)
        self.assertIn("NET/Socket on 2 of 3 connections, NET/SPCX/GDRDMA on 1 of 3 connections", out)


if __name__ == "__main__":
    unittest.main()
