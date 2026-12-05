"""cluster_tools.host_evidence on a stand-in /proc and cgroup tree, with stand-ins for
nvidia-smi and systemctl answering as the real ones print: the facts an alert states
that no exporter gave (owner 2026-12-04: a GPU busy with no job named no process, a
host out of memory no person, a failed unit no result)."""

import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import host_evidence as he  # noqa: E402
from cluster_tools import prom  # noqa: E402

UID = os.getuid()
ME = he.name_of(UID)
JOB = "0::/system.slice/slurmstepd.scope/job_7/step_0/user/task_0"
LOGIN = f"0::/user.slice/user-{UID}.slice/session-3.scope"
MIB = 2**20


class Host:
    """A temporary host: /proc, the cgroup root and the two commands."""

    def __init__(self, test):
        tmp = tempfile.TemporaryDirectory()
        test.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        (self.d / "proc").mkdir()
        (self.d / "cgroup").mkdir()

    def process(self, pid, uid, comm, cgroup):
        d = self.d / "proc" / str(pid)
        d.mkdir()
        (d / "status").write_text(f"Name:\t{comm}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
        (d / "comm").write_text(comm + "\n")
        (d / "cgroup").write_text(cgroup + "\n")

    def memory(self, cgroup, anon, shmem, file=10**12):
        d = self.d / "cgroup" / cgroup.lstrip("/")
        d.mkdir(parents=True, exist_ok=True)
        (d / "memory.stat").write_text(f"anon {anon}\nfile {file}\nkernel 5\nshmem {shmem}\n")

    def command(self, name, script):
        path = self.d / name
        path.write_text("#!/bin/sh\n" + script)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return str(path)

    def cfg(self, nvidia_smi=None, systemctl=None):
        return {"proc_root": str(self.d / "proc"), "cgroup_root": str(self.d / "cgroup"),
                "textfile": str(self.d / "prom/host-evidence.prom"),
                "nvidia_smi": nvidia_smi or str(self.d / "no-nvidia-smi"),
                "systemctl": systemctl or self.command("systemctl", "exit 0\n")}  # fmt: skip


NVIDIA_SMI = """case "$*" in
  *--query-gpu=*) printf 'GPU-aaa, 0\\nGPU-bbb, 1\\n' ;;
  *--query-compute-apps=*) printf 'GPU-aaa, 100, 1024\\nGPU-aaa, 101, 512\\nGPU-bbb, 102, 2048\\nGPU-bbb, 103, [N/A]\\nGPU-bbb, 999, 7\\nGPU-zzz, 100, 1\\n' ;;
esac
"""
SYSTEMCTL = """case "$1" in
  list-units) printf 'train.service loaded failed failed A training run\\nhome.mount loaded failed failed /home\\nkilled.service loaded failed failed Killed\\n' ;;
  show) printf 'Result=exit-code\\nExecMainCode=1\\nExecMainStatus=203\\nId=train.service\\n\\nResult=timeout\\nId=home.mount\\n\\nResult=signal\\nExecMainCode=2\\nExecMainStatus=9\\nId=killed.service\\n' ;;
esac
"""


class Gpu(unittest.TestCase):
    def test_the_processes_on_a_gpu_that_are_in_no_job(self):
        h = Host(self)
        h.process(100, UID, "python", LOGIN)  # a login's, on card 0
        h.process(101, UID, "python", LOGIN)  # the same command again: summed
        h.process(102, UID, "torchrun", JOB)  # a job's own: Slurm says whose
        h.process(103, 0, "dcgmi", "0::/system.slice/nvidia-dcgm.service")  # root's, memory unknown
        values = he.collect(h.cfg(nvidia_smi=h.command("nvidia-smi", NVIDIA_SMI)), now=5)
        gpu = {tuple(dict(labels)[k] for k in ("device", "user", "process")): v
               for (name, labels), v in values.items() if name == "host_evidence_gpu_process_bytes"}  # fmt: skip
        self.assertEqual(gpu, {("nvidia0", ME, "python"): 1536 * MIB, ("nvidia1", he.name_of(0), "dcgmi"): 0})

    def test_a_host_without_nvidia_smi_or_with_one_that_fails_reports_the_rest(self):
        h = Host(self)
        h.memory(f"/user.slice/user-{UID}.slice", 100, 20)
        for nvidia_smi in (None, h.command("nvidia-smi", "echo 'NVIDIA-SMI has failed' >&2; exit 9\n")):
            values = he.collect(h.cfg(nvidia_smi=nvidia_smi), now=5)
            self.assertFalse([k for k in values if k[0] == "host_evidence_gpu_process_bytes"])
            self.assertEqual(
                values[prom.key("host_evidence_user_memory_bytes", user=ME, source="login")], 120
            )
            self.assertEqual(values[prom.key("host_evidence_last_success_timestamp_seconds")], 5)


class Memory(unittest.TestCase):
    def test_what_each_persons_logins_and_jobs_hold_without_the_page_cache(self):
        """The page cache is not counted: the kernel drops it before it kills anyone, and
        a login reading large files would lead every list."""
        h = Host(self)
        h.memory(f"/user.slice/user-{UID}.slice", anon=1000, shmem=24, file=10**12)
        h.memory("/user.slice/user-0.slice", anon=7, shmem=0)
        (h.d / "cgroup/user.slice/session-9.scope").mkdir()  # no person's slice
        h.memory("/system.slice/slurmstepd.scope/job_7", anon=500, shmem=12)
        h.memory("/system.slice/slurmstepd.scope/job_8", anon=30, shmem=0)
        h.process(1, 0, "slurmstepd", "0::/system.slice/slurmstepd.scope/job_7/step_0/slurm")
        h.process(2, UID, "python", JOB)
        h.process(3, UID, "python", JOB.replace("task_0", "task_1"))
        h.process(4, UID, "python", "0::/system.slice/slurmstepd.scope/job_8/step_batch/user/task_0")
        h.process(5, UID, "bash", LOGIN)
        values = he.collect(h.cfg(), now=5)
        memory = {tuple(dict(labels)[k] for k in ("user", "source")): v
                  for (name, labels), v in values.items() if name == "host_evidence_user_memory_bytes"}  # fmt: skip
        self.assertEqual(memory, {(ME, "login"): 1024, (he.name_of(0), "login"): 7, (ME, "job"): 542},
                         "each job's cgroup once, whatever its processes; both jobs to their user")  # fmt: skip

    def test_a_cgroup_without_the_v2_counts_is_left_out(self):
        h = Host(self)
        d = h.d / "cgroup/user.slice" / f"user-{UID}.slice"
        d.mkdir(parents=True)
        (d / "memory.stat").write_text("cache 5\nrss 9\n")  # cgroup v1's names
        self.assertFalse([k for k in he.collect(h.cfg(), now=5) if k[0] == "host_evidence_user_memory_bytes"])


class Units(unittest.TestCase):
    def test_each_failed_unit_with_its_result_and_how_its_main_process_ended(self):
        h = Host(self)
        values = he.collect(h.cfg(systemctl=h.command("systemctl", SYSTEMCTL)), now=5)
        units = {dict(labels)["name"]: (dict(labels)["result"], dict(labels)["detail"])
                 for (name, labels), _ in values.items() if name == "host_evidence_unit_failed_info"}  # fmt: skip
        self.assertEqual(units, {"train.service": ("exit-code", "exit-code, status 203"),
                                 "home.mount": ("timeout", "timeout"),
                                 "killed.service": ("signal", "signal, signal 9")})  # fmt: skip

    def test_no_failed_unit_and_a_systemctl_that_fails_are_no_series(self):
        h = Host(self)
        for script in ("exit 0\n", "exit 1\n"):
            values = he.collect(h.cfg(systemctl=h.command("systemctl", script)), now=5)
            self.assertEqual(list(values), [prom.key("host_evidence_last_success_timestamp_seconds")])


def shown(name, state, began, ended, kind="notify", remain="no", by="", load="loaded"):
    return (f"Id={name}\\nLoadState={load}\\nActiveState={state}\\nType={kind}\\nRemainAfterExit={remain}\\n"
            f"TriggeredBy={by}\\nActiveEnterTimestampMonotonic={began}\\nInactiveEnterTimestampMonotonic={ended}\\n\\n")  # fmt: skip


HOUR = 3600 * 10**6
STOPPED = "".join((
    shown("mariadb.service", "inactive", 5 * 10**6, 9 * 24 * HOUR),  # ran nine days, stopped: the incident
    shown("nfs-server.service", "active", 5 * 10**6, 0, kind="oneshot", remain="yes"),
    shown("exports.service", "inactive", 5 * 10**6, 2 * HOUR, kind="oneshot", remain="yes"),  # stays active: stopped
    shown("dmesg.service", "inactive", 5 * 10**6, 6 * 10**6, kind="idle"),  # a job of the boot
    shown("e2scrub_reap.service", "inactive", 5 * 10**6, HOUR, kind="oneshot"),  # a oneshot that ends
    shown("io-usage.service", "inactive", 5 * 10**6, HOUR, kind="simple", by="io-usage.timer"),
    shown("io-usage.timer", "inactive", 5 * 10**6, HOUR, kind=""),  # the timer itself: stopped
    shown("never.service", "inactive", 0, 0),  # never started this boot (held at install)
    shown("broken.service", "failed", 5 * 10**6, HOUR),  # the failed units' own alert
    shown("ufw.service", "inactive", 5 * 10**6, HOUR, load="masked"),
    shown("gone.service", "inactive", 0, 0, load="not-found"),
))  # fmt: skip
SYSTEMCTL_STOPPED = f"""case "$*" in
  list-dependencies*) printf 'default.target\\n  mariadb.service\\n  nfs-server.service\\n  system.slice\\n  io-usage.timer\\n' ;;
  *LoadState*) printf '{STOPPED}' ;;
esac
"""


class Stopped(unittest.TestCase):
    def test_a_unit_the_boot_starts_that_ran_and_was_stopped(self):
        """2026-12-05: a package's script stopped the accounting database; its unit was
        inactive, not failed, and nothing said so for three hours."""
        h = Host(self)
        values = he.collect(h.cfg(systemctl=h.command("systemctl", SYSTEMCTL_STOPPED)), now=5)
        stopped = sorted(dict(labels)["name"] for (name, labels), _ in values.items()
                         if name == "host_evidence_unit_stopped_info")  # fmt: skip
        self.assertEqual(stopped, ["exports.service", "io-usage.timer", "mariadb.service"])

    def test_only_the_boot_targets_units_are_asked_for(self):
        h = Host(self)
        log = h.d / "asked"
        script = f"""case "$*" in
  list-dependencies*) printf 'default.target\\n  mariadb.service\\n  -.mount\\n  basic.target\\n    ssh.socket\\n' ;;
  *LoadState*) echo "$*" > {log} ;;
esac
"""
        he.collect(h.cfg(systemctl=h.command("systemctl", script)), now=5)
        self.assertEqual(log.read_text().split(" -- ")[1].split(), ["mariadb.service", "ssh.socket"])


class Program(unittest.TestCase):
    def test_the_command_writes_the_textfile_and_refuses_a_broken_config(self):
        h = Host(self)
        h.memory(f"/user.slice/user-{UID}.slice", 1, 2)
        import json

        config = h.d / "config.json"
        config.write_text(json.dumps(h.cfg()))
        env = {**os.environ, "PYTHONPATH": str(ROOT / "roles/cluster_tools_lib/files")}
        run = [sys.executable, "-m", "cluster_tools.host_evidence"]
        done = subprocess.run([*run, str(config)], env=env, capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        values = prom.parse((h.d / "prom/host-evidence.prom").read_text())
        self.assertEqual(values[prom.key("host_evidence_user_memory_bytes", user=ME, source="login")], "3")
        config.write_text("{}")
        done = subprocess.run([*run, str(config)], env=env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 2)
        self.assertIn("proc_root", done.stderr)
        self.assertEqual(subprocess.run(run, env=env, capture_output=True).returncode, 2)


if __name__ == "__main__":
    unittest.main()
