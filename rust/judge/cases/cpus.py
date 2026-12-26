"""cpus: CPU sets, quotas from the process' own cgroup up, and a Slurm step's variables."""

import os
import random
import shutil

import world
from judge import Case

TASKSET = shutil.which("taskset")
# The CPUs this run of the judge may give a case.
OWN = sorted(os.sched_getaffinity(0))


def cases():
    out = []

    def add(
        name,
        args=(),
        cgroup="0::/user.slice/user-1.slice/session-2.scope\n",
        quotas=None,
        env=None,
        among=4,
        **kw,
    ):
        files = {
            f"sys/fs/cgroup/{path}/cpu.max".replace("//", "/"): text for path, text in (quotas or {}).items()
        }
        spec = {"mounts": {"/sys": "sys"}, "dirs": ["sys/fs/cgroup"]}
        if cgroup is not None:
            # The process' own file, and nothing else of its own that this program reads.
            files["proc/self/cgroup"] = cgroup
            spec["mounts"]["/proc"] = "proc"
        through = (TASKSET, "-c", ",".join(map(str, OWN[:among])), *world.THROUGH)
        out.append(
            Case(name, "cpus", args, env or {}, world.files(spec, **files), through=through, fakes="", **kw)
        )

    scope, slice_ = "user.slice/user-1.slice/session-2.scope", "user.slice/user-1.slice"
    for args in ((), ("--job",), ("--job", "x"), ("CHECK_JOBS",), ("NOT_SET", "CHECK_JOBS"), ("-h",), ("",)):
        add(f"arguments {args}", args, env={"CHECK_JOBS": "3", "SLURM_CPUS_ON_NODE": "2"})
    for value in ("3", "0", "-1", "x", "", " 2", "1000", "007", "٣", "1.5"):
        add(f"a variable of {value!r}", ("A", "B"), env={"A": value, "B": "2"})
    for name, quotas in {
        "none": {}, "max": {scope: "max 100000\n"}, "the slice's": {scope: "max 100000\n", slice_: "200000 100000\n"}, "a part of one": {slice_: "50000 100000\n"}, "a part more": {slice_: "250000 100000\n"},
        "two": {scope: "300000 100000\n", "user.slice": "100001 100000\n"}, "the root's": {"": "200000 100000\n"}, "larger than the set": {slice_: "900000 100000\n"}, "no pair": {scope: "100000\n", slice_: "300000 100000\n"},
        "three words": {scope: "1 2 3\n", slice_: "200000 100000\n"}, "nothing": {scope: "", slice_: "200000 100000\n"}, "a max of its own period": {scope: "max max\n"}, "0": {slice_: "0 100000\n"},
        "in the middle alone": {"user.slice": "300000 100000"},
    }.items():  # fmt: skip
        add(f"a quota: {name}", quotas=quotas)
        add(
            f"a quota: {name}, for a job",
            ("--job",),
            quotas=quotas,
            env={"SLURM_CPUS_ON_NODE": "4", "SLURM_TASKS_PER_NODE": "2"},
        )
    quota = {slice_: "200000 100000\n", "x": "100000 100000\n", "": "300000 100000\n"}
    for name, text in {"of v1": "4:cpu,cpuacct:/x\n1:name=systemd:/x\n", "of both": f"4:cpu:/y\n0::/{scope}\n", "of the root": "0::/\n", "nothing": "", "a deleted one": f"0::/{scope} (deleted)\n",
                       "above the root": "0::/../x\n", "without a slash": "0::x\n", "of two slashes": f"0:://{scope}\n", "odd ends": f"0::/{scope}\r\n", "a colon in it": "0::/x::y\n"}.items():  # fmt: skip
        add(f"a cgroup {name}", cgroup=text, quotas=quota)
    for among in (1, 2, 3):
        add(f"a set of {among}", among=among, quotas={slice_: "200000 100000\n"})
    names = (
        "SLURM_STEP_TASKS_PER_NODE",
        "SLURM_TASKS_PER_NODE",
        "SLURM_NODEID",
        "SLURM_CPUS_PER_TASK",
        "SLURM_CPUS_ON_NODE",
        "SLURM_GPUS_ON_NODE",
    )
    for step in (("2(x3),1", "", "3", "", "4", ""), ("2(x3),1", "", "0", "", "4", ""), ("", "2", "", "", "4", "0"), ("1", "4", "", "", "4", ""), ("3", "", "", "2", "4", ""), ("", "", "", "9", "4", ""), ("2(x3),1", "", "9", "", "4", ""),
                 ("", "", "", "", "4", "2"), ("", "", "", "", "4", "8"), ("", "3", "", "", "2", ""), ("x(x2),2", "", "2", "", "4", ""), ("2(x0)", "", "", "", "4", ""), ("2(xy)", "", "", "", "3", ""), (",,2", "", "2", "", "4", ""),
                 ("", "", "", "", "", "3"), ("", "", "", "0", "0", "x"), ("2(x2", "", "1", "", "4", ""), ("4", "", "-1", "", "4", ""), ("", "", "", "٢", "4", "")):  # fmt: skip
        add(f"a step {step}", ("--job",), env=dict(zip(names, step)))
    for seed in range(40):
        r = random.Random(seed)
        env = {
            name: r.choice(("", "1", "2", "3", "4", "8", "2(x2),1", "1,3"))
            for name in names
            if r.random() < 0.6
        }
        some = {
            path: r.choice(("max 100000\n", f"{r.randint(1, 500000)} 100000\n"))
            for path in (scope, slice_, "user.slice", "")
            if r.random() < 0.5
        }
        add(
            f"made up {seed}",
            r.choice(((), ("--job",), ("--job",))),
            quotas=some,
            env=env,
            among=r.randint(1, 4),
        )
    return out


BREAKS = [
    ("cpus", "math.ceil(int(limit) / int(period))", "int(limit) // int(period)"),
    ("cpus", "if here == root or root not in here.parents:\n            return found", "if here == root or found:\n            return found"),
    ("cpus", "count = min([count, *quotas(path, root)])", "count = min([count, *quotas(path, root)[:1]])"),
    ("cpus", "if value.isdigit() and int(value) > 0:", "if value.isdigit():"),
    ("cpus", 'if hierarchy == "0":', "if True:"),
    ("cpus", "(_count(repeat.rstrip(\")\")) or 1)", "1"),
    ("cpus", "return min(per_task, most)", "return per_task"),
    ("cpus", "return max(1, min(on_node // workers, most))", "return min(on_node // workers, most)"),
    ("cpus", 'environ.get("SLURM_STEP_TASKS_PER_NODE") or environ.get("SLURM_TASKS_PER_NODE")', 'environ.get("SLURM_TASKS_PER_NODE") or environ.get("SLURM_STEP_TASKS_PER_NODE")'),
    ("cpus", 'tasks_on_node(environ), _count(environ.get("SLURM_GPUS_ON_NODE", ""))', "tasks_on_node(environ)"),
    ("cpus", 'if argv == ["--job"]', 'if "--job" in argv'),
    ("cpus", "return max(1, min(_count(environ.get(\"SLURM_CPUS_ON_NODE\", \"\")) or most, most))", "return most"),
]  # fmt: skip
