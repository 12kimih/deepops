"""usage gpu: what a job's GPUs did, by Slurm's accounting or by Prometheus, and the idle GPU rule for the
person's jobs."""

import copy
import json
import random

import stub
from cases import idle
from judge import NOW
from person import ASKED, BROKEN, FIXTURES, SITE, asked

H = 3600
RECORDED = json.loads((FIXTURES / "accounting.json").read_text())["jobs"]
RULE = {"gpu_idle": {"idle_hours": 6, "idle_util_threshold": 0, "cancel": "enforce"}}
SERIES = {"util": "job_device:dcgm_gpu_util_ratio:max", "sm": "job_device:dcgm_sm_util_ratio:max", "memory": "job_device:dcgm_fb_used_bytes:max", "power": "job_device:dcgm_power_watts:max"}  # fmt: skip


def tres(**counts):
    names = {"cpu": ("cpu", ""), "gpu": ("gres", "gpu"), "h100": ("gres", "gpu:h100"), "util": ("gres", "gpuutil"), "mem": ("gres", "gpumem"), "node": ("node", "")}  # fmt: skip
    return [{"type": names[k][0], "name": names[k][1], "id": 1, "count": v} for k, v in counts.items()]


def record(n=7, start=NOW - 7200, end=0, state=("RUNNING",), elapsed=7200, total=(3600, 500000), held=None, steps=(), **more):  # fmt: skip
    """A job as sacct has it. STEPS: [(id, mean, peak)], each the TRES of tres()."""
    return {
        "account": "lab", "array": {"job_id": 0, "task": "", "task_id": idle.value(None)}, "cluster": "c1", "job_id": n, "nodes": "n1", "partition": "gpu", "qos": "high", "state": {"current": list(state)}, "user": "ann",
        "steps": [{"state": ["COMPLETED"], "step": {"id": i, "name": i}, "tres": {"requested": {"average": mean, "max": peak}}} for i, mean, peak in steps],
        "time": {"elapsed": elapsed, "end": end, "start": start, "total": {"seconds": total[0], "microseconds": total[1]}}, "tres": {"allocated": tres(cpu=16, gpu=2, h100=2) if held is None else held}, **more,
    }  # fmt: skip


def kept(label="7", span=7200, places=(("n1", "nvidia0"), ("n1", "nvidia1")), figures=None):
    """The series of a job's GPUs over its run."""
    figures = {"util": (0.5, 0.995), "sm": (0.25, 0.8), "memory": (2**33, 1.5 * 2**34), "power": (310.5, 699)} if figures is None else figures  # fmt: skip
    out = {}
    for name, (mean, peak) in figures.items():
        for function, value in (("avg_over_time", mean), ("max_over_time", peak)):
            query = f'max by (host, device) ({function}({SERIES[name]}{{job_id="{label}"}}[{span}s]))'
            out[query] = [stub.sample(str(value), **{k: v for k, v in (("host", h), ("device", d)) if v is not None}) for h, d in places]  # fmt: skip
    return out


def cases():
    out = []

    def add(name, args=("7",), series=None, jobs=(), accounting=None, rules=RULE, **kw):
        out.append(asked("gpu", "gpu_usage", name, args, {} if series is None and "answer" not in kw else series, rules, slurm={"jobs": {"jobs": list(jobs), "meta": {}}}, accounting=[record()] if accounting is None else accounting, **kw))  # fmt: skip

    mine = [idle.job(7, "ann"), idle.job(8, "bob"), idle.job(9, "ann", gres=())]
    idle_gpu = idle.series_of({"n1 0": idle.gpu()})
    for args in ASKED:
        add(f"arguments {args}", args, {**idle_gpu, **kept()}, mine)
        add(f"arguments {args}, of a job", (*args, "7"), {**idle_gpu, **kept()}, mine)
    for args in (("7", "8"), ("",), ("x",), ("--source", "slurm", "7"), ("--source", "prometheus", "7"), ("--source", "nothing", "7"), ("7_1",)):  # fmt: skip
        add(f"asked for {args}", args, kept(), mine)
    steps = {
        "a step with figures": [("7.0", tres(util=43, mem=2**33), tres(util=99, mem=2**34))], "no memory": [("7.0", tres(util=43), tres(util=99))], "no mean": [("7.0", [], tres(util=99, mem=5))], "a mean alone": [("7.0", tres(util=5), [])],
        "two steps, one without": [("7.batch", [], []), ("7.0", tres(util=0, mem=0), tres(util=0, mem=0)), ("7.1", tres(util=100), tres(util=100))], "figures of null": [("7.0", [{"type": "gres", "name": "gpuutil", "id": 1, "count": None}], tres(mem=1))],
    }  # fmt: skip
    for name, given in steps.items():
        for source in ("auto", "slurm", "prometheus"):
            for more in ((), ("--json",)):
                add(f"{name}, by {source} {more}", ("7", "--source", source, *more), kept(), accounting=[record(steps=given)])  # fmt: skip
    for name, job in {
        "a finished job": record(end=NOW - 100, start=NOW - 7300, state=("COMPLETED",)), "one never started": record(start=0, elapsed=0, state=("PENDING",)), "one that ended before it began": record(end=NOW - 9000), "a run of no time": record(elapsed=0, end=NOW - 7200),
        "a run under a sample": record(start=NOW - 5, elapsed=5), "no CPUs": record(held=tres(gpu=1)), "one GPU": record(held=tres(cpu=8, h100=1, gpu=1)), "no GPUs": record(held=tres(cpu=8)), "GPUs by type alone": record(held=tres(cpu=8, h100=1)),
        "a count of nought": record(held=tres(cpu=8, gpu=0)), "an array's task": record(12, array={"job_id": 7, "task": "", "task_id": idle.value(3)}), "days of run": record(elapsed=400000, start=NOW - 400000), "more CPU than there was": record(total=(16 * 7200 + 5, 0)),
        "names of Korean": record(user="김", account="연구실", nodes="가[1-2]"), "several states": record(state=("CANCELLED", "COMPLETING")), "microseconds past a second": record(total=(1, 2500000)),
    }.items():  # fmt: skip
        for more in ((), ("--json",)):
            for span in (7200, 60):
                add(f"{name}, {span} s kept {more}", ("7", *more), kept("7_3" if "array" in name else "7", span), accounting=[job])  # fmt: skip
    for name, series in {
        "nothing kept": {}, "one figure alone": kept(figures={"power": (1, 2)}), "GPUs of several hosts": kept(places=(("n2", "nvidia1"), ("n10", "nvidia0"), ("n2", "nvidia0"))), "no names": kept(places=((None, None), ("n1", None))), "odd figures": kept(figures={"util": ("NaN", "+Inf"), "memory": (0, -1)}),
    }.items():  # fmt: skip
        for more in ((), ("--json",)):
            add(f"kept: {name} {more}", ("7", *more), series)
    for span in ("60s", "2min", "90", " 5 m ", "1 sec", "", None):
        add(f"an interval of {span}", ("7",), kept(span={"2min": 120, "90": 90, " 5 m ": 300, "1 sec": 7}.get(span, 60)), accounting=[record(start=NOW - 7, elapsed=7)], site={**SITE, "gpu_allocation_interval": span})  # fmt: skip
    recorded(add)
    rows(add, idle_gpu)
    for name, answer in BROKEN.items():
        add(f"Prometheus answers {name}", ("7",), answer=answer, rules={})
        add(f"Prometheus answers {name}, with the rule", ("7",), answer=answer, jobs=mine)
    add("no Prometheus", ("7",), rules={"prometheus_url": "", **RULE})
    add("no job in the accounting", ("7",), accounting=[])
    add("an accounting that is none", ("7",), accounting="{")
    add("no Slurm", ("7",), env={"FAKE_FAIL": "slurmctld is away"})
    add("no Slurm, of one's own", (), env={"FAKE_FAIL": "slurmctld is away"})
    add("no rules file", ("7",), kept(), env={"CLUSTER_TOOLS_USAGE_CONFIG": "{dir}/none.json"})
    for cols in ("30", "60", "160"):
        add(f"{cols} columns", ("7",), kept(), env={"COLUMNS": cols})
    return out


def recorded(add):
    """Real records, and several at once."""
    for job in RECORDED:
        for more in ((), ("--json",)):
            add(f"recorded {job['job_id']} {more}", (str(job["job_id"]), *more), accounting=[job], rules={})
    theirs = copy.deepcopy(RECORDED[:4])
    for job in theirs:
        job["user"] = "ann"
    jobs = [idle.job(job["job_id"], "ann") for job in theirs] + [idle.job(999999, "ann")]
    jobs.append(idle.job(55, "ann", array_job_id=idle.value(50), array_task_id=idle.value(5)))
    add("several of one's own, some not recorded yet", (), jobs=jobs, accounting=theirs, rules={})
    add("several of one's own, as JSON", ("--json",), jobs=jobs, accounting=theirs, rules={})
    tasks = [record(55, array={"job_id": 50, "task": "", "task_id": idle.value(5)}), record(60)]
    held = [idle.job(55, "ann", array_job_id=idle.value(50), array_task_id=idle.value(5)), idle.job(60, "ann"), idle.job(50, "ann")]  # fmt: skip
    add("an array's task and its array", ("--json",), jobs=held, accounting=tasks, rules={})


def rows(add, idle_gpu):
    """The rule on idle GPUs, for the person."""
    jobs = [idle.job(7, "ann"), idle.job(8, "ann", gres=("gpu:h100:1(IDX:1)",)), idle.job(12, "ann", array_job_id=idle.value(10), array_task_id=idle.value(0)), idle.job(9, "bob")]  # fmt: skip
    busy = idle.series_of({"n1 0": idle.gpu(highest="50")})
    rules = {
        "enforced": {"cancel": "enforce"}, "on report": {"cancel": "report"}, "off": {"cancel": "off"}, "of an older config": {"cancel_after_hours": 6}, "of an older config, never": {"cancel_after_hours": 0}, "of no cancel": {},
    }  # fmt: skip
    for name, more in rules.items():
        rule = {"gpu_idle": {"idle_hours": 6, "idle_util_threshold": 0, **more}}
        for args in (("7",), ("7", "--json")):
            add(f"the rule {name} {args[1:]}", args, idle_gpu, jobs, rules=rule)
            add(f"the rule {name}, nothing idle {args[1:]}", args, busy, jobs, rules=rule)
        add(f"the rule {name}, no job", ("7",), idle_gpu, rules=rule)
    half = {"gpu_idle": {"idle_hours": 0.5, "idle_util_threshold": 5, "cancel": "enforce"}}
    add("the rule of half an hour", ("7",), idle.series_of({"n1 0": idle.gpu(minutes="30", healthy="30")}, window=1800), jobs, rules=half)  # fmt: skip
    for ago in (60, 6 * H - 1, 6 * H, 6 * H + 1, 30 * H):
        resumed = [idle.job(7, "ann", suspend_time=idle.value(NOW - ago))]
        add(f"a job resumed {ago} s ago", ("7",), idle_gpu, resumed)
    add("a rule of nothing", ("7",), idle_gpu, jobs, rules={"gpu_idle": {}})
    r = random.Random(1)
    for n in range(20):
        gpus = {f"n1 {i}": idle.gpu(highest=r.choice(("0", "3", None)), fault=r.choice(("0", "0", "1"))) for i in range(4)}  # fmt: skip
        held = [idle.job(i, r.choice(("ann", "bob")), gres=(f"gpu:h100:1(IDX:{i % 4})",), ran=r.choice((H, 6 * H, 9 * H))) for i in range(1, 9)]  # fmt: skip
        add(f"the rule, made up {n}", ("7", *r.choice(((), ("--json",)))), idle.series_of(gpus), held)


BREAKS = [
    ("gpu_usage", 'if "gres/gpuutil" not in peak and "gres/gpumem" not in peak:', 'if "gres/gpuutil" not in peak:'),
    ("gpu_usage", "max(int(end - start), step())", "int(end - start)"),
    ("gpu_usage", "end if end and end >= start else now", "end or now"),
    ("gpu_usage", 'k == "gres/gpu" or k.startswith("gres/gpu:")', 'k == "gres/gpu"'),
    ("gpu_usage", 'if source == "prometheus" or (source == "auto" and not out["rows"]):', 'if source != "slurm":'),
    ("gpu_usage", '", finished steps only" if "RUNNING" in', '", finished steps only" if "COMPLETED" in'),
    ("gpu_usage", 'str(j["job_id"]), str(array or "")}', 'str(j["job_id"])}'),
    ("gpu_usage", "return jobs, [] if jobs else list(ids)", "return jobs, []"),
    ("gpu_usage", 'if j["user"] == user and j["gpus"]]', 'if j["user"] == user]'),
    ("gpu_usage", '60 if unit in ("min", "m") else 1', '60 if unit == "min" else 1'),
    ("gpu_usage", "for w, f in sorted(figures.items(), key=lambda r: natural(r[0]))", "for w, f in sorted(figures.items())"),
    ("rules", '"enforce" if rule.get("cancel_after_hours") else "off"', '"enforce"'),
    ("rules", 'if cancel == "report" else ids', 'if cancel == "none" else ids'),
    ("rules", "[j for j in running if j[\"user\"] == user and j[\"gpus\"]]\n    limit", "[j for j in running if j[\"gpus\"]]\n    limit"),
]  # fmt: skip
