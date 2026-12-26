"""The worked job scripts (roles/job_examples) ask for what each cluster's submit policy
takes, and are scripts bash reads."""

import re
import subprocess
import unittest
from pathlib import Path

import yaml
from ansible.parsing.dataloader import DataLoader
from ansible.template import Templar, trust_as_template

ROLE = Path(__file__).resolve().parents[2] / "roles/job_examples"
# A cluster whose partitions take whole or half nodes, one that shares a node's GPUs, one
# without a policy of its own.
BY_PARTITION = {
    "default_gpu_type": "a100",
    "gpu_partitions": {"a100": ["whole", "half"], "a30": ["small"]},
    "gpus_per_node": [],
    "gpus_per_node_by_partition": {"whole": [8], "half": [4], "small": [1]},
}
SHARED = {"default_gpu_type": "a30", "gpu_partitions": {"a30": ["small"]}, "gpus_per_node": [1, 2, 4, 8]}
POLICY_DEFAULTS = yaml.safe_load((ROLE.parent / "slurm_paths/defaults/main.yml").read_text())[
    "slurm_job_submit_policy_defaults"
]
NONE = {"default_gpu_type": "", "gpu_partitions": {}, "gpus_per_node": []}


def trusted(value):
    if isinstance(value, dict):
        return {k: trusted(v) for k, v in value.items()}
    if isinstance(value, list):
        return [trusted(v) for v in value]
    return trust_as_template(value) if isinstance(value, str) else value


def rendered(policy, **settings):
    """{file name: text} of what the role writes under POLICY."""
    values = {
        "slurm_submit_policy": {**POLICY_DEFAULTS, **policy},
        "job_examples_dir": "/sw/examples",
        "scratch_space_root": "/scratch",
        "slurm_enable_scratch_space": False,
        "slurm_install_enroot": True,
        "slurm_install_pyxis": True,
        "cluster_info": {"docs_url": "https://docs.example.com/"},
        "ngc_ready_pytorch_container": f"registry.example.com/org/pytorch:1.0@sha256:{'0' * 64}",
    }
    for part in ("defaults", "vars"):
        values |= trusted(yaml.safe_load((ROLE / part / "main.yml").read_text()))
    templar = Templar(loader=DataLoader(), variables=values | settings)
    names = [s["name"] for s in templar.template(values["job_examples_scripts"])]
    return {
        name: templar.template(trust_as_template((ROLE / "templates" / f"{name}.j2").read_text()))
        for name in ["README.md", *names]
    }


def requests(files):
    return {
        name: re.search(r"^#SBATCH --gres=(\S+)", text, re.M).group(1)
        for name, text in files.items()
        if "#SBATCH --gres" in text
    }


class JobExamples(unittest.TestCase):
    def test_the_container_is_the_clusters_own_pinned_image_as_pyxis_names_it(self):
        text = rendered(SHARED)["container.sbatch"]
        self.assertTrue(text.startswith("#!/bin/bash\n"), text[:40])
        image = f"registry.example.com#org/pytorch:1.0@sha256:{'0' * 64}"
        self.assertIn(f"srun --container-image={image} ", text)
        self.assertIn(f"docker://{image}\n", text)

    def test_the_gpus_are_those_the_policy_takes(self):
        self.assertEqual(set(requests(rendered(BY_PARTITION)).values()), {"gpu:a100:4"})
        shared = requests(rendered(SHARED))
        self.assertEqual(shared["gpu.sbatch"], "gpu:a30:1")
        self.assertEqual(shared["ddp.sbatch"], "gpu:a30:4")

    def test_a_cluster_without_gpus_or_pyxis_gets_the_scripts_it_can_run(self):
        self.assertEqual(sorted(rendered(NONE)), ["README.md", "array.sbatch", "cpu.sbatch"])
        self.assertNotIn("container.sbatch", rendered(SHARED, slurm_install_pyxis=False))

    def test_each_script_is_listed_and_bash_reads_it(self):
        files = rendered(BY_PARTITION)
        for name, text in files.items():
            self.assertNotIn("{{", text)
            if name != "README.md":
                self.assertIn(f"`{name}`", files["README.md"])
                done = subprocess.run(["bash", "-n"], input=text, text=True, capture_output=True, check=False)
                self.assertEqual((done.returncode, done.stderr), (0, ""), name)

    def test_the_sbatch_lines_come_before_the_first_command(self):
        """sbatch reads no option after the first command (sbatch(1))."""
        for name, text in rendered(SHARED).items():
            if name == "README.md":
                continue
            lines = text.splitlines()
            first = next(n for n, line in enumerate(lines) if line and not line.startswith("#"))
            self.assertFalse([line for line in lines[first:] if line.startswith("#SBATCH")], name)

    def test_the_checkpoints_go_to_the_scratch_space_where_there_is_one(self):
        self.assertIn('"$HOME/checkpoints/$SLURM_JOB_NAME"', rendered(SHARED)["checkpoint.sbatch"])
        scratch = rendered(SHARED, slurm_enable_scratch_space=True)
        self.assertIn('"/scratch/$USER/checkpoints/$SLURM_JOB_NAME"', scratch["checkpoint.sbatch"])


if __name__ == "__main__":
    unittest.main()
