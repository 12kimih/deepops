"""cluster_tools.io_usage: what each job and login is counted, from a stand-in /proc and
cgroup tree and a stand-in scontrol listpids. The jobs sit under SLUID-named cgroups, as
Slurm 26.05 lays them out: before, a job was found only by a job_<id> directory, so on
26.05 no job was ever counted (2026-11-27)."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import io_usage  # noqa: E402

UID = os.getuid()
NAME = io_usage.name_of(UID)


class Host:
    def __init__(self, d):
        self.d = Path(d)
        self.proc, self.cg, self.sys = self.d / "proc", self.d / "cg", self.d / "sys"
        for p in (self.proc, self.cg, self.sys, self.d / "bin"):
            p.mkdir()
        self.listed, self.scontrol = {}, self.d / "bin/scontrol"
        self.scontrol.write_text(
            f'#!/bin/sh\necho "$*" >> {self.d}/calls\n'
            f"[ -f {self.d}/listpids ] || {{ echo 'Unable to contact slurmstepd' >&2; exit 1; }}\n"
            f"cat {self.d}/listpids\n"
        )
        self.scontrol.chmod(0o755)

    def task(self, pid, job, rchar, wchar, **kw):
        """A task of job JOB, under its SLUID-named cgroup (sluid(JOB))."""
        self.pid(pid, STEP.format(sluid(job)), rchar, wchar, job=job, **kw)

    def listpids(self, up=True):
        """What scontrol listpids prints (the processes listed so far), or, UP false, a
        failing scontrol."""
        path = self.d / "listpids"
        if not up:
            path.unlink(missing_ok=True)
            return
        rows = ["PID      JOBID    STEPID   LOCALID GLOBALID"]
        rows += [f"{pid:<8} {job:<8} batch    0       0" for pid, job in self.listed.items()]
        path.write_text("\n".join(rows) + "\n")

    def calls(self):
        path = self.d / "calls"
        return path.read_text().splitlines() if path.exists() else []

    def pid(
        self,
        pid,
        cgroup,
        rchar,
        wchar,
        uid=UID,
        ppid=1,
        start=100,
        job=None,
        syscr=1,
        syscw=1,
        read_bytes=0,
        write_bytes=0,
        cancelled=0,
    ):
        """A process; JOB: the job id listpids gives it."""
        if job is not None:
            self.listed[str(pid)] = str(job)
            self.listpids()
        p = self.proc / str(pid)
        p.mkdir(exist_ok=True)
        (p / "stat").write_text(f"{pid} (a b) S {ppid} " + " ".join(["0"] * 17) + f" {start} 0 0\n")
        (p / "cgroup").write_text(f"0::{cgroup}\n")
        (p / "io").write_text(
            f"rchar: {rchar}\nwchar: {wchar}\nsyscr: {syscr}\nsyscw: {syscw}\n"
            f"read_bytes: {read_bytes}\nwrite_bytes: {write_bytes}\n"
            f"cancelled_write_bytes: {cancelled}\n"
        )
        (p / "status").write_text(f"Name:\tx\nPPid:\t{ppid}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")

    def gone(self, pid):
        self.listed.pop(str(pid), None)
        for f in (self.proc / str(pid)).iterdir():
            f.unlink()
        (self.proc / str(pid)).rmdir()

    def cfg(self):
        return {"proc_root": str(self.proc), "cgroup_root": str(self.cg), "sys_root": str(self.sys),
                "slices": ["system.slice", "user.slice"], "textfile": str(self.d / "prom/io-usage.prom"),
                "state_file": str(self.d / "state/state.json"), "scontrol": str(self.scontrol),
                "mmpmon": str(self.d / "bin/mmpmon"), "mmdiag": str(self.d / "bin/mmdiag")}  # fmt: skip

    def text(self):
        return (self.d / "prom/io-usage.prom").read_text()


STEP = "/system.slice/slurmstepd.scope/{}/step_0/user/task_0"


def sluid(job):
    """A SLUID-like name for JOB's cgroup: opaque to io_usage."""
    return f"s{job:013d}"


def series(job, user=NAME, cgroup=None):
    return f'job_id="{job}",cgroup="{cgroup or sluid(int(job))}",user="{user}"'


class Jobs(unittest.TestCase):
    def test_a_jobs_processes_are_summed_under_its_user_and_others_are_not_counted(self):
        with tempfile.TemporaryDirectory() as d:
            h = Host(d)
            h.task(10, 7, 100, 10)
            h.task(11, 7, 50, 5)
            h.pid(12, f"/system.slice/slurmstepd.scope/{sluid(7)}/step_0/slurm", 1, 1, uid=0)
            h.pid(13, "/system.slice/cron.service", 999, 999)
            h.task(14, 70, 3, 4)
            io_usage.run(h.cfg(), now=1000)
            text = h.text()
            self.assertIn(f"io_usage_job_read_bytes_total{{{series(7)}}} 151", text)
            self.assertIn(f"io_usage_job_written_bytes_total{{{series(7)}}} 16", text)
            self.assertIn(f"io_usage_job_read_bytes_total{{{series(70)}}} 3", text)
            self.assertNotIn("999", text)
            self.assertIn("io_usage_last_success_timestamp_seconds{} 1000", text)

    def test_the_counter_never_goes_back_when_a_process_takes_its_counts_away(self):
        with tempfile.TemporaryDirectory() as d:
            h = Host(d)
            h.task(10, 7, 100, 10)
            h.task(11, 7, 50, 5)
            io_usage.run(h.cfg())
            h.gone(11)  # a step ended, its counts went with slurmstepd
            h.task(10, 7, 120, 10)
            io_usage.run(h.cfg())
            self.assertIn(series(7), h.text())
            self.assertIn(f"io_usage_job_read_bytes_total{{{series(7)}}} 170", h.text())
            h.task(10, 7, 130, 10)
            io_usage.run(h.cfg())
            self.assertIn(f"io_usage_job_read_bytes_total{{{series(7)}}} 180", h.text())

    def test_the_calls_are_counted_beside_the_bytes_and_kept_like_them(self):
        """syscr and syscw: many small reads load a hard disk as few large ones do not
        (the rules split a node's disk time by them with the bytes)."""
        with tempfile.TemporaryDirectory() as d:
            h = Host(d)
            h.task(10, 7, 100, 10, syscr=25, syscw=3)
            h.task(11, 7, 50, 5, syscr=5, syscw=2)
            io_usage.run(h.cfg())
            self.assertIn(f"io_usage_job_read_syscalls_total{{{series(7)}}} 30", h.text())
            self.assertIn(f"io_usage_job_written_syscalls_total{{{series(7)}}} 5", h.text())
            h.gone(11)
            h.task(10, 7, 100, 10, syscr=26, syscw=3)
            io_usage.run(h.cfg())
            self.assertIn(
                f"io_usage_job_read_syscalls_total{{{series(7)}}} 31", h.text(), "the gone one's kept"
            )

    def test_what_a_job_fetched_from_storage_is_counted_apart_from_its_calls(self):
        """read_bytes and write_bytes less cancelled_write_bytes: a job reading its local
        /tmp through the page cache moves much through rchar and fetches nothing, so its
        syscall volume is no proof of NFS traffic (the I/O rule's guard)."""
        with tempfile.TemporaryDirectory() as d:
            h = Host(d)
            h.task(10, 7, 10_000, 500, read_bytes=300, write_bytes=200, cancelled=50)
            h.task(11, 7, 1, 1, read_bytes=20, write_bytes=10, cancelled=30)  # more cancelled: 0, never below
            io_usage.run(h.cfg())
            self.assertIn(f"io_usage_job_storage_read_bytes_total{{{series(7)}}} 320", h.text())
            self.assertIn(f"io_usage_job_storage_written_bytes_total{{{series(7)}}} 150", h.text())
            h.gone(11)
            h.task(10, 7, 10_000, 500, read_bytes=400, write_bytes=200, cancelled=50)
            io_usage.run(h.cfg())
            self.assertIn(
                f"io_usage_job_storage_read_bytes_total{{{series(7)}}} 420", h.text(), "the gone one's kept"
            )

    def test_a_jobs_local_disk_io_comes_from_its_cgroup_io_stat_where_there_is_one(self):
        with tempfile.TemporaryDirectory() as d:
            h = Host(d)
            h.task(10, 7, 100, 10)
            h.task(11, 8, 100, 10)
            job7 = h.cg / f"system.slice/slurmstepd.scope/{sluid(7)}"
            job7.mkdir(parents=True)
            (job7 / "io.stat").write_text("259:0 rbytes=4096 wbytes=8192 rios=1 wios=2 dbytes=0 dios=0\n")
            io_usage.run(h.cfg())
            text = h.text()
            labels = series(7) + ',device="259:0"'
            self.assertIn(f"io_usage_job_local_read_bytes_total{{{labels}}} 4096", text)
            self.assertIn(f"io_usage_job_local_written_bytes_total{{{labels}}} 8192", text)
            self.assertNotIn(f'cgroup="{sluid(8)}",user="{NAME}",device', text, "no io.stat, no series")
            self.assertIn("io_usage_job_local_unmeasured{} 1", text)

    def test_a_state_of_bytes_only_still_counts_on(self):
        """A state file written before the calls were counted: [rchar, wchar, ppid] each."""
        with tempfile.TemporaryDirectory() as d:
            h = Host(d)
            h.task(10, 7, 100, 10)
            io_usage.run(h.cfg())
            state = json.loads(Path(h.cfg()["state_file"]).read_text())
            for job in state.values():
                job["procs"] = {k: v[:3] for k, v in job["procs"].items()}
                job["lost"] = [7, 0]
                job["procs"]["99:1"] = [5, 5, "1"]  # gone since, taking its counts
            Path(h.cfg()["state_file"]).write_text(json.dumps(state))
            io_usage.run(h.cfg())
            self.assertIn(f"io_usage_job_read_bytes_total{{{series(7)}}} 112", h.text())
            self.assertIn(f"io_usage_job_read_syscalls_total{{{series(7)}}} 1", h.text())

    def test_a_counter_never_goes_back(self):
        """A child reaped between the read of its parent and its own is in neither: a drop
        would read as a restart from 0, and the job's whole total as new."""
        with tempfile.TemporaryDirectory() as d:
            h = Host(d)
            figures = []
            h.task(10, 7, 100, 10)
            h.task(11, 7, 50, 5, ppid=10)
            for parent in (100, 100, 170, 200):
                h.task(10, 7, parent, 10)
                io_usage.run(h.cfg())
                figures.append(next(int(line.split()[-1]) for line in h.text().splitlines()
                                    if line.startswith(f"io_usage_job_read_bytes_total{{{series(7)}}}")))  # fmt: skip
                if len(figures) == 1:
                    h.gone(11)
            self.assertEqual(figures, [150, 150, 170, 200])

    def test_a_child_reaped_into_its_parent_is_not_counted_twice(self):
        with tempfile.TemporaryDirectory() as d:
            h = Host(d)
            h.task(10, 7, 100, 10)
            h.task(11, 7, 50, 5, ppid=10)
            io_usage.run(h.cfg())
            h.gone(11)
            h.task(10, 7, 100 + 60, 10 + 5)  # the child's last 60/5 now in its parent
            io_usage.run(h.cfg())
            self.assertIn(f"io_usage_job_read_bytes_total{{{series(7)}}} 160", h.text())
            self.assertIn(f"io_usage_job_written_bytes_total{{{series(7)}}} 15", h.text())

    def test_a_reused_pid_is_another_process(self):
        with tempfile.TemporaryDirectory() as d:
            h = Host(d)
            h.task(10, 7, 100, 10, start=100)
            h.task(20, 7, 1, 1)
            io_usage.run(h.cfg())
            h.task(10, 7, 5, 0, start=200)  # pid 10 exited (parent outside) and came back
            io_usage.run(h.cfg())
            self.assertIn(f"io_usage_job_read_bytes_total{{{series(7)}}} 106", h.text())

    def test_a_finished_job_leaves_the_file_and_the_state(self):
        with tempfile.TemporaryDirectory() as d:
            h = Host(d)
            h.task(10, 7, 100, 10)
            io_usage.run(h.cfg())
            h.gone(10)
            io_usage.run(h.cfg())
            self.assertNotIn(sluid(7), h.text())
            self.assertEqual(json.loads(Path(h.cfg()["state_file"]).read_text()), {})

    def test_a_job_of_root_alone_is_roots(self):
        with tempfile.TemporaryDirectory() as d:
            h = Host(d)
            h.task(10, 8, 5, 5, uid=0)
            io_usage.run(h.cfg())
            self.assertIn(series(8, "root"), h.text())


class JobIds(unittest.TestCase):
    """Which job a job cgroup is comes from Slurm (scontrol listpids), never its name."""

    def test_the_job_id_layout_of_older_slurm_is_counted_the_same_way(self):
        with tempfile.TemporaryDirectory() as d:
            h = Host(d)
            h.pid(10, STEP.format("job_7"), 100, 10, job=7)
            io_usage.run(h.cfg())
            self.assertIn(f"io_usage_job_read_bytes_total{{{series(7, cgroup='job_7')}}} 100", h.text())

    def test_a_job_slurm_does_not_name_is_counted_with_no_id_and_said(self):
        with tempfile.TemporaryDirectory() as d:
            h = Host(d)
            h.pid(10, STEP.format(sluid(7)), 100, 10)  # listpids lists nothing for it
            h.task(11, 8, 5, 5)
            io_usage.run(h.cfg())
            text = h.text()
            self.assertIn(
                f'io_usage_job_read_bytes_total{{job_id="",cgroup="{sluid(7)}",user="{NAME}"}} 100', text
            )
            self.assertIn(f"io_usage_job_read_bytes_total{{{series(8)}}} 5", text)
            self.assertIn("io_usage_job_unmapped{} 1", text)

    def test_scontrol_failing_leaves_the_counts_and_says_so(self):
        with tempfile.TemporaryDirectory() as d:
            h = Host(d)
            h.task(10, 7, 100, 10)
            h.listpids(up=False)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(io_usage.run(h.cfg()), 0)
            self.assertIn(
                f'io_usage_job_read_bytes_total{{job_id="",cgroup="{sluid(7)}",user="{NAME}"}} 100', h.text()
            )
            self.assertIn("io_usage_job_unmapped{} 1", h.text())
            self.assertIn("Unable to contact slurmstepd", err.getvalue())

    def test_a_job_id_once_known_is_kept(self):
        with tempfile.TemporaryDirectory() as d:
            h = Host(d)
            h.task(10, 7, 100, 10)
            io_usage.run(h.cfg())
            h.listpids(up=False)
            with contextlib.redirect_stderr(io.StringIO()):
                io_usage.run(h.cfg())
            self.assertIn(f"io_usage_job_read_bytes_total{{{series(7)}}} 100", h.text())
            self.assertIn("io_usage_job_unmapped{} 0", h.text())

    def test_listpids_is_asked_once_and_only_with_a_job_on_the_node(self):
        with tempfile.TemporaryDirectory() as d:
            h = Host(d)
            h.pid(13, "/user.slice/user-1000.slice/session-1.scope", 9, 9)
            io_usage.run(h.cfg())
            self.assertEqual(h.calls(), [])
            h.task(10, 7, 1, 1)
            h.task(11, 8, 1, 1)
            io_usage.run(h.cfg())
            self.assertEqual(h.calls(), ["listpids"])

    def test_listpids_is_read_by_its_header(self):
        with tempfile.TemporaryDirectory() as d:
            h = Host(d)
            (h.d / "listpids").write_text("JOBID PID STEPID LOCALID GLOBALID\n42 10 batch 0 0\n- 11 - - -\n")
            self.assertEqual(io_usage.listpids(str(h.scontrol)), {"10": "42"})


class Config(unittest.TestCase):
    def test_scontrol_is_optional_and_the_role_gives_the_slurm_installs(self):
        self.assertIn("scontrol", io_usage.CONFIG_OPTIONAL)
        self.assertNotIn("scontrol", io_usage.CONFIG_KEYS)
        vars_ = (ROOT / "roles/io_usage/vars/main.yml").read_text()
        self.assertIn('scontrol: "{{ slurm_install_prefix }}/bin/scontrol"', vars_)


class Logins(unittest.TestCase):
    def test_each_logins_disk_io_and_the_slices_waits(self):
        with tempfile.TemporaryDirectory() as d:
            h = Host(d)
            slice_ = h.cg / "user.slice" / f"user-{UID}.slice"
            slice_.mkdir(parents=True)
            (slice_ / "io.stat").write_text("8:16 rbytes=4096 wbytes=8192 rios=1 wios=2 dbytes=0 dios=0\n")
            (h.cg / "user.slice" / "io.pressure").write_text(
                "some avg10=0.00 avg60=0.00 avg300=0.00 total=2500000\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=1000000\n"
            )
            dev = h.sys / "dev/block/8:16"
            dev.mkdir(parents=True)
            (dev / "uevent").write_text("MAJOR=8\nMINOR=16\nDEVNAME=sdb\nDEVTYPE=disk\n")
            io_usage.run(h.cfg())
            text = h.text()
            self.assertIn(f'io_usage_login_read_bytes_total{{user="{NAME}",device="sdb"}} 4096', text)
            self.assertIn(f'io_usage_login_written_bytes_total{{user="{NAME}",device="sdb"}} 8192', text)
            self.assertIn('io_usage_slice_pressure_seconds_total{slice="user.slice",kind="some"} 2.5', text)
            self.assertIn(f'io_usage_login_read_ios_total{{user="{NAME}",device="sdb"}} 1', text)
            self.assertIn(f'io_usage_login_written_ios_total{{user="{NAME}",device="sdb"}} 2', text)
            self.assertNotIn(
                "io_usage_login_cost_seconds_total{", text, "no iocost, no cost.usage, no series"
            )
            self.assertNotIn('slice="system.slice"', text, "a slice without the file is left out")

    def test_the_disk_time_iocost_charged_while_it_is_on(self):
        """blk-iocost's ioc_pd_stat adds cost.usage (microseconds) to io.stat while iocost
        is on for the disk; the root cgroup alone also shows cost.vrate."""
        with tempfile.TemporaryDirectory() as d:
            h = Host(d)
            slice_ = h.cg / "user.slice" / f"user-{UID}.slice"
            slice_.mkdir(parents=True)
            (slice_ / "io.stat").write_text(
                "8:16 rbytes=4096 wbytes=0 rios=1 wios=0 dbytes=0 dios=0 cost.usage=2500000\n"
            )
            dev = h.sys / "dev/block/8:16"
            dev.mkdir(parents=True)
            (dev / "uevent").write_text("MAJOR=8\nMINOR=16\nDEVNAME=sdb\nDEVTYPE=disk\n")
            io_usage.run(h.cfg())
            self.assertIn(f'io_usage_login_cost_seconds_total{{user="{NAME}",device="sdb"}} 2.5', h.text())

    def test_a_logins_calls_are_summed_and_never_go_back(self):
        """On a login node a network filesystem is in no disk's io.stat."""
        with tempfile.TemporaryDirectory() as d:
            h = Host(d)
            session = f"/user.slice/user-{UID}.slice/session-1.scope"
            h.pid(20, session, 100, 10)
            h.pid(21, session, 1000, 1, uid=0)  # sudo: the login's still
            h.task(10, 7, 5, 5)
            io_usage.run(h.cfg(), now=1000)
            row = f'io_usage_login_syscall_read_bytes_total{{user="{NAME}"}}'
            self.assertIn(f"{row} 1100", h.text())
            self.assertIn("io_usage_job_unmapped{} 0", h.text(), "a login is no job")
            h.gone(21)
            io_usage.run(h.cfg(), now=1060)
            self.assertIn(f"{row} 1100", h.text())


class Scale(unittest.TestCase):
    """What a Storage Scale node counts itself (mmpmon -p, as 5.2.3 prints it)."""

    LINES = (
        "_fs_io_s_ _n_ 192.0.2.21 _nn_ n21 _rc_ 0 _t_ 1797118840 _tu_ 207915 _cl_ storage _fs_ data _d_ 8"
        " _br_ 3048 _bw_ 7 _oc_ 2 _cc_ 1 _rdc_ 4 _wc_ 5 _dir_ 6 _iu_ 3\n"
        "_fs_io_s_ _n_ 192.0.2.21 _nn_ n21 _rc_ 0 _t_ 1797118840 _tu_ 207915 _cl_ storage _fs_ home _d_ 24"
        " _br_ 184742101 _bw_ 0 _oc_ 745 _cc_ 721 _rdc_ 4589 _wc_ 0 _dir_ 59 _iu_ 97\n"
    )

    def count(self, script):
        with tempfile.TemporaryDirectory() as d:
            h = Host(d)
            if script is not None:
                (h.d / "bin/mmpmon").write_text("#!/bin/sh\n" + script)
                (h.d / "bin/mmpmon").chmod(0o755)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                io_usage.run(h.cfg(), now=1000)
            return [
                line for line in h.text().splitlines() if line.startswith("io_usage_scale_")
            ], err.getvalue()

    def test_each_filesystems_counts(self):
        rows, said = self.count(
            f"read -r ask; [ \"$1 $ask\" = '-p fs_io_s' ] && printf '%s' '{self.LINES}'\n"
        )
        self.assertIn('io_usage_scale_read_bytes_total{filesystem="home"} 184742101', rows)
        self.assertIn('io_usage_scale_written_bytes_total{filesystem="data"} 7', rows)
        self.assertIn('io_usage_scale_inode_updates_total{filesystem="data"} 3', rows)
        self.assertEqual((len(rows), said), (16, ""))

    def test_no_client_has_none_and_one_that_is_down_says_so(self):
        self.assertEqual(self.count(None), ([], ""))
        rows, said = self.count("echo 'mmpmon: daemon is down' >&2; exit 1\n")
        self.assertEqual(rows, [])
        self.assertIn("daemon is down", said)


class Waiters(unittest.TestCase):
    """The Storage Scale daemon's waiting threads (mmdiag --waiters -Y, as 5.2.3 prints it)."""

    LINES = (
        "mmdiag:waiters:HEADER:version:reserved:reserved:threadId:threadAddr:threadName:waitStartTime:waitTime:"
        "isMonitored:condVarAddr:condVarName:condVarReason:mutexAddr:mutexName:auxReason:delayTime:delayReason:\n"
        "mmdiag:waiters:0:1:::4027175:000000009000B9F0:InodePrefetchWorkerThread:2026-12-15_09%3A39%3A39+0900:0.0006:"
        "monitored::::000001802095EFC0:InodePrefetchMutex::::\n"
        "mmdiag:waiters:0:1:::172099:000000007002C380:FileBlockReadFetchHandlerThread:2026-12-15_09%3A39%3A39+0900:"
        "12.5000:monitored::::::::\n"
    )

    def count(self, script):
        with tempfile.TemporaryDirectory() as d:
            h = Host(d)
            if script is not None:
                (h.d / "bin/mmdiag").write_text("#!/bin/sh\n" + script)
                (h.d / "bin/mmdiag").chmod(0o755)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                io_usage.run(h.cfg(), now=1000)
            return [
                line for line in h.text().splitlines() if "waiter" in line and not line.startswith("#")
            ], err.getvalue()

    def test_how_many_wait_and_the_longest(self):
        rows, said = self.count(f"[ \"$*\" = '--waiters -Y' ] && cat <<'EOF'\n{self.LINES}EOF\n")
        self.assertEqual(rows, ["io_usage_scale_waiters{} 2", "io_usage_scale_longest_waiter_seconds{} 12.5"])
        self.assertEqual(said, "")

    def test_none_waiting_is_zero_and_no_client_has_none(self):
        header = self.LINES.splitlines()[0]
        rows, _ = self.count(f"cat <<'EOF'\n{header}\nEOF\n")
        self.assertEqual(rows, ["io_usage_scale_waiters{} 0", "io_usage_scale_longest_waiter_seconds{} 0.0"])
        self.assertEqual(self.count(None), ([], ""))
        rows, said = self.count("echo 'mmdiag: daemon is down' >&2; exit 1\n")
        self.assertEqual(rows, [])
        self.assertIn("daemon is down", said)


class Services(unittest.TestCase):
    def test_a_system_services_io_on_the_measured_disks_only(self):
        """The weekly walk of every file was a third of the writes of a home disk during
        its stalls, and no count named it."""
        with tempfile.TemporaryDirectory() as d:
            h = Host(d)
            for name in ("scan.service", "home.mount", "backup.slice"):
                (h.cg / "system.slice" / name).mkdir(parents=True)
                (h.cg / "system.slice" / name / "io.stat").write_text(
                    "8:16 rbytes=4096 wbytes=8192 rios=1 wios=2 dbytes=0 dios=0\n8:0 rbytes=1 wbytes=1 rios=1 wios=1\n"
                )
            for number, name in (("8:16", "sdb"), ("8:0", "sda")):
                (h.sys / "dev/block" / number).mkdir(parents=True)
                (h.sys / "dev/block" / number / "uevent").write_text(f"DEVNAME={name}\n")
            rows = io_usage.services(str(h.cg), str(h.sys), {"sdb"})
            self.assertEqual(
                rows, [("scan.service", "sdb", {"rbytes": 4096, "wbytes": 8192, "rios": 1, "wios": 2})]
            )
            text = io_usage.textfile({}, [], [], 1, service_rows=rows)
            self.assertIn('io_usage_service_written_ios_total{service="scan.service",device="sdb"} 2\n', text)
            self.assertEqual(io_usage.services(str(h.cg), str(h.sys), set()), [], "no measured mount here")


class DeviceMounts(unittest.TestCase):
    """Which local disk holds each measured mount, so a login's io.stat lines (named by
    disk) are charged to the mount without iocost (it stays off)."""

    def disks(self, sys_root, mounts):
        """A stand-in sysfs: each mount's filesystem a partition (or the whole device)."""
        numbers = {}
        for mount, (disk, part, major, base, minor) in mounts.items():
            whole = sys_root / "devices" / disk
            whole.mkdir(parents=True, exist_ok=True)
            (whole / "dev").write_text(f"{major}:{base}\n")
            (whole / "uevent").write_text(f"DEVNAME={disk}\n")
            node = whole / part if part else whole
            if part:
                node.mkdir()
                (node / "partition").write_text("1\n")
                (node / "dev").write_text(f"{major}:{minor}\n")
            (sys_root / "dev/block").mkdir(parents=True, exist_ok=True)
            (sys_root / "dev/block" / f"{major}:{minor}").symlink_to(node)
            if part:
                (sys_root / "dev/block" / f"{major}:{base}").symlink_to(whole)
            numbers[mount] = os.makedev(major, minor)
        return numbers

    def test_a_partitions_disk_by_its_kernel_name_nvme_too_and_nfs_left_out(self):
        with tempfile.TemporaryDirectory() as d:
            h = Host(d)
            numbers = self.disks(h.sys, {"/home": ("sdb", "sdb1", 8, 16, 17), "/data": ("nvme0n1", "nvme0n1p2", 259, 0, 2),
                                         "/raw": ("sdc", "", 8, 32, 32)})  # fmt: skip
            numbers["/scratch"] = os.makedev(0, 51)  # an NFS mount: no block device
            with mock.patch("cluster_tools.blockdev.device_number", lambda m: numbers[m]):
                rows = io_usage.device_mounts(["/data", "/home", "/raw", "/scratch"], str(h.sys))
                self.assertEqual(rows, [("nvme0n1", "/data"), ("sdb", "/home"), ("sdc", "/raw")])
                io_usage.run({**h.cfg(), "mounts": ["/home", "/scratch"]})
            text = h.text()
            self.assertIn('io_usage_device_mount{device="sdb",mountpoint="/home"} 1', text)
            self.assertNotIn('mountpoint="/scratch"', text)

    def test_a_mount_not_here_and_a_config_without_mounts_name_none(self):
        with tempfile.TemporaryDirectory() as d:
            h = Host(d)
            self.assertEqual(io_usage.device_mounts([str(Path(d, "gone"))], str(h.sys)), [])
            io_usage.run(h.cfg())
            self.assertNotIn("io_usage_device_mount{", h.text())


if __name__ == "__main__":
    unittest.main()
