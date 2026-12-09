"""playbooks/slurm-cluster/slurm-validation.yml: the NCCL allreduce summary was echoed
through a shell (its quotes and $ the shell's) and its out-of-bounds count only printed,
"should be 0 otherwise FAIL": a run with wrong results passed. Ansible runs the
playbook's own tasks on sample output."""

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
NAMES = ['Extract "Out of bounds values" and "Avg bus bandwidth"', "Print the results",
         "Require no out-of-bounds values"]  # fmt: skip
GOOD = """#  Rank  0 Group  0 Pid  1234 on node1 device  0 [0x07] NVIDIA "$(rm -rf ~)" GPU
#       size         count      type   redop    root     time   algbw   busbw #wrong
     8388608       2097152     float     sum      -1    123.4   67.98  118.97      0
# Out of bounds values : 0 OK
# Avg bus bandwidth    : 118.97
"""


def tasks():
    for play in yaml.safe_load(PLAYBOOK.read_text()):
        for task in play.get("tasks") or []:
            if task.get("name") in NAMES:
                yield task


def run(stdout):
    with tempfile.TemporaryDirectory() as d:
        play = [{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": list(tasks())}]
        (Path(d) / "play.yml").write_text(yaml.safe_dump(play))
        result = {"stdout": stdout, "stdout_lines": stdout.splitlines(), "stderr": ""}
        done = subprocess.run(
            [str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,",
             "-e", json.dumps({"result": result}), str(Path(d) / "play.yml")],
            cwd=ROOT, capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
            env=unrecorded.env(ANSIBLE_LOCALHOST_WARNING="false", ANSIBLE_INVENTORY_UNPARSED_WARNING="false"),
        )  # fmt: skip
    return done.returncode, done.stdout + done.stderr


class NcclSummary(unittest.TestCase):
    def test_the_three_tasks_are_there(self):
        self.assertEqual([t["name"] for t in tasks()], NAMES)

    def test_no_out_of_bounds_passes_and_prints_the_summary(self):
        code, out = run(GOOD)
        self.assertEqual(code, 0, out)
        self.assertIn("Avg bus bandwidth    : 118.97", out)

    def test_out_of_bounds_values_fail(self):
        code, out = run(GOOD.replace("Out of bounds values : 0 OK", "Out of bounds values : 3 FAILED"))
        self.assertNotEqual(code, 0, out)
        self.assertIn("returned 3 out-of-bounds values", out)

    def test_no_summary_line_fails(self):
        code, out = run("NCCL WARN something went wrong\n")
        self.assertNotEqual(code, 0, out)
        self.assertIn('printed no "Out of bounds values" line', out)


if __name__ == "__main__":
    unittest.main()
