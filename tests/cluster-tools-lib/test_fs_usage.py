"""cluster_tools.fs_usage: what each job, login and service asked of the watched
filesystems, from a stand-in bpftrace that prints what the role's program prints (its
maps in text, then the end marker), over a cgroup tree of real directories (their inode
numbers are the cgroup ids the program keys by)."""

import contextlib
import errno
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "tests/lib"))
import bounds  # noqa: E402
from cluster_tools import fs_usage  # noqa: E402

UID = os.getuid()
NAME = fs_usage.user_of(UID)
GPFS = 52  # the kernel's dev_t of 0:52
OTHER = 99  # a filesystem no longer mounted


class Host:
    """A host: its cgroup tree with a job, a login and a service, a mountinfo with a GPFS
    filesystem mounted twice (a bind of a directory of it), and stand-in bpftrace,
    scontrol and squeue."""

    def __init__(self, d):
        self.d = Path(d)
        self.cg = self.d / "cgroup"
        self.job = self.cg / "system.slice/slurmstepd.scope/job_77"
        (self.job / "step_0/user/task_0").mkdir(parents=True)
        (self.cg / "system.slice/slurmstepd.scope/system").mkdir()
        (self.job / "step_0/user/task_0/cgroup.procs").write_text(f"{os.getpid()}\n")
        self.login = self.cg / f"user.slice/user-{UID}.slice/session-4.scope"
        self.login.mkdir(parents=True)
        self.service = self.cg / "system.slice/backup.service"
        self.service.mkdir(parents=True)
        (self.d / "mountinfo").write_text(
            "29 1 8:4 / / rw,relatime shared:1 - xfs /dev/sda4 rw\n"
            "60 29 0:52 /apps /opt/apps rw,relatime shared:30 - gpfs home rw\n"
            "61 29 0:52 / /gpfs/home rw,relatime shared:31 - gpfs home rw\n"
        )
        for name, text in (("scontrol", f"echo 'PID JOBID STEPID LOCALID GLOBALID'; echo '{os.getpid()} 77 0 0 0'"),
                           ("squeue", "echo '77|lab-a|gpu'")):  # fmt: skip
            path = self.d / name
            path.write_text(f"#!/bin/sh\n{text}\n")
            path.chmod(0o755)
        self.bpftrace = self.d / "bpftrace"

    def ids(self):
        return {"job": self.job.stat().st_ino, "login": self.login.stat().st_ino,
                "service": self.service.stat().st_ino}  # fmt: skip

    def program(self, runs, tail="exit 3"):
        """The stand-in: each of RUNS (one per start, a list of prints, each a list of
        lines) printed in turn, then TAIL."""
        counter = self.d / "runs"
        cases = []
        for i, prints in enumerate(runs):
            body = "\n".join("cat <<'EOF'\n" + "\n".join(lines + [f"fs-usage end {n}"]) + "\nEOF\nsleep 0.1"
                             for n, lines in enumerate(prints))  # fmt: skip
            cases.append(f"{i}) {body} ;;")
        self.bpftrace.write_text(
            "#!/bin/sh\n"
            f'echo "$@" > {self.d}/argv\n'
            f"n=$(cat {counter} 2>/dev/null || echo 0); echo $((n + 1)) > {counter}\n"
            f"case $n in\n" + "\n".join(cases) + f"\nesac\n{tail}\n"
        )
        self.bpftrace.chmod(0o755)

    def cfg(self, **kw):
        return {"bpftrace": str(self.bpftrace), "program": "fs-usage.bt", "textfile": str(self.d / "fs-usage.prom"),
                "state_file": str(self.d / "state.json"), "filesystems": ["gpfs", "nfs", "nfs4"],
                "cgroup_root": str(self.cg), "mountinfo": str(self.d / "mountinfo"),
                "scontrol": str(self.d / "scontrol"), "squeue": str(self.d / "squeue"), **kw}  # fmt: skip


def lines(ids, n=1):
    return [
        f"@ops[{ids['job']}, {GPFS}, 1]: {10 * n}",
        f"@ops[{ids['job']}, {GPFS}, 5]: {300 * n}",
        f"@ops[{ids['job']}, {OTHER}, 3]: {2 * n}",
        f"@ops[{ids['login']}, {GPFS}, 6]: {7 * n}",
        f"@ops[{ids['service']}, {GPFS}, 12]: {1 * n}",
        f"@ops[123456789, {GPFS}, 9]: {4 * n}",  # a cgroup gone before it was seen
        f"@bytes[{ids['job']}, {GPFS}, 1]: {4096 * n}",
        f"@bytes[{ids['login']}, {GPFS}, 2]: {100 * n}",
        f"@ns[{GPFS}, 5]: {2_000_000_000 * n}",
    ]


def run(h, **kw):
    seen = []
    real = fs_usage.write_textfile

    def keep(path, text, *a):
        seen.append(text)
        real(path, text, *a)

    fs_usage.write_textfile = keep
    try:
        rc = fs_usage.run(h.cfg(**kw))
    finally:
        fs_usage.write_textfile = real
    return rc, seen


def labels(
    scope, cgroup="", job_id="", user="", account="", partition="", mountpoint="/gpfs/home", fstype="gpfs"
):
    return (f'scope="{scope}",cgroup="{cgroup}",job_id="{job_id}",user="{user}",account="{account}",'
            f'partition="{partition}",mountpoint="{mountpoint}",fstype="{fstype}"')  # fmt: skip


JOB = labels("job", "job_77", "77", NAME, "lab-a", "gpu")


class Parse(unittest.TestCase):
    def test_rows(self):
        maps = fs_usage.parse(
            ["@ops[1, 52, 5]: 9", "@bytes[1, 52, 2]: 10", "@ns[52, 5]: 30", "@start[3, 1]: 4", "junk"]
        )
        self.assertEqual(maps, {"ops": {(1, 52, 5): 9}, "bytes": {(1, 52, 2): 10}, "ns": {(52, 5): 30}})

    def test_mounts_name_each_filesystem_by_its_root(self):
        with tempfile.TemporaryDirectory() as d:
            h = Host(d)
            self.assertEqual(
                fs_usage.mounts(h.cfg()["mountinfo"], ["gpfs"]), {"0:52": ("/gpfs/home", "gpfs")}
            )

    def test_a_mount_whose_path_the_kernel_escapes(self):
        with tempfile.TemporaryDirectory() as d:
            table = Path(d, "mountinfo")
            table.write_text("40 29 0:52 / /a\\040b\\011c\\134d rw - gpfs data rw\n")
            self.assertEqual(fs_usage.mounts(str(table), ["gpfs"]), {"0:52": ("/a b\tc\\d", "gpfs")})

    def test_level_is_the_job_directory_under_slurms_scope(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(fs_usage.level(Host(d).cg), 3)
            self.assertEqual(fs_usage.level(Path(d) / "none"), fs_usage.LEVEL)

    def test_config_names_known_filesystems_within_the_programs_slots(self):
        with tempfile.TemporaryDirectory() as d:
            path, host = Path(d) / "c.json", Host(d)
            for bad in (["zfs"], [], list(fs_usage.MAGIC)):
                cfg = {**host.cfg(), "filesystems": bad}
                path.write_text(json.dumps(cfg))
                with self.assertRaises(fs_usage.config.ConfigError, msg=bad):
                    fs_usage.load_config(str(path))
            path.write_text(json.dumps({**host.cfg(), "stall_seconds": 0}))
            with self.assertRaisesRegex(fs_usage.config.ConfigError, "stall_seconds"):
                fs_usage.load_config(str(path))
            path.write_text(json.dumps({**host.cfg(), "filesystems": ["gpfs", "lustre", "nfs", "nfs4"]}))
            self.assertEqual(
                fs_usage.magics(fs_usage.load_config(str(path))["filesystems"]),
                [0x47504653, 0x0BD00BD0, 0x6969],
            )


class Run(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.h = Host(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_each_source_by_filesystem_and_operation(self):
        h = self.h
        h.program([[lines(h.ids(), 1), lines(h.ids(), 2)]])
        rc, seen = run(h)
        self.assertEqual(rc, 1, "the program exited: so does this, its unit restarts it")
        self.assertEqual(
            (h.d / "argv").read_text().split()[-3:],
            ["3", str(0x47504653), str(0x6969)],
            "the job level, and each magic once (nfs and nfs4 share one)",
        )
        last = seen[-1]
        self.assertIn(
            f'fs_usage_operations_total{{{JOB},op="read"}} 20', last, "the totals of the last print"
        )
        self.assertIn(f'fs_usage_operations_total{{{JOB},op="getattr"}} 600', last)
        self.assertIn(f"fs_usage_read_bytes_total{{{JOB}}} 8192", last)
        self.assertIn(f'fs_usage_operations_total{{{labels("job", "job_77", "77", NAME, "lab-a", "gpu", "", "")},op="open"}} 4',
                      last, "a filesystem no longer mounted")  # fmt: skip
        self.assertIn(f'fs_usage_operations_total{{{labels("login", user=NAME)},op="readdir"}} 14', last)
        self.assertIn(f"fs_usage_written_bytes_total{{{labels('login', user=NAME)}}} 200", last)
        self.assertIn(f'fs_usage_operations_total{{{labels("system", "backup.service")},op="fsync"}} 2', last)
        self.assertIn(f'fs_usage_operations_total{{{labels("other")},op="remove"}} 8', last)
        self.assertIn(
            'fs_usage_operation_seconds_total{mountpoint="/gpfs/home",fstype="gpfs",op="getattr"} 4', last
        )
        self.assertIn("fs_usage_up 1", last)
        self.assertFalse(Path(h.cfg()["textfile"]).exists(), "no frozen counts once it stopped")

    def test_slurm_that_does_not_answer_is_told_by_this_program(self):
        self.h.program([[lines(self.h.ids())]])
        with contextlib.redirect_stderr(io.StringIO()) as err:
            run(self.h, scontrol="/nonexistent/scontrol")
        self.assertIn("fs-usage: /nonexistent/scontrol listpids:", err.getvalue())
        self.assertNotIn("io-usage", err.getvalue())

    def test_the_totals_go_on_across_the_programs_restarts(self):
        h = self.h
        h.program([[lines(h.ids(), 1)], [lines(h.ids(), 3)]])
        real = fs_usage.MAX_KEYS
        fs_usage.MAX_KEYS = 8  # six keys in @ops: three quarters of it
        try:
            rc, seen = run(h)
        finally:
            fs_usage.MAX_KEYS = real
        self.assertEqual(rc, 1)
        self.assertIn(
            f'fs_usage_operations_total{{{JOB},op="read"}} 40',
            seen[-1],
            "10 of the first run, 30 of the second",
        )
        self.assertIn("fs_usage_restarts_total 1", seen[-1])
        self.assertIn('op="getattr"} 8', seen[-1], "the time on this host too")
        h.program([[lines(h.ids(), 1)]])
        (h.d / "runs").unlink()
        rc, seen = run(h)
        self.assertIn(
            f'fs_usage_operations_total{{{JOB},op="read"}} 50', seen[-1], "and across the unit's restarts"
        )

    def test_what_was_shown_is_saved_and_a_full_disk_leaves_no_frozen_counts(self):
        """The totals shown are never past the ones the next run begins with: a counter that
        goes back reads as that much new traffic. Totals that cannot be saved end the run,
        and the textfile with it: it stayed, frozen, with what the last print had shown."""
        h, saved = self.h, []
        real = fs_usage.write_atomic

        def disk(path, text, mode=0o644):
            if len(saved) == 2:
                raise OSError(errno.ENOSPC, "No space left on device", path)
            saved.append(json.loads(text))
            real(path, text, mode)

        config = h.d / "fs-usage.json"
        config.write_text(json.dumps(h.cfg()))
        h.program([[lines(h.ids(), n) for n in (1, 2, 3)]])
        shown = []
        with mock.patch.object(fs_usage, "write_atomic", disk), \
             mock.patch.object(fs_usage, "write_textfile", lambda path, text: (shown.append(text), real(path, text))), \
             contextlib.redirect_stderr(io.StringIO()) as err:  # fmt: skip
            rc = fs_usage.main([str(config)])
        self.assertNotEqual(rc, 0)
        self.assertEqual(err.getvalue(), f"fs-usage: {h.d}/state.json: No space left on device\n")
        self.assertFalse(Path(h.cfg()["textfile"]).exists())
        self.assertEqual(len(shown), 2, "a print that is not saved is not shown")
        for text, state in zip(shown, saved):
            self.assertEqual(
                fs_usage.textfile(fs_usage.Tally(state), 0).splitlines()[:3], text.splitlines()[:3]
            )
            job = next(v for k, v in state["done"].items() if json.loads(k)[2] == "77" and "read" in v["ops"])
            self.assertIn(f'{{{JOB},op="read"}} {job["ops"]["read"]}', text)

    def test_a_program_that_stops_printing_is_stopped(self):
        h = self.h
        h.program([[lines(h.ids())]], tail="sleep 60")
        rc, _ = run(h, stall_seconds=1)
        self.assertEqual(rc, 1)
        self.assertFalse(Path(h.cfg()["textfile"]).exists())


PROGRAM = ROOT / "roles/fs_usage/files/fs-usage.bt"


class Program(unittest.TestCase):
    """The role's program as bpftrace takes it."""

    def test_the_climb_up_the_cgroup_tree_counts_in_one_signed_type(self):
        # bpftrace 0.23 types $cg->level - $1 unsigned, and the $up-- that follows
        # signed: the program is refused ("Type mismatch for $up") unless both are int64.
        text = PROGRAM.read_text()
        sets = re.findall(r"\$up = ([^;]+);", text)
        self.assertTrue(sets)
        self.assertEqual(set(sets), {"(int64)$cg->level - (int64)$1"})

    def test_it_reads_only_what_every_platform_s_kernel_has(self):
        # What a kernel of one platform lacks, bpftrace refuses there at the start: each of
        # these is gone from one of 6.12 (Rocky Linux 10) and 7.0 (Ubuntu 26.04).
        text = re.sub(r"//.*", "", PROGRAM.read_text())
        self.assertNotRegex(text, r"args\.inode\b", "do_dentry_open's argument, until 6.12")
        self.assertNotRegex(text, r"kn->parent\b", "__parent in 7.0")
        self.assertNotRegex(text, r"rd->old_dir\b", "renamedata's, until 7.0")
        create = re.search(r"^fexit:vfs_create\n\{.*?^\}", text, re.S | re.M)[0]
        self.assertNotIn("args.dir", create, "vfs_create's argument, until 7.0")

    def test_a_close_is_counted_where_close_2_goes(self):
        # close(2) calls filp_flush itself, never filp_close, in every platform's kernel (5.14
        # of Rocky Linux 9.6 on, 6.8, 6.12, 7.0): counted at filp_close alone, a file closed
        # by its program was not seen, only those left open at its exit.
        text = PROGRAM.read_text()
        for function in ("filp_flush", "filp_close"):
            for kind in ("fentry", "fexit"):
                self.assertEqual(len(re.findall(rf"^{kind}:{function}$", text, re.M)), 1)
        ends = re.findall(r"^fexit:filp_\w+\n\{.*?^\}", text, re.S | re.M)
        self.assertTrue(all("&& @start[tid, 4])" in e and "delete(@start[tid, 4])" in e for e in ends))

    def test_each_call_is_counted_at_a_function_the_kernels_pass(self):
        """A probe on a function its callers have folded in attaches and never fires: no stat,
        splice or fdatasync was counted on any platform."""
        text = re.sub(r"//.*", "", PROGRAM.read_text())
        probed = set(re.findall(r"^f(?:entry|exit):(\w+)$", text, re.M))
        self.assertLessEqual({"vfs_getattr_nosec", "splice_file_to_pipe", "splice_direct_to_actor"}, probed)
        self.assertFalse({"vfs_getattr", "vfs_splice_read", "do_splice_read"} & probed)
        for call in ("fsync", "fdatasync"):
            for way in ("enter", "exit"):
                self.assertRegex(text, rf"tracepoint:syscalls:sys_{way}_{call}\b")
        # fsync(2) passes vfs_fsync_range inside: the one that ends first counts it, alone.
        ends = re.findall(
            r"^(?:fexit:vfs_fsync_range|tracepoint:syscalls:sys_exit_fsync,.*?)\n.*?^\}", text, re.S | re.M
        )
        self.assertEqual(len(ends), 2)
        self.assertTrue(all("@start[tid, 12])" in e and "delete(@start[tid, 12])" in e for e in ends))

    def test_a_short_command_counts_for_what_started_it(self):
        """Of a script that starts a cp for each file, no cp is there long enough to be judged:
        nobody was named, however long it went on. Every count goes by the nearest ancestor that
        was there when the program began, by the clock nsecs is."""
        text = PROGRAM.read_text()
        self.assertIn("@begun = nsecs;", re.search(r"^BEGIN\n\{.*?^\}", text, re.S | re.M)[0])
        whose = re.findall(r"if \(\$8\) \{\n(.*?)\n\t+\}\n", text, re.S)
        self.assertEqual(len(whose), len(re.findall(r"\$who = \(uint64\)\$cg->kn->id;", text)))
        self.assertEqual({re.sub(r"\s+", " ", w).strip() for w in whose}, {
            "$t = curtask->group_leader; unroll(8) { if ($t->start_boottime > @begun) "
            "{ $t = $t->real_parent->group_leader; } } $who = (uint64)$t->tgid;"})  # fmt: skip

    def test_a_directory_made_counts_whatever_vfs_mkdir_returns(self):
        # 0 or -errno; in 7.0 the new dentry (a kernel address, negative as an int64) or -errno.
        text = re.search(r"^fexit:vfs_mkdir\n\{.*?^\}", PROGRAM.read_text(), re.S | re.M)[0]
        self.assertIn("$r = (int64)retval;", text)
        condition = re.search(r"if \((\$r .*)\) \{", text)[1].replace("$r", "r").replace("||", "or")
        dentry = 0xFFFF888012345678 - 2**64
        made = {r: eval(condition, {"r": r}) for r in (0, -1, -17, -4095, dentry)}
        self.assertEqual(made, {0: True, -1: False, -17: False, -4095: False, dentry: True})

    @unittest.skipUnless(shutil.which("bpftrace") and os.geteuid() == 0, "bpftrace, as root")
    def test_bpftrace_takes_it(self):
        r = subprocess.run(
            ["bpftrace", "--dry-run", str(PROGRAM), "3", "0x47504653", "0", "0", "0", "0", "0"],
            capture_output=True, text=True, timeout=bounds.CHILD,
        )  # fmt: skip
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])


class Expire(unittest.TestCase):
    def test_a_source_gone_keeps_its_totals_for_the_grace_then_goes(self):
        with tempfile.TemporaryDirectory() as d:
            h = Host(d)
            ids, cfg = h.ids(), h.cfg(grace_seconds=600)
            paths = fs_usage.cgroups(h.cg)
            devs = fs_usage.mounts(cfg["mountinfo"], cfg["filesystems"])
            tally = fs_usage.Tally()
            tally.update(fs_usage.parse(lines(ids)), paths, devs, cfg, lambda: {str(os.getpid()): "77"}, 1000)
            gone = {k: v for k, v in paths.items() if k != ids["job"]}
            tally.update(fs_usage.parse(lines(ids, 2)), gone, devs, cfg, dict, 1500)
            self.assertIn(
                f'{JOB},op="read"}} 20', fs_usage.textfile(tally, 1500), "within the grace: its final totals"
            )
            tally.update(fs_usage.parse(lines(ids, 2)), gone, devs, cfg, dict, 1700)
            text = fs_usage.textfile(tally, 1700)
            self.assertNotIn('scope="job"', text, "past the grace: gone")
            self.assertIn('scope="login"', text)
            self.assertEqual(tally.jobs, {}, "nor is the job remembered")


if __name__ == "__main__":
    unittest.main()
