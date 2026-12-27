"""energy-ledger: days with gaps, shared and overbooked nodes, runs that cross midnight or have
no end, the period's report by each way of sharing the pool, and what is kept of a day."""

import json
import random
import sys

from judge import ROOT, Case
from ranges import at, url

sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools.energy_ledger import GPU_ENERGY, GPU_HELD, GPU_POWER, WALL  # noqa: E402

DAY = 86400
YESTERDAY = at("2026-12-25 00:00")
GPUS = {"gpu_watts": 700.0, "cpu_watts": 3.5, "gpus": 2, "cpus": 64}
CPUS = {"gpu_watts": 0, "cpu_watts": 4, "gpus": 0, "cpus": 128}
CONFIG = {
    "prometheus": "http://127.0.0.1:9", "dir": "{dir}/ledger", "compute_nodes": ["g1", "g2", "c1"],
    "ratings": {"g1": GPUS, "g2": GPUS, "c1": CPUS},
    "members": {"alice": {"group": "lab-a", "ends": ""}, "bob": {"group": "연구실 나"}, "carol": {"group": "lab-c", "ends": "2026-12-24"}, "root": {"group": ""}},
    "pool_split": "users", "bill_figure": "allocated", "max_gap_minutes": 5, "catch_up_days": 0,
    "maintenance": {"admin_groups": ["wheel"], "reservations": ["repairs"]},
    "textfile_dir": "{dir}", "textfile": "energy-ledger.prom", "metrics_file": "{dir}/kept.prom",
}  # fmt: skip
PARTITIONS = [
    {"name": "gpu", "nodes": {"configured": "g[1-2]"}, "groups": {"allowed": ""}, "flags": []},
    {"name": "all", "nodes": {"configured": "g[1-2],c1"}, "groups": {"allowed": "users"}, "flags": ["DEFAULT"]},
    {"name": "maint", "nodes": {"configured": "g1,c1"}, "groups": {"allowed": "wheel"}, "flags": ["HIDDEN"]},
    {"name": "roots", "nodes": {"configured": "c1"}, "groups": {}, "flags": ["ROOT_ONLY"]},
]  # fmt: skip
FIELDS = (
    "nodes",
    "max",
    "partition",
    "tres",
    "defaults",
    "priority",
    "qos",
    "maximums",
    "minimums",
    "timeouts",
)


def reply(kind, records, **more):
    return json.dumps(
        {"meta": {"slurm": {"release": "26.05.6"}}, "errors": [], "warnings": [], kind: records, **more}
    )


def partitions(records=PARTITIONS):
    """The recorded reply's first partition with what the case says over it."""
    whole = json.loads((ROOT / "tests/cluster-tools/fixtures/slurm-25.11/partitions.json").read_text())
    return json.dumps({**whole, "partitions": [{**whole["partitions"][0], **p} for p in records]})


def jobs(*ids):
    """The controller's own list, of running jobs with these ids."""
    whole = json.loads((ROOT / "tests/cluster-tools/fixtures/slurm-25.11/jobs.json").read_text())
    first = whole["jobs"][0]
    return json.dumps({**whole, "jobs": [{**first, "job_id": i, "job_state": ["RUNNING"]} for i in ids]})


def run(job_id, user, start, end, nodes="g1", cpus=32, gpus=1, **more):
    """A run as sacct has it; START and END in minutes of yesterday, END None while it goes on."""
    allocated = [
        {"type": "cpu", "name": "", "id": 1, "count": cpus},
        {"type": "billing", "name": "", "id": 5, "count": 99},
    ]
    if gpus:
        allocated += [
            {"type": "gres", "name": "gpu", "id": 1001, "count": gpus},
            {"type": "gres", "name": "gpu:h100", "id": 1002, "count": gpus},
        ]
    begun = YESTERDAY + int(start * 60)
    return {"cluster": "c", "job_id": job_id, "user": user, "account": more.pop("account", "acct"), "partition": more.pop("partition", "all"),
            "qos": "normal", "nodes": nodes, "reservation": {"name": more.pop("reservation", "")},
            "time": {"start": begun, "end": 0 if end is None else YESTERDAY + int(end * 60), "elapsed": 60},
            "tres": {"allocated": allocated}, **more}  # fmt: skip


def slurm(*runs, known=(), flags="", days=None, parts=None):
    """The files of the stand-ins: every day's runs, or DAYS' own."""
    out = {
        "slurm/sacct": reply("jobs", list(runs)), "slurm/sacctmgr": flags, "slurm/scontrol.partitions": parts or partitions(),
        "slurm/scontrol.jobs": jobs(*known),
    }  # fmt: skip
    for day, theirs in (days or {}).items():
        out[f"slurm/sacct.{day}T000000"] = reply("jobs", theirs)
    return out


def steady(value, missing=()):
    """The same value at every minute but those of MISSING, (first, last) in minutes of yesterday,
    a sample standing at the end of its minute."""

    def of(t):
        minute = (t - YESTERDAY) // 60 - 1
        return None if any(a <= minute <= b for a, b in missing) else value

    return of


def power(name, wall=None, energy=None, watts=None, held=None):
    """The address of a Prometheus with these series, {labels: a function of the time} each."""

    def named(series, *labels):
        return [
            (dict(zip(labels, k if isinstance(k, tuple) else (k,))), f) for k, f in (series or {}).items()
        ]

    return url(name, series={
        WALL: named(wall, "host", "source"), GPU_ENERGY: named(energy, "host", "gpu"),
        GPU_POWER: named(watts, "host", "gpu"), GPU_HELD: named(held, "host", "gpu", "job_id"),
    })  # fmt: skip


ALL = {("g1", "hwmon"): steady(2000.5), ("g2", "hwmon"): steady(1500), ("c1", "dcmi"): steady(400.25), ("login", "dcmi"): steady(150), ("nas", "hwmon"): steady(333.3)}  # fmt: skip
COUNTERS = {(n, g): lambda t, w=w: (t - YESTERDAY + 7 * DAY) * w for n, g, w in (("g1", "0", 300.25), ("g1", "1", 90), ("g2", "0", 80), ("g2", "1", 85.5))}  # fmt: skip
RUNS = [
    run(10, "alice", -600, 200), run(11, "alice", 200, 200.5, cpus=8), run(12, "bob", 300, 301.25, "g1", 64, 2), run(12, "bob", 302, 700, "g1", 64, 2),
    run(13, "bob", 650, 800, "c1", 128, 0), run(14, "zoe", 651, 799, "c1", 64, 0), run(15, "alice", 900, None, "g[1-2]", 64, 2), run(16, "root", 100, 160, "c1", 128, 0, partition="maint"),
    run(17, "root", 170, 180, "c1", 16, 0, reservation="diag"), run(25, "root", 240, 250, "c1", 2, 0, reservation="x"), run(18, "root", 185, 190.4, "c1", 16, 0, reservation="repairs"), run(19, "carol", 1439.5, None, "g2", 1, 0),
    run(20, "bob", 40, 40, "c1"), run(21, "bob", 0, 50, "elsewhere", 4, 0), {**run(22, "bob", 5, 6), "time": {"start": 0, "end": 0, "elapsed": 0}},
    {**run(23, "bob", 5, 6), "time": {"start": 0xFFFFFFFE, "end": 0, "elapsed": 0}}, run(24, "", 500, 560, "c1", 3, 0, account=""),
    {**run(105, "alice", 820, 830, "c1", 7, 0), "array": {"job_id": 100, "task_id": {"set": True, "infinite": False, "number": 5}}},
]  # fmt: skip
HELD = {("g1", "0", "10"): steady(1, [(200, 9999)]), ("g1", "0", "12"): steady(1, [(-9999, 301), (700, 9999)]), ("g1", "1", "12"): steady(1, [(-9999, 303), (700, 9999)]),
        ("g1", "1", "15"): steady(1, [(-9999, 900)]), ("g2", "0", "15"): steady("1", [(-9999, 899)])}  # fmt: skip
WHOLE = slurm(
    *RUNS, known=(15, 19), flags="diag|MAINT,SPEC_NODES\nother|DAILY\n|MAINT\n x | IGNORE_JOBS , MAINT \n"
)


def day_file(day, jobs_=(), nodes=None, shared=None, **more):
    """A day as the ledger keeps it."""
    start = at(f"{day} 00:00")
    return json.dumps({"version": 1, "start": start, "end": start + DAY, "complete": True, "incomplete": [], "nodes": nodes or {},
                       "shared": shared or {}, "jobs": list(jobs_), "day": day, "labs_active": ["lab-a", "lab-c"],
                       "groups": {"alice": "lab-a", "bob": "연구실 나", "carol": "lab-c"}, "computed": start + DAY + 1200, **more})  # fmt: skip


def row(
    user, allocated, measured=0.5, rated=1.0, maintenance=False, account="acct", start=0, job_id="1", **more
):
    return {"user": user, "account": account, "maintenance": maintenance, "allocated_kwh": allocated, "measured_kwh": measured,
            "rated_kwh": rated, "job_id": job_id, "start": start, **more}  # fmt: skip


def node(idle, measured, wall, partition="gpu", missing=0):
    return {
        "idle_allocated_kwh": idle,
        "idle_measured_kwh": measured,
        "wall_kwh": wall,
        "partition": partition,
        "wall_missing_minutes": missing,
    }


def made_up(seed):
    """A month of days, by a seed."""
    r, days = random.Random(seed), {}
    labs = ["lab-a", "lab-c", "연구실 나", "물리"]
    for d in range(1, 26):
        name = f"2026-12-{d:02d}"

        def kwh(top):
            return round(r.random() * top, 6)

        rows = [row(r.choice(("alice", "bob", "carol", "zoe", "root", "vendor", "")), kwh(30), kwh(30), kwh(60), r.random() < 0.1,
                    r.choice(("acct", "", "b")), job_id=str(r.randint(1, 9)), start=r.randint(1, 9),
                    **({"allocated_complete": False, **({"unmeasured_rated_kwh": kwh(3)} if r.random() < 0.7 else {})} if r.random() < 0.2 else {}))
                for _ in range(r.randint(0, 12))]  # fmt: skip
        nodes = {
            n: node(kwh(40), kwh(40), kwh(90), r.choice(("gpu", "", "cpu+gpu")))
            for n in ("g1", "g2", "c1")
            if r.random() < 0.9
        }
        bad = r.random() < 0.2
        days[name] = day_file(name, rows, nodes, {h: {"wall_kwh": kwh(9)} for h in ("login", "nas") if r.random() < 0.8},
                              complete=not bad, incomplete=["g1: wall 9 min", "nas: wall 3 min"] if bad else [],
                              labs_active=r.sample(labs, r.randint(0, 3)), groups=r.choice(({}, {"alice": "lab-a", "bob": "연구실 나"}, {"alice": "물리", "vendor": "", "carol": "lab-c"})),
                              **({"unknown_runs": [{"job_id": str(r.randint(1, 9)), "start": r.randint(1, 9), "seconds": r.randint(1, DAY)} for _ in range(r.randint(0, 3))]} if r.random() < 0.6 else {}))  # fmt: skip
    return {f"ledger/days/{k}.json": v for k, v in days.items()}


def config(**changes):
    return json.dumps({**CONFIG, **changes}, ensure_ascii=False)


def cases():
    out = []

    def add(name, args, files=None, changes=None, **more):
        out.append(Case(name, "energy_ledger", args, fakes="reports", files={"c.json": config(**(changes or {})), "ledger/readme": "", **(files or {})}, **more))  # fmt: skip

    day = ("day", "{dir}/c.json")
    usual = {"prometheus": power("usual", ALL, COUNTERS, {}, HELD)}
    add("a day", day, WHOLE, usual)
    add(
        "a day, run again",
        day,
        {
            **WHOLE,
            "ledger/days/2026-12-25.json": day_file(
                "2026-12-25", labs_active=["old"], groups={"alice": "before", "gone": "x"}
            ),
        },
        usual,
    )
    add(
        "a day, again without its labs",
        day,
        {**WHOLE, "ledger/days/2026-12-25.json": day_file("2026-12-25", labs_active=[], groups={})},
        usual,
    )
    # One that is an object but no day the Rust leaves as it is, where the Python computes over it
    # (rust/PORTING.md, Known differences; the crate's own tests).
    for text in ("{", "", "[]", "5"):
        broken = {**WHOLE, "ledger/days/2026-12-25.json": text}
        add(f"a day whose file is broken: {text!r}", day, broken, usual)
        broken = {**WHOLE, "ledger/days/2026-12-24.json": text}
        add(f"a day caught up whose file is broken: {text!r}", day, broken, {**usual, "catch_up_days": 2})
    add("a date", (*day, "--date", "2026-12-25"), WHOLE, usual)
    add("today", (*day, "--date", "2026-12-26"), WHOLE, usual)
    add("days from and to", (*day, "--from", "2026-12-23", "--to", "2026-12-25"), WHOLE, usual)
    add("days the wrong way round", (*day, "--from", "2026-12-25", "--to", "2026-12-23"), WHOLE, usual)
    for words in (("--from", "2026-12-23"), ("--to", "2026-12-23"), ("--date", "2026-12-23", "--from", "2026-12-23", "--to", "2026-12-23"), ("--date", "x"), ("--date", "2026-02-30"), ("--date", "2026-1-1")):  # fmt: skip
        add(f"day {' '.join(words)}", (*day, *words), WHOLE, usual)
    add(
        "days caught up",
        day,
        {**WHOLE, "ledger/days/2026-12-23.json": day_file("2026-12-23")},
        {**usual, "catch_up_days": 3},
    )
    add("the last day of a month", day, {**slurm(), **made_up(3), **{f"ledger/days/2026-11-{d:02d}.json": day_file(f"2026-11-{d:02d}", [row("alice", 1.5)]) for d in range(1, 30)}},
        {**usual, "prometheus": power("november", {("g1", "x"): steady(10)})}, env={"JUDGE_NOW": str(at("2026-12-01 00:20"))})  # fmt: skip
    add(
        "a month with a day it lacks",
        day,
        {**slurm(), "ledger/days/2026-11-01.json": day_file("2026-11-01")},
        usual,
        env={"JUDGE_NOW": str(at("2026-12-01 00:20"))},
    )
    for began in ("2026-10-31", "2026-11-02"):
        add(
            f"a month with days it lacks, the ledger begun on {began}",
            day,
            {**slurm(), f"ledger/days/{began}.json": day_file(began), "ledger/days/readme.json": ""},
            usual,
            env={"JUDGE_NOW": str(at("2026-12-01 00:20"))},
        )
    # Each person under their lab of now, on days that are kept: nothing is computed again.
    kept = {f"ledger/days/{name}.json": day_file(name, [row("alice", 1.5), row("gone", 2.0)], groups=groups, labs_active=["old"])
            for name, groups in {"2026-12-20": {"alice": "before", "gone": "x"}, "2026-12-21": {}, "2026-12-23": {"alice": "lab-a"}}.items()}  # fmt: skip
    kept["ledger/days/2026-12-24.json"] = "{"
    now = ("--labs-of-now",)
    for words in (("--date", "2026-12-20"), ("--date", "2026-12-21"), ("--date", "2026-12-22"), ("--date", "2026-12-24"), ("--from", "2026-12-20", "--to", "2026-12-24"), ("--from", "2026-12-23", "--to", "2026-12-20"), ()):  # fmt: skip
        add(
            f"the labs of now, {' '.join(words) or 'no day named'}",
            (*day, *words, *now),
            {**slurm(), **kept},
            usual,
        )
    members = {
        **CONFIG["members"],
        "gone": {"group": "", "ends": ""},
        "alice": {"group": "before", "ends": "2026-12-20"},
    }
    add("the labs of now, of another roster", (*day, "--from", "2026-12-20", "--to", "2026-12-23", *now), {**slurm(), **kept}, {**usual, "members": members})  # fmt: skip
    add(
        "the end of February in a leap year",
        ("day", "{dir}/c.json"),
        slurm(),
        usual,
        env={"JUDGE_NOW": str(at("2028-03-01 00:20"))},
    )
    for name, when in {"a day an hour short": 1773039600, "a day an hour long": 1793599200}.items():
        add(name, day, slurm(), usual, env={"TZ": "America/New_York", "JUDGE_NOW": str(when + 3600 * 20)})

    def gap(*missing):
        return {("g1", ""): steady(2000, missing), ("c1", ""): steady(300)}

    for name, missing in {
        "a gap of five minutes": [(600, 604)], "a gap of six": [(600, 605)], "the first minute": [(0, 0)], "the last minute": [(1439, 1439)], "five at midnight": [(-3, 1)],
        "six at midnight": [(-3, 2)], "five at the day's end": [(1437, 1441)], "six at the day's end": [(1436, 1441)], "gaps all over": [(10, 12), (20, 29), (31, 31), (33, 40), (1430, 1500)],
        "nothing before the day": [(-9999, 3)], "nothing after": [(1435, 9999)], "nothing within it": [(0, 1439)], "one minute alone": [(-9999, 699), (701, 9999)],
    }.items():  # fmt: skip
        runs = [
            run(1, "alice", -5, 700, "g1", 32, 1),
            run(2, "bob", 602, 1440, "g1", 8, 0),
            run(3, "bob", 0, None, "c1", 1, 0),
        ]
        held = {("g1", "0", "1"): steady(1)}
        for gap_max in (5, 0) if name in ("a gap of five minutes", "the first minute") else (5,):
            add(f"{name}, {gap_max} filled", day, slurm(*runs, known=(3,)), {"max_gap_minutes": gap_max, "prometheus": power(f"gap {name} {gap_max}".replace(" ", "-").replace("'", ""), gap(*missing), {("g1", "0"): lambda t, f=steady(1, missing): f(t) and (t - YESTERDAY + 9 * DAY) * 100.0, ("g1", "1"): COUNTERS["g1", "1"]}, {("g1", "0"): steady(111.5, missing)}, held)})  # fmt: skip

    def counter(t):
        return (t - YESTERDAY) % 40000 * 50.5

    for name, series in {
        "a counter that begins again": {"energy": {("g1", "0"): counter, ("g1", "1"): COUNTERS["g1", "1"]}, "watts": {("g1", "0"): steady(200)}, "held": HELD},
        "power without counters": {"watts": {k: steady(100.1) for k in COUNTERS}, "held": HELD}, "one GPU of two": {"energy": {("g1", "0"): COUNTERS["g1", "0"]}, "held": HELD},
        "more GPU energy than the wall": {"energy": {k: (lambda t: (t - YESTERDAY + 7 * DAY) * 5000.0) for k in COUNTERS}, "held": HELD},
        "odd samples": {"watts": {("g1", "0"): lambda t: ("NaN", "+Inf", "-Inf", "12.5", "1e2")[t // 60 % 5], ("g1", "1"): steady("3")}, "held": {("g1", "0", ""): steady("0"), ("g1", "1", "10"): steady("2")}},
        "a GPU two runs hold": {"energy": COUNTERS, "held": {**HELD, ("g1", "0", "11"): steady(1), ("g1", "0", "12"): steady(1), ("g1", "0", "10"): steady(1)}},
    }.items():  # fmt: skip
        add(name, day, WHOLE, {"prometheus": power(name.replace(" ", "-"), ALL, **series)})
    add("two meters of one host", day, slurm(run(1, "alice", 0, 60)), {"prometheus": power("meters", {("g1", "hwmon"): steady(100, [(5, 9)]), ("g1", "dcmi"): steady(90), ("", ""): steady(5)})})  # fmt: skip
    # Hosts go by the site's order, the others by their numbers.
    lacking = steady(100, [(5, 40)])
    many = {(h, "x"): lacking for h in ("g2", "g10", "g1", "nas2", "nas10", "login")}
    ordered = {"files": {"site.json": '{"service_uids": [], "hosts": ["g10", "nas10"], "pools": ["p2", "p1", "p10"]}'}, "env": {"CLUSTER_TOOLS_SITE": "{dir}/site.json"}}  # fmt: skip
    parts = partitions([{"name": n, "nodes": {"configured": c}, "groups": {"allowed": ""}, "flags": []} for n, c in (("p10", "g[1-2]"), ("p2", "g2"), ("p1", "g10"))])  # fmt: skip
    gone = {**ordered, "files": {"site.json": '{"service_uids": [], "pools": ["p2"]}'}}
    for name, facts in {
        "by their numbers": {},
        "by the site's order": ordered,
        "of partitions since gone": gone,
    }.items():
        given = {
            "prometheus": power("many-hosts", many),
            "compute_nodes": ["g2", "g10", "g1"],
            "ratings": dict.fromkeys(("g2", "g10", "g1"), GPUS),
        }
        add(f"many hosts {name}", day, {**slurm(run(1, "alice", 0, 60, "g[1-2],g10", 4, 0), parts=parts), **facts.get("files", {})}, given, env=facts.get("env", {}))  # fmt: skip
        kept = {"ledger/days/2026-11-30.json": day_file("2026-11-30", nodes={n: node(5, 5, 9, p) for n, p in (("g1", "p10"), ("g2", "p10+p2"), ("g10", "p1"))}, shared={h: {"wall_kwh": 2} for h in ("nas2", "nas10", "login")})}  # fmt: skip
        add(f"report of many hosts {name}", ("report", "{dir}/c.json", "--from", "2026-11-30", "--to", "2026-11-30"), {**kept, **facts.get("files", {})}, env=facts.get("env", {}))  # fmt: skip
    add("no host at all", day, WHOLE, {"prometheus": power("none")})
    add("ratings of nothing", day, WHOLE, {**usual, "ratings": {"g1": {"gpu_watts": 0, "cpu_watts": 0, "gpus": 0, "cpus": 0}, "g2": {**GPUS, "gpus": 2.7, "cpus": 63.9}, "more": 1} if False else {"g1": {"gpu_watts": 0, "cpu_watts": 0, "gpus": 0, "cpus": 0}, "g2": {**GPUS, "gpus": 2.7, "cpus": 63.9}}})  # fmt: skip
    add(
        "a compute node of no partition",
        day,
        slurm(run(1, "alice", 0, 60, "x9", 1, 0), parts=partitions([])),
        {**usual, "compute_nodes": ["x9", "g1"]},
    )
    add("an hour of many runs", day, slurm(*(run(i, f"u{i % 7}", i / 3, i / 3 + 1 + i % 5, ("g1", "g2", "c1", "g[1-2]")[i % 4], 1 + i % 40, i % 3) for i in range(400))), usual)  # fmt: skip
    for name, (files, changes) in {
        "sacct does not answer": ({k: v for k, v in WHOLE.items() if k != "slurm/sacct"}, usual), "sacctmgr does not": ({k: v for k, v in WHOLE.items() if k != "slurm/sacctmgr"}, usual),
        "scontrol does not": ({k: v for k, v in WHOLE.items() if "scontrol" not in k}, usual), "sacct says no JSON": ({**WHOLE, "slurm/sacct": "slurmdbd: hello"}, usual),
        "sacct tells an error": ({**WHOLE, "slurm/sacct": json.dumps({"jobs": [], "errors": [{"description": "no access"}]})}, usual), "sacct has no jobs": ({**WHOLE, "slurm/sacct": "{}"}, usual),
        "Prometheus is away": (WHOLE, {}), "Prometheus refuses": (WHOLE, {"prometheus": url("refuses", status=422, body='{"status": "error", "error": "too many points"}')}),
        "Prometheus fails": (WHOLE, {"prometheus": url("fails", body='{"status": "error", "error": "x"}')}), "Prometheus says a text": (WHOLE, {"prometheus": url("text", body="hello")}),
        "Prometheus' JSON is cut": (WHOLE, {"prometheus": url("cut", body='{"status": ')}),
    }.items():  # fmt: skip
        lacks = "a reply without its list" if name == "sacct has no jobs" else ""
        add(name, day, files, {**changes, "catch_up_days": 1}, abrupt=lacks)
    add("Prometheus holds less by now", day, {**WHOLE, "ledger/days/2026-12-25.json": day_file("2026-12-25", nodes={n: node(1, 1, 2) for n in ("g1", "g2", "gone")})}, {"prometheus": power("less", {("g1", ""): steady(5, [(0, 99)])})})  # fmt: skip
    add("days nobody can write", day, {**WHOLE, "blocked": ""}, {**usual, "dir": "{dir}/blocked"})

    month = made_up(1)
    for split in ("users", "equal", "direct"):
        for seed in (1, 2) if split != "equal" else (1, 2, 4):
            for words in ((), ("--json",)):
                add(f"report, {split}, {seed} {' '.join(words)}", ("report", "{dir}/c.json", "--from", "2026-12-01", "--to", "2026-12-25", *words), made_up(seed), {"pool_split": split})  # fmt: skip
    one = {
        "ledger/days/2026-11-30.json": day_file(
            "2026-11-30", [row("alice", 2.5), row("nobody-knows", 1.25)], {"g1": node(3, 2, 9)}
        )
    }
    for name, (words, files, changes) in {
        "report of the last month": ((), {f"ledger/days/2026-11-{d:02d}.json": day_file(f"2026-11-{d:02d}", [row("alice", d / 7)]) for d in range(1, 31)}, {}),
        "report of a month": (("--month", "2026-12"), month, {}), "report from a day": (("--from", "2026-12-20"), month, {}), "report to a day": (("--to", "2026-11-30"), one, {}),
        "report of one day, kept": (("--from", "2026-11-30", "--to", "2026-11-30", "--write"), one, {"bill_figure": ""}), "report, kept, as JSON": (("--from", "2026-11-30", "--to", "2026-11-30", "--write", "--json"), one, {}),
        "report of nobody": (("--from", "2026-11-30", "--to", "2026-11-30"), {"ledger/days/2026-11-30.json": day_file("2026-11-30", labs_active=[])}, {}),
        "report of an idle day shared equally": (("--from", "2026-11-30", "--to", "2026-11-30"), {"ledger/days/2026-11-30.json": day_file("2026-11-30", nodes={"g": node(5, 5, 5, "")}, labs_active=[])}, {"pool_split": "equal"}),
        "report of an idle day by energy": (("--from", "2026-11-30", "--to", "2026-11-30"), {"ledger/days/2026-11-30.json": day_file("2026-11-30", nodes={"g": node(5, 5, 5, "")})}, {"pool_split": "direct"}),
    }.items():  # fmt: skip
        add(name, ("report", "{dir}/c.json", *words), files, changes)
    for name, files in {"publish": month, "publish with nothing": {}, "publish a broken day": {**month, "ledger/days/2026-12-25.json": "{"}, "publish an old day": {"ledger/days/2025-01-01.json": day_file("2025-01-01"), "ledger/days/2025-01-01.json.bak": ""}}.items():  # fmt: skip
        add(name, ("publish", "{dir}/c.json"), {**files, "ledger/days/readme": "x"})
    add(
        "publish days nobody may list",
        ("publish", "{dir}/c.json"),
        month,
        prepare=lambda top: (top / "ledger/days").chmod(0),
    )
    add(
        "publish on the 1st",
        ("publish", "{dir}/c.json"),
        month,
        env={"JUDGE_NOW": str(at("2027-01-01 00:20"))},
    )
    for words in ((), ("-h",), ("day",), ("day", "-h"), ("report", "-h"), ("publish", "-h"), ("bill", "x"), ("report", "{dir}/none"), ("day", "{dir}/c.json", "x"), ("report", "{dir}/c.json", "--json=1")):  # fmt: skip
        add(f"words {' '.join(words)}", words)
    for name, changes in {
        "split": {"pool_split": "lottery"}, "figure": {"bill_figure": "guessed"}, "gap": {"max_gap_minutes": -1}, "days": {"catch_up_days": -1}, "a flag for a number": {"catch_up_days": True},
        "ratings": {"ratings": {"g1": {"gpu_watts": 1}}}, "a rating below 0": {"ratings": {"g1": {**GPUS, "cpus": -1}}}, "a rating that is a flag": {"ratings": {"g1": {**GPUS, "cpus": True}}}, "a node's list": {"ratings": {"g1": []}},
        "a member without a group": {"members": {"a": {}}}, "a member that is a text": {"members": {"a": "lab"}}, "ends": {"members": {"a": {"group": "x", "ends": None}}}, "maintenance": {"maintenance": {}}, "groups": {"maintenance": {"admin_groups": "wheel", "reservations": []}},
        "an unknown key": {"color": 1}, "a kind": {"dir": 3},
    }.items():  # fmt: skip
        add(f"config: {name}", ("publish", "{dir}/c.json"), None, changes)
    return out


F = "energy_ledger"
BREAKS = [
    (F, 'now = {**had, **{n: m["group"] for n, m in cfg["members"].items()}}', 'now = {**{n: m["group"] for n, m in cfg["members"].items()}, **had}'),
    (F, 'led["groups"], led["labs_active"] = now, labs_active(cfg["members"], day)', 'led["groups"] = now'),
    (F, "return sum(had.get(n) != lab for n, lab in now.items())", "return sum(had.get(n) != lab for n, lab in now.items() if n in had)"),
    (F, "if args.command == \"day\" and args.labs_of_now and not (args.date or args.first):", "if False:"),
    (F, "rated_days += [day] if rated_days[-1:] != [day] else []", "rated_days += [day]"),
    (F, 'return job.get("unmeasured_rated_kwh", job["rated_kwh"])', 'return job["rated_kwh"]'),
    (F, 'if "unmeasured_rated_kwh" in job or job.get("allocated_complete", True):', 'if job.get("allocated_complete", True):'),
    (F, 'row_of(r)["unmeasured_rated_j"] += (gpus_n * gw + cpus * cw) * overlap', 'row_of(r)["unmeasured_rated_j"] += gpus_n * gw * overlap'),
    (F, "beyond = max_gap + 1 if max_gap else 0", "beyond = 0"),
    (F, "if 0 < i and j < n and j - i <= max_gap:", "if 0 < i and j < n and j - i < max_gap:"),
    (F, "scale = 1 / total if total > 1 else 1\n            for (r, *_), s in zip(active, shares):", "scale = 1\n            for (r, *_), s in zip(active, shares):"),
    (F, "share = len(r[\"nodes\"]) or 1", "share = 1"),
    (F, "overlap = max(0, min(r[\"end\"], t1) - max(r[\"start\"], t0))", "overlap = 60 if r[\"end\"] > t0 and r[\"start\"] < t1 else 0"),
    (F, "rest = max(0.0, e - gpu_e)", "rest = e - gpu_e"),
    (F, "if gpus_reported < n_gpus or any(v is None for v in values):", "if any(v is None for v in values):"),
    (F, "and b >= a else None", "else None"),
    (F, 'return groups.get(job["user"]) or UNASSIGNED', 'return groups.get(job["user"], UNASSIGNED)'),
    (F, 'if r["direct"] > 0 and name != UNASSIGNED]', 'if r["direct"] > 0]'),
    (F, "lab(name)[\"common\"] += amount / len(active)", "lab(name)[\"common\"] += amount / max(1, len(labs))"),
    (F, 'if job["maintenance"] or job["user"] in exclude:', 'if job["user"] in exclude:'),
    (F, "if before and _lost(before, led) > 0:", "if False:"),
    (F, '**(before or {}).get("groups", {})}', '**{}}'),
    (F, '(before or {}).get("labs_active") or labs_active', 'labs_active'),
    (F, 'm["ends"] >= iso', 'm["ends"] > iso'),
    (F, "if end in UNSET_TIMES or end > now else end\n    return {", "if end in UNSET_TIMES else end\n    return {"),
    (F, 'if r["open"] and r["job"]["job_id"] not in known', 'if r["open"]'),
    (F, "if today.day == 1 and not (args.date or args.first):", "if today.day == 1 and args.date:"),
    (F, "return 1 if failed else 0", "return 0"),
    (F, "        key=_of_host,\n", ""),
    (F, "sorted(measured, key=_of_host)", "sorted(measured)"),
    (F, '"+".join(sorted(set(names), key=order.pool))', '"+".join(sorted(set(names)))'),
    (F, 'if not have or p in have) or vocab.PAST', ") or vocab.PAST"),
    (F, "if not have or p in have) or vocab.PAST", "if not have or p in have)"),
    (F, 'order.first_pool(r[0].split("+"))', "order.pool(r[0])"),
    (F, "key=lambda r: order.host(r[0])", "key=lambda r: r[0]"),
    (F, "failed += [first] if _began(cfg) <= first else []", "pass"),
    (F, "failed += [first] if _began(cfg) <= first else []", "failed += [first]"),
    (F, "_began(cfg) <= first", "_began(cfg) < first"),
    (F, "\"energy-ledger\", refuse=True)", "\"energy-ledger\")"),
    (F, "    except OSError:\n        return True\n", "    except OSError:\n        return False\n"),
    (F, "return round(joules / J_PER_KWH, 6)", "return round(joules / J_PER_KWH, 5)"),
    ("accounting", "allowed and allowed <= admins", "allowed <= admins"),
    ("accounting", "ROOT_ONLY_FLAG in (p.get(\"flags\") or []) or", ""),
    ("accounting", "if name.strip() and MAINT_FLAG in _names(flags):", "if name.strip() and MAINT_FLAG in flags.split(\",\"):"),
]  # fmt: skip
