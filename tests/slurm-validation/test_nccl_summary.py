"""playbooks/slurm-cluster/slurm-validation.yml: the NCCL allreduce summary was echoed
through a shell (its quotes and $ the shell's) and its out-of-bounds count only printed,
"should be 0 otherwise FAIL": a run with wrong results passed. A run between nodes over
sockets, or without GPUDirect RDMA, passed too, at a fraction of the adapters' rate, and
so did one at any bandwidth: a node with a port down, or an allreduce far below the ports'
or NVLink's rate. Ansible runs the playbook's own tasks on sample output; the report
filter (plugins/filter/nccl_tests.py) is read on its own too."""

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
NAMES = ['Extract "Out of bounds values" and "Avg bus bandwidth"', "Read the job's report",
         "Read the transport between nodes", "Print the results", "Require no out-of-bounds values",
         "Require RDMA between nodes", "Require the nodes' RDMA ports alike",
         "Require the allreduce's bandwidth"]  # fmt: skip
GOOD = """#  Rank  0 Group  0 Pid  1234 on node1 device  0 [0x07] NVIDIA "$(rm -rf ~)" GPU
#       size         count      type   redop    root     time   algbw   busbw #wrong
     8388608       2097152     float     sum      -1    123.4   67.98  118.97      0
# Out of bounds values : 0 OK
# Avg bus bandwidth    : 118.97
"""
# Two nodes as the job's probe step prints them, and as NCCL_DEBUG=INFO prints the
# devices and connections (an NGC image's HPC-X plugin).
NODE = '# deepops: node {} {{"rdma_ports": 4, "rdma_active": {}, "rdma_gbps": {}, "nvlink_gbs": 478.116}}\n'
NODES = NODE.format("node1", 4, 800) + NODE.format("node2", 4, 800)
NET = (
    NODES
    + """node1:1:1 [0] NCCL INFO NET/IB : Using [0]mlx5_0:1/IB [1]mlx5_1:1/IB [2]mlx5_2:1/IB [3]mlx5_3:1/IB [RO]
node1:1:1 [0] NCCL INFO Channel 00/0 : 8[0] -> 0[0] [receive] via NET/SPCX/0/GDRDMA/flush=None
node1:1:1 [0] NCCL INFO Channel 01/0 : 0[0] -> 8[0] [send] via NET/SPCX/1/GDRDMA
node1:1:1 [0] NCCL INFO Channel 02/0 : 0[0] -> 9[1] [send] via NET/SPCX/2(5)/GDRDMA/Shared
node1:1:1 [0] NCCL INFO Channel 02/0 : 0[0] -> 1[1] via P2P/CUMEM
"""
)


# The playbook's own defaults of what the tasks read (its play with vars; the first
# entry imports slurm-primary.yml).
DEFAULTS = {k: v for k, v in next(p for p in yaml.safe_load(PLAYBOOK.read_text()) if "vars" in p)["vars"].items()
            if k in ("allreduce_command", "require_gpudirect_rdma", "min_bandwidth_fraction")}  # fmt: skip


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
             "-e", json.dumps({"result": result, "nccl_tests_expected": 1, **DEFAULTS, **extra}),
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
        self.assertIn("NET/SPCX/GDRDMA on 3 of 3 connections, through 3 of the 4 network devices", out)
        self.assertIn("node1: 4 of 4 RDMA ports active, 800 Gb/s", out)
        self.assertIn(
            "Allreduce at its largest size: 68.0 GB/s sent by each node (algbw x 2(N-1)/N), 68% of 100.0 GB/s",
            out,
        )

    def test_sockets_beside_an_active_rdma_port_fail(self):
        code, out = run(NET.replace("NET/SPCX/0/GDRDMA/flush=None", "NET/Socket/0") + GOOD)
        self.assertNotEqual(code, 0, out)
        self.assertIn(
            "NCCL connected nodes over sockets although every node has at least 4 active RDMA ports", out
        )

    def test_no_gpudirect_rdma_fails_unless_waived(self):
        stdout = NET.replace("/GDRDMA", "") + GOOD
        code, out = run(stdout)
        self.assertNotEqual(code, 0, out)
        self.assertIn("No NCCL connection between nodes used GPUDirect RDMA", out)
        code, out = run(stdout, require_gpudirect_rdma=False)
        self.assertEqual(code, 0, out)

    def test_sockets_without_rdma_ports_pass(self):
        stdout = NET.replace('"rdma_active": 4, "rdma_gbps": 800', '"rdma_active": 0, "rdma_gbps": 0')
        stdout = stdout.replace("SPCX/0/GDRDMA/flush=None", "Socket/0")
        code, out = run(stdout.replace("SPCX/1/GDRDMA", "Socket/1") + GOOD)
        self.assertEqual(code, 0, out)
        self.assertIn("NET/Socket on 2 of 3 connections, NET/SPCX/GDRDMA on 1 of 3 connections", out)

    def test_a_node_with_a_port_down_fails(self):
        stdout = NET.replace(NODE.format("node2", 4, 800), NODE.format("node2", 3, 600))
        code, out = run(stdout + GOOD)
        self.assertNotEqual(code, 0, out)
        self.assertIn("node2 has 3 active RDMA ports, 600 Gb/s, where another node has 800 Gb/s", out)

    def test_an_allreduce_below_the_ports_fails_unless_waived(self):
        # busbw counts ranks (2(n-1)/n of 16), not nodes: 118.97 is above the ports, yet
        # each of the two nodes sent only algbw x 2(2-1)/2 = 50 GB/s of its 100.
        stdout = NET + GOOD.replace("67.98  118.97", "50.00  118.97")
        code, out = run(stdout)
        self.assertNotEqual(code, 0, out)
        self.assertIn(
            "reached 50.0 GB/s sent by each node, below 0.6 of the 100.0 GB/s of the active RDMA ports", out
        )
        code, out = run(stdout, min_bandwidth_fraction=0)
        self.assertEqual(code, 0, out)

    def test_one_node_is_judged_against_nvlink(self):
        code, out = run(NODE.format("node1", 4, 800) + GOOD)
        self.assertNotEqual(code, 0, out)
        self.assertIn("below 0.6 of the 478.1 GB/s of the NVLink of each GPU", out)
        code, out = run(NODE.format("node1", 4, 800) + GOOD.replace("118.97      0", "478.00      0"))
        self.assertEqual(code, 0, out)

    def test_no_nvlink_on_one_node_is_not_judged(self):
        code, out = run(NODE.format("node1", 4, 800).replace("478.116", "0") + GOOD)
        self.assertEqual(code, 0, out)


class Report(unittest.TestCase):
    """The filter alone: the largest size's out-of-place algbw and busbw of each test, in order."""

    def setUp(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location("nccl_tests", ROOT / "plugins/filter/nccl_tests.py")
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)

    def test_each_test_its_largest_size(self):
        rows = """     1048576        262144     float     sum      -1    135.3    7.75   15.02      0    132.7    7.90   15.31      0
  4294967296    1073741824     float     sum      -1    43557   98.61  191.05      0    43440   98.87  191.56      0
# Out of bounds values : 0 OK
  4294967296      67108864     float    none      -1   218190   19.68   18.45      0   218246   19.68   18.45    N/A
# Out of bounds values : 0 OK
# Out of bounds values : 0 OK
"""
        report = self.mod.nccl_tests_report(rows.splitlines())
        self.assertEqual([t["busbw"] for t in report["tests"]], [191.05, 18.45, None])
        self.assertEqual([t["algbw"] for t in report["tests"]], [98.61, 19.68, None])

    def test_devices_found_and_used(self):
        report = self.mod.nccl_tests_report(NET.splitlines())
        self.assertEqual((report["net_found"], report["net_used"]), (4, [0, 1, 2]))
        self.assertEqual([n["host"] for n in report["nodes"]], ["node1", "node2"])


if __name__ == "__main__":
    unittest.main()
