"""roles/slurm/tasks/upgrade-job.yml: what it copies to a controller is all its validator
reads there. A copy without the modules the cluster tools share with Ansible did not
import, and an upgrade's last step failed without a job."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import load, render  # noqa: E402

ROOT = Path(os.environ.get("DEEPOPS_TEST_ROOT", Path(__file__).resolve().parents[2]))


class UpgradeJob(unittest.TestCase):
    STEPS = next(t for t in load("roles/slurm/tasks/upgrade-job.yml") if "block" in t)["block"]

    def copies(self):
        return [t for t in self.STEPS if "copy" in t]

    def test_the_copied_validator_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            v = {
                "role_path": str(ROOT / "roles/slurm"),
                "_slurm_validator_dir": {"path": tmp},
                "_slurm_validator_lib": load("roles/cluster_tools_lib/vars/main.yml"),
            }
            for task in self.copies():
                items = task["loop"] if isinstance(task["loop"], list) else render(task["loop"], v)
                self.assertTrue(items, task["name"])
                for item in items:
                    item = render(item, v)
                    src = Path(render(task["copy"]["src"], {**v, "item": item}))
                    dest = Path(render(task["copy"]["dest"], {**v, "item": item}))
                    dest.mkdir(parents=True, exist_ok=True)
                    if src.is_dir():
                        shutil.copytree(src, dest / src.name, ignore=shutil.ignore_patterns("__pycache__"))
                    else:
                        shutil.copy(src, dest)
            script = Path(tmp) / "scripts/validation/validate_slurm.py"
            got = subprocess.run([sys.executable, str(script), "--help"], capture_output=True, text=True)
            self.assertEqual(got.returncode, 0, got.stderr[-400:])

    def test_no_gpus_is_allowed_only_where_slurm_conf_names_none(self):
        argv = next(t for t in self.STEPS if t.get("name") == "Run the validator's job")["command"]["argv"]
        for records, allowed in (
            ([{"NodeName": "n1"}, {"NodeName": "n2", "Gres": "fpga:1"}], True),
            ([{"NodeName": "n1"}, {"NodeName": "n2", "Gres": "gpu:a:8"}], False),
        ):
            v = {"_slurm_node_records": records, "_slurm_validator_dir": {"path": "/tmp/v"}}
            self.assertEqual("--allow-no-gpus" in render(argv, v), allowed)

    def test_a_verdict_without_the_job_reports_its_own_failure(self):
        check = next(t for t in self.STEPS if "assert" in t)
        for verdict in ({}, {"failures": ["no GPU was free"]}):
            v = {"_slurm_validator": {"rc": 1, "stderr": "why"}, "_verdict": verdict}
            render(check["assert"]["success_msg"], v)
            said = render(check["assert"]["fail_msg"], v)
            self.assertIn((verdict.get("failures") or ["why"])[0], said)


if __name__ == "__main__":
    unittest.main()
