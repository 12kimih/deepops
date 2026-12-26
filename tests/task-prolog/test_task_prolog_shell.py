"""roles/slurm's task prolog runs inside every Pyxis container: Pyxis enters the
container in its task_init callback, before slurmstepd runs TaskProlog (exec_task,
src/slurmd/slurmstepd/task.c), so the prolog and its #! interpreter are looked up in the
image. They name the static busybox roles/pyxis binds into every container
(slurm_task_shell), never an interpreter an image may lack (bash: job 97028, every
containerized step failed "slurm task_prolog can not be executed")."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import host_guard  # noqa: E402
from ansible_yaml import role_vars  # noqa: E402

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


class Parts(unittest.TestCase):
    """The task prolog hands each part what the earlier ones set: the thread counts
    (65-thread-counts) follow the CPUs of a rank (40-rank-cpus), which the batch step's
    environment does not hold yet."""

    def run_prolog(self, parts, **env):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "task-prolog.d").mkdir()
            path = host_guard.path("/usr/bin:/bin")
            shell = f"{shutil.which('busybox') or '/usr/bin/env'} sh"
            text = (TEMPLATES / "task-prolog.sh").read_text()
            for name, value in {
                "{{ slurm_task_shell }} sh": shell,
                "{{ deepops_system_path }}": path,
                "{{ slurm_config_dir }}": tmp,
            }.items():
                text = text.replace(name, value)
            for name, body in {"../task-prolog.sh": text, **parts}.items():
                script = Path(tmp) / "task-prolog.d" / name
                script.write_text(body if body.startswith("#!") else f"#!{shell}\n{body}")
                script.chmod(0o755)
            done = subprocess.run([f"{tmp}/task-prolog.sh"], env={"PATH": path, **env},
                                  capture_output=True, text=True, check=True)  # fmt: skip
        self.assertEqual(done.stderr, "")
        return done.stdout.splitlines()

    def test_a_part_sees_what_an_earlier_one_set_and_unset(self):
        out = self.run_prolog(
            {
                "10-set": "echo 'export CPUS=8 a=b $HOME'\necho 'unset GONE'\necho 'print said'\necho noise",
                "20-fails": "exit 3",
                "30-path": "echo 'export PATH=/nowhere'",
                "40-read": 'echo "export SEEN=$CPUS/${GONE-none}/$(basename /x/y)"',
            },
            GONE="1",
        )
        self.assertEqual(
            out,
            ["export CPUS=8 a=b $HOME", "unset GONE", "print said", "export PATH=/nowhere",
             "export SEEN=8 a=b $HOME/none/y"],
        )  # fmt: skip

    def test_the_ranks_cpus_come_before_the_thread_counts(self):
        names = sorted(p.name for p in (TEMPLATES / "task-prolog.d").iterdir())
        self.assertLess(names.index("40-rank-cpus"), names.index("65-thread-counts"))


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


class Lmod(unittest.TestCase):
    """task-prolog.d/55-lmod: a task whose environment names no Lmod this node has (a job
    submitted from cron or a cleared environment, or from a host whose Lmod is elsewhere:
    2026-12-15, a head node's OpenHPC Lmod, which the nodes lack) reads this node's, so its
    bash batch script and srun steps define `module`."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        files = yaml.safe_load((ROOT / "roles/user_environment_defaults/vars/main.yml").read_text())
        name = files["user_environment_files"]["lmod"]
        self.init = self.root / name
        # Lmod's init, as far as a script sees it: it defines module.
        self.init.write_text('module() { echo module "$@"; }\n')
        text = (TEMPLATES / "task-prolog.d/55-lmod").read_text().removeprefix(SHEBANG)
        text = text.replace("{{ user_environment_files.lmod }}", name)
        self.assertIn(f"'/etc/profile.d/{name}'", text)
        self.part = self.root / "part"
        self.part.write_text(text.replace("/etc/profile.d/", f"{self.root}/"))

    def run_part(self, **env):
        shell = [busybox, "sh"] if (busybox := shutil.which("busybox")) else ["sh"]
        done = subprocess.run([*shell, str(self.part)], env={"PATH": os.environ["PATH"], **env},
                              capture_output=True, text=True, check=True)  # fmt: skip
        self.assertEqual(done.stderr, "")
        return done.stdout

    def test_a_task_without_lmod_or_with_one_this_node_lacks_reads_the_nodes(self):
        want = f"export BASH_ENV={self.init}\n"
        self.assertEqual(self.run_part(), want)
        self.assertEqual(self.run_part(BASH_ENV=""), want)
        self.assertEqual(self.run_part(BASH_ENV="/opt/elsewhere/lmod/lmod/init/bash"), want)

    def test_a_bash_env_this_node_has_is_left_alone(self):
        own = self.root / "my-bash-env"
        own.write_text("")
        self.assertEqual(self.run_part(BASH_ENV=str(own)), "")
        self.assertEqual(self.run_part(BASH_ENV=str(self.init)), "")

    def test_a_node_or_container_without_the_init_sets_nothing(self):
        self.init.unlink()
        self.assertEqual(self.run_part(), "")

    @unittest.skipUnless(shutil.which("bash"), "bash not installed")
    def test_a_bash_script_and_bash_c_then_define_module(self):
        line = self.run_part().strip()
        name, value = line.removeprefix("export ").split("=", 1)
        script = self.root / "job.sh"
        script.write_text("#!/bin/bash\nmodule load x\n")
        env = {"PATH": os.environ["PATH"], name: value}
        for argv in (["bash", str(script)], ["bash", "-c", "module load x"]):
            with self.subTest(argv=argv[1]):
                done = subprocess.run(argv, env=env, capture_output=True, text=True, check=True)
                self.assertEqual(done.stdout, "module load x\n")


class BatchStepId(unittest.TestCase):
    """task-prolog.d/40-batch-step-id: Slurm 26.05 gives the batch step SLURM_STEP_ID=-5,
    and Open MPI 4.1 run straight from the script took it for an srun launch and aborted
    ("OPAL ERROR: Unreachable in file pmix3x_client.c")."""

    def run_part(self, **env):
        text = (TEMPLATES / "task-prolog.d/40-batch-step-id").read_text().removeprefix(SHEBANG)
        shell = [busybox, "sh"] if (busybox := shutil.which("busybox")) else ["sh"]
        done = subprocess.run([*shell, "-c", text], env={"PATH": os.environ["PATH"], **env},
                              capture_output=True, text=True, check=True)  # fmt: skip
        self.assertEqual(done.stderr, "")
        return done.stdout

    def test_it_stays_as_long_as_a_26_05_gets_the_scripts(self):
        # It went with the pin's move to 26.11, and a held 26.05 would have lost it (2026-12-26).
        self.assertEqual(
            role_vars("slurm")["_slurm_jobs_oldest"], "26.05", "drop it, and this class, with 26.05"
        )

    def test_the_batch_step_loses_its_step_id(self):
        self.assertEqual(self.run_part(SLURM_STEP_ID="-5", SLURM_STEPID="-5"),
                         "unset SLURM_STEP_ID\nunset SLURM_STEPID\n")  # fmt: skip

    def test_every_other_step_keeps_its_own(self):
        for step in ("0", "1", "4294967290", "-6", ""):
            with self.subTest(step=step):
                self.assertEqual(self.run_part(SLURM_STEP_ID=step, SLURM_STEPID=step), "")
        self.assertEqual(self.run_part(), "", "a release that sets none in the batch step")

    def test_the_prolog_passes_both_lines(self):
        """task-prolog.sh lets only lines of its forms through to slurmstepd."""
        script = (TEMPLATES / "task-prolog.sh").read_text()
        pattern = script.split("grep -E '", 1)[1].split("'", 1)[0]
        for line in ("unset SLURM_STEP_ID", "unset SLURM_STEPID"):
            done = subprocess.run(["grep", "-E", pattern], input=line + "\n", capture_output=True, text=True)
            self.assertEqual(done.stdout, line + "\n")


if __name__ == "__main__":
    unittest.main()
