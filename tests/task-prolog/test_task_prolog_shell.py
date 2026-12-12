"""roles/slurm's task prolog runs inside every Pyxis container: Pyxis enters the
container in its task_init callback, before slurmstepd runs TaskProlog (exec_task,
src/slurmd/slurmstepd/task.c), so the prolog and its #! interpreter are looked up in the
image. They name the static busybox roles/pyxis binds into every container
(slurm_task_shell), never an interpreter an image may lack (bash: job 97028, every
containerized step failed "slurm task_prolog can not be executed")."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = ROOT / "roles/slurm/templates/etc/slurm"
SHEBANG = "#!{{ slurm_task_shell }} sh\n"


class TaskPrologShell(unittest.TestCase):
    def test_the_prolog_and_every_part_run_with_the_task_shell(self):
        scripts = [TEMPLATES / "task-prolog.sh", *sorted((TEMPLATES / "task-prolog.d").iterdir())]
        self.assertGreater(len(scripts), 1)
        for script in scripts:
            with self.subTest(script=script.name):
                self.assertTrue(script.read_text().startswith(SHEBANG), script)

    def test_pyxis_binds_the_prolog_its_parts_and_its_interpreter(self):
        tasks = (ROOT / "roles/pyxis/tasks/task-prolog.yml").read_text()
        # What slurmd runs: scontrol on a host, the rendered setting in a node image.
        for needed in ('/bin/scontrol", show, config', "slurm_task_prolog", "task-prolog.d", "#!", "ldd"):
            self.assertIn(needed, tasks)
        self.assertIn("task-prolog.yml", (ROOT / "roles/pyxis/tasks/present.yml").read_text())


class ImageRdma(unittest.TestCase):
    """task-prolog.d/70-image-rdma: a GPU step across nodes is told when its image lacks
    the InfiniBand libraries (2026-12-13: CUDA's image ran NCCL over TCP, 2.5 GB/s for 94,
    without a word)."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        text = (TEMPLATES / "task-prolog.d/70-image-rdma").read_text().removeprefix(SHEBANG)
        for path in ("/dev/infiniband", "/usr/lib", "/lib64", "/usr/local/lib"):
            text = text.replace(f" {path}", f" {self.root}{path}")
        self.part = self.root / "part"
        self.part.write_text(text)
        self.have("dev/infiniband/uverbs0")

    def have(self, *files):
        for name in files:
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).touch()

    def run_part(self, **env):
        step = {"SLURM_PROCID": "0", "SLURM_STEP_NUM_NODES": "2", "SLURM_GPUS_ON_NODE": "8"}
        shell = [busybox, "sh"] if (busybox := shutil.which("busybox")) else ["sh"]
        done = subprocess.run([*shell, str(self.part)], env={"PATH": os.environ["PATH"], **step, **env},
                              capture_output=True, text=True, check=True)  # fmt: skip
        self.assertEqual(done.stderr, "")
        return done.stdout

    def test_an_image_without_the_libraries_is_named_once(self):
        self.assertRegex(self.run_part(), r"\Aprint WARNING: .*libibverbs1 ibverbs-providers.*\n\Z")
        self.assertEqual(self.run_part(SLURM_PROCID="1"), "")

    def test_a_step_that_needs_no_fabric_is_left_alone(self):
        self.assertEqual(self.run_part(SLURM_STEP_NUM_NODES="1"), "")
        self.assertEqual(self.run_part(SLURM_GPUS_ON_NODE=""), "")
        (self.root / "dev/infiniband/uverbs0").unlink()
        self.assertEqual(self.run_part(), "", "no adapter in the container")

    def test_the_verbs_library_needs_its_provider(self):
        self.have("usr/lib/x86_64-linux-gnu/libibverbs.so.1")
        self.assertIn("WARNING", self.run_part())
        self.have("usr/lib/x86_64-linux-gnu/libibverbs/libmlx5-rdmav34.so")
        self.assertEqual(self.run_part(), "")

    def test_libraries_on_the_programs_own_path_count(self):
        self.have("env/lib/libibverbs.so.1", "env/lib/libmlx5.so.1")
        self.assertEqual(self.run_part(LD_LIBRARY_PATH=f"/nowhere:{self.root}/env/lib"), "")
        self.assertEqual(self.run_part(CONDA_PREFIX=f"{self.root}/env"), "")

    def test_the_prolog_lets_a_parts_message_through(self):
        self.assertIn("print ", (TEMPLATES / "task-prolog.sh").read_text().split("grep -E", 1)[1])


if __name__ == "__main__":
    unittest.main()
