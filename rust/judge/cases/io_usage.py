"""io_usage: a node's processes, cgroups and disks as recorded trees, Slurm's and Storage
Scale's programs as stand-ins, and the counters an earlier run left."""

import json
import random

from devices import ENV, NAMES, answers, broken_configs, config, failing_writes
from judge import NOW, Case, unreadable

SCOPE = "/system.slice/slurmstepd.scope"
CONFIG = {
    "proc_root": "proc",
    "cgroup_root": "cg",
    "sys_root": "sys",
    "slices": ["user.slice", "system.slice"],
    "textfile": "prom/io.prom",
    "state_file": "state/io.json",
    "mmpmon": "answers/mmpmon",
    "mmdiag": "answers/mmdiag",
}
PASSWD = "root:x:0:0:root:/root:/bin/sh\nuser1:x:1001:1001::/:/bin/sh\nuser2:x:1002:1002::/:/bin/sh\n김철수:x:1003:1003::/:/bin/sh\n"


# Configs whose proc_root is no directory.
NO_PROCESSES = (
    "config proc_root 'x'",
    "config a proc_root that is not there",
    "config a proc_root that is a file",
)


def process(pid, cgroup, uid=1001, ppid=1, start=100, comm="python", missing=(), **counts):
    """The files of one process; COUNTS as /proc/PID/io names them."""
    counted = {
        "rchar": 0,
        "wchar": 0,
        "syscr": 0,
        "syscw": 0,
        "read_bytes": 0,
        "write_bytes": 0,
        "cancelled_write_bytes": 0,
        **counts,
    }
    files = {"cgroup": f"0::{cgroup}\n", "io": "".join(f"{k}: {v}\n" for k, v in counted.items()), "status": f"Name:\t{comm}\nPPid:\t{ppid}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n",
             "stat": f"{pid} ({comm}) S {ppid} " + " ".join("0" for _ in range(17)) + f" {start} 0 0\n"}  # fmt: skip
    return {f"proc/{pid}/{name}": text for name, text in files.items() if name not in missing}


def task(pid, job, step="step_0", **kw):
    return process(pid, f"{SCOPE}/job_{job}/{step}/user/task_0", **kw)


def disk(number, name):
    return {f"sys/dev/block/{number}/uevent": f"MAJOR=8\nDEVNAME={name}\nDEVTYPE=disk\n"}


def listpids(*rows, header="PID JOBID STEPID LOCALID GLOBALID"):
    return "cat <<'EOF'\n" + "\n".join([header, *rows]) + "\nEOF\n"


def cases():
    out = []

    def plain(name, args, files, **kw):
        given = {
            "proc/meminfo": "",
            "cg/cgroup.procs": "",
            **answers(scontrol=listpids("10 7 0 0 0", "11 7 0 0 0", "12 8 0 0 0")),
            **files,
            "passwd": PASSWD,
        }
        kw = {"host": ["?passwd\t{dir}/passwd"], **kw}
        out.append(
            Case(
                name,
                "io_usage",
                args,
                {**ENV, **kw.pop("env", {})},
                given,
                fakes=kw.pop("fakes", "devices"),
                **kw,
            )
        )

    def add(name, *trees, keys=None, state=None, **kw):
        files = {k: v for tree in trees for k, v in tree.items()}
        if state is not None:
            files["state/io.json"] = state if isinstance(state, str) else json.dumps(state)
        plain(name, ("config.json",), {**config(**{**CONFIG, **(keys or {})}), **files}, **kw)

    job = task(
        10,
        7,
        rchar=100,
        wchar=10,
        syscr=25,
        syscw=3,
        read_bytes=4096,
        write_bytes=8192,
        cancelled_write_bytes=4096,
    )
    for args in ((), ("config.json", "x"), ("-h",), ("--once",)):
        plain(f"arguments {args}", args, config(**CONFIG))
    needed = {k: v for k, v in CONFIG.items() if k not in ("mmpmon", "mmdiag")}
    broken_configs(lambda name, args, files: plain(name, args, files, uncaught="io-usage" if name in NO_PROCESSES else ""), ("config.json",), {**needed}, {
        "a slice of nothing": {"slices": ["user.slice", ""]}, "a slice of a number": {"slices": [1]}, "mounts of a text": {"mounts": "/x"}, "a scontrol of null": {"scontrol": None}, "a proc_root that is not there": {"proc_root": "none"}, "a proc_root that is a file": {"proc_root": "config.json"},
    }, written=("textfile", "state_file", "proc_root", "cgroup_root", "sys_root"))  # fmt: skip
    add("nobody")
    add("a job", job)
    add(
        "two jobs and a login",
        job,
        task(12, 8, uid=1002, wchar=5),
        process(20, "/user.slice/user-1001.slice/session-3.scope", rchar=9, wchar=8),
        process(21, "/user.slice/user-1001.slice/user@1001.service/x", uid=0, rchar=1),
    )
    add("a login nobody knows", process(20, "/user.slice/user-4242.slice/session-3.scope", uid=4242, rchar=9))
    add("a job of root alone", task(10, 7, uid=0, rchar=5))
    add(
        "a job of root and others",
        task(10, 7, uid=0, rchar=5),
        task(11, 7, uid=0),
        task(13, 7, uid=1002),
        task(14, 7, uid=1003),
        task(15, 7, uid=1003),
    )
    add("a job of a user without a name", task(10, 7, uid=4242, rchar=5))
    add(
        "outside of all",
        process(5, "/system.slice/sshd.service", rchar=9),
        process(6, "/init.scope"),
        process(7, f"{SCOPE}/system"),
    )
    add(
        "cgroups of v1",
        {
            **process(10, "x"),
            "proc/10/cgroup": "9:memory:/slurm/uid_1001/job_7/step_0\n4:cpu:/slurm/uid_1001/job_7\n1:name=systemd:/x\n",
        },
        {
            **process(11, "x"),
            "proc/11/cgroup": "9:memory:/slurm_n1/uid_1001/job_8/step_0\n0::/user.slice/user-1001.slice/x\n",
        },
    )
    for part in ("cgroup", "io", "status", "stat"):
        add(f"a process that goes before its {part}", job, task(11, 7, rchar=1, missing=(part,)))
    add(
        "a process whose files nobody may read",
        job,
        task(11, 7, rchar=7),
        prepare=lambda top: (top / "proc/11/io").chmod(0),
    )
    add("a name with parentheses", task(10, 7, comm="a) b (c) 1 2", rchar=3, start=555))
    for name, comm in NAMES.items():
        named = {k: v.encode().replace(b"python", comm) for k, v in task(10, 7, rchar=3, start=555).items()}
        add(f"a name {name}", named)
        login = process(10, "/user.slice/user-1001.slice/session-1.scope", rchar=3)
        add(f"a login's name {name}", {k: v.encode().replace(b"python", comm) for k, v in login.items()})
    add("fewer counts", {**job, "proc/10/io": "rchar: 5\nodd line\nwchar:7\nread_bytes: 0\n"})
    add("more cancelled than written", task(10, 7, write_bytes=5, cancelled_write_bytes=9))
    add("large counts", task(10, 7, rchar=2**62, wchar=2**53 + 1), task(11, 7, rchar=2**60))
    add(
        "other names in proc",
        job,
        {"proc/self/x": "", "proc/1a/cgroup": f"0::{SCOPE}/job_9/x\n", "proc/99": "a file"},
    )
    slurm_cases(add, job)
    state_cases(add, job)
    disk_cases(add, job)
    scale_cases(add, job)
    add("a textfile that cannot be", job, keys={"textfile": "/proc/io.prom"}, uncaught="io-usage")
    add("a state that cannot be read", job, {"state/io.json": unreadable}, uncaught="io-usage")
    for text in ("{", "[]", "", '"x"'):
        add(f"a state of {text!r}", job, state=text)
    add("a state that cannot be", job, keys={"state_file": "/proc/io.json"}, uncaught="io-usage")
    for name, lines in failing_writes("io.prom", "io.json"):
        add(name, job, host=lines, uncaught="io-usage")
    add("another clock", job, env={"JUDGE_NOW": str(NOW + 777)})
    for seed in range(60):
        r = random.Random(seed)
        made_up(add, seed, r)
    return out


def slurm_cases(add, job):
    """Which job a cgroup is, by listpids."""
    others = (task(11, 7, rchar=1), task(12, 8, rchar=2), task(13, 9, rchar=3))
    for name, script in {
        "by its header": listpids("7 10 x", "- 11 x", " 8  12  x ", header="JOBID PID STEPID"), "without one of them": listpids("10 7 0 0 0"), "with none": listpids(), "no header": "echo 10 7", "nothing": "exit 0", "a failure": "echo first >&2; echo 'Unable to contact slurmstepd 연결 실패' >&2; exit 1",
        "a failure without a word": "exit 5", "a failure with rows": listpids("10 7 0 0 0") + "exit 1", "odd rows": listpids("10 7", "x 7 0 0 0", "11 - 0 0 0", "12 8 0 0 0 0", "٣ 5 0 0 0", "", "13 9 0 0 0"), "two answers for one job": listpids("10 7 0 0 0", "11 70 0 0 0", "12 8 0 0 0"), "killed": "kill -9 $$",
    }.items():  # fmt: skip
        add(f"listpids gives {name}", job, *others, answers(scontrol=script))
    add("no scontrol", job, keys={"scontrol": "/none/scontrol"})
    add("scontrol that cannot run", job, keys={"scontrol": "./config.json"})
    known = {"job_7": {"procs": {}, "lost": [0] * 6, "said": {}, "job_id": "77"}}
    add("an id known before", job, answers(scontrol="exit 1"), state=known)
    add("an id known before that Slurm corrects", job, state=known)
    add(
        "logins alone ask nobody",
        process(20, "/user.slice/user-1001.slice/x", rchar=1),
        answers(scontrol="exit 1"),
    )


def state_cases(add, job):
    """Counters that never go back."""

    def was(procs, lost=(0, 0, 0, 0, 0, 0), said=None, name="job_7", **more):
        return {
            name: {"procs": procs, "lost": list(lost), **({} if said is None else {"said": said}), **more}
        }

    whole = {
        "read": 150,
        "written": 15,
        "read_calls": 30,
        "written_calls": 5,
        "storage_read": 4096,
        "storage_written": 4096,
    }
    child, parent = {"11:100": [50, 5, "10", 5, 2, 0, 0]}, {"10:100": [100, 10, "1", 25, 3, 4096, 4096]}
    add(
        "one that took its counts away",
        job,
        state=was({**parent, "11:100": [50, 5, "1", 5, 2, 7, 8]}, said=whole),
    )
    add("a child reaped by its parent", job, state=was({**parent, **child}, said=whole))
    add(
        "a child reaped, its counts not yet in the parent",
        job,
        state=was({**parent, **child}, said={**whole, "read": 1000}),
    )
    add("counts lost before", job, state=was(parent, lost=(7, 6, 5, 4, 3, 2)))
    add("a pid used again", job, state=was({"10:55": [40, 4, "1", 1, 1, 1, 1]}))
    add("a pid used again below another", job, task(11, 7), state=was({"10:55": [40, 4, "11", 1, 1, 1, 1]}))
    add("a state of bytes alone", job, state=was({"10:100": [90, 9, "1"], "99:1": [5, 5, "1"]}, lost=(7, 0)))
    add("a state of five counts", job, state=was({"99:1": [5, 5, "1", 3, 4]}, lost=(1, 2, 3, 4)))
    add("a job that has ended", job, state={**was(parent), **was(child, name="job_5", job_id="5")})
    add("a state without lost", job, state={"job_7": {"procs": parent}})
    add("a lost of null", job, state={"job_7": {"procs": parent, "lost": None, "said": None}})
    add("a job of nothing kept", job, state={"job_7": {}})
    add(
        "a login's",
        process(20, "/user.slice/user-1001.slice/x", rchar=5),
        state=was({"21:1": [100, 1, "1", 0, 0, 0, 0]}, name="user-1001.slice"),
    )
    for text in ("", "{", "[", '{"job_7": '):
        add(f"a damaged state {text!r}", job, state=text)
    add("a large count kept", job, state=was(parent, said={**whole, "read": 2**63 - 1}))


def disk_cases(add, job):
    """io.stat and io.pressure of slices, services and jobs, and the disks below the mounts."""
    line = "8:16 rbytes=4096 wbytes=8192 rios=1 wios=2 dbytes=0 dios=0"
    users = "cg/user.slice"
    add(
        "a login's disks",
        disk("8:16", "sdb"),
        {
            f"{users}/user-1001.slice/io.stat": f"{line}\n259:0 rbytes=1 wbytes=2 rios=3 wios=4 cost.usage=2500000\n",
            f"{users}/user-1002.slice/io.stat": "",
            f"{users}/user-x.slice/io.stat": line,
            f"{users}/other.slice/io.stat": line,
        },
    )
    add(
        "a login in letters",
        {
            f"{users}/user-1003.slice/io.stat": line + " cost.usage=1\n",
            f"{users}/user-0.slice/io.stat": line,
            f"{users}/user-4242.slice/io.stat": line,
        },
    )
    for name, text in {"no pairs": "8:16\n", "words for figures": "8:16 rbytes=x wbytes=-1 rios=1.5 wios=\n", "one key": "8:16 rios=7\n", "a key twice": "8:16 rios=7 rios=8\n", "keys of others": "8:16 cost.vrate=100.00 rbytes=5\n", "a large figure": f"8:16 rbytes={2**63} cost.usage=123456789012345\n", "a name that is empty": "8:99 rbytes=1\n",
                       "equal signs": "8:16 rbytes=1=2 wbytes=3\n", "small costs": "8:16 cost.usage=1\n8:17 cost.usage=7\n8:18 cost.usage=33\n8:19 cost.usage=0\n8:20 cost.usage=1000000\n8:21 cost.usage=299999999\n"}.items():  # fmt: skip
        add(
            f"an io.stat with {name}",
            disk("8:16", "sdb"),
            {
                "sys/dev/block/8:99/uevent": "DEVTYPE=disk\n",
                f"{users}/user-1001.slice/io.stat": text,
                f"cg{SCOPE}/job_7/io.stat": text,
            },
            job,
        )
    local = {f"cg{SCOPE}/job_7/io.stat": f"{line}\n8:17 rbytes=7\n259:0 rbytes=1 wbytes=0\n"}
    add("a job's local disks", job, disk("8:16", "sdb"), local, task(12, 8))
    pressure = "some avg10=0.00 avg60=0.00 avg300=0.00 total=2500000\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=1\n"
    for name, text in {
        "both": pressure,
        "nothing": "",
        "no total": "some avg10=0\n",
        "whole seconds": "some total=3000000\n",
        "small": "some total=7\nfull total=12\n",
        "large": "some total=123456789012345678\n",
    }.items():
        add(f"a pressure of {name}", {f"{users}/io.pressure": text})
    add(
        "slices by their paths",
        {f"cg{SCOPE}/io.pressure": pressure, "cg/io.pressure": pressure},
        keys={"slices": ["system.slice/slurmstepd.scope", ".", "none", "가"]},
    )
    services = {
        f"cg/system.slice/{name}/io.stat": line + "\n259:0 rbytes=1\n"
        for name in ("backup.service", "a@b.service", "x.socket", "deep.slice/in.service")
    }

    def mounts(top):
        (top / "srv").mkdir()
        (top / "config.json").write_text((top / "config.json").read_text().replace('"/srv', f'"{top}/srv'))
        for name in ("disk", "part", "net"):
            (top / "srv" / name).mkdir()
        block = top / "sys/devices/block"
        for path, number in (("sdb", "8:16"), ("sdb/sdb1", "8:17")):
            (block / path).mkdir(parents=True)
            (block / path / "dev").write_text(number + "\n")
            (block / path / "uevent").write_text(f"DEVNAME={path.split('/')[-1]}\n")
            (top / "sys/dev/block").mkdir(parents=True, exist_ok=True)
            (top / "sys/dev/block" / number).symlink_to(f"../../devices/block/{path}")
        (block / "sdb/sdb1/partition").write_text("1\n")

    def host(top):
        return [
            "?passwd\t{dir}/passwd",
            *(
                f"?device\t{(top / 'srv' / name).stat().st_ino}\t{number}"
                for name, number in (("disk", "8:16"), ("part", "8:17"), ("net", "0:52"))
            ),
        ]

    for measured in (
        ["/srv/disk"],
        ["/srv/part"],
        ["/srv/net"],
        ["/srv/none"],
        ["/srv/part", "/srv/net", "/srv/disk"],
        [],
    ):
        add(f"services on {measured}", services, keys={"mounts": measured}, prepare=mounts, host=host)
    add("no cgroups", keys={"cgroup_root": "none"})


def scale_cases(add, job):
    """What a Storage Scale client counts itself."""
    row = "_fs_io_s_ _n_ 192.0.2.21 _nn_ n21 _rc_ 0 _t_ 1797118840 _tu_ 207915 _cl_ storage _fs_ {} _d_ 8 _br_ 3048 _bw_ 7 _oc_ 2 _cc_ 1 _rdc_ 4 _wc_ 5 _dir_ 6 _iu_ 3"
    header = "mmdiag:waiters:HEADER:version:reserved:reserved:threadId:waitStartTime:waitTime:auxReason:"

    def said(*lines):
        return "cat <<'EOF'\n" + "\n".join(lines) + "\nEOF\n"

    waits = said(header, "mmdiag:waiters:0:1:::1:x:0.5:a:", "mmdiag:waiters:0:1:::2:x:12.25:b:")
    counts = {"two filesystems": said(row.format("data"), row.format("home")), "one that failed": said(row.format("data").replace("_rc_ 0", "_rc_ 1"), row.format("home")), "none mounted": said("mmpmon node 192.0.2.21 name n21 fs_io_s status 1", "no file systems mounted"),
              "fewer fields": said("_fs_io_s_ _rc_ 0 _fs_ data _br_ 5 _bw_ x _oc_"), "a name with quotes": said(row.format('a"b\\')), "a failure": "echo 'daemon down 데몬 없음' >&2; exit 1", "a failure with rows": said(row.format("data")) + "exit 3", "nothing": "exit 0",
              "what it was asked": 'read -r asked; [ "$asked $*" = "fs_io_s -p" ] && ' + said(row.format("data")), "a long failure": "printf 'x%.0s' {1..400} >&2; exit 1"}  # fmt: skip
    for name, script in counts.items():
        add(f"mmpmon gives {name}", answers(mmpmon=script, mmdiag=waits), prepare=runnable)
    threads = {"two": waits, "none": said(header), "no header": said("mmdiag:waiters:0:1:::1:x:0.5:a:"), "nothing": "exit 0", "a failure": "echo no >&2; exit 2", "words for a time": said(header, "mmdiag:waiters:0:1:::1:x:long:a:", "mmdiag:waiters:0:1:::1:x: 3 :a:", "mmdiag:waiters:0", "mmdiag:other:0:1:::1:x:9:a:"),
               "a header without the time": said("mmdiag:waiters:HEADER:x:", "mmdiag:waiters:0:1:"), "a second header": said(header, "mmdiag:waiters:0:1:::1:x:4:a:", "mmdiag:waiters:HEADER:waitTime:", "mmdiag:waiters:0:7.125:"), "a failure with rows": waits + "exit 1", "whole seconds": said(header, "mmdiag:waiters:0:1:::1:x:7:a:"),
               "a tiny time": said(header, "mmdiag:waiters:0:1:::1:x:0.00001:a:"), "NaN": said(header, "mmdiag:waiters:0:1:::1:x:nan:a:")}  # fmt: skip
    for name, script in threads.items():
        add(
            f"mmdiag gives {name}", answers(mmpmon=counts["two filesystems"], mmdiag=script), prepare=runnable
        )
    add("mmpmon alone", answers(mmpmon=counts["two filesystems"]), prepare=runnable)
    add("an mmpmon nobody may run", answers(mmpmon=counts["two filesystems"]))


def runnable(top):
    """The case's scripts as programs: Storage Scale's are named by their paths."""
    for path in (top / "answers").iterdir():
        path.write_text("#!/bin/bash\n" + path.read_text())
        path.chmod(0o755)


def made_up(add, seed, r):
    trees, rows, state = [], [], {}
    for pid in r.sample(range(10, 99), r.randint(0, 25)):
        job = r.randint(1, 4)
        where = r.choice(("job", "job", "job", "login", "none"))
        counts = {
            k: r.randint(0, 10 ** r.randint(1, 12))
            for k in (
                "rchar",
                "wchar",
                "syscr",
                "syscw",
                "read_bytes",
                "write_bytes",
                "cancelled_write_bytes",
            )
        }
        who = r.choice((0, 1001, 1002, 1003, 4242))
        if where == "job":
            trees.append(
                task(
                    pid,
                    job,
                    r.choice(("step_0", "step_batch")),
                    uid=who,
                    ppid=r.randint(1, 99),
                    start=r.randint(1, 2),
                    **counts,
                )
            )
            rows += [f"{pid} {job} 0 0 0"] if r.random() < 0.8 else []
        else:
            trees.append(
                process(
                    pid,
                    f"/user.slice/user-{r.choice((1001, 1002))}.slice/s"
                    if where == "login"
                    else "/system.slice/x.service",
                    uid=who,
                    **counts,
                )
            )
    for name in [f"job_{n}" for n in range(1, 6)] + ["user-1001.slice"]:
        if r.random() < 0.6:
            procs = {
                f"{pid}:{r.randint(1, 2)}": [
                    r.randint(0, 10**9),
                    r.randint(0, 9),
                    str(r.randint(1, 99)),
                    *(r.randint(0, 10**6) for _ in range(4)),
                ]
                for pid in r.sample(range(10, 99), r.randint(0, 9))
            }
            state[name] = {
                "procs": procs,
                "lost": [r.randint(0, 99) for _ in range(6)],
                "said": {"read": r.randint(0, 10**12), "written": 0},
                **({"job_id": str(r.randint(1, 9))} if r.random() < 0.5 else {}),
            }
        if name.startswith("job") and r.random() < 0.5:
            trees.append(
                {
                    f"cg{SCOPE}/{name}/io.stat": f"8:16 rbytes={r.randint(0, 10**9)} wbytes={r.randint(0, 9)} rios=1 wios=2\n"
                }
            )
    add(
        f"made up {seed}",
        *trees,
        answers(scontrol=listpids(*rows)),
        state=state if r.random() < 0.8 else None,
    )


BREAKS = [
    ("procfs", '(text or "").split("\\n")', '(text or "").splitlines()'),
    ("procfs", '.decode("utf-8", "replace")', '.decode("utf-8")'),
    ("io_usage", 'and kept[PPID] not in live_pids:', "and True:"),
    ("io_usage", "said.get(name, 0))", "0)"),
    ("io_usage", "max(int(fields.get(\"write_bytes\", 0)) - int(fields.get(\"cancelled_write_bytes\", 0)), 0)", "int(fields.get(\"write_bytes\", 0)) - int(fields.get(\"cancelled_write_bytes\", 0))"),
    ("io_usage", 'stat.rsplit(")", 1)[-1].split()[19]', 'stat.split(")", 1)[-1].split()[19]'),
    ("io_usage", 'cols[job_at] not in ("", "-")', 'cols[job_at] not in ("",)'),
    ("io_usage", "len(cols) == len(header)", "len(cols) >= len(header)"),
    ("io_usage", 'state.get(cgroup, {}).get("job_id", "")', '""'),
    ("io_usage", "        1e-6,\n    ),", "        1e-3,\n    ),"),
    ("io_usage", 'if entry.endswith(".service") else None', "if True else None"),
    ("io_usage", "for device, kept in io_stat(stat, sys_root) if device in devices]", "for device, kept in io_stat(stat, sys_root)]"),
    ("io_usage", 'if values.get("_rc_") == "0" and "_fs_" in values:', 'if "_fs_" in values:'),
    ("io_usage", "return len(times), max(times, default=0.0)", "return len(times), max(times, default=0)"),
    ("io_usage", "int(total) / 1e6", "int(total) // 1e6"),
    ("io_usage", "for job in set(state) - set(now):\n        del state[job]", "pass"),
    ("io_usage", "pids = listpids(cfg.get(\"scontrol\", \"scontrol\")) if in_jobs else {}", "pids = listpids(cfg.get(\"scontrol\", \"scontrol\"))"),
    ("io_usage", 'mode=0o600)', "mode=0o644)"),
    ("io_usage", "sum(1 for job in job_rows if local.get(job) is None)", "sum(1 for job in job_rows if not local.get(job))"),
    ("job_cgroup", "if uid != 0]", "if uid >= 0]"),
]  # fmt: skip
