"""qos on the recorded and made-up clusters: every column, quota, cap and default, and Slurm's
replies cut short."""

import json
import random

import person
from cases import sq
from judge import Case

RULES = {"prometheus_url": ""}
ARGS = [
    (), ("-h",), ("--help",), ("--completion", "bash"), ("--themes",), ("--json",), ("-a",), ("--all", "--json"), ("-m",), ("--me",),  ("-m", "--json"),
    ("-u", "user4"), ("-u", "user14", "-m"), ("--user=nobody",), ("-u", "nobody", "-m"), ("-u", ""), ("-u", "root"), ("--no-usage",), ("--no-usage", "--json"),
    ("--usage",), ("--ascii",), ("--ascii", "--no-usage", "-a"), ("--wide",), ("--color", "always"), ("--color", "always", "-a", "--theme", "latte"),
    ("--color=always", "-m", "--no-usage"), ("--theme", "nosuch"), ("--json", "--color", "always"),
]  # fmt: skip
WRONG = [
    ("--bogus",),
    ("stray",),
    ("-u",),
    ("--completion", "zsh"),
    ("--no-me",),
    ("--json=1",),
    ("--us",),
    ("-mz",),
]


def limited(seed):
    """Changes to a cluster's replies: QoS with every kind of limit, partitions that take only some
    of them, and accounts of accounts with caps on jobs."""
    r, cpus = random.Random(seed), random.Random(f"cpus {seed}")
    no = sq.UNSET
    maybe = lambda *some: r.choice((no, no, sq.ENDLESS, *map(sq.value, some)))  # noqa: E731

    def qos(data):
        names = [q["name"] for q in data["qos"]]
        for q in data["qos"]:
            kinds = [("cpu", "", (1, 256, 255)), ("mem", "", (2048, 1500, 524288)), ("node", "", (0, 1, 4)), ("gres", "gpu", (1, 8)),
                     ("gres", "gpu:a10", (0, 1, 2)), ("gres", "gpu:odd-gpu", (3,)), ("license", "high", (1, 3)), ("billing", "", (100,)), ("fs", "disk", (7,))]  # fmt: skip
            user = [
                {"type": t, "name": n, "count": r.choice(c)}
                for t, n, c in r.sample(kinds, r.choice((0, 0, 1, 3, 9)))
            ]
            if cpus.random() < 0.4:  # drawn apart: what the seeds gave before stays
                user.append({"type": "license", "name": "cpu", "count": cpus.choice((1, 256, 255))})
            q["description"] = r.choice((q["name"], "", None, "a QoS, 설명"))
            q["preempt"] = {
                "list": r.sample(names, r.randint(0, len(names))),
                "exempt_time": maybe(0, 60, 86400),
            }
            q["flags"] = r.choice(([], [], ["PARTITION_TIME_LIMIT"], ["DENY_LIMIT", "partition_time_limit"]))
            most = q["limits"].setdefault("max", {})
            most.setdefault("tres", {})["per"] = {"user": user}
            most["wall_clock"] = {"per": {"job": maybe(0, 1, 1440, 43200)}}
            most["jobs"] = {
                "active_jobs": {"per": {"user": maybe(0, 1, 30)}},
                "per": {"user": maybe(0, 1, 200)},
            }
            q["limits"]["grace_time"] = r.choice((0, 0, 30, 3600))
        long = {
            "name": "a_name_of_more_than_twenty_letters",
            "description": "",
            "priority": sq.value(5),
            "preempt": {},
            "flags": [],
            "limits": {},
        }
        data["qos"] += [long] if r.random() < 0.3 else []
        if r.random() < 0.3:
            data["qos"].append({"name": "gpuq", "description": "", "priority": sq.value(0), "preempt": {}, "flags": [], "limits": {
                "max": {"tres": {"total": [], "per": {"user": r.choice(([], [{"type": "license", "name": "high", "count": 1}],
                                                                        [{"type": "cpu", "name": "", "count": 64}]))}}}}})  # fmt: skip

    same = {"jobs": {"total": sq.value(200), "active": sq.value(1)}}

    def assoc(data):
        for a in data["associations"]:
            a["max"] = (
                {"jobs": {"total": maybe(0, 1, 200), "active": maybe(0, 1, 9)}}
                if r.random() < 0.7
                else r.choice((None, {}))
            )
            if a["user"]:
                a["qos"] = r.sample(a["qos"], r.randint(0, len(a["qos"])))
                a["qos"] += r.choice(([], ["a_name_of_more_than_twenty_letters"]))
                a["default"] = r.choice(({}, None, {"qos": r.choice(a["qos"] or [""])}))
                a["partition"] = r.choice(("", "", "", "debug"))
        some = (
            r.sample([a for a in data["associations"] if a["user"]], 3)
            if len(data["associations"]) > 8
            else []
        )
        for a in some:  # people charged in several accounts, some of the same caps
            for account in r.sample(["root", "lab", "lab-sub", "other", "a-10", "a-9"], 4):
                data["associations"].append(
                    {**a, "account": account, "partition": "", "max": r.choice((a["max"], same))}
                )
        if r.random() < 0.2:  # accounts one below the other in a ring: no caps to find, and an end
            for a in data["associations"]:
                if not a["user"]:
                    a.update(
                        parent_account="lab-sub" if a["account"] == "root" else a["parent_account"], max={}
                    )
        if r.random() < 0.15:
            data["associations"] = [a for a in data["associations"] if not a["user"] or a["user"] == "root"]

    def partitions(data):
        names = [f"q{n}" for n in range(3)]
        for p in data["partitions"]:
            known = r.sample(
                ["high_a", "high_b", "high", "medium", "low", "normal", "lab1", "urgent", *names], 4
            )
            p["qos"] = {
                "allowed": r.choice(("", "", ",".join(known), known[0] + ",")),
                "assigned": r.choice(("", "", "gpuq", known[1])),
            }
            p["maximums"] = {
                "time": r.choice(
                    (sq.value(0), sq.value(60), sq.value(1440), sq.value(1440), sq.ENDLESS, sq.UNSET)
                )
            }

    if seed % 4:
        return {"qos": qos, "assoc": assoc, "partitions": partitions}
    # Teams that are accounts, on every fourth: what the other seeds gave before stays.
    teams = sq.team_licences(seed + 1)
    return {
        "qos": lambda data: (qos(data), teams["qos"](data)),
        "assoc": lambda data: (assoc(data), teams["assoc"](data)),
        "partitions": partitions,
        "jobs": teams["jobs"],
    }


def held_to_cpus(data):
    """Each QoS holds a person to a number of CPUs, by the license of the jobs without GPUs."""
    for n, q in enumerate(data["qos"]):
        most = q["limits"].setdefault("max", {}).setdefault("tres", {})
        most["per"] = {"user": [{"type": "license", "name": "cpu", "count": 128 * n}]}


def counted_cpus(data):
    """Every second job is one without GPUs and holds a license for each CPU, as the submit policy
    gives them, and for one more, as a job that was given whole cores differs too."""
    for n, job in enumerate(data["jobs"]):
        held = [t for t in (job.get("tres_alloc_str") or "").split(",") if not t.startswith("gres/gpu")]
        if n % 2 and held[0].startswith("cpu="):
            job["tres_alloc_str"] = ",".join([*held, f"license/cpu={int(held[0][4:]) + 1}"])
        job["user_name"] = "user2" if n % 3 else job["user_name"]


def held_to_jobs(data):
    """The partitions' own QoS, and one more, hold a person to some GPU jobs by a license."""
    data["qos"].append({"name": "gpuq", "description": "", "priority": sq.value(0), "preempt": {}, "flags": [], "limits": {
        "max": {"tres": {"total": [], "per": {"user": [{"type": "license", "name": "one", "count": 2}]}}}}})  # fmt: skip
    limits = {"active_jobs": {"per": {"user": sq.value(3)}}}
    for q in data["qos"]:
        if q["name"] == "low":
            q["limits"].setdefault("max", {})["jobs"] = limits


def of_that_qos(data):
    data["partitions"][-1]["qos"] = {"allowed": "", "assigned": "gpuq"}


def counted_jobs(data):
    """Every GPU job on a QoS so counted holds one, as the submit policy gives them."""
    for n, job in enumerate(data["jobs"]):
        job["user_name"] = "user2" if n % 3 else job["user_name"]
        if job["qos"] in ("high", "high_t1") and "gres/gpu" in (job.get("tres_alloc_str") or ""):
            job["tres_alloc_str"] += ",license/one=1"


def in_two_teams(data):
    """user2 is in two teams, and the second has its quota on a QoS nobody may submit against."""
    of = {a["account"]: a for a in data["associations"] if not a["user"]}
    of["t2"]["max"] = {"tres": {"total": [{"type": "license", "name": "low_a10", "count": 2}]}}
    one = next(a for a in data["associations"] if a["user"])
    data["associations"] += [{**one, "user": "user2", "account": team} for team in ("t1", "t2")]
    for a in data["associations"]:
        a["qos"] = [name for name in a["qos"] if name != "low"]


def of_kinds(seed):
    """The rules file's job_rules: the kinds of job each QoS takes, and how long each may run."""
    r = random.Random(f"kinds {seed}")
    if r.random() < 0.5:
        return {}
    walls = lambda: {"max_wall": r.choice((0, 60, 1440, 43200))} if r.random() < 0.8 else {}  # noqa: E731
    names = ("high", "medium", "low", "normal", "high_a", "high_t1")
    rules = {n: {k: walls() for k in ("cpu", "gpu") if r.random() < 0.7} for n in names if r.random() < 0.7}
    return {"job_rules": rules}


def ordered(seed):
    r = random.Random(seed)
    names = ["high_a", "high_b", "high", "medium", "low", "normal", "lab1", "urgent", "gone"]
    some = lambda of: r.sample(of, r.randint(0, len(of)))  # noqa: E731
    accounts = ["root", "lab", "lab-sub", "other"]
    return {
        **RULES,
        **of_kinds(seed),
        "qos_order": some(names),
        "account_order": some(accounts),
        "job_accounts": r.choice(([], [], some(accounts))),
        "qos_licenses": random.Random(f"licenses {seed}").choice(
            ({}, {"high": "high"}, {"high": "high", "low": "high", "lab1": "high"}, {"gone": "high", "medium": "other"})),
        **r.choice(({}, {"cpu_job_license": ""}, {"cpu_job_license": "cpu"}, {"cpu_job_license": "cpu"}, {"cpu_job_license": "high"})),
    }  # fmt: skip


def cases():
    busy, drained, recorded = sq.busy_cluster(), sq.drained_cluster(), sq.REPLIES / "slurm-26.05"
    out = []

    def add(name, args, replies=busy, rules=None, **kw):
        files = {"slurm": replies, **kw.pop("files", {})}
        env = {"FIXTURES": "{dir}/slurm", **kw.pop("env", {})}
        if rules is not None:
            files["rules.json"] = rules if isinstance(rules, str) else json.dumps(person.rules_file(rules))
            env["CLUSTER_TOOLS_USAGE_CONFIG"] = "{dir}/rules.json"
        out.append(Case(name, "qos", tuple(args), env, files, **kw))

    for args in (*ARGS, *WRONG):
        add(f"busy {' '.join(args) or 'plain'}", args)
    for args in ((), ("--json",), ("-a", "-u", "user14"), ("-m", "-u", "user14", "--json")):
        add(f"drained {' '.join(args) or 'plain'}", args, drained)
        add(f"recorded {' '.join(args) or 'plain'}", args, recorded)
    for columns in (30, 50, 64, 72, 80, 90, 100, 120, 200):
        add(f"{columns} columns", ("-a",), env={"COLUMNS": str(columns)})
        add(f"a terminal of {columns} columns", (), tty=(columns, 30), env={"TERM": "xterm-256color"})
    for name, env in (
        ("options of one's own", {"QOS_OPTIONS": "-a --ascii"}), ("which a script's reading ignores", {"QOS_OPTIONS": "-a --ascii"}),
        ("options that are no words", {"QOS_OPTIONS": "'-a"}), ("a wrong option of one's own", {"QOS_OPTIONS": "--bogus"}),
        ("a theme of its own", {"QOS_THEME": "latte"}), ("the cluster's theme first", {"QOS_THEME": "latte", "CLUSTER_THEME": "frappe"}),
        ("no user named", {"USER": ""}),
    ):  # fmt: skip
        args = ("--json",) if "script" in name else ("--color", "always") if "theme" in name else ()
        add(name, args, env=env)
    order = {
        **RULES,
        "qos_order": ["low", "hotfix"],
        "account_order": ["acct8", "acct1"],
        "job_accounts": ["acct1", "acct8"],
    }
    for name, rules in (
        ("the site's order", order),
        ("an order nobody can read", "{"),
        ("an order with a mistake", {**order, "nosuch": 1}),
    ):
        add(name, ("-a", "-u", "user14"), rules=rules)
        add(f"{name}, as JSON", ("-u", "user14", "--json"), rules=rules)
    add("the site's defaults", (), files={"site.json": json.dumps({"command_defaults": {"qos": {"usage": False, "all": True}}})},
        env={"CLUSTER_TOOLS_SITE": "{dir}/site.json"})  # fmt: skip
    # Teams that are accounts, and QoS that take each kind of job for a time of its own.
    kinds = {"high": {"cpu": {"max_wall": 1440}, "gpu": {"max_wall": 10080}}, "low": {"cpu": {"max_wall": 43200}, "gpu": {}}, "high_t1": {"gpu": {"max_wall": 60}}}  # fmt: skip
    plain = {"submit_policy": {"cpu_partitions": "a30-1, a30-2", "gpu_partitions": {"a30": ["a30-2"]}}}
    for args in ((), ("--json",), ("-m",), ("-m", "--json"), ("-a", "--color", "always"), ("--no-usage",), ("-u", "nobody", "-m")):  # fmt: skip
        where = {"files": {"site.json": json.dumps(plain)}, "env": {"CLUSTER_TOOLS_SITE": "{dir}/site.json"}}
        who = () if "-u" in args else ("-u", "user2")
        add(f"teams by account {' '.join(args)}", (*args, *who), sq.team_cluster(), {**RULES, "job_rules": kinds}, **where)  # fmt: skip
        held = sq.scene("cpu-limit", sq.edited(sq.team_cluster(), qos=held_to_cpus, jobs=counted_cpus))
        rules = {**RULES, "job_rules": kinds, "cpu_job_license": "cpu"}
        add(f"a limit on the CPUs of jobs without GPUs {' '.join(args)}", (*args, *who), held, rules, **where)
    counts = {"qos": held_to_jobs, "partitions": of_that_qos, "jobs": counted_jobs}
    counts = sq.scene("jobs-limit", sq.edited(sq.team_cluster(), **counts))
    for licenses in ({"high": "one", "high_t1": "one"}, {"high": "one"}, {"low": "one", "high": "one"}, {"gone": "one"}, {}):  # fmt: skip
        for args in ((), ("--json",), ("-m",), ("-a", "--color", "always"), ("--no-usage",)):
            who = f"by {' and '.join(licenses) or 'nothing'} {' '.join(args)}"
            add(f"a limit on GPU jobs counted {who}", (*args, "-u", "user2"), counts, {**RULES, "qos_licenses": licenses})  # fmt: skip
    two = sq.scene("in-two-teams", sq.edited(sq.team_cluster(), assoc=in_two_teams))
    for args in ((), ("-a",), ("--json",)):
        add(
            f"in two teams, the quota of one on a QoS that is hidden {' '.join(args)}",
            (*args, "-u", "user2"),
            two,
        )
    # One QoS on the partitions of the jobs without GPUs alone, and no rules that say so.
    apart = lambda data: [p.update(qos={"allowed": "low" if p["name"] == "a30-1" else "high_t1,high_t2,hotfix", "assigned": ""}) for p in data["partitions"]]  # noqa: E731  # fmt: skip
    untyped = lambda data: [n.update(gres="gpu:4") for n in data["nodes"][:2]]  # noqa: E731
    apart = sq.scene("qos-apart", sq.edited(busy, partitions=apart, nodes=untyped))
    for args in (("-a",), ("-a", "--json")):
        add(f"a QoS for jobs without GPUs alone, GPUs without a type {' '.join(args)}", args, apart, {**RULES}, files={"site.json": json.dumps(plain)}, env={"CLUSTER_TOOLS_SITE": "{dir}/site.json"})  # fmt: skip
    facts = {"gpu_order": ["a30", "2080_ti", "a10"], "hosts": ["gpu4", "gpu3", "gpu10"]}

    def typed(data):
        for qos, kinds in zip(data["qos"], (("a10", "h100"), ("a30", "2080_ti", "odd"))):
            total = [{"type": "gres", "name": f"gpu:{kind}", "count": 2, "id": 1001} for kind in kinds]
            qos["limits"]["max"]["tres"]["total"] = total

    quotas = sq.scene("qos-typed", sq.edited(busy, qos=typed))
    for args in (("-a",), ("-a", "--json")):
        add(f"quotas by type, {' '.join(args)}", args, quotas)
        add(f"quotas by type in the site's order, {' '.join(args)}", args, quotas, files={"site.json": json.dumps(facts)}, env={"CLUSTER_TOOLS_SITE": "{dir}/site.json"})  # fmt: skip
    for by in ("nodes", "gpus", "names"):
        for args in (("-a",), ("-a", "--json"), ("-u", "user14")):
            add(f"the site's order of pools by {by}, {' '.join(args)}", args, files={"site.json": json.dumps({**facts, "pool_order": by})}, env={"CLUSTER_TOOLS_SITE": "{dir}/site.json"})  # fmt: skip
    # Slurm that fails, a reply at a time.
    broken = {"errors": '{"errors": [{"description": "a mistake", "error": "E"}], "meta": {"slurm": {"release": "26.05.6"}}}', "no JSON": "{", "nothing": "",
              "no list": '{"meta": {}}', "a record without its fields": None}  # fmt: skip
    keys = {
        "qos": "qos",
        "assoc": "associations",
        "jobs": "jobs",
        "partitions": "partitions",
        "nodes": "nodes",
    }
    for file, key in keys.items():
        for what, content in broken.items():
            content = json.dumps({"meta": {}, key: [{"name": "x"}]}) if content is None else content
            place = sq.scene(f"qos-{file}-{what}", sq.edited(busy, **{file: content}))
            lacks = "a reply without its fields" if what in ("no list", "a record without its fields") else ""
            add(f"{file}: {what}", (), place, abrupt=lacks)
            add(f"{file}: {what}, as JSON", ("--json",), place, abrupt=lacks)
        add(
            f"{file}: gone",
            (),
            sq.scene(f"qos-{file}-gone", sq.edited(busy, **{file: None})),
            abrupt="the stand-in fails as Slurm would",
        )
    add("no Slurm here", (), fakes="")
    add("no Slurm here, no usage", ("--no-usage",), fakes="")
    add("a database that does not answer", (), env={"FAKE_DBD_SLEEP": "30", "CLUSTER_TOOLS_TIMEOUT": "1"})
    add("a reader that has gone", ("-a",), unread=True)
    twins = sq.twin_cluster()
    for args in ((), ("--json",), ("-a", "--json"), ("-m",)):
        add(f"partitions with a twin {' '.join(args)}", args, twins)
    empty = sq.scene("qos-empty", sq.edited(busy, qos=lambda d: d.update(qos=[]), assoc=lambda d: d.update(associations=[]),
                                            partitions=lambda d: d.update(partitions=[]), jobs=lambda d: d.update(jobs=[])))  # fmt: skip
    for args in ((), ("--json",), ("-a",), ("-m",)):
        add(f"an empty cluster {args}", args, empty)
    for seed in range(260):
        r = random.Random(seed)
        base = sq.scene(f"made-{seed % 65}", sq.made_up(seed % 65))
        place = sq.scene(f"qos-made-{seed}", sq.edited(base, **limited(seed)))
        args = r.choice(((), (), ("-a",), ("-m",), ("--no-usage",), ("-a", "--ascii"), ("--color", "always")))
        who = f"user{r.randint(1, 5)}"
        env = {"COLUMNS": str(r.choice((40, 60, 80, 100, 140, 220)))}
        rules = ordered(seed) if r.random() < 0.7 else None
        add(f"made up {seed} {args} {who}", (*args, "-u", who), place, rules, env=env)
        add(f"made up {seed} as JSON {who}", (*args, "-u", who, "--json"), place, rules)
    return out


FEWER = (
    49,
    45,
    "a QoS renamed is known by its own name alone, and a limit of 0 is none before it is compared",
)
BREAKS = [
    ("qos", "least[key] = min(limits[key],", "least[key] = max(limits[key],"),
    ("qos", "if together[k]]  # fmt: skip", "]  # fmt: skip"),
    ("qos", 'GPU if tres.get("gres/gpu") else CPU)', "CPU)"),
    ("qos", "k: both if limited else cell(n, None)", "k: cell(n, None)"),
    ("qos", 'cell(_held(own, limit["key"]), limit["limit"])', 'cell(own_jobs[GPU], limit["limit"])'),
    ("qos", 'jobs["any"] = both if limited else jobs[GPU]', "pass"),
    ("qos", '[time["jobs"] or "any"]', '["any"]'),
    ("qos", '[("RUNNING", "r")] * running', '[("RUNNING", "r")]'),
    ("qos", "if k not in told}", 'if not k.startswith(LICENSE)}'),
    ("qos", '", counted together" if len(one["qos"]) > 1 else ""', '", counted together"'),
    ("qos", 'sorted(together[k], key=order.qos)', "together[k]"),
    ("qos", 'if time["jobs"] != GPU:', "if True:"),
    ("qos", 'if time["jobs"] != CPU:', "if True:"),
    ("qos", 'if time["jobs"] or i == 0:', "if i == 0:"),
    ("qos", 'gpus = gpu_used({"jobs": own})', 'gpus = gpu_used({"jobs": held})'),
    ("qos", 'if r["team"] in model["teams_mine"]]\n    shared', "]\n    shared"),
    ("qos", 'r["name"] in {q["qos"] for q in quotas}', "quotas"),
    ("qos", 'for q in quotas if q["qos"] in shared}', "for q in quotas}"),
    ("qos", "0 if key and tres.get", "0 if tres.get"),
    ("qos", "tres.get(key) or (", "("),
    ("qos", "for r in teams.rows if r[\"team\"] in mine and", "for r in teams.rows if"),
    ("qos", 'if q.get(t, {}).get("limit") is not None]', "if q.get(t)]"),
    ("qos", 'elif row["gpu"][t]["limit"] is not None:', "elif False:"),
    ("qos", 'limits.get(key, limits.get("cpu"))', "limits.get(key)"),
    ("qos", 'used if known else None, "limit"', 'used, "limit"'),
    ("qos", "types | {t or ANY for t in pools.of_cluster(nodes_data)}", "types"),
    ("qos", "types | {t or ANY for t in", "types | {t for t in"),
    ("qos", '| set(of_teams.columns)', ""),
    ("qos", 'cpus = model["usage"] or', "cpus ="),
    ("qos", 'if model["usage"] or any(r["use"]["gpu"]', 'if any(r["use"]["gpu"]'),
    ("qos", "'s' * (len(teams) > 1)", "'s'"),
    ("qos", "(show_all or n in granted)", "True"),
    ("quota", 'style = "text" if used else "faint"', 'style = "faint"'),
    ("qos", "kinds = any(time", "kinds = False and any(time"),
    ("qos", "named = (without or both) and", "named ="),
    ("qos", "== [1] * len(set().union(*kinds))", "!= []"),
    ("qos", 'types = {t for r in rows for t in r["gpu"]}', 'types = {t for q in qos_data["qos"] for t in gpu_limits(q)}'),
    ("qos", 'if cfg.get("cpu_job_license") else None', 'if "cpu_job_license" in cfg else None'),
    ("vocab", "return (not gpu_type, place, *gpu_rank(gpu_type))", "return gpu_rank(gpu_type)"),
    ("qos", "sorted(on, key=shown.index) for name", "sorted(on) for name"),
    ("qos", 'set(allowed.get("*", [])), key=shown.index)', 'set(allowed.get("*", [])), key=list(max_time).index)'),
    ("pools", "return chosen if chosen in ORDERS else ORDERS[0]", "return ORDERS[0]"),
    # Of the partitions, a twin is its partition; what only has a twin's name is one of its own.
    ("slurm", 'data["partitions"] = [p for p in records if p not in twins and p not in gone]', 'data["partitions"] = records'),
    ("slurm", "for p in records if p not in twins and", 'for p in records if not p["name"].endswith(TWIN) and'),
    ("qos", "NAME_MAX = 20", "NAME_MAX = 8"),
    ("qos", 'if a.get("user") and a.get("user") != "root":', 'if a.get("user"):'),
    ("qos", 'if d and not a.get("partition"):', "if d:"),
    ("qos", "if name in assigned and name not in mine:", "if name in assigned:"),
    ("qos", "if mine_only and name not in mine:", "if mine_only and name not in granted:"),
    ("qos", "if not show_all and name not in granted:", "if name not in granted:"),
    ("qos", "min(filter(None, limits), default=None)", "max(filter(None, limits), default=None)"),
    ("qos", "[own] if over else [own, max_time.get(p)]", "[own, max_time.get(p)]"),
    ("qos", "rule = rules.get(kind)", "rule = rules.get(GPU)"),
    ("qos", "if p is None or here & (runs.get(n) or here))", ")"),
    ("qos", "here & (runs.get(n) or here)", "here & (runs.get(n) or set())"),
    ("qos", "((CPU, GPU) if p in both else (CPU,) if p in without else (GPU,))", "((CPU,) if p in without else (GPU,))"),
    ("qos", "if walls else sides(parts, without, both)", ""),
    ("qos", 'plain(",".join(time["preempts"]) or dot)', 'plain(",".join(r["preempts"]) or dot)'),
    ("qos", 'ranked({n for line in lines for n in line["preempted_by"]})', 'lines[0]["preempted_by"]'),
    ("qos", "return list(walls), walls", "return list(parts), walls"),
    ("qos", "min(filter(None, limits), default=None), {})", "min(filter(None, [n or wall for n in limits]), default=None), {})"),
    ("qos", 'or bool(cfg.get("job_rules"))', ""),
    ("qos", 'if not mine_only or r["team"] in of_teams.of(who)]', "]"),
    ("quota", "None if jobs_data is None else used.get", "used.get"),
    ("qos", "(found or {wall or None: {}}).items()", "found.items()"),
    ("qos", '(found or {wall or None: {}}).items()', '(found or {None: {}}).items()'),
    ("qos", 'model.get("partitions_shown", False) or any(len(r["times"]) > 1 for r in rows)', 'model.get("partitions_shown", False)'),
    ("qos", 'plain(",".join(time["partitions"] or []) or dot)', 'plain(",".join(r["partitions"] or []) or dot)'),
    ("qos", "if n in mine or (n not in assigned and (show_all or n in granted))", ""),
    ("qos", "if n in mine or (n not in assigned and", "if (n not in assigned and"),
    ("render", "enumerate(heads if first.strip() else ())", "enumerate(heads)"),
    ("qos", 'if "HIDDEN" in (p.get("flags") or []) and not show_all:', 'if "HIDDEN" in (p.get("flags") or []):'),
    ("qos", "while value is None and parent in accounts and parent not in seen:", "if value is None and parent in accounts:"),
    ("qos", 'if a.get("user") != who or a.get("partition") or', 'if a.get("user") != who or'),
    ("qos", "or not rules.job_account(a[\"account\"], job_accounts)", ""),
    ("qos", 'key=lambda x: order.account(x["account"])', 'key=lambda x: x["account"]'),
    ("qos", "return sorted(told, key=order.qos)", "return sorted(told)"),
    ("qos", 'sorted(qos_data.get("qos", []), key=lambda q: order.qos(q["name"]))', 'list(qos_data.get("qos", []))'),
    ("qos", 'usage = args.usage and not usage_error', 'usage = args.usage'),
    ("qos", "bool(parts_data) and restricted", "bool(parts_data)"),
    ("qos", "{'s' * (n != 1)}\")\n        else:", "s\")\n        else:"),
    ("qos", 'if threads > 1 and n % threads == 0 else ""', 'if threads > 1 else ""'),
    ("qos", 'if pu["submitted_jobs"] is not None:', 'if pu["submitted_jobs"]:'),
    ("qos", 'each = ", each" if len(accounts) > 1 else ""', 'each = ""'),
    ("qos", "if not shared:", "if False:"),
    ("qos", "out[p] = max(out.get(p, 1), slurm.num(n.get(\"threads\")) or 1)", "out[p] = slurm.num(n.get(\"threads\")) or 1"),
    ("qos", "except (slurm.Failed, slurm.SchemaError):\n            parts = nodes = None", "except slurm.Failed:\n            parts = nodes = None"),
    ("qos", "hang=4", "hang=2"),
    ("qos", 'json.dump(model, sys.stdout, indent=1)', 'json.dump(model, sys.stdout, indent=1, ensure_ascii=False)'),
]  # fmt: skip
