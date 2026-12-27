"""usage_bill: whole bills from Slurm's accounting and the energy ledger, across the edges of a
period, and the page, the text and the workbook of made-up hours."""

import json
import random
from time import localtime, strftime

from cases.energy_ledger import CONFIG as LEDGER
from cases.energy_ledger import day_file, node, partitions, reply, row
from judge import Case, held_by_another
from ranges import at

DAY = 86400
NOW = {"JUDGE_NOW": str(at("2027-01-10 09:00"))}  # the period 2026-12-10 ~ 2027-01-09
SMTP = {
    "host": "smtp.example.org",
    "port": 587,
    "security": "starttls",
    "user": "bills@example.org",
    "password": "pw",
}
BILL = {
    "recipients": ["admin@example.org", "office@example.org"], "start_day": 10, "rates": {"cpu": 1.0, "gpu": 170.0}, "currency": "",
    "groups": {"alice": "lab-a", "bob": "연구실 나", "carol": "lab-a", "eve": ""}, "group_title": "연구실", "exclude": ["vendor"], "admin_groups": ["wheel"],
    "smtp": SMTP, "sender": "", "dir": "{dir}/bills", "energy": "",
}  # fmt: skip


def run(job_id, user, start, end, cpus=4, gpus=0, elapsed=None, account="acct", cluster="c", **more):
    """A run as sacct has it, its times local texts, END "" while it goes on."""
    begun, over = at(start), at(end) if end else 0
    allocated = [{"type": "cpu", "name": "", "count": cpus}, {"type": "billing", "name": "", "count": 9}]
    if gpus:
        allocated += [
            {"type": "gres", "name": "gpu:h100", "count": gpus},
            {"type": "gres", "name": "gpu", "count": gpus},
            {"type": "gres", "name": "gpumem", "count": 80000},
        ]
    return {"cluster": cluster, "job_id": job_id, "user": user, "account": account, "partition": more.pop("partition", "all"), "qos": "normal",
            "reservation": {"name": more.pop("reservation", "")}, "time": {"start": begun, "end": over, "elapsed": (over or begun) - begun if elapsed is None else elapsed},
            "tres": {"allocated": allocated}, **more}  # fmt: skip


def slurm(*runs, days=None, flags=""):
    """Every day's read holds every run, as sacct gives one on each day it touched; or DAYS' own."""
    out = {
        "slurm/sacct": reply("jobs", list(runs)),
        "slurm/sacctmgr": flags,
        "slurm/scontrol.partitions": partitions(),
    }
    for name, theirs in (days or {}).items():
        out[f"slurm/sacct.{name}T000000"] = reply("jobs", theirs)
    return out


def odd(job_id, user, **more):
    return {**run(job_id, user, "2026-12-21 05:00", "2026-12-21 06:00"), **more}


EDGES = [
    run(1, "alice", "2026-12-20 00:00", "2026-12-20 10:00", 8, 2), run(2, "bob", "2026-12-09 12:00", "2026-12-10 12:00", 2), run(3, "bob", "2027-01-09 23:00", "2027-01-10 05:00", 4, 1),
    run(4, "carol", "2026-12-01 00:00", "2027-01-12 00:00", 1), run(5, "zoe", "2027-01-09 20:00", "", 16, 4, elapsed=13 * 3600), run(6, "alice", "2026-12-10 00:00", "2026-12-10 00:00", 64),
    run(7, "alice", "2026-12-09 00:00", "2026-12-10 00:00", 5, 1), run(8, "alice", "2027-01-10 00:00", "2027-01-10 01:00", 5, 1), run(9, "eve", "2026-12-31 23:59", "2027-01-01 00:01", 3),
]  # fmt: skip
KINDS = [
    run(11, "alice", "2026-12-20 00:00", "2026-12-20 10:00", 4, 1, elapsed=5 * 3600), run(12, "bob", "2026-12-20 00:00", "2026-12-20 01:00", 4, 1), run(12, "bob", "2026-12-20 02:00", "2026-12-20 05:00", 4, 1),
    run(12, "bob", "2026-12-20 02:00", "2026-12-20 05:00", 4, 1, cluster="d"), run(13, "vendor", "2026-12-21 00:00", "2026-12-22 00:00", 100, 8), run(14, "", "2026-12-21 00:00", "2026-12-22 00:00", 100, 8),
    odd(15, "bob", time={"start": 0, "end": 0, "elapsed": 0}), odd(16, "bob", time={"start": 0xFFFFFFFE, "end": 0, "elapsed": 0}), odd(17, "bob", time={"start": at("2026-12-21 00:00"), "end": 0xFFFFFFFE, "elapsed": None}),
    run(18, "alice", "2026-12-21 05:00", "2026-12-21 04:00", 4, 1), run(19, "alice", "2026-12-21 05:00", "2026-12-21 06:00", 4, 1, elapsed=-5), run(20, "alice", "2026-12-21 05:00", "2026-12-21 06:00", 0, 0), odd(21, "alice", tres={}),
    odd(22, "carol", tres={"allocated": [{"type": "cpu", "name": "", "count": -3}, {"type": "gres", "name": "gpu", "count": None}]}), run(23, "bob", "2026-12-23 00:00", "2027-01-30 00:00", 4, 1),
]  # fmt: skip
REPAIRS = [
    run(31, "alice", "2026-12-20 00:00", "2026-12-20 01:00", 4, 1), run(32, "root", "2027-01-09 22:00", "2027-01-10 04:00", 64, 8, reservation="window"), run(33, "root", "2026-12-09 22:00", "2026-12-10 04:00", 64, 8, reservation="window"),
    run(34, "alice", "2026-12-12 00:00", "2026-12-12 02:00", 2, 1, partition="maint"), run(35, "bob", "2026-12-12 00:00", "2026-12-12 02:00", 2, 1, partition="roots"), run(36, "bob", "2026-12-13 00:00", "2026-12-13 02:00", 2, 1, reservation="class"),
    run(37, "vendor", "2026-12-12 00:00", "2026-12-12 02:00", 2, 1, partition="maint"),
]  # fmt: skip
WINDOWS = "window|MAINT,IGNORE_JOBS\nclass|DAILY\n"


def ledger(first="2026-12-10", last="2027-01-09", lack=(), more=None, groups=None):
    """The ledger's files of a period, but for the days of LACK; GROUPS(day): {login: group} of it."""
    r, out, t = random.Random(9), {}, at(f"{first} 00:00")
    while t <= at(f"{last} 00:00"):
        name = strftime("%Y-%m-%d", localtime(t))

        def kwh(top):
            return round(r.random() * top, 6)

        rows = [
            row(u, kwh(20), kwh(20), kwh(50), job_id=str(i), start=i)
            for i, u in enumerate(("alice", "bob", "zoe", "vendor"))
        ]
        rows += [
            row("root", kwh(5), maintenance=True),
            row("bob", kwh(5), rated=kwh(20), allocated_complete=False, unmeasured_rated_kwh=kwh(2)),
        ]
        if name not in lack:
            out[f"ledger/days/{name}.json"] = day_file(
                name,
                rows,
                {"g1": node(kwh(30), kwh(20), kwh(80))},
                {"login": {"wall_kwh": kwh(4)}},
                **(more or {}),
                **({"groups": groups(name)} if groups else {}),
            )
        t += DAY
    return out


def energy(**changes):
    return {"e.json": json.dumps({**LEDGER, **changes}, ensure_ascii=False)}


def made_up(seed):
    """Hours of people and accounts, by a seed: [[person, account, CPU-hours, GPU-hours]]."""
    r = random.Random(seed)
    people = [
        "alice",
        "bob",
        "carol",
        "zoe",
        "eve",
        "vendor",
        "<b>x</b>",
        "민수",
        "",
        *(f"u{i}" for i in range(r.choice((0, 3, 40)))),
    ]

    def size():
        return r.choice(
            (
                0.0,
                0.0,
                r.random(),
                r.random() * 1000,
                r.random() * 1e6,
                float(r.randint(0, 9)),
                1e-5,
                2.675,
                0.125,
            )
        )

    keys = {(r.choice(people), r.choice(("acct", "other", "", "a&b"))) for _ in range(r.randint(0, 60))}
    return [[u, a, size(), size()] for u, a in sorted(keys)]


def power(seed, split="users"):
    """What the ledger's report says of a period, by a seed."""
    r, labs = random.Random(seed), []
    for name in ("lab-a", "연구실 나", "(unassigned)", "<c>"):
        direct, common = r.random() * 900, r.choice((0.0, r.random() * 90))
        labs.append(
            {
                "lab": name,
                "direct_kwh": direct,
                "common_kwh": common,
                "total_kwh": r.choice((direct + common, 0.0)),
                "percent": r.choice((0.0, 0.004, r.random() * 100)),
            }
        )
    return {
        "labs": labs,
        "pool": {"total_kwh": r.random() * 5000},
        "pool_split": split,
        "charged_by_rating_kwh": r.choice((0.0, r.random() * 100)),
        "charged_by_rating_days": [
            f"2026-12-{d:02d}" for d in sorted(r.sample(range(1, 32), r.randint(1, 9)))
        ],
    }


PID = (r"PID \d+", "PID N", "a process's own number")
REFUSED = (
    r"(?<=usage_bill: ).*",
    "refused",
    "the Rust names the file, the row and the key; the Python its own error",
)


def damaged(text, path, kind):
    """A day's file with the value at PATH another."""
    day = json.loads(text)
    of = day
    for key in path[:-1]:
        of = of[key]
    of[path[-1]] = kind
    return json.dumps(day)


def cases():
    out = []

    def add(name, files, changes=None, *options, now=NOW, env=None, **more):
        bill = {**BILL, **(changes or {})}
        out.append(Case(name, "usage_bill", ("run", json.dumps([bill, *options])), fakes="reports", files={"bills/readme": "", **files}, env={**now, **(env or {})}, driver="ct-reports", **{"masks": (PID,), **more}))  # fmt: skip

    def shown(
        name,
        bill,
        used,
        earlier=(),
        maintenance=None,
        now=None,
        before=None,
        span=("2026-12-10", "2027-01-09"),
    ):
        out.append(
            Case(
                name,
                "usage_bill",
                (
                    "model",
                    json.dumps([{**BILL, **bill}, span, used, list(earlier), maintenance, now, before]),
                ),
                fakes="",
                driver="ct-reports",
            )
        )

    def driven(name, function, *given):
        out.append(Case(name, "usage_bill", (function, json.dumps(given)), fakes="", driver="ct-reports"))

    add("jobs across both ends", slurm(*EDGES))
    add("jobs across both ends, read by day", slurm(days={"2026-12-08": EDGES[6:7], "2026-12-09": EDGES[1:2] + EDGES[3:4] + EDGES[6:7], "2026-12-10": EDGES[1:2] + EDGES[3:4] + EDGES[5:6], "2026-12-20": EDGES[:1] + EDGES[3:4], "2026-12-31": EDGES[8:9], "2027-01-09": EDGES[2:5]}))  # fmt: skip
    add("every kind of run", slurm(*KINDS))
    add("maintenance across both ends", slurm(*REPAIRS, flags=WINDOWS))
    add("people without a map", slurm(*EDGES, *KINDS, *REPAIRS), {"groups": {}})
    add(
        "an amount of money",
        slurm(*EDGES, *KINDS),
        {"currency": "KRW", "rates": {"cpu": 12.5, "gpu": 1234567.0}, "group_title": '그룹 "A"'},
    )
    add("rates of nothing", slurm(*EDGES), {"rates": {"cpu": 0, "gpu": 0}})
    add("everybody is excluded", slurm(*EDGES), {"exclude": ["alice", "bob", "carol", "zoe", "eve"]})
    add("no job at all", slurm())
    add(
        "only jobs that never started",
        slurm(
            odd(1, "alice", time={"start": 0xFFFFFFFE, "end": 0, "elapsed": 0}),
            odd(2, "bob", time={"start": 0xFFFFFFFF, "end": 0, "elapsed": 0}),
        ),
    )
    add(
        "jobs of the period before alone",
        slurm(days={"2026-12-01": [run(1, "alice", "2026-12-01 00:00", "2026-12-01 01:00")]}),
    )
    add("only a job that ends at the edge", slurm(EDGES[6]))
    for name, when, day in (("a leap day", "2028-03-01 09:00", 1), ("a February without one", "2027-03-01 09:00", 1), ("a year's end", "2027-01-01 09:00", 1), ("the 28th", "2028-03-28 00:00", 28), ("the day before its day", "2027-01-09 23:59", 10)):  # fmt: skip
        runs = [run(1, "alice", "2028-02-28 12:00", "2028-03-01 12:00", 1, 1), run(2, "bob", "2027-02-27 00:00", "2027-03-02 00:00", 1), run(3, "bob", "2026-11-20 00:00", "2027-01-20 00:00", 1), run(4, "carol", "2028-01-31 00:00", "2028-02-29 00:00", 2)]  # fmt: skip
        add(name, slurm(*runs), {"start_day": day}, now={"JUDGE_NOW": str(at(when))})
    add("where the clock changes", slurm(odd(1, "alice", time={"start": 1772900000, "end": 1773300000, "elapsed": 400000})), {"start_day": 1}, now={"JUDGE_NOW": "1775100000"}, env={"TZ": "America/New_York"})  # fmt: skip
    by_energy = {"energy": "{dir}/e.json"}
    for split in ("users", "equal", "direct"):
        add(
            f"by energy, {split}",
            {**slurm(*EDGES, *KINDS), **ledger("2026-11-10"), **energy(pool_split=split)},
            by_energy,
        )
    add("by energy, nothing before", {**slurm(*EDGES), **ledger(), **energy()}, by_energy)
    add(
        "by energy, a day before is missing",
        {**slurm(*EDGES), **ledger("2026-11-10", lack=("2026-11-30",)), **energy()},
        by_energy,
    )
    add(
        "by energy, two days missing",
        {**slurm(*EDGES), **ledger(lack=("2026-12-10", "2027-01-02")), **energy()},
        by_energy,
    )
    add(
        "by energy, a day is broken",
        {**slurm(*EDGES), **ledger(), "ledger/days/2026-12-31.json": "{", **energy()},
        by_energy,
    )
    add(
        "by energy, days that lack minutes",
        {**slurm(*EDGES), **ledger(more={"complete": False, "incomplete": ["g1: wall 9 min"]}), **energy()},
        by_energy,
    )
    # Each day's hours go to the group the person had that day, and who moved is named.
    since = lambda day, had, now: lambda name: now if name >= day else had  # noqa: E731
    had = {"alice": "lab-a", "bob": "연구실 나", "carol": "lab-c", "zoe": "<b>x</b>"}
    for name, groups in {
        "somebody moves": since("2026-12-20", had, {**had, "alice": "lab-b"}),
        "somebody moves as their job runs": since("2027-01-01", had, {**had, "carol": "lab-a", "eve": "lab-b"}),
        "somebody moves and comes back": lambda name: {**had, "carol": "lab-b" if "2026-12-15" <= name < "2026-12-18" else "lab-c"},
        "somebody comes into the roster": since("2026-12-25", {k: v for k, v in had.items() if k != "carol"}, had),
        "somebody leaves it, by a group of no name": since("2027-01-05", had, {**had, "carol": "", "zoe": "lab-a"}),
        "somebody moved before the period": since("2026-12-01", had, {**had, "carol": "lab-a", "bob": "lab-a"}),
        "nobody has a group": lambda name: {},
    }.items():  # fmt: skip
        for before in ("2026-11-10", "2026-12-10"):
            add(f"by energy, {name}, the ledger from {before}", {**slurm(*EDGES, *KINDS, *REPAIRS, flags=WINDOWS), **ledger(before, groups=groups), **energy()}, by_energy)  # fmt: skip
        add(f"by energy, {name}, billed by account", {**slurm(*EDGES, *KINDS), **ledger("2026-11-10", groups=groups), **energy()}, {**by_energy, "groups": {}})  # fmt: skip
    for name, runs in {
        "somebody the bill leaves out moves": [run(41, "vendor", "2026-12-18 00:00", "2026-12-22 00:00", 4, 1), *EDGES],
        "a node held by nobody moves": [run(42, "", "2026-12-18 00:00", "2026-12-22 00:00", 4, 1), *EDGES],
        "somebody moves whose only job before had no unit": [run(43, "bob", "2026-12-18 00:00", "2026-12-19 00:00", 0), run(43, "bob", "2026-12-21 00:00", "2026-12-22 00:00", 4)],
        "two move": [run(44, "bob", "2026-12-18 00:00", "2026-12-22 00:00", 4, 1), run(45, "alice", "2026-12-18 00:00", "2026-12-22 00:00", 1)],
    }.items():  # fmt: skip
        groups = since("2026-12-20", {"bob": "lab-c", "vendor": "lab-c", "": "lab-c"}, {"bob": "lab-b", "vendor": "lab-b", "": "lab-b", "alice": "lab-a"})  # fmt: skip
        add(f"by energy, {name}", {**slurm(*runs), **ledger(groups=groups), **energy()}, by_energy)
    # sacct is read some seconds after the bill's own moment, and a run may end between the two.
    later = [
        run(46, "alice", "2026-12-18 07:00", "", 64, 2, elapsed=int(NOW["JUDGE_NOW"]) - at("2026-12-18 07:00") + 45),
        run(47, "bob", "2027-01-09 08:00", "2027-01-10 09:01", 16, 1), run(48, "carol", "2027-01-08 00:00", "", 8, 1, elapsed=3600),
    ]  # fmt: skip
    midnights = [
        run(49, "alice", "2026-12-18 07:00", "2026-12-19 00:00", 3, 1), run(49, "alice", "2026-12-19 00:00", "2026-12-23 11:11", 3, 1),
        run(50, "bob", "2026-12-20 00:00", "2026-12-20 00:00", 128, 8), run(51, "bob", "2026-12-20 23:59", "2026-12-21 00:00", 7), run(52, "carol", "2026-12-15 13:07", "2026-12-24 01:01", 5, 1, elapsed=500000),
    ]  # fmt: skip
    for name, runs in {
        "runs that still go as they are read": later,
        "runs across midnights": midnights,
    }.items():
        add(name, slurm(*runs))
        add(f"by energy, {name}", {**slurm(*runs), **ledger(), **energy()}, by_energy)
    apart = ledger("2026-12-10")
    for name in ("2026-12-10", "2026-12-11", "2026-12-20"):  # days from before the minutes were kept apart
        kept = json.loads(apart[f"ledger/days/{name}.json"])
        kept["jobs"] = [{k: v for k, v in of.items() if k != "unmeasured_rated_kwh"} for of in kept["jobs"]]
        apart[f"ledger/days/{name}.json"] = json.dumps(kept)
    add("by energy, days of both forms", {**slurm(*EDGES), **apart, **energy()}, by_energy)
    add("by energy, its config is not there", slurm(*EDGES), {"energy": "{dir}/none.json"})
    add("by energy, its config is wrong", {**slurm(*EDGES), **energy(pool_split="x")}, by_energy)
    sent = {
        "bills/state.json": '{"sent": {"20261210_20270109": "2027-01-10T09:00:00", "20261110_20261209": "x"}}'
    }
    add("sent already", {**slurm(*EDGES), **sent})
    add("sent already, again", {**slurm(*EDGES), **sent}, None, False, True)
    # A day or a job that is not what it should be: no bill, no letter, no record that one was sent.
    # The Python ends with a traceback; what the Rust says is in its own tests (energy_ledger).
    refused = {"uncaught": "usage_bill", "masks": (REFUSED, PID)}
    for day in ("2026-12-20", "2026-11-20"):
        for path, kind in (
            (("jobs", 0, "allocated_kwh"), "5"), (("jobs", 0, "allocated_kwh"), None), (("jobs", 5, "rated_kwh"), {}),
            (("jobs", 1, "measured_kwh"), []), (("nodes", "g1", "idle_allocated_kwh"), "1"), (("nodes", "g1", "wall_kwh"), None),
            (("shared", "login", "wall_kwh"), "x"), (("jobs",), None), (("nodes",), []), (("groups",), "x"), (("incomplete",), None),
        ):  # fmt: skip
            files = ledger("2026-11-10")
            name = f"ledger/days/{day}.json"
            files[name] = damaged(files[name], path, kind)
            add(
                f"a damaged ledger, {day} {path} {kind!r}",
                {**slurm(*EDGES), **files, **energy()},
                by_energy,
                **refused,
            )
    for key, wrong in {
        "elapsed": {
            "time": {"start": at("2026-12-21 00:00"), "end": at("2026-12-22 00:00"), "elapsed": "60"}
        },
        "count": {"tres": {"allocated": [{"type": "cpu", "name": "", "count": "four"}]}},
        "tres": {"tres": 5},
    }.items():
        # What int() refuses the Python says itself.
        how = {**refused, "uncaught": "" if key == "count" else "usage_bill"}
        add(f"a damaged job, {key}", slurm(*EDGES, odd(40, "alice", **wrong)), **how)
    add("sent already, a look", {**slurm(*EDGES), **sent}, None, True)
    for text in ("", "{", "[]", "{}", '{"sent": []}', '{"sent": {}}', '{"sent": {}, "more": 1}'):
        add(f"a record that says {text!r}", {**slurm(*EDGES), "bills/state.json": text})
    add("a broken record, sent all the same", {**slurm(*EDGES), "bills/state.json": "{"}, None, False, True)
    add("a broken record, a look", {**slurm(*EDGES), "bills/state.json": "{"}, None, True)
    add("a look", slurm(*EDGES), None, True)
    add("a refused recipient", slurm(*EDGES), None, False, False, ["office@example.org"])
    # A mail whose end nobody saw: nothing goes again by itself, and a person ends it.
    add("a server that refuses the connection", slurm(*EDGES), None, False, False, "no")
    add("a server silent over the mail", slurm(*EDGES), None, False, False, "silent")
    now, before = "20261210_20270109", "20261110_20261209"
    for name, record in {
        "this period": {"sending": {now: "2027-01-10T09:00:00"}, "sent": {before: "x"}},
        "this period, at no text": {"sending": {now: 5}, "sent": {}},
        "the period before": {"sending": {before: "2026-12-10T09:00:00"}, "sent": {}},
        "the period before, this one sent": {"sending": {before: "a"}, "sent": {now: "b"}},
        "both": {"sending": {now: "b", before: "a"}, "sent": {}},
        "sending in a list": {"sending": [], "sent": {}},
        "sending is nothing": {"sending": None, "sent": {}},
    }.items():
        held = {**slurm(*EDGES), "bills/state.json": json.dumps(record)}
        add(f"being sent, {name}", held)
        add(f"being sent, {name}, a look", held, None, True)
        add(f"being sent, {name}, sent all the same", held, None, False, True)
        add(f"being sent, {name}, sent all the same and refused", held, None, False, True, "no")
        add(f"being sent, {name}, sent all the same to silence", held, None, False, True, "silent")
        for key in (now, before, "2026"):
            out.append(Case(f"being sent, {name}, settled {key}", "usage_bill", ("settle", json.dumps([BILL, key])), fakes="reports",
                            files={"bills/state.json": json.dumps(record)}, env=NOW, masks=(PID,), driver="ct-reports"))  # fmt: skip
    # Another run has the record for good: this one ends once it has waited long enough.
    held = held_by_another("bills/state.json.lock", 1000)
    add("another has the record for good", slurm(*EDGES), **held)
    out.append(Case("settled, another has the record for good", "usage_bill", ("settle", json.dumps([BILL, now])), fakes="reports", files={"bills/readme": ""},
                    masks=(PID,), driver="ct-reports", through=held["through"], env={**NOW, **held["env"]}))  # fmt: skip
    for name, files in {"nothing": {}, "a broken record": {"bills/state.json": "{"}}.items():
        out.append(Case(f"settled, {name}", "usage_bill", ("settle", json.dumps([BILL, now])), fakes="reports", files=files, env=NOW, masks=(PID,), driver="ct-reports"))  # fmt: skip
    add("a directory to be made", slurm(*EDGES), {"dir": "{dir}/a/b"})
    add("a directory nobody can make", {**slurm(*EDGES), "blocked": ""}, {"dir": "{dir}/blocked/x"})
    add("a sender", slurm(*EDGES), {"sender": "Bills <b@example.org>"})
    add(
        "a cluster with a name",
        {**slurm(*EDGES), "site.json": json.dumps({"name": "example-cluster", "title": "Example cluster"})},
        env={"CLUSTER_TOOLS_SITE": "{dir}/site.json"},
    )
    moving = {"now": str(at("2027-01-10 09:00"))}
    add(
        "accounting is away",
        {**{k: v for k, v in slurm().items() if k != "slurm/sacct"}, **moving},
        now={"JUDGE_NOW": "{dir}/now"},
    )
    add(
        "accounting is away for a day",
        {**slurm(*EDGES), "slurm/sacct.2026-12-15T000000": "not ready", **moving},
        now={"JUDGE_NOW": "{dir}/now"},
    )
    add("the reservations are not told", {k: v for k, v in slurm(*EDGES).items() if k != "slurm/sacctmgr"})
    add("the partitions are not told", {k: v for k, v in slurm(*EDGES).items() if "scontrol" not in k})

    for seed in range(40):
        r = random.Random(seed)
        bill = {"groups": r.choice((BILL["groups"], {}, {f"u{i}": f"lab-{i % 7}" for i in range(40)})), "rates": r.choice(({"cpu": 1.0, "gpu": 170.0}, {"cpu": 0.35, "gpu": 1500}, {"cpu": 0, "gpu": 1})),
                "currency": r.choice(("", "KRW", "<원>")), "group_title": r.choice(("연구실", "계정", "a & b"))}  # fmt: skip
        spent = r.choice((None, {"cpu": r.random() * 1e5, "gpu": 0.0}, {"cpu": 0.0, "gpu": 3.0}))
        now = power(seed, ("users", "equal", "direct")[seed % 3]) if seed % 4 == 0 else None
        shown(
            f"made up {seed}",
            bill,
            made_up(seed),
            made_up(seed + 100) if seed % 3 else (),
            spent,
            now,
            power(seed + 1) if seed % 8 == 0 else None,
        )
    shown(
        "a person of two groups alike",
        {"groups": {}},
        [["alice", "a", 10.0, 5.0], ["alice", "b", 5.0, 5.0], ["bob", "b", 1.0, 1.0]],
    )
    shown(
        "shares that hardly change",
        {},
        [["alice", "", 50.004, 1.0], ["bob", "", 49.996, 1.0]],
        [["alice", "", 50.0, 1.0], ["bob", "", 50.0, 0.9998]],
    )
    shown("a share of almost nothing", {}, [["alice", "", 0.0001, 0.0], ["bob", "", 1e9, 1.0]])
    shown("nobody", {}, [], [["alice", "", 1.0, 1.0]])
    driven(
        "periods",
        "periods",
        10,
        "2026-12-10",
        "2026-12-09",
        "2027-01-09",
        "2027-01-10",
        "2028-03-10",
        "2028-02-29",
    )
    driven(
        "periods of the 28th",
        "periods",
        28,
        "2026-02-28",
        "2028-02-28",
        "2028-02-29",
        "2027-03-01",
        "2026-01-31",
    )
    driven("periods of a month", "periods", 1, "2026-12-31", "2027-01-01", "2028-03-01", "2027-03-31")
    for name, changes in {
        "none": None, "a good one": {}, "no recipients": {"recipients": []}, "a recipient that is no address": {"recipients": ["office"]}, "recipients in a text": {"recipients": "a@b"}, "a day that is none": {"start_day": 29}, "day 0": {"start_day": 0},
        "a day in a text": {"start_day": "1"}, "one rate": {"rates": {"cpu": 1}}, "a rate below 0": {"rates": {"cpu": 1, "gpu": -1}}, "a rate that is a flag": {"rates": {"cpu": True, "gpu": 1}}, "three rates": {"rates": {"cpu": 1, "gpu": 1, "disk": 1}},
        "energy for money": {"energy": "/e", "currency": "KRW"}, "energy that is a flag": {"energy": True}, "groups in a list": {"groups": []}, "without energy": "energy", "without a title": "group_title",
    }.items():  # fmt: skip
        driven(
            f"config: {name}",
            "check",
            {}
            if changes is None
            else {k: v for k, v in BILL.items() if k != changes}
            if isinstance(changes, str)
            else {**BILL, **changes},
        )
    return out


B = "usage_bill"
BREAKS = [
    (B, "hours(found, (day, day), maintenance).items()", "hours(found, span, maintenance).items()"),
    (B, 'out.setdefault((user, of.get(user) or ""), [0.0, 0.0])', 'out.setdefault((user, _), [0.0, 0.0])'),
    (B, "return bill if groups is None else", "return bill if True else"),
    (B, "if len(names) > 1):", "if names):"),
    (B, "if user and user not in exclude and max(figures) > 0:", "if user and max(figures) > 0:"),
    (B, "if user and user not in exclude and max(figures) > 0:", "if user not in exclude and max(figures) > 0:"),
    (B, "if user and user not in exclude and max(figures) > 0:", "if user and user not in exclude:"),
    (B, "if had is not None and now != had:", "if had is None or now != had:"),
    (B, "now = of.get(user) or UNASSIGNED", "now = of.get(user, UNASSIGNED)"),
    (B, 'if bill["groups"] else None\n    return energy_ledger', 'if True else None\n    return energy_ledger'),
    (B, "power_before = by_day_before = None", "power_before, by_day_before = None, by_day"),
    (B, 'dates.listed(datetime.date.fromisoformat(d) for d in now["charged_by_rating_days"])', '", ".join(now["charged_by_rating_days"])'),
    (B, "STATE_WAIT = 600", "STATE_WAIT = 300"),
    (B, "wall = end - start\n        inside", "wall = max(1, elapsed)\n        inside"),
    (B, "inside = max(0, min(end, hi) - max(start, lo))", "inside = wall if lo <= start < hi else 0"),
    (B, "h = min(elapsed, wall) * inside / wall / 3600", "h = inside / 3600"),
    (B, "h = min(elapsed, wall) * inside / wall / 3600", "h = elapsed * inside / wall / 3600"),
    (B, "found[(r.get(\"cluster\"), r.get(\"job_id\"), start)]", "found[(r.get(\"cluster\"), r.get(\"job_id\"))]"),
    (B, "found[(r.get(\"cluster\"), r.get(\"job_id\"), start)]", "found[(r.get(\"job_id\"), start)]"),
    (B, "end = now if end in UNSET_TIMES or end > now else end", "end = start if end in UNSET_TIMES else end"),
    (B, "if maint != maintenance:", "if False:"),
    (B, "if start in UNSET_TIMES:", "if start == 0:"),
    (B, "return max(0, int(item.get(\"count\") or 0))", "return int(item.get(\"count\") or 0)"),
    (B, "or user in bill[\"exclude\"] or", "or"),
    (B, "(bill[\"groups\"].get(user) or UNASSIGNED) if bill[\"groups\"]", "bill[\"groups\"].get(user, UNASSIGNED) if bill[\"groups\"]"),
    (B, "main = max(sorted(by_group), key=lambda g: by_group[g])", "main = max(by_group, key=lambda g: by_group[g][1])"),
    (B, "key=lambda x: (-x[1], x[0])", "key=lambda x: -x[1]"),
    (B, "if today.day >= start_day", "if today.day > start_day"),
    (B, "return _month_before(span[0]), span[0] - DAY", "return span[0] - (span[1] - span[0]) - DAY, span[0] - DAY"),
    (B, 'f"{p:.4f}%" if 0 < p < 0.01', 'f"{p:.4f}%" if p < 0.01'),
    (B, "if diff > 0.01 else", "if diff > 0 else"),
    (B, "if group not in earlier or before_total[kind] <= 0:", "if before_total[kind] <= 0:"),
    (B, 'for r in now["labs"] if r["total_kwh"] > 0', 'for r in now["labs"]'),
    (B, "power, by_day = energy(bill, span)\n", "power, by_day = energy({**bill, \"exclude\": []}, span)\n"),
    (B, "    if not force and not dry_run:\n        if key(span) in state[\"sending\"]:", "    if not dry_run:\n        if key(span) in state[\"sending\"]:"),
    (B, "if key(span) in state[\"sending\"]:", "if False:"),
    (B, "    state[\"sending\"][key(span)] = _moment(now)\n    _write_state(state_path, state)\n", ""),
    (B, "    except mail.Unknown as e:", "    except ZeroDivisionError as e:"),
    (B, "        if earlier_try is None:\n            del state[\"sending\"][key(span)]\n        else:", "        if True:"),
    (B, "            state[\"sending\"][key(span)] = earlier_try\n", "            del state[\"sending\"][key(span)]\n"),
    (B, "    del state[\"sending\"][key(span)]\n    state[\"sent\"]", "    state[\"sent\"]"),
    (B, "    if state[\"sending\"]:\n        raise", "    if False:\n        raise"),
    (B, "render_html(model)))", "\"\"))"),
    (B, "{set_aside(state_path)}", "{state_path}"),
    (B, "if period_key not in state[\"sending\"]:", "if period_key not in state[\"sending\"] and state[\"sending\"]:"),
    (B, "        if not force and not dry_run:\n            raise\n        broken", "        broken"),
    (B, "    if dry_run:\n        log", "    if False:\n        log"),
    (B, "round(v[1], 4)", "round(v[1], 2)"),
    (B, "key=lambda x: (-x[1][2], -x[1][0], x[0])", "key=lambda x: (-x[1][0], -x[1][2], x[0])"),
    (B, 'return f"{value:.15g}"', 'return f"{value:g}"'),
    (B, "mode=0o600)\n    xlsx", "mode=0o644)\n    xlsx"),
    (B, "accounting.maintenance(first.isoformat(), last.isoformat()", "accounting.maintenance(span[0].isoformat(), last.isoformat()"),
]  # fmt: skip
