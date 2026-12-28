"""usage io: how hard a person loads the shared storage, by what, and the I/O rule for them."""

import random

import stub
from cases import idle, io_report
from cases.io_report import at
from person import ASKED, BROKEN, SITE, asked

RULE = {"mounts": ["/home", "/data"], "minutes": 15, "cancel_after_hours": 2, "cancel_window_hours": 6, "cancel_jobs": "enforce", "end_processes": "enforce", "login_hosts": ["n9"]}  # fmt: skip
IO = {("job", "read"): "io_usage_job_read_bytes_total", ("job", "written"): "io_usage_job_written_bytes_total", ("login", "read"): "io_usage_login_read_bytes_total", ("login", "written"): "io_usage_login_written_bytes_total"}  # fmt: skip


def moved(rows, hours=24, user="ann"):
    """ROWS: [(who, direction, host, what, bytes)]."""
    out = {}
    for (who, way), counter in IO.items():
        label = "job_id" if who == "job" else "device"
        query = f'sum by (host, {label}) (increase({counter}{{user="{user}"}}[{hours}h]))'
        out[query] = [stub.sample(str(v), **{"host": h, label: what}) for w, d, h, what, v in rows if (w, d) == (who, way)]  # fmt: skip
    return out


def wire(rows, hosts):
    """ROWS: [(host, mount, direction, bytes a second, disk seconds a second)]."""
    pick = "|".join(sorted(hosts))
    out = {}
    for way in ("read", "write"):
        rates, costs = f'host_mount:nfs_{way}_bytes:rate5m{{host=~"{pick}"}}', f'host_mount_direction:nfs_disk_seconds:rate5m{{direction="{way}",host=~"{pick}"}}'  # fmt: skip
        out[rates] = [stub.sample(str(rate), host=h, mountpoint=m) for h, m, d, rate, _ in rows if d == way]
        out[costs] = [stub.sample(str(cost), host=h, mountpoint=m) for h, m, d, _, cost in rows if d == way and cost is not None]  # fmt: skip
    return out


def judged(share=0.4, nodes=1):
    return {f"max({name})": [stub.sample(str(v))] if v is not None else [] for name, v in (("deepops_io_heavy_share", share), ("deepops_io_heavy_slow_nodes", nodes))}  # fmt: skip


ONE = [("job", at("n1", "ann", job_id="7"), 0.4), ("proven", at("n1", "ann", job_id="7"), 0.4), ("job", at("n2", "ann", job_id="7"), 0.1), ("login", at("n9", "ann"), 0.2), ("node", at("n5", "ann"), 0.1), ("share", at(user="ann"), 0.55)]  # fmt: skip
STATE = [("total", at(), 1.6), ("slow_at", at(), 0.1), ("slow", at("n3"), 0.4)]
LATELY = [("held", at(user="ann"), 9000), ("lately", at(user="ann"), 60)]
MOVED = [("job", "read", "n1", "7", 5 * 2**30), ("job", "written", "n1", "7", 2**20), ("job", "read", "n2", "8", 0), ("job", "written", "n2", "9", 7 * 2**30), ("login", "written", "n9", "sda", 3.5 * 2**30), ("login", "read", "n9", "nvme0n1", 100)]  # fmt: skip


def both(rows, minutes=15, window=6 * 3600, user="ann"):
    """What the rule and the command ask of the same rows, with a window and without one."""
    return io_report.series_of(rows, minutes, window, user)


def cases():
    out = []

    def add(name, args=(), rows=(), series=None, rule=RULE, jobs=(), **kw):
        given = None if "answer" in kw else {**moved(MOVED), **judged(), **both(rows), **(series or {})}
        rules = {"io": rule} if rule is not None else {}
        out.append(asked("io", "io_load", name, args, given, {**rules, **kw.pop("rules", {})}, slurm={"jobs": {"jobs": list(jobs), "meta": {}}}, **kw))  # fmt: skip

    mine = [idle.job(7, "ann", nodes="n[1-2]"), idle.job(8, "bob", nodes="n5"), idle.job(9, "ann", nodes="n6", state=("PENDING",)), idle.job(10, "ann", nodes="")]  # fmt: skip
    on_wire = wire([("n1", "/home", "read", 5e8, 0.9), ("n2", "/home", "read", 1e6, 0.4), ("n1", "/home", "write", 3e7, None), ("n1", "/x", "read", 1, 1), ("n2", "/data", "write", 0, 0.5)], ("n1", "n2"))  # fmt: skip
    every = [*ONE, *STATE, *LATELY]
    for args in ASKED:
        add(f"arguments {args}", args, every, on_wire, jobs=mine)
    for args in (("--hours", "0"), ("--hours", "x"), ("--hours", "1"), ("--hours=48", "--top", "1"), ("--top", "0"), ("--top", "-3"), ("--top", "1"), ("--top", "1.5"), ("--hours", " 5 "), ("extra",)):  # fmt: skip
        for hours in (1, 48, 5):
            add(f"asked for {args}, {hours} h kept", args, every, moved(MOVED, hours), jobs=mine)
    for more in ((), ("--json",)):
        add(f"no I/O at all {more}", more, series=moved([]))
        add(f"nobody's nodes {more}", more, every, on_wire)
        add(f"no measured export {more}", more, every, rule={**RULE, "mounts": []}, jobs=mine)
        add(f"no I/O rule {more}", more, every, rule=None, jobs=mine)
        add(f"rules older than this {more}", more, every, judged(None, None), jobs=mine)
        add(f"no count of slow nodes {more}", more, every, judged(0.4, None), jobs=mine)
        add(f"nothing on the disks {more}", more, STATE, on_wire, jobs=mine)
    # Shared storage is named where the cluster measures it, or where no file says.
    for name, facts in {"measured": {"io_share_measured": True}, "not measured": {"io_share_measured": False}, "empty": {"io_share_measured": ""}}.items():  # fmt: skip
        for args in (("--help",), ("-h",), ()):
            rule = RULE if name == "measured" else None
            add(
                f"shared storage {name}: {args}",
                args,
                every,
                on_wire,
                rule=rule,
                jobs=mine,
                site={**SITE, **facts},
            )
    settings = {
        "no cancel": {"cancel_after_hours": 0}, "no cancel said": {"cancel_after_hours": None}, "a usual window": {"cancel_window_hours": 0}, "jobs on report": {"cancel_jobs": "report"}, "both on report": {"cancel_jobs": "report", "end_processes": "report"},
        "no login host": {"login_hosts": []}, "a part of an hour": {"cancel_after_hours": 0.75, "cancel_window_hours": 1.5}, "other minutes": {"minutes": 30}, "no minutes": {"minutes": 0},
    }  # fmt: skip
    for name, more in settings.items():
        rule = {**RULE, **more}
        minutes, window = rule["minutes"], int((rule["cancel_window_hours"] or 3) * 3600)
        add(f"the rule with {name}", (), series={**both(every, minutes, window), **both(every, 15, window)}, rule=rule)  # fmt: skip
    for held, now in ((899, 60), (900, 60), (900, 0), (90061, 60), (0, 0)):
        for share in (0.55, 0.05, 1.4):
            rows = [*ONE[:-1], ("share", at(user="ann"), share), *STATE, ("held", at(user="ann"), held), ("lately", at(user="ann"), now)]  # fmt: skip
            add(f"a mount held {held} s, {now} lately, at {share}", (), rows)
            add(f"a mount held {held} s, {now} lately, at {share}, nothing proven", (), [r for r in rows if r[0] != "proven"] + [("proven", at("n1", "bob", job_id="1"), 1)])  # fmt: skip
    for name, answer in BROKEN.items():
        add(f"Prometheus answers {name}", (), answer=answer)
    add("no Prometheus", (), rules={"prometheus_url": ""})
    add("no Slurm", (), every, env={"FAKE_FAIL": "slurmctld is away"})
    add("no rules file", (), every, env={"CLUSTER_TOOLS_USAGE_CONFIG": "{dir}/none.json"})
    for cols in ("30", "60", "200"):
        add(f"{cols} columns", (), every, on_wire, jobs=mine, env={"COLUMNS": cols})
    add("of another person", ("-u", "김"), series={**moved(MOVED, user="김"), **both([(k, {**v, "user": "김"} if "user" in v else v, n) for k, v, n in every], user="김")})  # fmt: skip
    for seed in range(40):
        made_up(add, seed, random.Random(seed))
    return out


def made_up(add, seed, r):
    hosts, mounts = [f"n{n}" for n in range(1, 6)], ("/home", "/data")
    rows = []
    for mount in mounts:
        rows += [("job", at(h, "ann", mount, job_id=str(j)), r.uniform(0, 0.5)) for h in hosts for j in range(4) if r.random() < 0.2]  # fmt: skip
        rows += [("proven", labels, value * r.choice((0, 1))) for kind, labels, value in rows if kind == "job" and labels["mountpoint"] == mount]  # fmt: skip
        rows += [(kind, at(h, "ann", mount), r.uniform(0, 0.4)) for kind in ("login", "node") for h in hosts if r.random() < 0.2]  # fmt: skip
        rows += [("share", at(user="ann", mount=mount), r.random()), ("total", at(mount=mount), r.uniform(0, 3)), ("held", at(user="ann", mount=mount), r.choice((0, 900, 9000))), ("lately", at(user="ann", mount=mount), r.choice((0, 60)))]  # fmt: skip
    given = [(who, way, h, what, r.choice((0, 1, 2**30, r.uniform(0, 2**42)))) for (who, way) in IO for h in hosts for what in ("a", "b") if r.random() < 0.4]  # fmt: skip
    on = r.sample(hosts, 2)
    traffic = [(h, m, w, r.uniform(0, 1e9), r.uniform(0, 1)) for h in on for m in (*mounts, "/x") for w in ("read", "write") if r.random() < 0.7]  # fmt: skip
    add(f"made up {seed}", r.choice(((), ("--json",), ("--top", "3"))), rows, {**moved(given), **wire(traffic, on)}, jobs=[idle.job(1, "ann", nodes=",".join(on))])  # fmt: skip


BREAKS = [
    ("cli", '"io_share": "io_share_measured"', '"io_share": "scratch_root"'),
    ("io_load", '("io_share", ", whether the I/O rule counts you")', '", whether the I/O rule counts you"'),
    ("io_load", 'io_, ("io_share", nodes), end)', "io_, nodes, end)"),
    ("io_load", 'if part.get("mounts") else f"I/O of {user}"', 'if part else f"I/O of {user}"'),
    ("io_load", "totals = {m: max(1.0, d[\"total\"])", "totals = {m: max(0.1, d[\"total\"])"),
    ("io_load", 'if d["read"] or d["written"]', 'if d["read"]'),
    ("io_load", "out[f\"{who}s\"] = listed[:top]", "out[f\"{who}s\"] = listed"),
    ("io_load", 'hot = d["share"] >= share', "hot = False"),
    ("io_load", 'and "RUNNING" in (j.get("job_state") or [])', ""),
    ("io_load", 'or {"share": 1}', 'or {"share": 0.5}'),
    ("io_load", 'out["nodes"].sort(key=lambda n: (-n["share"], order.host(n["host"])))', "pass"),
    ("io_load", "if args.hours < 1 or args.top < 1:", "if args.hours < 1:"),
    ("io_load", "if mount in totals:", "if totals.setdefault(mount, 1):"),
    ("rules", 'if p["now"] and p["held"] >= held_minimum:', 'if p["now"] and p["held"] > held_minimum:'),
    ("rules", 'if p["now"] and p["held"] >= held_minimum:', 'if p["held"] >= held_minimum:'),
    ("rules", 'unnamed=rule.get("login_hosts") or ()', "unnamed=()"),
    ("rules", 'float(rule.get("cancel_window_hours") or 3)', 'float(rule.get("cancel_window_hours") or 6)'),
    ("rules", "    if not cancel:\n        return over\n", ""),
    ("rules", 'if rule.get(name) == "report")', "if rule.get(name))"),
]  # fmt: skip
