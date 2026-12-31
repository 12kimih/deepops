"""qos: the QoS levels, and what you and your team hold on each of what it
allows, how long a job may run, and which jobs give way to which.

build() turns Slurm's JSON into a model and show() draws it; --json prints the model
itself, so a script reads the same figures a person sees.
"""

import json
import sys

from . import config, order, pools, quota, rules, site, slurm, vocab
from .cli import Command, Opt, me, opt_all, opt_json, opt_me, opt_user, run_main
from .quota import ANY, gpu_limits, gpu_type, gpu_used, quota_cell
from .render import Grid, duration, gpu_label

NAME_MAX = 20

NOTES = [
    "A QoS decides three things about a job: where it sits in the queue (Priority), what\n"
    "it may push aside to start (Preempt), and how many GPUs may be held on it at once,\n"
    "by a team (Teams) or by the whole QoS (GrpTRES): a limit on the SUM of their running\n"
    "jobs, not per user. The last is why a job can wait on AssocGrpLicense or QOSGrpGRES\n"
    "while the cluster looks idle.",
    "JOBS appears where a QoS holds CPU jobs (without GPUs) and GPU jobs each to its own\n"
    "limits, PARTITIONS where a partition takes only some QoS (AllowQos), RUNNING where the\n"
    "jobs of one person on a QoS are limited, and EXEMPT and GRACE only once a QoS sets them. A narrow terminal goes without some: --json has every\n"
    "figure.",
    "Reading the table:\n"
    "  RUNNING is how many of your jobs run on the QoS now, of how many of one person's may\n"
    "  at once. A limit that several QoS share, as said under the table, counts the jobs on\n"
    "  them all; the next job waits on QOSMaxLicensePerUser or QOSMaxJobsPerUserLimit.\n"
    "  CPU is what your jobs hold on the QoS now, of what one person's may: the CPUs of the\n"
    "  jobs without GPUs where the two kinds are told apart, a CPU being a hardware thread.\n"
    "  A GPU type is what your jobs hold of it, but where your team has a quota on the QoS\n"
    "  what all its jobs hold of that. 9/- has no limit, -/8 a use that is not known.\n"
    "  PARTITIONS are those that take the QoS. A partition's own QoS (its QOS=) is no row:\n"
    "  every job there is held to it, and its limits are listed under the table.\n"
    "  A QoS with a quota of its own (GrpTRES), a project's, shows what all its jobs hold.\n"
    "  Under PrivateData=jobs only your own jobs are visible, so usage reads low.\n"
    "  The ANY column counts GPUs of every type together (gres/gpu=N).\n"
    "  A limit of 0 is not a full quota: that GPU type may not be used there at all.\n"
    "  MAX WALL is the longest --time a job on it may ask: its MaxWall, or the partition's\n"
    "  MaxTime where shorter, unless the QoS holds over it (PartitionTimeLimit). Partitions\n"
    "  that differ in it have a line each, those with the same figure together.\n"
    "  PREEMPTS and PREEMPTED BY too are said for each: where jobs without GPUs have\n"
    "  partitions of their own, a job takes the place of its own kind alone.\n"
    "  EXEMPT is how long a job runs before it may be preempted; GRACE how long a\n"
    "  preempted job has, after its signal, to stop before Slurm stops it.\n"
    "  A job pending on QOSGrpGRES is waiting for its own QoS's quota, not for the cluster.",
    "Teams, where an account is a team: the GPUs of each type its running jobs hold on that\n"
    "QoS against its quota, your own team marked. Jobs on a QoS that has no row there count\n"
    "against none. A job pending on AssocGrpLicense is waiting for its team's quota.",
    "Under the table: each QoS's limits per person, a CPU being a hardware thread (cores\n"
    "are counted where a core has several), and the caps on your jobs in each account jobs\n"
    "are charged to: running jobs MaxJobs (a job past it waits on AssocMaxJobsLimit), queued\n"
    "jobs MaxSubmitJobs (a job past it is refused), your own association's or else the\n"
    "account's above it.",
]

COMMAND = Command(
    "qos",
    "the QoS levels, how much of each is in use, and which preempts which",
    [
        opt_me("only the QoS you may submit against"),
        opt_all("include QoS held by no user"),
        opt_user("answer for someone else instead of you", metavar="NAME"),
        Opt(
            "--usage",
            negate=True,
            default=True,
            help="the live usage figures (--no-usage skips the job list)",
        ),
        opt_json("the model as JSON, for scripts (ignores $QOS_OPTIONS)"),
    ],
    env="QOS_OPTIONS",
    machine="--json",
    notes=NOTES,
    theme_env="QOS_THEME",
    summary_ko="QoS마다 사용량과 한도, 선점 관계",
)


def _dig(d, *path):
    for key in path:
        d = (d or {}).get(key)
    return d


def account_limits(assoc_data, jobs_data, who, cfg=None):
    """[{account, running_limit, submit_limit, running}] for each account WHO submits as
    that holds a job cap: MaxJobs (max.jobs.active) and MaxSubmitJobs (max.jobs.total),
    WHO's own association's where set, else the nearest account's above it, as Slurm
    applies them (sacctmgr(1): a limit unset is inherited from the parent); RUNNING the
    jobs WHO runs as that account now, None where jobs were not read. Only CFG's
    job_accounts (rules.job_account) where the site names them."""
    cfg = cfg or {}
    job_accounts = cfg.get("job_accounts", ())
    records = assoc_data.get("associations", [])
    accounts = {a.get("account"): a for a in records if not a.get("user")}

    def limit(a, key):
        value = slurm.num(_dig(a, "max", "jobs", key))
        parent, seen = a.get("account") if a.get("user") else a.get("parent_account"), set()
        while value is None and parent in accounts and parent not in seen:
            seen.add(parent)
            value = slurm.num(_dig(accounts[parent], "max", "jobs", key))
            parent = accounts[parent].get("parent_account")
        return value

    running = {}
    for j in (jobs_data or {}).get("jobs", []):
        if j.get("user_name") == who and "RUNNING" in (j.get("job_state") or []):
            running[j.get("account")] = running.get(j.get("account"), 0) + 1
    out = []
    for a in records:
        if a.get("user") != who or a.get("partition") or not rules.job_account(a["account"], job_accounts):
            continue
        caps = {"running_limit": limit(a, "active"), "submit_limit": limit(a, "total")}
        if any(v is not None for v in caps.values()):
            out.append({"account": a["account"], **caps,
                        "running": running.get(a["account"], 0) if jobs_data is not None else None})  # fmt: skip
    return sorted(out, key=lambda x: order.account(x["account"]))


def _in_order(tres):
    """The items of TRES ({key: n}) by kind (cpu, GPUs, memory), its GPU types in the one
    order every table has (order.gpu_type)."""
    return sorted(tres.items(), key=lambda kv: (kv[0].partition(":")[0], order.gpu_type(kv[0].partition(":")[2])
                                                if ":" in kv[0] else (), kv[0]))  # fmt: skip


def _tres_count(key, value):
    """VALUE of the TRES KEY in a job's TRES string, in the unit a limit counts it in."""
    return slurm.mem_mib(value) if key == "mem" else int(value)


# What a limit a person meets counts, by its TRES (i18n): a GPU type and any other TRES go
# by their own name.
WHAT = {"cpu": "CPU", "mem": "메모리", "node": "노드", "gres/gpu": "GPU"}
JOBS, GPU_JOBS = "실행 잡", "실행 GPU 잡"
LICENSE = "license/"


def counted_together(cfg, names):
    """{TRES key: [QoS]}: the licenses the submit policy puts one of on each GPU job of a QoS (CFG's
    qos_licenses), a limit on which counts the jobs of all its QoS together, those of NAMES."""
    out = {}
    for name, license_ in (cfg.get("qos_licenses") or {}).items():
        out.setdefault(LICENSE + license_, []).extend([name] if name in names else [])
    return out


def _held(jobs, key):
    """What JOBS hold of the TRES KEY now, in the unit a limit counts it in."""
    return sum(_tres_count(key, slurm.tres_str(j.get("tres_alloc_str")).get(key, 0)) for j in jobs)


def person_limits(who, jobs_data, load, cfg):
    """[{where, what, used, everyone, limit, team}]: every limit WHO's running jobs are held to,
    with what those jobs hold of it now: each QoS's MaxTRESPerUser and MaxJobsPerUser and its
    GPU quota (GrpTRES, shared: everyone, what all its jobs hold; None for a person's own),
    their team's quota of GPUs on a QoS, shared too (team: its name, "" for the others),
    the partitions' own QoS's and each account's MaxJobs. A license the submit filter puts on
    a QoS's jobs (CFG's qos_licenses) is a count of those QoS's jobs together. LOAD reads
    Slurm (slurm.load), JOBS_DATA its jobs."""
    qos_data, assoc_data = load("qos"), load("associations")
    model = build(qos_data, assoc_data, jobs_data, who, True, True, False, load("partitions"), None, cfg)
    held = [j for j in (jobs_data or {}).get("jobs", [])
            if j.get("user_name") == who and vocab.job_holds(j.get("job_state"))]  # fmt: skip
    my_part = quota.Teams(assoc_data, qos_data, None).held(held)
    licensed = counted_together(cfg, {r["name"] for r in model["qos"]})
    out = []

    def add(where, what, used, limit, everyone=None, team=""):
        out.append(
            {
                "where": where,
                "what": what,
                "used": used,
                "everyone": everyone,
                "limit": limit,
                "team": team,
            }
        )

    def tres(where, limits, jobs):
        for key, limit in _in_order(limits):
            used = _held(jobs, key)
            if key == _cpu_key(cfg):  # the CPUs of the jobs without GPUs alone
                add(where, WHAT["cpu"], used, limit)
            elif key.startswith(LICENSE):
                if group := licensed.get(key):
                    add(f"QoS {', '.join(group)}", GPU_JOBS, used, limit)
            else:
                kind = gpu_label(key[len("gres/gpu:") :]) if key.startswith("gres/gpu:") else key
                add(where, WHAT.get(key, kind), used, limit)

    for r in model["teams"]:
        for kind, team in r["gpu"].items() if r["team"] in model["teams_mine"] else ():
            if team["limit"]:  # none of a type at all (0) is no limit to be near
                what = WHAT["gres/gpu"] if kind == ANY else gpu_label(kind)
                add(f"Team {r['team']} {r['qos']}", what, my_part.get((r["team"], r["qos"], kind), 0),
                    team["limit"], team["used"], r["team"])  # fmt: skip
    for r in model["qos"]:
        jobs = [j for j in held if j.get("qos") == r["name"]]
        tres(f"QoS {r['name']}", r["per_user"]["tres"], jobs)
        if r["per_user"]["running_jobs"] is not None:
            add(f"QoS {r['name']}", JOBS, len(jobs), r["per_user"]["running_jobs"])
        for kind, shared in r["gpu"].items():
            if shared["limit"]:
                key = "gres/gpu" if kind == ANY else f"gres/gpu:{kind}"
                mine = sum(int(slurm.tres_str(j.get("tres_alloc_str")).get(key, 0)) for j in jobs)
                add(
                    f"QoS {r['name']}",
                    WHAT["gres/gpu"] if kind == ANY else gpu_label(kind),
                    mine,
                    shared["limit"],
                    shared["used"],
                )
    for entry in model["partition_qos"].values():
        tres(
            ", ".join(entry["partitions"]),
            entry["per_user"],
            [j for j in held if j.get("partition") in entry["partitions"]],
        )
    for a in model["accounts"]:
        if a["running_limit"] is not None:
            add(a["account"], JOBS, a["running"], a["running_limit"])
    return out


def _cpu_key(cfg):
    """The TRES that counts the CPUs of the jobs without GPUs, where the submit policy puts a
    license on each (CFG's cpu_job_license): a QoS that GPU jobs run on too caps those so."""
    return f"{LICENSE}{cfg['cpu_job_license']}" if cfg.get("cpu_job_license") else None


def _partition_qos(parts_data, show_all=False):
    """({QoS: [partitions that take it]}, {QoS: [partitions it is the QoS of]}, {partition:
    MaxTime seconds}) from scontrol's partitions: a partition without AllowQos takes every
    QoS ("*"). A hidden partition counts only with SHOW_ALL, as sinfo lists it."""
    allowed, assigned, limits = {}, {}, {}
    for p in (parts_data or {}).get("partitions") or []:
        if "HIDDEN" in (p.get("flags") or []) and not show_all:
            continue
        q = p.get("qos") or {}
        for name in [n for n in (q.get("allowed") or "").split(",") if n] or ["*"]:
            allowed.setdefault(name, []).append(p["name"])
        if q.get("assigned"):
            assigned.setdefault(q["assigned"], []).append(p["name"])
        limits[p["name"]] = (slurm.num(_dig(p, "maximums", "time")) or 0) * 60 or None
    return allowed, assigned, limits


CPU, GPU = "cpu", "gpu"  # the two kinds of job: without GPUs, with them


def of_kinds(parts, rules, without, both=()):
    """(those of PARTS a QoS takes jobs in, {partition: {kind of job: its longest --time there in
    seconds, None for no limit}}) by its RULES for each kind of job ({kind: {"max_wall":
    minutes}}, the rules file's job_rules), WITHOUT being the partitions of the jobs without
    GPUs, BOTH those of either kind. Every partition and no time where it has no such rules."""
    if not rules:
        return list(parts), {}
    walls = {}
    for p in parts:
        for kind in sorted(sides([p], without, both)):
            rule = rules.get(kind)
            if rule is not None:
                walls.setdefault(p, {})[kind] = rule["max_wall"] * 60 if rule.get("max_wall") else None
    return list(walls), walls


def kinds_run(parts, walls, without, both=()):
    """The kinds of job a QoS runs on its PARTS by its WALLS (of_kinds)."""
    return {kind for own in walls.values() for kind in own} if walls else sides(parts, without, both)


def times(parts, max_time, wall, over=False, walls=None, both=()):
    """[{"partitions", "seconds"}]: the longest --time a job on a QoS of MaxWall WALL may ask
    on each of PARTS (MAX_TIME: {partition: MaxTime}, all in seconds), the partitions of one
    figure together, in PARTS' order; None for no limit. The shorter of the two holds, or the
    QoS's own for each kind of job on a partition: one of BOTH kinds whose times differ stands in
    several entries, which say of which it is ("kinds": {partition: [kind]}). One entry at least."""
    found = {}
    for p in parts:
        for kind, own in ((walls or {}).get(p) or {None: wall}).items():
            limits = [own] if over else [own, max_time.get(p)]
            on = found.setdefault(min(filter(None, limits), default=None), {})
            on.setdefault(p, []).append(kind)
    out = []
    for seconds, on in (found or {wall or None: {}}).items():
        part = {p: kinds for p, kinds in on.items() if walls and p in both and len(kinds) == 1}
        out.append({"partitions": list(on), "seconds": seconds, **({"kinds": part} if part else {})})
    return out


def sides(parts, without, both=()):
    """The kinds of job that run on PARTS: those WITHOUT GPUs have partitions of their own, on GPU
    nodes too, where neither kind takes what the other holds; those of BOTH run either."""
    return {kind for p in parts for kind in ((CPU, GPU) if p in both else (CPU,) if p in without else (GPU,))}


def by_kind(times, runs, preempts, preempted_by, without, both=()):
    """TIMES (times) with what a job preempts and what preempts it on each entry's partitions:
    {"jobs", ..., "preempts", "preempted_by"}, those of PREEMPTS and PREEMPTED_BY that run jobs of its
    kind (RUNS: {QoS: the kinds it runs}). An entry whose partitions differ in it is split. A QoS or
    a cluster without partitions known has the whole lists. "jobs" is the kind of job an entry is
    of (CPU, GPU), None where partitions of one kind differ or an entry holds both."""
    found, kinds_of = {}, {}
    for entry in times:
        for p in entry["partitions"] or [None]:
            here = set(entry.get("kinds", {}).get(p) or sides([p], without, both))

            def beside(names, p=p, here=here):
                # A QoS that runs nowhere known is not left out.
                return tuple(n for n in names if p is None or here & (runs.get(n) or here))

            key = (entry["seconds"], beside(preempts), beside(preempted_by))
            found.setdefault(key, []).extend([] if p is None else [p])
            kinds_of.setdefault(key, set()).update(set() if p is None else here)
    entries = [
        {"partitions": on, "seconds": seconds, "preempts": list(down), "preempted_by": list(up)}
        for (seconds, down, up), on in found.items()
    ]
    # Where each entry is one kind of job and each kind one entry, its name says it all.
    kinds = list(kinds_of.values())
    named = (without or both) and [len(k) for k in kinds] == [1] * len(set().union(*kinds))
    return [{"jobs": min(k) if named else None, **e} for e, k in zip(entries, kinds)]


def partition_threads(nodes_data):
    """{partition: the most threads a core has on its nodes}: what a count of CPUs is in
    cores there."""
    out = {}
    for n in (nodes_data or {}).get("nodes") or []:
        for p in n.get("partitions") or []:
            out[p] = max(out.get(p, 1), slurm.num(n.get("threads")) or 1)
    return out


def tres_words(tres, threads=1):
    """A per-person TRES limit in words: 256 CPUs (128 cores), 4 GPUs, 2 h100 GPUs, 512G
    memory; any other TRES as Slurm names it."""
    out = []
    for key, n in _in_order(tres):
        if key == "cpu":
            cores = f" ({n // threads} cores)" if threads > 1 and n % threads == 0 else ""
            out.append(f"{n} CPU{'s' * (n != 1)}{cores}")
        elif key == "mem":
            out.append(f"{n // 1024}G memory" if n % 1024 == 0 else f"{n}M memory")
        elif gpu_type(key):
            kind = gpu_type(key)
            out.append(f"{n} {'' if kind == ANY else kind + ' '}GPU{'s' * (n != 1)}")
        elif key == "node":
            out.append(f"{n} node{'s' * (n != 1)}")
        else:
            out.append(f"{key}={n}")
    return ", ".join(out)


def _jobs(n, kind):
    return f"at most {n} {kind} job{'s' * (n != 1)} per person"


def _either(items, word="or"):
    items = [str(i) for i in items]
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} {word} {items[-1]}"


def own_use(who, jobs_data, teams, cfg, counted=()):
    """f(row, types): {"jobs": {kind of job: {"used", "limit"}}, "cpu": {"used", "limit"}, "gpu":
    {type: {"used", "limit"}}}, what a limit on a QoS counts for WHO now and the limit, None for none;
    used None where jobs were not read. The jobs are those running of each kind ("any": of either),
    the CPUs and GPUs the person's own, but where a limit is shared what all it counts hold: the
    jobs of every QoS a limit of COUNTED (build's "counted") names, their team's GPUs (TEAMS,
    quota.Teams), or the whole QoS's where that has a quota (GrpTRES)."""
    mine, key = teams.of(who), _cpu_key(cfg)
    held = [j for j in (jobs_data or {}).get("jobs", []) if vocab.job_holds(j.get("job_state"))]
    own = [j for j in held if j.get("user_name") == who]
    gpus = gpu_used({"jobs": own})
    cpus, running = {}, {}
    for j in own:
        tres = slurm.tres_str(j.get("tres_alloc_str"))
        of_kind = (j.get("qos", ""), GPU if tres.get("gres/gpu") else CPU)
        running[of_kind] = running.get(of_kind, 0) + 1
        n = tres.get(key) or (0 if key and tres.get("gres/gpu") else tres.get("cpu") or 0)
        cpus[j.get("qos", "")] = cpus.get(j.get("qos", ""), 0) + int(n)
    known = jobs_data is not None

    def cell(used, limit):
        return {"used": used if known else None, "limit": limit}

    def of(row, types):
        name, out = row["name"], {}
        quotas = [r["gpu"] for r in teams.rows if r["team"] in mine and r["qos"] == name]
        for t in types:
            shares = [q[t] for q in quotas if q.get(t, {}).get("limit") is not None]
            if shares:
                out[t] = cell(known and sum(s["used"] for s in shares), sum(s["limit"] for s in shares))
            elif row["gpu"][t]["limit"] is not None:
                out[t] = dict(row["gpu"][t])
            else:
                out[t] = cell(gpus.get((name, t), 0), None)
        own_jobs = {kind: running.get((name, kind), 0) for kind in (CPU, GPU)}
        both = cell(sum(own_jobs.values()), row["per_user"]["running_jobs"])
        limited = both["limit"] is not None
        jobs = {"any": both, **{k: both if limited else cell(n, None) for k, n in own_jobs.items()}}
        for limit in counted:
            if name in limit["qos"]:
                jobs[GPU] = cell(_held(own, limit["key"]), limit["limit"])
                jobs["any"] = both if limited else jobs[GPU]
        limits = row["per_user"]["tres"]
        return {"jobs": jobs, "cpu": cell(cpus.get(name, 0), limits.get(key, limits.get("cpu"))), "gpu": out}

    return of


def build(qos_data, assoc_data, jobs_data, who, usage=True, mine_only=False, show_all=False,
          parts_data=None, nodes_data=None, cfg=None):  # fmt: skip
    """The model: one entry per QoS shown, with what WHO may use and live usage, in the
    site's order (order.qos; CFG, site_config: its job_accounts); the
    partitions that take each (PARTS_DATA), its per-person CPUs in cores (NODES_DATA) and
    WHO's caps in its accounts. A partition's own QoS is no
    row and stands in no list: it is not submitted against, and its limits are listed with
    its partitions."""
    cfg = cfg or {}
    mine, granted, defaults = set(), set(), {}
    for a in assoc_data.get("associations", []):
        names = set(a.get("qos") or [])
        if a.get("user") == who:
            mine |= names
            d = (a.get("default") or {}).get("qos") or ""
            if d and not a.get("partition"):
                defaults[a.get("account", "")] = d
        if a.get("user") and a.get("user") != "root":
            granted |= names
    if not granted:  # read nothing: filtering on it would hide all
        show_all = True

    used = gpu_used(jobs_data) if usage else {}  # (qos, gpu column) -> GPUs held by its jobs

    qos_list = sorted(qos_data.get("qos", []), key=lambda q: order.qos(q["name"]))
    preempted_by = {}
    for q in qos_list:
        for victim in (q.get("preempt") or {}).get("list") or []:
            preempted_by.setdefault(victim, []).append(q["name"])

    allowed, assigned, max_time = _partition_qos(parts_data, show_all)
    shown = pools.partitions(parts_data, nodes_data)
    assigned = {name: sorted(on, key=shown.index) for name, on in assigned.items()}
    threads, without = partition_threads(nodes_data), pools.without_gpus()
    both = pools.of_both(site.info().get("submit_policy") or {})
    restricted = "*" not in allowed or len(allowed) > 1 or bool(cfg.get("job_rules"))
    partition_qos = {}
    rows, hidden = [], 0

    def runs(name):
        """of_kinds of the QoS NAME."""
        parts = sorted(set(allowed.get(name, [])) | set(allowed.get("*", [])), key=shown.index)
        return of_kinds(parts, (cfg.get("job_rules") or {}).get(name), without, both)

    on = {q["name"]: kinds_run(*runs(q["name"]), without, both) for q in qos_list}

    def ranked(names):
        # One nobody may submit against (a retired one, say) is told of only beside its row.
        told = (n for n in names or [] if n in mine or (n not in assigned and (show_all or n in granted)))
        return sorted(told, key=order.qos)

    for q in qos_list:
        name = q["name"]
        if name in assigned and name not in mine:
            partition_qos[name] = {
                "partitions": assigned[name],
                "per_user": slurm.tres_list(_dig(q.get("limits") or {}, "max", "tres", "per", "user")),
            }
            continue
        if mine_only and name not in mine:
            continue
        if not show_all and name not in granted:
            hidden += 1
            continue
        limits = q.get("limits") or {}
        wall = (slurm.num(_dig(limits, "max", "wall_clock", "per", "job")) or 0) * 60 or None
        parts, walls = runs(name)
        over = "PARTITION_TIME_LIMIT" in [str(f).upper() for f in q.get("flags") or []]
        lines = by_kind(
            times(parts, max_time, wall, over, walls, both),
            on,
            ranked((q.get("preempt") or {}).get("list")),
            ranked(preempted_by.get(name)),
            without,
            both,
        )
        rows.append(
            {
                "name": name,
                "description": q.get("description") if q.get("description") not in (None, "", name) else "",
                "partitions": parts if parts_data else None,
                "threads": max((threads.get(p, 1) for p in parts), default=1),
                "over_partition_time": over,
                "priority": slurm.num(q.get("priority")) or 0,
                "preempts": ranked({n for line in lines for n in line["preempts"]}),
                "preempted_by": ranked({n for line in lines for n in line["preempted_by"]}),
                "mine": name in mine,
                "gpu": gpu_limits(q),
                "max_wall_seconds": wall,
                "times": lines,
                "exempt_seconds": slurm.num((q.get("preempt") or {}).get("exempt_time")) or None,
                "grace_seconds": slurm.num(limits.get("grace_time")) or None,
                "per_user": {
                    "tres": slurm.tres_list(_dig(limits, "max", "tres", "per", "user")),
                    "running_jobs": slurm.num(_dig(limits, "max", "jobs", "active_jobs", "per", "user")),
                    "submitted_jobs": slurm.num(_dig(limits, "max", "jobs", "per", "user")),
                },
            }
        )
    # Every GPU type of the cluster or of a limit, so each row has the same cells; None: no limit.
    of_teams = quota.Teams(assoc_data, qos_data, jobs_data if usage else None)
    types = {t for r in rows for t in r["gpu"]} | set(of_teams.columns)
    types = sorted(types | {t or ANY for t in pools.of_cluster(nodes_data)}, key=order.gpu_type)
    together, least = counted_together(cfg, [r["name"] for r in rows]), {}
    for limits in [e["per_user"] for e in partition_qos.values()] + [r["per_user"]["tres"] for r in rows]:
        for key in together.keys() & limits.keys():
            least[key] = min(limits[key], least.get(key, limits[key]))
    counted = [{"key": k, "qos": sorted(together[k], key=order.qos), "limit": n}
               for k, n in sorted(least.items()) if together[k]]  # fmt: skip
    held = own_use(who, jobs_data if usage else None, of_teams, cfg, counted)
    for r in rows:
        limits = r["gpu"]
        used_by = {t: used.get((r["name"], t), 0) if usage else None for t in types}
        r["gpu"] = {t: {"used": used_by[t], "limit": limits.get(t)} for t in types}
        r["use"] = held(r, types)
    return {
        "user": who,
        "accounts": account_limits(assoc_data, jobs_data if usage else None, who, cfg),
        "default_qos": defaults,
        "gpu_types": types,
        "team_names": of_teams.names,
        "team_gpu_types": of_teams.columns,
        "teams_mine": of_teams.of(who),
        "teams": [r for r in of_teams.rows if not mine_only or r["team"] in of_teams.of(who)],
        "usage": usage,
        "hidden": hidden,
        "qos": rows,
        "partitions_shown": bool(parts_data) and restricted,
        "partition_qos": partition_qos,
        "cpu_key": _cpu_key(cfg),
        "counted": counted,
        "licenses_told": sorted({*together, _cpu_key(cfg)} - {None}),
    }


JOBS_NAMES = {CPU: "CPU", GPU: "GPU", None: "any"}


def _table(t, model):
    """The table of the QoS: a line for each kind of job, or for each time their partitions
    allow, where a QoS differs in it; what holds for the whole QoS on its first line."""
    rows, types = model["qos"], model["gpu_types"]
    lines = [time for r in rows for time in r["times"]]
    kinds = any(time["jobs"] for time in lines) and all(
        time["jobs"] or len(r["times"]) == 1 for r in rows for time in r["times"]
    )
    parts = not kinds and (model.get("partitions_shown", False) or any(len(r["times"]) > 1 for r in rows))
    # Without the use, the limits alone, where there are any.
    cpus = model["usage"] or any(r["use"]["cpu"]["limit"] is not None for r in rows)
    types = [
        ty for ty in types if model["usage"] or any(r["use"]["gpu"][ty]["limit"] is not None for r in rows)
    ]
    exempt = any(r["exempt_seconds"] for r in rows)
    grace = any(r["grace_seconds"] for r in rows)
    running = any(cell["limit"] is not None for r in rows for cell in r["use"]["jobs"].values())
    # (header, align) of the columns there are.
    columns = [("NAME", "l")] + [("JOBS", "l")] * kinds + [("PARTITIONS", "l")] * parts + [("MAX WALL", "r")]
    columns += [("RUNNING", "r")] * running
    gpus = {gpu_label("" if ty == ANY else ty): ty for ty in types}
    columns += [("CPU", "r")] * cpus + [(head, "r") for head in gpus]
    columns += [("PREEMPTS", "l"), ("PREEMPTED BY", "l"), ("PRIORITY", "r")]
    columns += [("EXEMPT", "r")] * exempt + [("GRACE", "r")] * grace
    heads = [h for h, _ in columns]
    wrap = [heads.index(h) for h in ("PARTITIONS", "PREEMPTS", "PREEMPTED BY") if h in heads]
    g = Grid(t, heads, align=[a for _, a in columns], maxw=[NAME_MAX], wrap=wrap,
             drop=("GRACE", "EXEMPT", "PRIORITY", "PREEMPTED BY"))  # fmt: skip
    dot = t.g["dot"]
    for r in rows:
        base = "text" if r["mine"] else "sub"

        def plain(value, style=base):
            return (value, style) if value != dot else (dot, "faint")  # absence is not a value

        def span(seconds):
            return plain(duration(seconds, short=False) if seconds else dot)

        for i, time in enumerate(r["times"]):
            cells = {
                "JOBS": plain(JOBS_NAMES[time["jobs"]]),
                "PARTITIONS": plain(",".join(time["partitions"] or []) or dot),
                "MAX WALL": span(time["seconds"]),
                "PREEMPTS": plain(",".join(time["preempts"]) or dot),
                "PREEMPTED BY": plain(",".join(time["preempted_by"]) or dot),
            }
            if i == 0:
                cells |= {
                    "NAME": (r["name"], t.c[base] + t.bold if r["mine"] else base),
                    "PRIORITY": plain(str(r["priority"])),
                    "EXEMPT": span(r["exempt_seconds"]),
                    "GRACE": span(r["grace_seconds"]),
                }
            if time["jobs"] or i == 0:  # what a kind of job holds stands in its own line
                use = r["use"]
                jobs = use["jobs"][time["jobs"] or "any"]
                cells["RUNNING"] = quota_cell(t, jobs["used"], jobs["limit"], 0)
                if time["jobs"] != GPU:
                    cells["CPU"] = quota_cell(t, use["cpu"]["used"], use["cpu"]["limit"], 0)
                if time["jobs"] != CPU:
                    cells |= {h: quota_cell(t, use["gpu"][ty]["used"], use["gpu"][ty]["limit"], 0)
                              for h, ty in gpus.items()}  # fmt: skip
            g.row(
                [cells.get(h, ("", "")) for h in heads],
                gutter=(t.g["self"], "self") if r["mine"] and not i else "",
            )
    return g


def _whose(model):
    """Whose use the figures of the table are, for its title."""
    who, quotas = model["user"], [r for r in model["teams"] if r["team"] in model["teams_mine"]]
    shared = [r["name"] for r in model["qos"] if r["name"] in {q["qos"] for q in quotas}]
    if not shared:
        return f"in use by {who}"
    teams = [n for n in model["teams_mine"] if n in {q["team"] for q in quotas if q["qos"] in shared}]
    by = f"team{'s' * (len(teams) > 1)} {_either(teams, 'and')}"
    return f"in use by {who}, GPUs on {_either(shared, 'and')} by {by}"


def show(t, model):
    rows = model["qos"]
    if not rows:
        return t.note([(f"{model['user']} may not submit against any QoS.", "warn")]) + "\n"

    tally = [(_whose(model), "sub")] if model["usage"] else []
    if model["hidden"]:
        tally.append((f"{model['hidden']} hidden (--all)", "faint"))
    out = [_table(t, model).render("QoS", tally), ""]
    if model["teams"]:
        out.append(
            quota.show(t, model["team_names"], model["teams"], model["team_gpu_types"], model["teams_mine"])
        )
    for line in facts(model):
        out.append(t.note([(text, style) for text, style in line], hang=4))
    if model.get("usage_error"):
        out.append(t.note([(f"live usage unavailable: {model['usage_error']}", "crit")]))
    return "\n".join(out).rstrip() + "\n\n"


def _per_person(tres, told):
    """The limits of TRES that no column and no line of its own says: of the licenses those not in
    TOLD (build's "licenses_told") stand as Slurm names them, so no limit goes unsaid."""
    return {k: v for k, v in tres.items() if k not in told}


def facts(model):
    """The lines under the table, each [(text, style)]: the limits per person, of the
    partitions' own QoS, of the jobs several QoS count together, of each QoS, and each
    account's caps on jobs."""
    lines, told = [], model["licenses_told"]
    for name, entry in (model.get("partition_qos") or {}).items():
        if limits := _per_person(entry["per_user"], told):
            lines.append([(f"On {_either(entry['partitions'], 'and')} (their QoS {name}): ", "part"),
                          (f"at most {tres_words(limits)} per person.", "sub")])  # fmt: skip
    for one in model["counted"]:
        shared = ", counted together" if len(one["qos"]) > 1 else ""
        lines.append([(f"{_either(one['qos'], 'and')}: ", "part"),
                      (f"{_jobs(one['limit'], 'running GPU')}{shared}.", "sub")])  # fmt: skip
    for r in model["qos"]:
        pu, parts = r["per_user"], []
        if tres := _per_person(pu["tres"], told):
            parts.append(f"at most {tres_words(tres, r.get('threads', 1))} per person")
        if pu["running_jobs"] is not None:  # 0 is a limit too: none may run
            parts.append(_jobs(pu["running_jobs"], "running"))
        if pu["submitted_jobs"] is not None:
            parts.append(_jobs(pu["submitted_jobs"], "queued"))
        if parts:
            lines.append([(f"{r['name']}: ", "part"), (", ".join(parts) + ".", "sub")])
    caps = {}
    for a in model.get("accounts", []):
        parts = []
        if a["running_limit"] is not None:
            now = "" if a["running"] is None else f" ({a['running']} running)"
            parts.append(_jobs(a["running_limit"], "running") + now)
        if a["submit_limit"] is not None:
            parts.append(_jobs(a["submit_limit"], "queued"))
        caps.setdefault(", ".join(parts), []).append(a["account"])
    for text, accounts in caps.items():
        each = ", each" if len(accounts) > 1 else ""
        lines.append([(f"Account{'s' * (len(accounts) > 1)} {_either(accounts, 'and')}: ", "part"),
                      (f"{text}{each}.", "sub")])  # fmt: skip
    return lines


def site_config():
    """What the cluster_tools role renders for qos (the rules file): job_accounts, those the
    site's jobs are charged to; {} where the file is not there or cannot be read (every
    account then)."""
    try:
        return rules.load_config()
    except config.ConfigError:
        return {}


def main(argv=None):
    def body():
        args, theme = COMMAND.parse(argv)
        qos_data, assoc_data = slurm.load("qos"), slurm.load("associations")
        # A failed usage read leaves usage unknown and says why, rather than failing qos;
        # a failed read of the partitions or nodes leaves their columns out.
        jobs, usage_error = None, ""
        if args.usage:
            try:
                jobs = slurm.load("jobs")
            except (slurm.Failed, slurm.SchemaError) as e:
                usage_error = str(e)
        try:
            parts, nodes = slurm.load("partitions"), slurm.load("nodes")
        except (slurm.Failed, slurm.SchemaError):
            parts = nodes = None
        usage = args.usage and not usage_error
        cfg = site_config()
        model = build(
            qos_data, assoc_data, jobs, args.user or me(), usage, args.me, args.all, parts, nodes, cfg
        )
        model["usage_error"] = usage_error
        if args.json:
            json.dump(model, sys.stdout, indent=1)
            sys.stdout.write("\n")
        else:
            sys.stdout.write(show(theme, model))

    return run_main("qos", body)


if __name__ == "__main__":
    sys.exit(main())
