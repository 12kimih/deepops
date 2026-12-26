"""fs_usage: the filesystem probe over a cgroup tree of real directories, whose inode numbers
are the ids it keys by: jobs, logins and services that come, end and are known late."""

import json
import random
import re

from devices import ENV, NAMES, STOPPED, answers, broken_configs, config, failing_writes, probe
from judge import NOW, Case, unreadable

SCOPE = "system.slice/slurmstepd.scope"
JOB, JOB8, LOGIN, SERVICE, INIT = (
    f"{SCOPE}/job_7",
    f"{SCOPE}/job_8",
    "user.slice/user-1001.slice/session-4.scope",
    "system.slice/backup.service",
    "init.scope",
)
TREE = {
    f"{JOB}/step_0/user/task_0": [10, 11],
    f"{JOB}/step_batch": [12],
    f"{JOB8}/step_0/user/task_0": [20],
    f"{SCOPE}/system": [],
    LOGIN: [30],
    "user.slice/user-4242.slice/x": [],
    SERVICE: [40],
    INIT: [1],
    "machine.slice/deep/er": [],
}
OWNERS = {10: 1001, 11: 1001, 12: 0, 20: 1003, 30: 1001, 40: 0, 1: 0}
GPFS, NFS, GONE = 52, 60, 99
CONFIG = {
    "bpftrace": "bpftrace",
    "program": "fs-usage.bt",
    "textfile": "prom/fs.prom",
    "state_file": "state/fs.json",
    "filesystems": ["gpfs", "nfs", "nfs4"],
    "cgroup_root": "cg",
    "proc_root": "proc",
    "mountinfo": "mountinfo",
}
MOUNTINFO = ("29 1 8:4 / / rw,relatime shared:1 - xfs /dev/sda4 rw\n60 29 0:52 /apps /opt/apps rw,relatime shared:30 - gpfs home rw\n61 29 0:52 / /gpfs/home rw,relatime shared:31 - gpfs home rw\n"
             "62 29 0:60 /export /srv/my\\040data rw - nfs4 server:/export rw\n63 29 0:60 /export /again rw - nfs4 server:/export rw\n64 29 0:61 / /other rw - tmpfs x rw\n")  # fmt: skip
PASSWD = "root:x:0:0:root:/root:/bin/sh\nuser1:x:1001:1001::/:/bin/sh\n김철수:x:1003:1003::/:/bin/sh\n"
PIDS = "cat <<'EOF'\nPID JOBID STEPID LOCALID GLOBALID\n10 7 0 0 0\n11 7 0 0 0\n20 8 0 0 0\nEOF\n"
SQUEUE = 'case "$*" in *--jobs=7,8*) echo "7|lab|gpu"; echo "8|lab-sub|cpu";; *--jobs=7*) echo "7|lab|gpu";; *--jobs=8*) echo " 8|lab-sub|cpu ";; *) echo "slurm_load_jobs error: Invalid job id specified" >&2; exit 1;; esac\n'


def rows(times=1):
    """One print: `{path}` is the id of the cgroup at the path."""
    return "\n".join([
        f"@ops[{{{JOB}}}, {GPFS}, 1]: {10 * times}", f"@ops[{{{JOB}}}, {GPFS}, 5]: {300 * times}", f"@ops[{{{JOB}}}, {GONE}, 3]: {2 * times}", f"@ops[{{{JOB8}}}, {NFS}, 2]: {5 * times}", f"@ops[{{{LOGIN}}}, {GPFS}, 6]: {7 * times}",
        f"@ops[{{{SERVICE}}}, {GPFS}, 12]: {times}", f"@ops[{{{INIT}}}, {NFS}, 4]: 3", f"@ops[123456789012, {GPFS}, 9]: {4 * times}", f"@ops[{{{JOB}}}, {GPFS}, 13]: 5",
        f"@bytes[{{{JOB}}}, {GPFS}, 1]: {4096 * times}", f"@bytes[{{{LOGIN}}}, {GPFS}, 2]: {100 * times}", f"@bytes[{{{JOB8}}}, {NFS}, 2]: 77", f"@bytes[{{{JOB8}}}, {NFS}, 3]: 1",
        f"@ns[{GPFS}, 5]: {2000000001 * times}", f"@ns[{NFS}, 1]: 7", f"@ns[{NFS}, 99]: 7", "@start[3, 1]: 4", "",
    ])  # fmt: skip


def cases():
    out = []

    def plain(name, args, files, script, tree=None, prepare=None, host=(), **kw):
        tree = TREE if tree is None else tree

        def prepared(top):
            for path, pids in tree.items():
                (top / "cg" / path).mkdir(parents=True, exist_ok=True)
                (top / "cg" / path / "cgroup.procs").write_text("".join(f"{pid}\n" for pid in pids))
            for path in [
                p for p in (top / "cg").rglob("*") if p.is_dir() and not (p / "cgroup.procs").exists()
            ]:
                (path / "cgroup.procs").write_text("")
            for pid, uid in OWNERS.items():
                (top / "proc" / str(pid)).mkdir(parents=True)
                (top / "proc" / str(pid) / "status").write_text(
                    f"Name:\tx\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n"
                )
            if prepare:
                prepare(top)
            own = top / "answers/bpftrace"
            # Beside the run's directory: the numbers are another run's others.
            said = re.sub(
                r"(?<=\[)\{([a-z][^{}\n ]*)\}",
                lambda m: str((top / "cg" / m[1]).stat().st_ino),
                own.read_text(),
            )
            (top.parent / "bpftrace.sh").write_text(said)
            own.write_text('. "$ANSWERS/../../bpftrace.sh"\n')

        given = {
            **answers(bpftrace=script, scontrol=PIDS, squeue=SQUEUE),
            "mountinfo": MOUNTINFO,
            "passwd": PASSWD,
            "now": f"{NOW}\n",
            **files,
        }
        env = {**ENV, "JUDGE_NOW": "{dir}/now"}
        out.append(
            Case(
                name,
                "fs_usage",
                args,
                env,
                given,
                fakes=kw.pop("fakes", "devices"),
                prepare=prepared,
                host=["?passwd\t{dir}/passwd", *host],
                **kw,
            )
        )

    def add(name, *runs, end="exit 3", keys=None, files=None, once=True, **kw):
        given = {**config(**{**CONFIG, **(keys or {})}), **(files or {})}
        plain(name, ("config.json",), given, probe("fs-usage", runs, end, "prom/fs.prom"), **kw)
        if once:
            plain(f"{name}, once", ("config.json", "--once", "50"), given, probe("fs-usage", runs, end), **kw)

    two = [(30, rows()), (30, rows(2))]
    simple = probe("fs-usage", [two])
    for args in (
        (),
        ("config.json", "--once"),
        ("config.json", "--once", "x"),
        ("config.json", "--twice", "3"),
        ("config.json", "x"),
        ("-h",),
        ("config.json", "--once", "3", "4"),
    ):
        plain(f"arguments {args}", args, config(**CONFIG), simple)
    needed = {
        k: v
        for k, v in CONFIG.items()
        if k in ("bpftrace", "program", "textfile", "state_file", "filesystems")
    }
    broken_configs(lambda name, args, files: plain(name, args, files, simple), ("config.json", "--once", "0"), needed, {
        "an unknown filesystem": {"filesystems": ["gpfs", "xfs", "ext4"]}, "filesystems of numbers": {"filesystems": ["nfs", 5, None]}, "seven kinds": {"filesystems": ["nfs", "gpfs", "lustre", "ceph", "cifs", "smb3", "9p"]},
        "six kinds": {"filesystems": ["nfs", "nfs4", "gpfs", "lustre", "ceph", "cifs", "smb3"]}, "a kind twice": {"filesystems": ["9p", "nfs", "9p"]}, "a grace of a text": {"grace_seconds": "5"},
    }, written=("bpftrace",))  # fmt: skip
    add("two prints", two)
    add("stopped by the service manager", two, end=STOPPED)
    add("its output closed, and running on", two, end="exec >&-; pause 1500")
    add("ended by a signal", two, end="kill -9 $$")
    for turn, what in ((1, "first"), (2, "second")):
        add(f"a full disk at the {what} save", two, once=False, host=[f"at\twrite\t.fs.json-*\t{turn}\terrno\t28"])  # fmt: skip
    add(
        "a state nobody may read",
        two,
        once=False,
        files={"state/fs.json": "{}", "prom/fs.prom": "old\n"},
        prepare=lambda top: (top / "state/fs.json").chmod(0),
    )
    add("no place for the state", two, once=False, files={"state": "a file"})
    add("silent for too long", [(30, rows())], end="pause 1500", keys={"stall_seconds": 1})
    for seconds in (0, -5):
        add(f"a silence of {seconds} seconds", two, keys={"stall_seconds": seconds})
    for name, comm in NAMES.items():

        def named(top, comm=comm):
            for path in (top / "proc").glob("*/status"):
                path.write_bytes(path.read_bytes().replace(b"x", comm, 1))

        add(f"processes with a name {name}", two, prepare=named)
    add("no print at all", [])
    add("killed", [(30, rows())], end="kill -9 $$")
    add("no bpftrace", two, keys={"bpftrace": "/none/bpftrace"})
    add("a print of nothing", [(30, ""), (30, rows())])
    odd = f"Attaching...\n@ops[1, 2]: 3\n@bytes[1, 2]: 4\n@ns[1, 2, 3]: 5\n@ops[1,2,3]: 4\n @ops[{{{JOB}}}, {GPFS}, 1]: 5 \n@ops[{{{JOB}}}, {GPFS}, 1]: 6\n@keys[1, 2, 3]: 1\n@ops[{{{JOB}}}, {GPFS}, 1]: -6\nfs-usage end\n@ops[٣, 1, 1]: 7"
    add("odd lines", [(30, odd)])
    add("no mount table", two, keys={"mountinfo": "none"})
    add("other filesystems", two, keys={"filesystems": ["nfs4"]})
    add(
        "odd mounts",
        two,
        files={
            "mountinfo": "\nx - gpfs\n1 2 0:52 / - gpfs x\n1 2 0:52 /a /b\\040c\\011d\\134e - gpfs x\n1 2 0:60 / /n - \n"
        },
    )
    add("no cgroups", two, keys={"cgroup_root": "none"})
    add("no processes known", two, keys={"proc_root": "none"})
    slurm = {"scontrol fails": {"scontrol": "echo no >&2; exit 1"}, "squeue fails": {"squeue": "echo first; echo 'cannot contact 실패' >&2; exit 1"}, "squeue fails without a word": {"squeue": "exit 7"}, "squeue says more": {"squeue": "echo; echo '7|lab|gpu'; echo '7|lab2|gpu2'; echo '9|x|y'; echo '7|a|b|c'"},
             "squeue says nothing": {"squeue": "exit 0"}, "squeue fails with rows": {"squeue": "echo '7|lab|gpu'; exit 1"}, "listpids has no job": {"scontrol": "echo PID JOBID"}, "two ids for a job": {"scontrol": "echo PID JOBID; echo 10 70; echo 11 71; echo 12 71; echo 20 8"}}  # fmt: skip
    for name, scripts in slurm.items():
        add(name, two, files=answers(**scripts))
    late = 'n=$(cat asked 2>/dev/null || echo 0); echo $((n + 1)) >asked; [ "$n" -gt 0 ] || exit 1\n'
    three = [*two, (30, rows(3))]
    add("a job known at the second look", three, files=answers(scontrol=late + PIDS))
    add("an account known at the second look", three, files=answers(squeue=late + SQUEUE))
    gone = "/usr/bin/rm -r cg/" + JOB
    for grace in (0, 29, 30, 60, 600):
        add(
            f"a job that ends, {grace} s of grace",
            [(30, rows()), (30, rows(2), gone), (30, rows(2)), (30, rows(2)), (1, rows(3))],
            keys={"grace_seconds": grace},
            end=STOPPED,
        )
    add(
        "all that end",
        [
            (30, rows()),
            (30, rows(2), "/usr/bin/rm -r cg/system.slice cg/user.slice cg/init.scope"),
            (700, rows(2)),
        ],
        end=STOPPED,
    )
    add(
        "a job that comes later",
        [(30, rows()), (30, rows(2) + f"@ops[{{{SCOPE}/job_9}}, {GPFS}, 1]: 3\n")],
        tree={**TREE, f"{SCOPE}/job_9": [30]},
    )
    add(
        "a job on a node of several",
        two,
        tree={path.replace("slurmstepd", "n1_slurmstepd"): pids for path, pids in TREE.items()} | TREE,
    )
    add("a scope deeper down", two, tree={**TREE, f"a.slice/b.slice/{SCOPE.split('/')[1]}/job_1": []})
    full = "\n".join(f"@ops[{n}, {GPFS}, 1]: 1" for n in range(10**6, 10**6 + 6143))
    add("a map near its bound", [(30, full)], end=STOPPED, once=False)
    add("a map at its bound", [(30, rows() + full + f"\n@ops[5, {GPFS}, 1]: 1")], [(30, rows())], end=STOPPED)
    add(
        "a map at its bound twice",
        [(30, rows()), (30, full + "\n" + rows())],
        [(30, full + "\n" + rows())],
        [(30, rows(4))],
        end=STOPPED,
        once=False,
    )
    states(add, two)
    add("a state that cannot be", two, keys={"state_file": "/proc/fs.json"}, once=False)
    for name, lines in failing_writes("fs.prom", "fs.json"):
        add(name, two, end=STOPPED, once=False, host=lines)
    for seed in range(30):
        made_up(add, seed, random.Random(seed))
    return out


def states(add, two):
    """What an earlier run left."""
    key = json.dumps(["job", "job_7", "7", "user1", "lab", "gpu", "/gpfs/home", "gpfs"])
    old = json.dumps(["login", "", "", "김철수", "", "", "", ""])
    done = {
        key: {"ops": {"read": 5, "fsync": 1}, "bytes": {"read": 9}, "seen": NOW - 10},
        old: {"ops": {"open": 3}, "bytes": {}, "seen": NOW - 580},
    }
    whole = {
        "done": done,
        "node": {json.dumps(["/gpfs/home", "gpfs", "getattr"]): 1.25, json.dumps(["", "", "read"]): 1e-7},
        "jobs": {
            "job_7": {"job_id": "7", "user": "user1", "account": "lab", "partition": "gpu"},
            "job_1": {"job_id": "1", "user": "x", "account": "", "partition": ""},
        },
        "restarts": 4,
    }
    for name, state in {
        "whole": whole,
        "of nothing": {},
        "of nulls": {"done": None, "node": None, "jobs": None},
        "damaged": None,
        "a list": [1],
        "without counts": {"done": {key: {}, old: 5}},
        "without jobs": {**whole, "jobs": {}},
        "of a job without a user": {
            **whole,
            "jobs": {"job_7": {"job_id": "7", "user": "", "account": "", "partition": ""}},
        },
    }.items():
        add(
            f"a state {name}",
            two,
            files={"state/fs.json": json.dumps(state) if state is not None else "{"},
            end=STOPPED,
        )
    add(
        "a state that cannot be read",
        two,
        files={"state/fs.json": unreadable},
        end=STOPPED,
        once=False,
    )


def made_up(add, seed, r):
    tree, cgroups = dict(TREE), []
    for n in range(r.randint(1, 12)):
        path = r.choice(
            (
                f"{SCOPE}/job_{n + 20}",
                f"user.slice/user-{r.choice((0, 1001, 1003, 4242))}.slice/session-{n}.scope",
                f"system.slice/s{n}.service",
                f"system.slice/s{n}.slice/x",
                f"other{n}",
            )
        )
        tree[path] = r.sample([10, 11, 12, 20, 30, 40, 1], r.randint(0, 4))
        cgroups.append(path)

    def said():
        lines = [
            f"@ops[{{{r.choice(cgroups)}}}, {r.choice((GPFS, NFS, GONE))}, {r.randint(1, 13)}]: {r.randint(0, 10**12)}"
            for _ in range(r.randint(0, 40))
        ]
        lines += [
            f"@bytes[{{{r.choice(cgroups)}}}, {r.choice((GPFS, NFS, GONE))}, {r.randint(1, 2)}]: {r.randint(0, 10**15)}"
            for _ in range(r.randint(0, 20))
        ]
        return "\n".join(
            [
                *lines,
                *(
                    f"@ns[{r.choice((GPFS, NFS, GONE))}, {r.randint(1, 12)}]: {r.randint(0, 10**13)}"
                    for _ in range(r.randint(0, 12))
                ),
            ]
        )

    prints = [(r.choice((30, 30, 400)), said()) for _ in range(r.randint(1, 4))]
    pids = "echo PID JOBID; " + "; ".join(
        f"echo {pid} {r.randint(20, 32)}" for pid in (10, 11, 12, 20, 30, 40, 1) if r.random() < 0.7
    )
    squeue = "; ".join(f"echo '{n}|lab{n % 3}|p'" for n in range(20, 32) if r.random() < 0.7) or "exit 0"
    add(
        f"made up {seed}",
        prints,
        end=r.choice((STOPPED, "exit 1")),
        tree=tree,
        files=answers(scontrol=pids, squeue=squeue),
        keys={"grace_seconds": r.choice((10, 600))},
    )


BREAKS = [
    ("proc", 'return f"closed its output', 'return f"shut its output'),
    ("proc", "else -end.si_status", "else end.si_status"),
    ("fs_usage", '"done": self.totals()', '"done": self.done'),
    ("fs_usage", 'remove(cfg["textfile"])  # whatever ended the run', "pass"),
    ("fs_usage", "unescape_mount(fields[4])", 'fields[4].replace("\\\\040", " ")'),
    ("fs_usage", 'cfg.get("stall_seconds", STALL) < 1', 'cfg.get("stall_seconds", STALL) < 0'),
    ("fs_usage", '"scontrol"), "fs-usage")', '"scontrol"))'),
    ("procfs", '(text or "").split("\\n")', '(text or "").splitlines()'),
    ("procfs", '.decode("utf-8", "replace")', '.decode("utf-8")'),
    ("fs_usage", "RESTART_AT = 0.75", "RESTART_AT = 0.7"),
    ("fs_usage", 'if dev not in out or (root == "/" and out[dev][2] != "/"):', "if dev not in out:"),
    ("fs_usage", "value / 1e9", "value / 1e6"),
    ("fs_usage", "return found[0].count(\"/\") + 1 if found else LEVEL", "return LEVEL"),
    ("fs_usage", "return list(dict.fromkeys(MAGIC[f] for f in filesystems))", "return sorted(set(MAGIC[f] for f in filesystems))"),
    ("fs_usage", 'v["seen"] and now - v["seen"] > grace', 'v["seen"] and now - v["seen"] >= grace'),
    ("fs_usage", "self.dropped.add(cg)", "pass"),
    ("fs_usage", "self.restarts += 1", "pass"),
    ("fs_usage", "if cg in live:\n                source[\"seen\"] = now", "if True:\n                source[\"seen\"] = now"),
    ("fs_usage", 'and not (s.get("job_id") and s.get("account"))', 'and not s.get("job_id")'),
    ("fs_usage", "row[kind][names[what]] = row[kind].get(names[what], 0) + value", "row[kind][names[what]] = value"),
    ("fs_usage", 'f"{value:.9g}" if isinstance(value, float)', 'f"{value:.12g}" if isinstance(value, float)'),
    ("fs_usage", "if len(parts) == 3:", "if len(parts) >= 3:"),
    ("fs_usage", "elif now - started >= once:", "elif now - started > once + 10:"),
    ("fs_usage", "self.jobs = {k: v for k, v in self.jobs.items() if k in alive_jobs}", "pass"),
    ("fs_usage", "sys.exit(0)", "sys.exit(3)"),
]  # fmt: skip
