"""roles/slurm's task prolog runs inside every Pyxis container: Pyxis enters the
container in its task_init callback, before slurmstepd runs TaskProlog (exec_task,
src/slurmd/slurmstepd/task.c), so the prolog and its #! interpreter are looked up in the
image. They name the static busybox roles/pyxis binds into every container
(slurm_task_shell), never an interpreter an image may lack (bash: job 97028, every
containerized step failed "slurm task_prolog can not be executed")."""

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


if __name__ == "__main__":
    unittest.main()
