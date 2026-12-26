"""cluster_tools.host_evidence on a stand-in /proc and cgroup tree, with stand-ins for
nvidia-smi and systemctl answering as the real ones print: the facts an alert states
that no exporter gave (a GPU busy with no job named no process, a
host out of memory no person, a failed unit no result)."""

import contextlib
import io
import os
import stat
import subprocess
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
import test_boots  # noqa: E402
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
        (self.d / "cluster.json").write_text('{"service_uids": []}')

    def process(self, pid, uid, comm, cgroup):
        d = self.d / "proc" / str(pid)
        d.mkdir()
        (d / "status").write_text(f"Name:\t{comm}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
        (d / "comm").write_text(comm + "\n")
        (d / "cgroup").write_text(cgroup + "\n")

    def thread(self, pid, comm, state, stack):
        """A kernel thread: its name, its state in stat and its kernel stack."""
        d = self.d / "proc" / str(pid)
        d.mkdir()
        (d / "comm").write_text(comm + "\n")
        (d / "stat").write_text(f"{pid} ({comm}) {state} 2 0 0 0 -1 2129984 0 0\n")
        (d / "stack").write_text(stack)

    def task(self, pid, tid, state, stack):
        """A thread TID of the process PID."""
        d = self.d / "proc" / str(pid) / "task" / str(tid)
        d.mkdir(parents=True)
        (d / "stat").write_text(f"{tid} (a (b) c) {state} 1 0 0 0 -1 0 0 0\n")
        (d / "stack").write_text(stack)
        (d / "status").write_text((self.d / "proc" / str(pid) / "status").read_text())

    def memory(self, cgroup, anon, shmem, file=10**12, kernel=0, slab_reclaimable=0, sock=0):
        d = self.d / "cgroup" / cgroup.lstrip("/")
        d.mkdir(parents=True, exist_ok=True)
        (d / "memory.stat").write_text(
            f"anon {anon}\nfile {file}\nkernel {kernel}\nshmem {shmem}\nsock {sock}\n"
            f"slab_reclaimable {slab_reclaimable}\n"
        )

    def meminfo(self, total_kib, available_kib):
        (self.d / "proc" / "meminfo").write_text(
            f"MemTotal:       {total_kib} kB\nMemFree:        1 kB\nMemAvailable:   {available_kib} kB\n"
        )

    def card(self, place, uuid, minor):
        """A GPU in the driver's own files, as the loaded driver lists each."""
        card = self.d / "proc/driver/nvidia/gpus" / place
        card.mkdir(parents=True)
        (card / "information").write_text(
            f"Model: \t\t NVIDIA X\nIRQ:   \t\t 90\nGPU UUID: \t {uuid}\nBus Location: \t {place}\nDevice Minor: \t {minor}\n"
        )

    def command(self, name, script):
        path = self.d / name
        path.write_text("#!/bin/sh\n" + script)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return str(path)

    def cfg(self, nvidia_smi=None, systemctl=None):
        return {"proc_root": str(self.d / "proc"), "cgroup_root": str(self.d / "cgroup"),
                "textfile": str(self.d / "prom/host-evidence.prom"),
                "nvidia_smi": nvidia_smi or str(self.d / "no-nvidia-smi"),
                "systemctl": systemctl or self.command("systemctl", "exit 0\n"),
                "resolv_conf": str(self.d / "resolv.conf"),  # none: no server is asked
                "run": str(self.d / "run"), "nft": self.command("nft", "echo asked >&2; exit 1\n"),
                "journal": str(self.d / "journal"), "machine_id": str(self.d / "machine-id"), "jobs_only": str(self.d / "jobs-only.json"), "subuid": str(self.d / "subuid"),
                "site_info": str(self.d / "cluster.json")}  # fmt: skip


NVIDIA_SMI = """case "$*" in
  *--query-gpu=uuid,index*) printf 'GPU-aaa, 0\\nGPU-bbb, 1\\n' ;;
  *--query-gpu=index,pci.bus_id,name*) printf '0, 00000000:3D:00.0, NVIDIA A40\\n1, 00000000:41:00.0, Tesla V100-SXM2-32GB\\n' ;;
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
        # The driver numbered the files out of order: a card goes by its NVML index.
        for place, uuid, minor in (("0000:3d:00.0", "GPU-aaa", 1), ("0000:41:00.0", "GPU-bbb", 0)):
            h.card(place, uuid, minor)
        h.process(100, UID, "python", LOGIN)  # a login's, on card 0
        h.process(101, UID, "python", LOGIN)  # the same command again: summed
        h.process(102, UID, "torchrun", JOB)  # a job's own: Slurm says whose
        h.process(103, 0, "dcgmi", "0::/system.slice/nvidia-dcgm.service")  # root's, memory unknown
        values = he.collect(h.cfg(nvidia_smi=h.command("nvidia-smi", NVIDIA_SMI)), now=5)
        gpu = {tuple(dict(labels)[k] for k in ("device", "user", "process")): v
               for (name, labels), v in values.items() if name == "host_evidence_gpu_process_bytes"}  # fmt: skip
        self.assertEqual(gpu, {("nvidia0", ME, "python"): 1536 * MIB, ("nvidia1", he.name_of(0), "dcgmi"): 0})
        # Whose it is decides whom an alert tells: the diagnostic of a service account is
        # no person's.
        cfg = dict(h.cfg(nvidia_smi=h.command("nvidia-smi", NVIDIA_SMI)), people_uids=[UID, UID])
        owners = {dict(labels)["user"]: dict(labels)["owner"] for (name, labels) in he.collect(cfg, now=5)
                  if name == "host_evidence_gpu_process_bytes"}  # fmt: skip
        self.assertEqual(owners, {ME: "person", he.name_of(0): "system"})
        self.assertNotIn(he.prom.key("host_evidence_gpu_outside_jobs_allowed"), values)
        # Where it is off (no Slurm runs, or the site allows it), a GPU in no job is how the
        # host is used: the series that says so, and a person's processes listed for the
        # usage reports (a system account's display server is no one's use), none ended.
        cfg = dict(h.cfg(nvidia_smi=h.command("nvidia-smi", NVIDIA_SMI)), gpu_outside_mode="off",
                   people_uids=[UID, UID])  # fmt: skip
        with mock.patch.object(he.forbidden, "end", side_effect=AssertionError("nothing is ended")):
            off = he.collect(cfg, now=5)
        listed = {tuple(dict(labels)[k] for k in ("device", "user", "process")): v
                  for (name, labels), v in off.items() if name == "host_evidence_gpu_process_bytes"}  # fmt: skip
        self.assertEqual(listed, {("nvidia0", ME, "python"): 1536 * MIB})
        self.assertEqual(off[he.prom.key("host_evidence_gpu_outside_jobs_allowed")], 1)

    def test_each_card_has_the_type_slurm_gives_it(self):
        """The driver numbered the files out of order (NVML index 0 is minor 1): the type
        of a card a File line names follows its minor, matched by the card's PCI bus; a card
        AutoDetect finds has the longest Type that is part of its NVML name as Slurm
        compares it (no File line to read, 2026-12-21); slurmd is never run."""
        h = Host(self)
        for place, uuid, minor in (("0000:3d:00.0", "GPU-aaa", 1), ("0000:41:00.0", "GPU-bbb", 0)):
            h.card(place, uuid, minor)
        conf = h.d / "slurm"
        conf.mkdir()
        (conf / "slurm.conf").write_text("ClusterName=c\n")
        (conf / "gres.conf").write_text(
            "AutoDetect=nvml\n"
            "NodeName=n1 Name=gpu Type=v100 Count=1\n"
            "NodeName=n1 Name=gpu Type=v100-sxm2 Count=1\n"
            "NodeName=n1 Name=gpu Type=a40 File=/dev/nvidia1\n"
            "NodeName=n2 Name=gpu Type=a40 Count=2\n"
            "NodeName=n4 AutoDetect=off\nNodeName=n4 Name=gpu Type=a40 Count=2\n"
        )
        gres = {"conf_dir": str(conf), "node": "n1"}
        cfg = dict(h.cfg(nvidia_smi=h.command("nvidia-smi", NVIDIA_SMI)), gres=gres)
        with mock.patch.dict(os.environ, clear=False) as env:
            env.pop("SLURM_CONF", None)
            values = he.collect(cfg, now=5)
            types = lambda node: he.gpu_types(cfg["nvidia_smi"], cfg["proc_root"], {**gres, "node": node})  # noqa: E731
            self.assertEqual(
                types("n2"), {"nvidia0": "a40", "nvidia1": ""}, "no Type is part of a V100's name"
            )
            self.assertEqual(types("n3"), {"nvidia0": "", "nvidia1": ""}, "a node gres.conf names nowhere")
            self.assertEqual(types("n4"), {"nvidia0": "", "nvidia1": ""}, "no AutoDetect: File lines alone")
        found = {dict(labels)["device"]: dict(labels)["gpu_type"]
                 for (name, labels), v in values.items() if name == "host_evidence_gpu_type"}  # fmt: skip
        self.assertEqual(found, {"nvidia0": "a40", "nvidia1": "v100-sxm2"})
        self.assertEqual(he.gpu_types(cfg["nvidia_smi"], cfg["proc_root"], {}), {}, "no Slurm node")
        self.assertEqual(he.bus_id("00000000:3D:00.0"), "0000:3d:00.0")

    def test_a_persons_process_in_no_job_is_ended_and_nothing_else_is(self):
        """Of five processes on a card: a person's old enough is ended; one of a minute ago
        (on its way into its job), a job's, an administrator's and a system account's stay."""
        h = Host(self)
        hz = he.os.sysconf("SC_CLK_TCK")
        for pid, uid, cgroup, age in ((100, 2001, LOGIN, 600), (101, 2001, LOGIN, 5), (102, 2001, JOB, 600),
                                      (103, 2002, LOGIN, 600), (104, 0, LOGIN, 600)):  # fmt: skip
            h.process(pid, uid, "python", cgroup)
            after = "S 1 1 1 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0"
            (h.d / f"proc/{pid}/stat").write_text(f"{pid} (python) {after} {(1000 - age) * hz} 0\n")
        found = [{"device": "nvidia0", "pid": pid, "uid": uid, "process": "python", "bytes": 1}
                 for pid, uid in ((100, 2001), (101, 2001), (103, 2002), (104, 0))]  # fmt: skip
        cfg = dict(h.cfg(), people_uids=[1000, 60000])
        signalled = []

        def end(pid, start, judge, proc_root, **_):
            judge()
            signalled.append(pid)
            return True

        named = mock.patch.object(he, "name_of", lambda uid: f"u{uid}")
        with named, mock.patch.object(he.forbidden, "end", end), mock.patch("builtins.print"):
            self.assertEqual(he.end_gpu_processes(cfg, found, 1000), ([], found), "no mode: told only")
            ended, left = he.end_gpu_processes(dict(cfg, gpu_outside_mode="enforce"), found, 1000)
        self.assertEqual(sorted(signalled), [100, 103], "an administrator's too")
        self.assertEqual(sorted(e["user"] for e in ended), ["u2001", "u2002"])
        self.assertEqual([r["pid"] for r in left], [101, 104])

    def test_the_commands_of_a_run_share_one_budget(self):
        """What hangs costs its own part: the unit's bound ended the run before it wrote."""
        he.PARTS.clear()
        self.addCleanup(he.PARTS.clear)
        self.addCleanup(he.SPENT.__setitem__, 0, 0.0)
        he.SPENT[0] = 0.0
        with mock.patch.object(he, "TIMEOUT", 0.4), mock.patch.object(he, "BUDGET", 0.5):
            with contextlib.redirect_stderr(io.StringIO()) as said:
                self.assertIsNone(he.answer(["sleep", "5"], "one"))
                self.assertIsNone(he.answer(["sleep", "5"], "two"))
                began = time.monotonic()
                self.assertIsNone(he.answer(["true"], "three"), "not started")
        self.assertLess(time.monotonic() - began, 0.1)
        self.assertLess(he.SPENT[0], 2)
        self.assertEqual(he.PARTS, {"one": False, "two": False, "three": False})
        self.assertIn("three", said.getvalue())

    def test_a_part_that_keeps_failing_keeps_the_time_it_last_answered(self):
        """nvidia-smi refused one query every minute on every node: a line in the journal,
        and the run's own time stayed current."""
        h = Host(self)
        h.card("0000:3d:00.0", "GPU-aaa", 0)
        (h.d / "prom").mkdir()
        key = prom.key("host_evidence_part_last_success_timestamp_seconds", part="nvidia-smi")

        def at(now, script):
            cfg = h.cfg(nvidia_smi=h.command("nvidia-smi", script))
            values = he.collect(cfg, now=now)
            Path(cfg["textfile"]).write_text(prom.render(values))
            return values[key]

        self.assertEqual(at(100, "exit 2\n"), 100, "since when it has not")
        self.assertEqual(at(700, "exit 2\n"), 100)
        self.assertEqual(at(800, "exit 0\n"), 800)
        self.assertEqual(at(900, "exit 2\n"), 800)
        self.assertNotIn(key, he.collect(h.cfg(), now=5), "no nvidia-smi: no such part")

    def test_a_host_without_nvidia_smi_or_with_one_that_fails_reports_the_rest(self):
        h = Host(self)
        h.card("0000:3d:00.0", "GPU-aaa", 0)
        h.memory(f"/user.slice/user-{UID}.slice", 100, 20)
        for nvidia_smi in (None, h.command("nvidia-smi", "echo 'NVIDIA-SMI has failed' >&2; exit 9\n")):
            values = he.collect(h.cfg(nvidia_smi=nvidia_smi), now=5)
            self.assertFalse([k for k in values if k[0] == "host_evidence_gpu_process_bytes"])
            self.assertEqual(
                values[prom.key("host_evidence_user_memory_bytes", user=ME, source="login")], 120
            )
            self.assertEqual(values[prom.key("host_evidence_last_success_timestamp_seconds")], 5)

    def test_a_host_whose_driver_lists_no_card_asks_no_nvidia_smi(self):
        """A CPU node booted from the GPU nodes' image holds nvidia-smi and the driver, with
        no card to load it for: nvidia-smi exits 9 every minute. Nothing runs on a GPU there,
        so it is not asked, and the part is not one the host has."""
        h = Host(self)
        (h.d / "prom").mkdir()
        asked = h.d / "asked"
        cfg = h.cfg(
            nvidia_smi=h.command("nvidia-smi", f"touch {asked}; echo 'NVIDIA-SMI has failed' >&2; exit 9\n")
        )
        values = he.collect(cfg, now=5)
        self.assertFalse(asked.exists())
        self.assertNotIn(
            prom.key("host_evidence_part_last_success_timestamp_seconds", part="nvidia-smi"), values
        )
        self.assertFalse([k for k in values if k[0] == "host_evidence_gpu_process_bytes"])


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

    def test_held_is_what_the_kernel_cannot_drop_its_own_memory_too(self):
        """Its own memory less the slab it may reclaim, and the socket buffers, charged
        apart from it (Linux 6.8 memory.stat); before "kernel" existed, its parts."""
        h = Host(self)
        h.memory("/a", anon=100, shmem=10, kernel=50, slab_reclaimable=20, sock=3)
        self.assertEqual(he.held(str(h.d / "cgroup/a")), 143)
        d = h.d / "cgroup/old"
        d.mkdir()
        (d / "memory.stat").write_text(
            "anon 100\nshmem 10\nkernel_stack 1\npagetables 2\npercpu 4\nslab_reclaimable 20\n"
            "slab_unreclaimable 8\nsock 3\n"
        )
        self.assertEqual(he.held(str(d)), 128)

    def test_held_has_the_huge_pages_where_the_cgroup_counts_them(self):
        """memory.stat lists hugetlb only under the memory_hugetlb_accounting mount option;
        a job's huge pages are not available to the host either."""
        h = Host(self)
        h.memory("/a", anon=100, shmem=10)
        with (h.d / "cgroup/a/memory.stat").open("a") as f:
            f.write("hugetlb 2048\n")
        self.assertEqual(he.held(str(h.d / "cgroup/a")), 2158)

    def test_outside_jobs_is_what_is_not_available_less_what_every_job_holds(self):
        """Both read in one run; a job with no process left still holds its memory."""
        h = Host(self)
        h.meminfo(total_kib=1000, available_kib=400)  # 600 KiB not available
        h.memory("/system.slice/slurmstepd.scope/job_7", anon=200 * 1024, shmem=0, kernel=10 * 1024)
        h.memory("/system.slice/slurmstepd.scope/job_8", anon=100 * 1024, shmem=40 * 1024)
        h.memory("/system.slice/slurmstepd.scope/system", anon=5 * 1024, shmem=0)  # slurmstepd's own
        values = he.collect(h.cfg(), now=5)
        self.assertEqual(values[("host_evidence_memory_outside_jobs_bytes", ())], 250 * 1024)
        self.assertEqual(he.memory_outside_jobs(str(h.d / "proc"), str(h.d / "nowhere")), None)

    def test_no_slurm_scope_no_outside_jobs(self):
        h = Host(self)
        h.meminfo(total_kib=1000, available_kib=400)
        h.memory(f"/user.slice/user-{UID}.slice", anon=1, shmem=0)
        self.assertNotIn(("host_evidence_memory_outside_jobs_bytes", ()), he.collect(h.cfg(), now=5))

    def test_a_cgroup_without_the_v2_counts_is_left_out(self):
        h = Host(self)
        d = h.d / "cgroup/user.slice" / f"user-{UID}.slice"
        d.mkdir(parents=True)
        (d / "memory.stat").write_text("cache 5\nrss 9\n")  # cgroup v1's names
        self.assertFalse([k for k in he.collect(h.cfg(), now=5) if k[0] == "host_evidence_user_memory_bytes"])


class LoginKills(unittest.TestCase):
    def test_a_login_process_killed_at_the_memory_limit_is_an_end_told_after(self):
        """A login process the kernel killed at the person's memory limit
        (their user slice's memory.events oom_kill) is recorded as an end, told by DM; a
        first run compares nothing, and a slice without a limit tells nothing."""
        h = Host(self)
        h.memory(f"/user.slice/user-{UID}.slice", anon=10, shmem=0)
        d = h.d / f"cgroup/user.slice/user-{UID}.slice"
        (d / "memory.max").write_text("1000\n")
        (d / "memory.events").write_text("low 0\nhigh 0\nmax 3\noom 1\noom_kill 1\n")
        cfg = h.cfg()
        Path(cfg["textfile"]).parent.mkdir(parents=True, exist_ok=True)
        ended = prom.key("rule_ended_timestamp_seconds", rule=he.LOGIN_RULE, user=ME)
        first = he.collect(cfg, now=5)
        self.assertEqual(first[prom.key("host_evidence_user_memory_max_bytes", user=ME)], 1000)
        self.assertEqual(first[prom.key(he.OOM_KILLS, user=ME)], 1)
        self.assertNotIn(ended, first, "a first run has no count to compare")
        Path(cfg["textfile"]).write_text(prom.render(first))
        same = he.collect(cfg, now=65)
        self.assertNotIn(ended, same)
        Path(cfg["textfile"]).write_text(prom.render(same))
        (d / "memory.events").write_text("low 0\nhigh 0\nmax 9\noom 2\noom_kill 2\n")
        killed = he.collect(cfg, now=125)
        self.assertEqual(killed[ended], 125)
        Path(cfg["textfile"]).write_text(prom.render(killed))
        self.assertEqual(he.collect(cfg, now=185)[ended], 125, "kept for the hour after")
        (d / "memory.max").write_text("max\n")
        (d / "memory.events").write_text("low 0\nhigh 0\nmax 9\noom 3\noom_kill 3\n")
        later = he.collect(cfg, now=245)
        self.assertEqual(later[ended], 125, "no limit: the host's own OOM killer, no new end")
        self.assertNotIn(prom.key("host_evidence_user_memory_max_bytes", user=ME), later)

    def test_a_kill_at_everyones_limit_is_the_persons_end_too(self):
        """A standalone server has no limit of each person's, only everyone's together
        (user.slice memory.max, the host's memory less the system's reserve): a person's
        process the kernel killed there is told as one at their own."""
        h = Host(self)
        h.memory(f"/user.slice/user-{UID}.slice", anon=10, shmem=0)
        d = h.d / f"cgroup/user.slice/user-{UID}.slice"
        (h.d / "cgroup/user.slice/memory.max").write_text("5000\n")
        (d / "memory.events").write_text("oom_kill 0\n")
        cfg = h.cfg()
        Path(cfg["textfile"]).parent.mkdir(parents=True, exist_ok=True)
        first = he.collect(cfg, now=5)
        self.assertEqual(first[prom.key("host_evidence_people_memory_max_bytes")], 5000)
        Path(cfg["textfile"]).write_text(prom.render(first))
        (d / "memory.events").write_text("oom_kill 1\n")
        ended = prom.key("rule_ended_timestamp_seconds", rule=he.LOGIN_RULE, user=ME)
        self.assertEqual(he.collect(cfg, now=65)[ended], 65)


class Units(unittest.TestCase):
    def test_each_failed_unit_with_its_result_and_how_its_main_process_ended(self):
        h = Host(self)
        values = he.collect(h.cfg(systemctl=h.command("systemctl", SYSTEMCTL)), now=5)
        units = {dict(labels)["name"]: (dict(labels)["result"], dict(labels)["detail"])
                 for (name, labels), _ in values.items() if name == "host_evidence_unit_failed_info"}  # fmt: skip
        self.assertEqual(units, {"train.service": ("exit-code", "exit-code, status 203"),
                                 "home.mount": ("timeout", "timeout"),
                                 "killed.service": ("signal", "signal, signal 9")})  # fmt: skip

    def test_the_next_run_reads_back_what_this_one_wrote(self):
        h = Host(self)
        (h.d / "prom").mkdir()
        cfg = h.cfg(systemctl=h.command("systemctl", SYSTEMCTL))
        first = he.collect(cfg, now=5)
        Path(cfg["textfile"]).write_text(prom.render(first))
        self.assertEqual(set(he.collect(cfg, now=6)), set(first))

    def test_no_failed_unit_and_a_systemctl_that_fails_are_no_series(self):
        h = Host(self)
        for script in ("exit 0\n", "exit 1\n"):
            values = he.collect(h.cfg(systemctl=h.command("systemctl", script)), now=5)
            self.assertEqual(
                list(values),
                [
                    prom.key("host_evidence_jobs_only"),
                    prom.key("host_evidence_boots_judged"),
                    *(
                        prom.key("host_evidence_part_last_success_timestamp_seconds", part=p)
                        for p in ("systemctl", "systemctl list-dependencies")
                    ),
                    prom.key("host_evidence_last_success_timestamp_seconds"),
                ],
            )


def shown(name, state, began, ended, kind="notify", remain="no", by="", load="loaded", restarts=0, stop=""):
    # systemctl show leaves out an ExecStop the unit has none of.
    stops = f"ExecStop={{ path={stop} ; argv[]={stop} }}\\n" if stop else ""
    return (f"Id={name}\\nLoadState={load}\\nActiveState={state}\\nType={kind}\\nRemainAfterExit={remain}\\n{stops}"
            f"TriggeredBy={by}\\nActiveEnterTimestampMonotonic={began}\\nInactiveEnterTimestampMonotonic={ended}\\nNRestarts={restarts}\\n\\n")  # fmt: skip


HOUR = 3600 * 10**6
STOPPED = "".join((
    shown("mariadb.service", "inactive", 5 * 10**6, 9 * 24 * HOUR),  # ran nine days, stopped: the incident
    shown("nfs-server.service", "active", 5 * 10**6, 0, kind="oneshot", remain="yes"),
    shown("exports.service", "inactive", 5 * 10**6, 2 * HOUR, kind="oneshot", remain="yes",
          stop="/usr/sbin/exportfs"),  # stays active: stopped, its stop undid it
    # 2026-12-17: stopped with NetworkManager three days after the boot; its stop runs
    # nothing, so nothing it did was undone.
    shown("NetworkManager-wait-online.service", "inactive", 5 * 10**6, 60 * HOUR, kind="oneshot", remain="yes"),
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


# `ipmitool sel elist` of a node whose mains went and came back, the day's own after an
# entry of a planned reboot (two 0xfe) and a lost one, as read (2026-12-07).
SEL = """ 19c | 11/23/26 | 01:35:14 KST | Unknown #0xfe |  | Asserted
 19e | 12/01/26 | 20:28:32 KST | Unknown #0xff |  | Asserted
 1a0 | 12/07/26 | 16:39:16 KST | Unknown #0xff |  | Asserted
 1a2 | 12/07/26 | 16:42:49 KST | Unknown #0xfe |  | Asserted
 1a3 | 12/07/26 | 16:45:29 KST | Power Supply PS1 Status | Presence detected () | Asserted
 1a4 | 12/07/26 | 16:45:29 KST | Power Supply PS2 Status | Presence detected () | Asserted
"""


class Boot(unittest.TestCase):
    def test_a_boot_is_unclean_when_no_shutdown_came_before_it(self):
        """A node lost power, HostDown resolved at its boot and nothing kept it. Read as NHC's
        check reads it (cluster_tools.boots); its journal in memory, that is said."""
        judged, unclean = prom.key("host_evidence_boots_judged"), prom.key("host_evidence_boot_unclean")
        for ends, on_disk, want in (
            ([(5, False), (1, False)], True, (1, 1)),
            ([(5, True), (1, False)], True, (1, 0)),
            ([(9, True), (5, False), (1, False)], True, (1, 1)),
            ([(1, False)], True, (1, None)),
            ([(5, False), (1, False)], False, (0, None)),
        ):
            with self.subTest(ends=ends, on_disk=on_disk):
                host = test_boots.Host(self, *ends, on_disk=on_disk)
                cfg = {"journalctl": host.command, "journal": str(host.kept), "machine_id": str(host.machine),
                       "ipmi_device": "/nonexistent"}  # fmt: skip
                facts = he.boot_facts(cfg, 60)
                self.assertEqual((facts[judged], facts.get(unclean)), want)
                self.assertNotIn(unclean, he.boot_facts(cfg, 90000), "the first day's alone")

    def test_the_journal_files_left_out_are_counted_beside_it(self):
        left_out = prom.key("host_evidence_journal_files_left_out")
        for says, want in (("", 0), ("Journal file x is truncated, ignoring file.", 1)):
            host = test_boots.Host(self, (5, False), (1, False), says=says)
            cfg = {"journalctl": host.command, "journal": str(host.kept), "machine_id": str(host.machine),
                   "ipmi_device": "/nonexistent"}  # fmt: skip
            self.assertEqual(he.boot_facts(cfg, 60)[left_out], want)
            self.assertNotIn(left_out, he.boot_facts(cfg, 90000))

    def test_every_program_answers_in_one_locale(self):
        """2026-12-21: a host whose locale is Korean had its BMC's dates in Korean in an alert."""
        seen = "import os; print(os.environ.get('LC_ALL'), os.environ.get('LANGUAGE'))"
        with mock.patch.dict(os.environ, {"LC_ALL": "ko_KR.UTF-8", "LANGUAGE": "ko"}):
            for env in (None, dict(os.environ)):
                self.assertEqual(
                    he.proc.outcome([sys.executable, "-c", seen], timeout=20, env=env)[1], "C.UTF-8 None"
                )

    def test_the_bmcs_log_is_read_once_after_an_unclean_boot(self):
        h = Host(self)
        host = test_boots.Host(self, (5, False), (1, False))
        (h.d / "ipmi0").write_text("")
        asked = h.d / "asked"
        tool = h.command("ipmitool", f"echo \"$*\" >> {asked}\ncat <<'EOF'\n{SEL}EOF\n")
        journal = {"journalctl": host.command, "journal": str(host.kept), "machine_id": str(host.machine)}
        cfg = {**h.cfg(), **journal, "ipmitool": tool, "ipmi_device": str(h.d / "ipmi0")}

        def events(uptime):
            values = he.collect(cfg, now=5, uptime=uptime)
            (h.d / "prom").mkdir(exist_ok=True)
            Path(cfg["textfile"]).write_text(prom.render(values))
            self.assertEqual(values[prom.key("host_evidence_boot_unclean")], 1)
            return sorted(
                dict(labels)["event"] for (name, labels) in values if name == "host_evidence_sel_event_info"
            )

        want = ["2026-12-07 16:39:16 KST Unknown #0xff, Asserted",
                "2026-12-07 16:42:49 KST Unknown #0xfe, Asserted",
                "2026-12-07 16:45:29 KST Power Supply PS1 Status, Presence detected (), Asserted",
                "2026-12-07 16:45:29 KST Power Supply PS2 Status, Presence detected (), Asserted"]  # fmt: skip
        self.assertEqual(events(60), [], "the BMC is not asked while the host still boots")
        self.assertEqual(events(200), want)
        self.assertEqual(events(260), want)
        self.assertEqual(asked.read_text(), "sel elist last 16\n", "read once")
        supplies = prom.key("host_evidence_sel_supplies_detected")
        self.assertEqual(
            he.collect(cfg, now=5, uptime=300)[supplies], 2, "every one detected anew: the mains was gone"
        )
        self.assertEqual(events(4000), [])
        self.assertEqual(he.sel_time("12/07/26", "16:45:29"), he.sel_time("12/07/26", "16:45:29 KST"))
        self.assertIsNone(he.sel_time("Pre-Init", "0000000012"))
        self.assertNotIn(prom.key("host_evidence_boot_unclean"), he.collect(cfg, now=5, uptime=90000))


class DnsServers(unittest.TestCase):
    """Nodes named a host that ran no DNS server first, and each lookup waited five seconds
    for it with nothing failing (2026-12-13)."""

    def test_each_server_of_resolv_conf_is_asked_once(self):
        with tempfile.TemporaryDirectory() as d:
            conf = Path(d) / "resolv.conf"
            conf.write_text("search x.example\n# nameserver 192.0.2.9\nnameserver 192.0.2.1\n"
                            "  nameserver 192.0.2.2\nnameserver 192.0.2.1\n")  # fmt: skip
            asked = []
            answers = mock.patch.object(he, "dns_answers", lambda s: asked.append(s) or s.endswith(".2"))
            with answers:
                self.assertEqual(he.dns_servers(conf), {"192.0.2.1": False, "192.0.2.2": True})
            self.assertEqual(asked, ["192.0.2.1", "192.0.2.2"])
            self.assertEqual(he.dns_servers(f"{d}/none"), {})

    def test_any_answer_counts_and_silence_or_a_closed_port_does_not(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server:
            server.bind(("127.0.0.1", 0))
            port = server.getsockname()[1]
            self.assertFalse(he.dns_answers("127.0.0.1", port, wait=0.05), "silent")

            def refuse():
                for _ in range(he.DNS_TRIES + 1):  # the silent round's datagrams, then this one's
                    query, client = server.recvfrom(512)
                    server.sendto(query[:2] + b"\x81\x05" + query[4:], client)  # REFUSED

            threading.Thread(target=refuse, daemon=True).start()
            self.assertTrue(he.dns_answers("127.0.0.1", port, wait=2))
        self.assertFalse(he.dns_answers("127.0.0.1", port, wait=0.05), "nothing listens")

    def test_the_series_names_the_server(self):
        h = Host(self)
        cfg = h.cfg()
        (h.d / "resolv.conf").write_text("nameserver 192.0.2.1\n")
        with mock.patch.object(he, "dns_answers", lambda server: False):
            values = he.collect(cfg, now=5)
        self.assertEqual(values[prom.key("host_evidence_dns_server_up", server="192.0.2.1")], 0)


class Tables(unittest.TestCase):
    """A controller ran two hours without its inbound filter: an image build deleted the
    table, the unit that had loaded it stayed active (2026-12-13)."""

    def missing(self, held, notes=("ingress-policy", "nat-gateway"), arp=True):
        h = Host(self)
        (h.d / "run").mkdir()
        rulesets = {"ingress-policy": "# roles/x\ntable inet ingress_policy {}\ndelete table inet ingress_policy\n"
                                      "table arp ingress_policy {}\ndelete table arp ingress_policy\n"
                                      "table inet ingress_policy {\n}\n" + ("table arp ingress_policy {\n}\n" if arp else ""),
                    "nat-gateway": "table inet nat_gateway {}\ndelete table inet nat_gateway\ntable inet nat_gateway {\n}\n"}  # fmt: skip
        for name in notes:
            (h.d / f"{name}.nft").write_text(rulesets[name])
            (h.d / "run" / f"{name}.loaded").write_text(f"{'0' * 64}  {h.d}/{name}.nft\n")
        (h.d / "run/other.loaded").write_text("yes\n")  # another program's
        cfg = h.cfg()
        if held is not None:
            cfg["nft"] = h.command("nft", f"printf '{held}'\n")
        values = he.collect(cfg, now=5)
        return sorted(
            (dict(labels)["family"], dict(labels)["table"])
            for name, labels in values
            if name == "host_evidence_nft_table_missing_info"
        ), values  # fmt: skip

    def test_a_table_its_unit_loaded_that_the_kernel_lost(self):
        every = "table ip filter\\ntable inet nat_gateway\\ntable inet ingress_policy\\ntable arp ingress_policy\\n"
        self.assertEqual(self.missing(every)[0], [])
        self.assertEqual(
            self.missing("table inet nat_gateway\\ntable ip ingress_policy\\n")[0],
            [("arp", "ingress_policy"), ("inet", "ingress_policy")],
        )
        self.assertEqual(self.missing("")[0][-1], ("inet", "nat_gateway"), "a flushed ruleset")

    def test_a_table_the_ruleset_deletes_and_does_not_make_again_is_not_meant(self):
        # ARP binding off: the ruleset clears the arp table an older one made (2026-12-13).
        held = "table inet nat_gateway\\ntable inet ingress_policy\\n"
        self.assertEqual(self.missing(held, arp=False)[0], [])

    def test_an_nft_that_fails_names_no_table_and_is_the_parts_failure(self):
        part = prom.key("host_evidence_part_last_success_timestamp_seconds", part="nft")
        missing, values = self.missing(None)
        self.assertEqual(missing, [])
        self.assertIn(part, values)
        self.assertNotIn(part, self.missing(None, notes=())[1], "no table loaded: nft is not asked")


class Stopped(unittest.TestCase):
    def test_a_unit_the_boot_starts_that_ran_and_was_stopped(self):
        """2026-12-05: a package's script stopped the accounting database; its unit was
        inactive, not failed, and nothing said so for three hours."""
        h = Host(self)
        values = he.collect(h.cfg(systemctl=h.command("systemctl", SYSTEMCTL_STOPPED)), now=5)
        stopped = sorted(dict(labels)["name"] for (name, labels), _ in values.items()
                         if name == "host_evidence_unit_stopped_info")  # fmt: skip
        self.assertEqual(stopped, ["exports.service", "io-usage.timer", "mariadb.service"])

    def test_a_unit_that_ended_by_itself_and_runs_again(self):
        """2026-12: every container of a controller was removed and started again 10 s
        later; none was failed or stopped when anything looked."""
        text = "".join((
            shown("docker.grafana.service", "active", 2 * HOUR, HOUR, restarts=1),
            shown("deployed.service", "active", 2 * HOUR, HOUR),  # restarted by hand: NRestarts 0
            shown("waited.service", "active", 30 * 10**6, 20 * 10**6, restarts=3),  # the boot's own retries
            shown("getty@tty1.service", "active", 2 * HOUR, HOUR, restarts=2),  # a logout
            shown("dead.service", "failed", 2 * HOUR, HOUR, restarts=5),  # the failed units' alert
        )).replace("\\n", "\n")  # fmt: skip
        units = he.unit_guard.parse(text)
        self.assertEqual(he.restarted_units(units, 3 * 3600.0), {"docker.grafana.service": 3600.0})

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


# The idle stack is as read on a home server's journal thread (2026-12-06); the waiting
# ones are shaped as the kernel prints them for these waits (functions of fs/jbd2,
# mm/filemap.c and fs/nfsd of Linux 6.8).
IDLE = "[<0>] kjournald2+0x26d/0x280\n[<0>] kthread+0xf2/0x120\n[<0>] ret_from_fork+0x47/0x70\n[<0>] ret_from_fork_asm+0x1b/0x30\n"
ORDERED = (
    "[<0>] folio_wait_bit_common+0x13d/0x350\n[<0>] folio_wait_writeback+0x2c/0x90\n"
    "[<0>] __filemap_fdatawait_range+0x7d/0xf0\n[<0>] filemap_fdatawait_range_keep_errors+0x12/0x50\n"
    "[<0>] jbd2_journal_finish_inode_data_buffers+0x1e/0x30\n"
    "[<0>] jbd2_journal_commit_transaction+0x7ef/0x1a40\n[<0>] kjournald2+0xab/0x280\n[<0>] kthread+0xf2/0x120\n"
)
LOG = (
    "[<0>] io_schedule+0x46/0x80\n[<0>] bit_wait_io+0x11/0x80\n[<0>] __wait_on_buffer+0x33/0x50\n"
    "[<0>] jbd2_journal_commit_transaction+0xfc7/0x1a40\n[<0>] kjournald2+0xab/0x280\n"
)
HANDLES = "[<0>] jbd2_journal_wait_updates+0x9a/0x100\n[<0>] jbd2_journal_commit_transaction+0x263/0x1a40\n[<0>] kjournald2+0xab/0x280\n"
NFSD_JOURNAL = (
    "[<0>] wait_transaction_locked+0x8a/0xd0\n[<0>] add_transaction_credits+0xd6/0x2a0\n"
    "[<0>] start_this_handle+0xfb/0x520\n[<0>] jbd2__journal_start+0xfb/0x1e0\n"
    "[<0>] ext4_dirty_inode+0x35/0x80\n[<0>] nfsd_vfs_write+0x2bd/0x6a0 [nfsd]\n[<0>] nfsd+0xd7/0x190 [nfsd]\n"
)
BITMAP = (
    "[<0>] __wait_on_buffer+0x2d/0x40\n[<0>] ext4_wait_block_bitmap+0x9a/0x100\n"
    "[<0>] ext4_mb_init_cache+0x1d1/0x770\n[<0>] ext4_mb_regular_allocator+0x5c1/0xef0\n"
    "[<0>] ext4_mb_new_blocks+0xa6a/0x1110\n[<0>] ext4_ext_map_blocks+0x5c8/0x9b0\n"
)
NFSD_DIRTY = "[<0>] balance_dirty_pages+0x4d9/0xa90\n[<0>] generic_perform_write+0x1a2/0x240\n[<0>] nfsd_vfs_write+0x2bd/0x6a0 [nfsd]\n"
MOUNTINFO = (
    "29 1 8:4 / / rw,relatime shared:1 - ext4 /dev/sda4 rw,errors=remount-ro\n"
    "95 29 8:17 / /home rw,relatime shared:42 - ext4 /dev/sdb1 rw,stripe=256\n"
)


class Journal(unittest.TestCase):
    """2026-12-06: every write on a home server stalled for minutes, the disk half idle,
    and what the journal waited on had to be reasoned out afterwards. The collector
    looks while it happens."""

    def host(self, journal, nfsd=()):
        h = Host(self)
        me = h.d / "proc" / "self"
        me.mkdir()
        (me / "mountinfo").write_text(MOUNTINFO)
        h.thread(1245, "jbd2/sdb1-8", "S", journal)
        h.thread(791, "jbd2/sda4-8", "S", IDLE)
        for i, (state, stack) in enumerate(nfsd):
            h.thread(2000 + i, "nfsd", state, stack)
        h.process(4000, UID, "nfsd", LOGIN)  # a person's program of that name: no stat, no stack
        return h

    def values(self, h, looks=1):
        naps = []
        found = he.collect(h.cfg(), now=1, looks=looks, sleep=naps.append)
        return found, naps

    def test_an_idle_journal_and_idle_servers_are_no_series(self):
        found, naps = self.values(self.host(IDLE, [("I", ""), ("S", "")]), looks=5)
        self.assertFalse(
            [k for k in found if k[0].startswith(("host_evidence_journal", "host_evidence_nfsd"))]
        )
        self.assertEqual(naps, [he.GAP] * 4, "five looks, a second apart")

    def test_a_commit_waiting_for_file_data_is_data_writeback(self):
        h = self.host(ORDERED, [("D", NFSD_JOURNAL), ("D", NFSD_JOURNAL), ("D", NFSD_DIRTY), ("I", "")])
        found, _ = self.values(h, looks=5)
        key = prom.key(
            "host_evidence_journal_wait_ratio", device="sdb1", mountpoint="/home", waits_on="data writeback"
        )
        self.assertEqual(found[key], 1.0)
        self.assertEqual(
            len([k for k in found if k[0] == "host_evidence_journal_wait_ratio"]),
            1,
            "the idle one is not there",
        )
        self.assertEqual(found[prom.key("host_evidence_nfsd_blocked", waits_on="the journal")], 2)
        self.assertEqual(found[prom.key("host_evidence_nfsd_blocked", waits_on="the dirty limit")], 1)

    def test_each_wait_has_its_name_the_narrower_first(self):
        self.assertEqual(he.waits_on(he.frames(ORDERED), he.JOURNAL_WAITS), "data writeback")
        self.assertEqual(he.waits_on(he.frames(LOG), he.JOURNAL_WAITS), "the disk")
        self.assertEqual(he.waits_on(he.frames(HANDLES), he.JOURNAL_WAITS), "open handles")
        self.assertEqual(
            he.waits_on(["schedule", "jbd2_journal_commit_transaction"], he.JOURNAL_WAITS), "other"
        )
        self.assertEqual(he.waits_on(he.frames(NFSD_JOURNAL), he.NFSD_WAITS), "the journal")
        self.assertEqual(he.frames(IDLE)[0], "kjournald2")
        self.assertEqual(he.frames(NFSD_JOURNAL)[-1], "nfsd")

    def test_the_share_of_the_looks_and_the_stack_in_the_units_journal(self):
        h = self.host(ORDERED)
        stacks = iter([ORDERED, IDLE, LOG, ORDERED, IDLE])

        def nap(_):
            (h.d / "proc/1245/stack").write_text(next(stacks))

        (h.d / "proc/1245/stack").write_text(next(stacks))
        import contextlib
        import io

        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            found = he.collect(h.cfg(), now=1, looks=5, sleep=nap)
        labels = {"device": "sdb1", "mountpoint": "/home"}
        self.assertEqual(
            found[prom.key("host_evidence_journal_wait_ratio", waits_on="data writeback", **labels)], 0.4
        )
        self.assertEqual(
            found[prom.key("host_evidence_journal_wait_ratio", waits_on="the disk", **labels)], 0.2
        )
        self.assertEqual(
            said.getvalue().count(
                "jbd2/sdb1 waits on data writeback: folio_wait_bit_common; folio_wait_writeback;"
            ),
            1,
        )
        self.assertEqual(said.getvalue().count("\n"), 2, "each wait once a run")

    def test_a_stack_that_cannot_be_read_is_not_a_wait(self):
        h = self.host(ORDERED, [("D", NFSD_JOURNAL)])
        (h.d / "proc/1245/stack").unlink()  # not root, or the thread is gone
        (h.d / "proc/2000/stack").unlink()
        found, _ = self.values(h)
        self.assertFalse([k for k in found if k[0] == "host_evidence_journal_wait_ratio"])
        self.assertEqual(
            found[prom.key("host_evidence_nfsd_blocked", waits_on="other")], 1, "blocked, on what unknown"
        )

    def test_who_holds_the_journal_open_is_named(self):
        """2026-12-09: writes on a home server took seconds for 22 minutes, the journal at
        "open handles" in every look, and nothing said whose transaction was open."""
        h = self.host(HANDLES)
        h.process(5000, UID, "python3", LOGIN)
        h.task(5000, 5000, "S", "[<0>] futex_wait+0x1/0x2\n")
        h.task(5000, 5001, "D", BITMAP)  # a thread, not the leader
        h.process(5100, 0, "kworker/u96:3+flush-8:16", "0::/")
        h.task(5100, 5100, "D", BITMAP)
        h.process(5200, UID, "waits", LOGIN)
        h.task(5200, 5200, "D", NFSD_JOURNAL)
        h.process(5300, UID, "reads", LOGIN)
        h.task(5300, 5300, "D", "[<0>] folio_wait_bit_common+0x1/0x2\n[<0>] filemap_read+0x1/0x2\n")
        found, _ = self.values(h, looks=2)
        name = "host_evidence_journal_holder_ratio"
        self.assertEqual(
            {k: v for k, v in found.items() if k[0] == name},
            {prom.key(name, user=ME, process="python3"): 1.0,
             prom.key(name, user=he.name_of(0), process="kworker"): 1.0},
        )  # fmt: skip
        (h.d / "proc/1245/stack").write_text(LOG)
        self.assertFalse([k for k in self.values(h)[0] if k[0] == name], "looked for at open handles only")

    def test_a_device_with_no_mount_of_its_name_has_none(self):
        h = self.host(IDLE)
        h.thread(900, "jbd2/dm-3-8", "D", LOG)
        found, _ = self.values(h)
        self.assertEqual(
            found[
                prom.key(
                    "host_evidence_journal_wait_ratio", device="dm-3", mountpoint="", waits_on="the disk"
                )
            ],
            1.0,
        )

    def test_a_logical_volume_has_its_mount(self):
        """jbd2 names the kernel's device (dm-0); mountinfo names an LVM volume by its
        /dev/mapper name: the mountpoint was always empty there."""
        h = self.host(IDLE)
        mountinfo = h.d / "proc" / "self" / "mountinfo"
        mountinfo.write_text(MOUNTINFO + "120 29 253:0 / /scratch rw,relatime shared:60 - ext4 "
                             "/dev/mapper/vg0-scratch rw\n")  # fmt: skip
        (h.d / "proc" / "partitions").write_text(
            "major minor  #blocks  name\n\n   8       16  1000000 sdb\n   8       17   999000 sdb1\n"
            " 253        0  5000000 dm-0\n"
        )
        h.thread(901, "jbd2/dm-0-8", "D", LOG)
        found, _ = self.values(h)
        key = prom.key(
            "host_evidence_journal_wait_ratio", device="dm-0", mountpoint="/scratch", waits_on="the disk"
        )
        self.assertEqual(found[key], 1.0)
        self.assertEqual(he.mount_of(str(h.d / "proc"), "sdb1"), "/home", "a partition still by its name")


def outside(values):
    return {(dict(labels)["user"], dict(labels)["process"]): v
            for (name, labels), v in values.items() if name == "host_evidence_outside_job_processes"}  # fmt: skip


class JobsOnly(unittest.TestCase):
    """A jobs-only host (roles/node_user_policy): each person's processes in no job."""

    def host(self, exempt=()):
        h = Host(self)
        rule = {
            "managed_by": "roles/node_user_policy",
            "uid_min": UID,
            "uid_max": UID + 10,
            "exempt": list(exempt),
        }
        import json

        (h.d / "jobs-only.json").write_text(json.dumps(rule))
        (h.d / "subuid").write_text(f"{ME}:500000:65536\nnobody-range:700000:10\n")
        return h

    def test_a_persons_processes_outside_every_job_by_command(self):
        h = self.host()
        h.process(10, UID, "python", JOB)  # in a job: never
        h.process(11, UID, "cron-task", "0::/system.slice/cron.service")
        h.process(12, UID, "cron-task", "0::/system.slice/cron.service")
        h.process(13, UID, "systemd", f"0::/user.slice/user-{UID}.slice/user@{UID}.service/init.scope")
        h.process(14, 500123, "conmon", "0::/user.slice")  # a rootless container's, by its range
        h.process(15, 0, "sshd", "0::/system.slice/ssh.service")  # root: no person
        h.process(16, 120, "chronyd", "0::/system.slice/chrony.service")  # a system account
        h.process(17, UID + 60000, "nobody-ish", "0::/system.slice/x.service")  # above uid_max
        h.process(18, UID, "stepd-child", "0::/system.slice/slurmstepd.scope/system")  # Slurm's, in no job
        values = he.collect(h.cfg(), now=5)
        self.assertEqual(values[prom.key("host_evidence_jobs_only")], 1)
        self.assertEqual(outside(values), {
            (ME, "cron-task"): 2, (ME, "systemd"): 1, (ME, "conmon"): 1, (ME, "stepd-child"): 1,
        })  # fmt: skip

    def test_a_service_account_in_the_range_is_no_person(self):
        """2026-12-15: deepops' service accounts hold numbers in a person's range (slurm's
        22078; cluster-bot's forced commands on every node were a person's processes)."""
        h = self.host()
        (h.d / "cluster.json").write_text(he.json.dumps({"service_uids": [UID + 2]}))
        h.process(11, UID, "cron-task", "0::/system.slice/cron.service")
        h.process(12, UID + 2, "sh", "0::/user.slice/user-1.slice/session-1.scope")
        values = he.collect(h.cfg(), now=5)
        self.assertEqual(outside(values), {(ME, "cron-task"): 1})

    def test_nothing_is_ended_while_the_site_facts_do_not_say_who_is_a_service(self):
        """2026-12-26: with a broken cluster.json no account was a service, so a service in the
        people's range was a person, whose processes the rules end."""
        h = self.host()
        h.process(11, UID, "tmux", "0::/system.slice/ssh.service")
        hz = he.os.sysconf("SC_CLK_TCK")
        (h.d / "proc/11/stat").write_text(f"11 (tmux) S 1 1 1 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 {400 * hz} 0\n")
        cfg, facts = dict(h.cfg(), outside_mode="enforce"), h.d / "cluster.json"
        unread = prom.key("host_evidence_site_facts_unread")
        for text in ("{", "{}", None):
            he.accounts.site._read.cache_clear()
            facts.unlink() if text is None else facts.write_text(text)
            with (
                self.subTest(text),
                mock.patch.object(he.forbidden, "end") as end,
                mock.patch.object(he.forbidden, "say") as say,
            ):
                values = he.collect(cfg, now=5000, uptime=1000)
                end.assert_not_called()
                self.assertEqual((values[unread], outside(values)), (1, {}))
                self.assertIn("nobody is taken for a person", say.call_args_list[0].args[0])
        he.accounts.site._read.cache_clear()
        facts.write_text('{"service_uids": []}')
        with mock.patch.object(he.forbidden, "end", return_value=True) as end, mock.patch("builtins.print"):
            self.assertNotIn(unread, he.collect(cfg, now=5000, uptime=1000))
        end.assert_called_once()

    def test_a_persons_process_in_no_job_is_ended_where_the_rule_enforces(self):
        """Using a computing node outside Slurm is forbidden, whatever
        the process. One that has run a minute is ended and said for an hour; one just
        started (on its way into its job), a job's and one of the rule's own exempt stay."""
        h = self.host(exempt=[he.name_of(UID + 1)])
        hz = he.os.sysconf("SC_CLK_TCK")
        for pid, uid, comm, cgroup, age in ((11, UID, "tmux", "0::/system.slice/ssh.service", 600),
                                            (12, 500123, "conmon", "0::/user.slice", 600),
                                            (13, UID, "python", "0::/system.slice/ssh.service", 5),
                                            (14, UID, "python", JOB, 600),
                                            (15, UID + 1, "tmux", "0::/system.slice/ssh.service", 600)):  # fmt: skip
            h.process(pid, uid, comm, cgroup)
            after = "S 1 1 1 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0"
            (h.d / f"proc/{pid}/stat").write_text(f"{pid} ({comm}) {after} {(1000 - age) * hz} 0\n")
        cfg = dict(h.cfg(), outside_mode="enforce")
        signalled = []

        def end(pid, start, judge, proc_root, **_):
            judge()
            signalled.append(pid)
            return True

        with mock.patch.object(he.forbidden, "end", end), mock.patch("builtins.print"):
            values = he.collect(cfg, now=5000, uptime=1000)
        self.assertEqual(sorted(signalled), [11, 12])
        self.assertEqual(outside(values), {(ME, "python"): 1}, "the young one is still counted")
        ended = {(dict(labels)["user"], dict(labels)["process"]) for (name, labels) in values
                 if name == "rule_ended_timestamp_seconds" and dict(labels)["rule"] == "process-outside-job"}  # fmt: skip
        self.assertEqual(ended, {(ME, "tmux"), (ME, "conmon")})

    def test_nobody_is_ended_while_the_directory_does_not_answer(self):
        """2026-12-26: the exempt are known by name, and while sssd was out of reach an
        exempt administrator was a number: the processes were ended. So it is where the name
        came at the first look and not at the second, right before the signal."""
        h = self.host(exempt=["admin1"])
        hz = he.os.sysconf("SC_CLK_TCK")
        for pid, uid in ((11, 2001), (12, 2004)):
            h.process(pid, uid, "tmux", "0::/system.slice/ssh.service")
            after = "S 1 1 1 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0"
            (h.d / f"proc/{pid}/stat").write_text(f"{pid} (tmux) {after} {400 * hz} 0\n")
        cfg = dict(h.cfg(), outside_mode="enforce")
        cfg["people_uids"] = [1000, 60000]
        rule = h.d / "jobs-only.json"
        rule.write_text(he.json.dumps({"uid_min": 1000, "uid_max": 60000, "exempt": ["admin1"]}))
        logins, signalled, asked = {2001: "user1", 2004: "admin1"}, [], []

        def end(pid, start, judge, proc_root, **_):
            judge()
            signalled.append(pid)
            return True

        def run(answers):
            asked.clear()
            signalled.clear()

            def getpwuid(uid):
                asked.append(uid)
                if uid not in logins or not answers(uid):
                    raise KeyError(uid)
                return mock.Mock(pw_name=logins[uid])

            with mock.patch.object(he.forbidden, "end", end), mock.patch("builtins.print"):
                with mock.patch("pwd.getpwuid", getpwuid):
                    values = he.collect(cfg, now=5000, uptime=1000)
            return list(signalled), values.get(prom.key("rule_unnamed_accounts", rule="process-outside-job"))

        self.assertEqual(run(lambda uid: True), ([11], None))
        self.assertEqual(run(lambda uid: False), ([], 2))
        self.assertEqual(run(lambda uid: uid == 2001), ([11], 1), "an answer for some only")
        self.assertEqual(run(lambda uid: asked.count(uid) < 3), ([], None), "silent at the last look")

    def test_the_exempt_are_not_counted(self):
        h = self.host(exempt=[ME])
        h.process(11, UID, "tmux", "0::/system.slice/ssh.service")
        h.process(14, 500123, "conmon", "0::/user.slice")
        self.assertEqual(outside(he.collect(h.cfg(), now=5)), {})

    def test_a_host_without_the_rule_reports_none(self):
        h = Host(self)
        h.process(11, UID, "tmux", LOGIN)
        values = he.collect(h.cfg(), now=5)
        self.assertEqual(values[prom.key("host_evidence_jobs_only")], 0)
        self.assertEqual(outside(values), {})

    def test_a_broken_rule_fails_the_run(self):
        h = Host(self)
        for text in (
            "{",
            "[]",
            '{"uid_min": 1000, "exempt": []}',
            '{"uid_min": "1000", "uid_max": 60000, "exempt": []}',
        ):
            (h.d / "jobs-only.json").write_text(text)
            with self.assertRaises(he.config.ConfigError, msg=text):
                he.collect(h.cfg(), now=5)

    def test_the_default_path_is_the_roles(self):
        import yaml

        paths = yaml.safe_load((ROOT / "roles/deepops_paths/defaults/main.yml").read_text())
        self.assertEqual(he.JOBS_ONLY, paths["deepops_jobs_only_file"])

    def test_an_old_config_without_the_keys_still_loads(self):
        import json

        h = Host(self)
        cfg = {k: v for k, v in h.cfg().items() if k not in ("jobs_only", "subuid")}
        path = h.d / "config.json"
        path.write_text(json.dumps(cfg))
        self.assertNotIn("jobs_only", he.load_config(str(path)))

    def test_a_mode_nobody_knows_is_refused(self):
        # It was read as report: the rule ended nothing and no run said why.
        import json

        h = Host(self)
        path = h.d / "config.json"
        for key in ("outside_mode", "gpu_outside_mode"):
            for value in ("enforce", "report", "off", "enforced"):
                path.write_text(json.dumps({**h.cfg(), "people_uids": [1000, 60000], key: value}))
                with self.subTest(key=key, value=value):
                    if value == "enforced":
                        with self.assertRaisesRegex(he.config.ConfigError, f"{key} is one of"):
                            he.load_config(str(path))
                    else:
                        self.assertEqual(he.load_config(str(path))[key], value)

    def test_a_host_that_is_no_login_node_loads_empty_login_leftovers(self):
        # roles/host_evidence writes {} there; 2026-12-15 it failed every compute node.
        import json

        h = Host(self)
        path = h.d / "config.json"
        for value, loaded in (({}, {}), ({"modes": {}}, None)):
            path.write_text(json.dumps({**h.cfg(), "login_leftovers": value}))
            if loaded is None:
                with self.assertRaises(he.config.ConfigError):
                    he.load_config(str(path))
            else:
                self.assertEqual(he.load_config(str(path))["login_leftovers"], loaded)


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
