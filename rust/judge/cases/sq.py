"""sq on recorded and made-up clusters."""

import atexit
import json
import random
import re
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace

import person
import scenario
import stub
from common import FIXTURES
from judge import NOW, Case

from cluster_tools import gpu_live, slurm

REPLIES = Path(__file__).resolve().parents[1] / "replies"
SIGTERM, SIGINT = 15, 2
_holder = tempfile.TemporaryDirectory(prefix="judge-sq-")
atexit.register(_holder.cleanup)
TOP = Path(_holder.name)
scenario.time = SimpleNamespace(time=lambda: NOW)  # its jobs start by the judge's clock

# Each option by itself, and what people type together.
ARGS = [
    (), ("-h",), ("--help",), ("--completion", "bash"), ("--themes",), ("--json",), ("-a",), ("-a", "--json"),
    ("-m",), ("--me", "-t", "R"), ("-u", "user4"), ("-u", "user*,nobody"), ("-u", "user?"), ("-p", "a10*"), ("-p", "debug", "-W"),
    ("-w", "gpu[1-2,8]"), ("-w", "gpu8", "-N"), ("-w", "node[01-03,20]"), ("-w", "none"), ("-t", "all"), ("-t", "running,PD"), ("-t", "cg"), ("-j", "90011,90013"),
    ("-j", "84151_2"), ("-j", "84151_7"), ("-A", "acct1"), ("-q", "high*"), ("-n", "toobig"),
    ("-n", "x UserId=root(0) JobState=RUNNING Partition=evil"), ("--queue", "mine"), ("--queue=none",), ("--no-queue",),
    ("-a", "-P"), ("--no-users",), ("-U", "--no-teams"), ("-W",), ("-W", "-d"), ("-Wd", "--wide"), ("--no-resources",), ("-d", "-N"), ("-dN",),
    ("--no-group",), ("--start",), ("--start", "-a", "--wide"), ("-S", "user,id"), ("--sort=-prio,id", "--no-group"),
    ("--sort=-limit,start", "-a"), ("--sort=nodes,-cpu,gres,time,qos,partition,name,state",), ("-r", "-a"), ("-ra", "--wide"), ("--split",), ("--split", "-a", "--ascii"),
    ("--no-cpu-nodes",), ("--view", "partitions"), ("-P",), ("-N",), ("--show-nodes",), ("-G",), ("-G", "-d"),
    ("--view=gpus", "--no-queue"), ("--gres", "gpu"), ("--gres", "nothing"), ("--gres", ""), ("--ascii",), ("--ascii", "-W"), ("--wide",),
    ("--color", "always"), ("--color", "always", "-W", "-d", "-G"), ("--color=always", "--theme", "latte", "-a"), ("--theme", "Frappé", "--color", "yes"),
    ("--theme", "nosuch"), ("--no-color", "--color", "always"), ("--themes", "--color", "always", "--theme", "macchiato"), ("--colour", "never"),
    ("--json", "-u", "user4", "--color", "always"), ("--json", "-w", "gpu6", "--view", "nodes"), ("--json", "-p", "debug"),
]  # fmt: skip
# The pools in either order: apart from ARGS, which the made-up cases are drawn from.
ORDERS = [("--pool-order", "nodes"), ("--pool-order=gpus", "-P"), ("-a", "--split", "--pool-order", "nodes"), ("--json", "--pool-order=nodes")]  # fmt: skip
WRONG = [
    ("--bogus",), ("-z",), ("stray",), ("--", "stray"), ("-u",), ("-u", "-m"), ("--me=1",), ("-m1",), ("-mz",), ("-i", "1"), ("-i", "x"), ("-i", "-5"),
    ("--view", "table"), ("--pool-order", "names"), ("--pool-order",), ("--queue", "Mine"), ("--sort", "colour"), ("--sort", "-prio"), ("--sort", ","), ("-o", "%i"), ("-o%i",), ("--format=%i",),
    ("-l",), ("--noheader",), ("--completion", "zsh"), ("--color", "maybe"), ("-ux", "--us", "y"), ("--json", "--us"), ("-5",), ("two words",),
    ("--no-queue=1",), ("-a", "--partitions", "--bogus"), ("--theme",), ("-S",), ("-aPz",), ("a", "-m", "b"),
]  # fmt: skip


def scene(name, make):
    """The directory of a cluster's replies that MAKE(directory) writes."""
    path = TOP / name
    if not path.exists():
        path.mkdir()
        make(path)
    return path


def complete(path):
    """What a cluster answers beside what the tests' replies in PATH have: its slurm.conf and the
    clusters of its accounting database, itself alone."""
    if not (path / "config.json").exists():
        shutil.copy(REPLIES / "slurm-26.05/config.json", path)
    if not (path / "clusters.json").exists():
        meta = json.loads((path / "nodes.json").read_text())["meta"]
        listed = [{"name": meta["slurm"]["cluster"], "controller": {"host": "ctl", "port": 6817}}]
        (path / "clusters.json").write_text(json.dumps({"meta": meta, "errors": [], "clusters": listed}))


def busy_cluster():
    """The tests' busy cluster."""

    def make(path):
        scenario.write(path)
        complete(path)

    return scene("busy", make)


def drained_cluster():
    """The tests' own fixture: a cluster with nothing running."""

    def make(path):
        shutil.copytree(FIXTURES, path, dirs_exist_ok=True)
        complete(path)

    return scene("drained", make)


def edited(base, **edits):
    """A copy of the replies in BASE with EDITS, {file: function of its data or a text}."""

    def make(path):
        shutil.copytree(base, path, dirs_exist_ok=True)
        for name, edit in edits.items():
            file = path / f"{name}.json"
            if isinstance(edit, str):
                file.write_text(edit)
            elif edit is None:
                file.unlink(missing_ok=True)
            else:
                data = json.loads(file.read_text())
                edit(data)
                file.write_text(json.dumps(data))

    return make


def mixed_cluster():
    """The busy cluster with a pool without GPUs after it, and a person in several accounts of a team."""

    def nodes(data):
        plain = json.loads(json.dumps(next(n for n in data["nodes"] if n["name"] == "gpu5")))
        plain.update(
            name="node1",
            partitions=["cpu"],
            gres="",
            gres_used="",
            tres="cpu=96,mem=480000M,billing=96",
            tres_used="",
        )
        data["nodes"].append(plain)

    def partitions(data):
        plain = json.loads(json.dumps(data["partitions"][0]))
        plain["name"], plain["nodes"]["configured"] = "cpu", "node1"
        data["partitions"].append(plain)

    def assoc(data):
        own = next(a for a in data["associations"] if a["user"] == "user2")
        data["associations"] += [{**own, "account": name} for name in ("acct5", "acct10", "acct3")]

    return scene("mixed", edited(busy_cluster(), nodes=nodes, partitions=partitions, assoc=assoc))


def team_licences(seed=0):
    """{file: edit}: quotas of GPUs by an account's own limit on the licences its jobs hold; SEED 0 as an accounting file writes them, another
    in every way a database can hold them."""
    r = random.Random(f"teams {seed}")

    def qos(data):
        own = {"name": "high", "description": "", "priority": value(9000), "preempt": {}, "flags": [], "limits": {}}  # fmt: skip
        data["qos"] += [
            json.loads(json.dumps(own)) for q in [data["qos"]] if "high" not in [x["name"] for x in q]
        ]

    def assoc(data):
        accounts = [a for a in data["associations"] if not a["user"]]
        for a in data["associations"]:
            a["qos"] = [*(a.get("qos") or []), "high"]
        if not seed:
            said = {"t1": {"high_a10": 8, "high_a30": 4}, "t2": {"high_a10": 2, "high_a30": 0}, "acct4": {"high_a10": 1}, "t3": {"nosuch_a10": 5, "high_": 1, "cpu": 9}}  # fmt: skip
        else:
            names = ("high_a10", "high_a30", "high_2080_ti", "low_a10", "high_t1_a30", "high", "high_", "cpu", "gone_a10")  # fmt: skip
            said = {a["account"]: {n: r.choice((0, 1, 4, 16)) for n in r.sample(names, r.randint(0, 4))} for a in accounts if r.random() < 0.5}  # fmt: skip
        for a in accounts:
            total = [
                {"type": "license", "name": n, "count": c} for n, c in said.get(a["account"], {}).items()
            ]
            if total:
                a["max"] = {**(a.get("max") or {}), "tres": {"total": total}}

    def jobs(data):
        names = ["acct4", "acct5", "t1", "t2", "acct8", "t3", "root", "gone"]
        for n, job in enumerate(data["jobs"]):
            if n % 3:
                job["qos"], job["account"] = "high", names[n % len(names)]

    return {"qos": qos, "assoc": assoc, "jobs": jobs}


def team_cluster(seed=0):
    """The busy cluster with teams that are accounts with a quota (team_licences)."""
    return scene(f"teams-{seed}", edited(busy_cluster(), **team_licences(seed)))


def placed_cluster():
    """Jobs over nodes, GPUs and pools in every way their list tells apart, given in no order."""

    def job(number, partition, nodes="", gpus=(), priority=100):
        one = scenario.running(
            number, f"user{number % 4}", partition, nodes, 4, 8, 1, priority=value(priority)
        )
        one["gres_detail"] = [f"gpu:a30:{len(own)}(IDX:{','.join(map(str, own)) or 'N/A'})" for own in gpus]
        one["qos"] = ("high_t1", "low", "high_t2")[number % 3]
        if not nodes:
            one.update(job_state=["PENDING"], state_reason="Priority", tres_alloc_str="", start_time=value(0))
        return one

    def jobs(data):
        data["jobs"] = [
            job(31, "a30-1", "gpu4", [(1,)]), job(12, "a30-1", "gpu2", [(4, 5)]), job(13, "a30-1", "gpu2", [(0, 1)]),
            # Nothing of a GPU: after those that have one, and alike.
            job(15, "a30-1", "gpu2", [()]), job(14, "a30-1", "gpu2", [()]),
            # Of several nodes: the first of them, and its GPUs there alone.
            job(16, "a10-2", "gpu[1,3]", [(5, 6), (0,)]), job(17, "a10-2", "gpu1", [(2,)]), job(18, "a10-1", "gpu8", [(0,)]),
            # Of several pools, of one that is hidden, and of none there is.
            job(20, "debug,a10-1", priority=1), job(21, "a10-2,a30-2", priority=7), job(22, "a30-1", priority=9),
            job(24, "a30-1", priority=8), job(23, "a30-2", priority=8), job(26, "gone", priority=99), job(25, "debug", priority=50),
            job(19, "debug", "gpu6", [(0,)]),
        ]  # fmt: skip

    def partitions(data):
        next(p for p in data["partitions"] if p["name"] == "debug")["flags"] = ["HIDDEN"]

    return scene("placed", edited(busy_cluster(), jobs=jobs, partitions=partitions))


def typed_cluster():
    """Partitions that are a GPU type each, every job on that of its GPUs; and an array whose list
    of tasks just fits a label, its limit beside it."""

    def jobs(data):
        kept = []
        for job in data["jobs"]:
            kind = re.search(r"gres/gpu:(\w+)=", job.get("tres_alloc_str") or job.get("tres_req_str") or "")
            if kind:
                kept.append({**job, "partition": kind[1]})
        tasks = ",".join(str(n) for n in range(10, 50, 2))
        kept.append({**kept[0], "job_id": 7000, "array_job_id": value(7000), "array_task_id": UNSET, "job_state": ["PENDING"],
                     "array_task_string": f"{tasks}%4", "nodes": "", "tres_alloc_str": ""})  # fmt: skip
        data["jobs"] = kept

    return scene("typed", edited(busy_cluster(), jobs=jobs))


def twin_cluster():
    """GPU partitions with a twin for the CPU jobs of their nodes: its limit above the room there is,
    below it, none, and names that only look like a twin's."""

    def partitions(data):
        by_name = {p["name"]: p for p in data["partitions"]}
        for name, limit in (("a10-1", value(79)), ("a30-2", value(20)), ("a30-1", UNSET), ("debug", None)):
            most = {**by_name[name]["maximums"], "cpus_per_node": limit}
            twin = {**by_name[name], "name": f"{name}.cpu", "maximums": None if limit is None else most}
            data["partitions"].append(twin)
            on = slurm.hostnames((twin["nodes"] or {}).get("configured") or "")
            if limit == value(20) and len(on) > 1:  # its last node leaves other jobs more
                twin["nodes"] = {**twin["nodes"], "configured": ",".join(on[:-1]), "total": len(on) - 1}
                data["partitions"].append({**twin, "name": f"{name}.cpu2", "nodes": {**twin["nodes"], "configured": on[-1], "total": 1},
                                           "maximums": {**most, "cpus_per_node": value(24)}})  # fmt: skip
        data["partitions"].append({**by_name["a10-2"], "name": "alone.cpu"})

    def nodes(data):
        for node in data["nodes"]:
            node["partitions"] += [f"{p}.cpu" for p in node["partitions"] if p != "a10-2"]
        # Cores kept for its GPUs leave its other jobs fewer CPUs than the twin does.
        data["nodes"][-1]["partitions"].append("alone.cpu")
        data["nodes"][-1]["res_cores_per_gpu"] = 1

    def jobs(data):
        for i, job in enumerate(data["jobs"]):
            own = job["partition"]
            job["partition"] = (own, f"{own}.cpu", f"{own},{own}.cpu", f"{own}.cpu,a10-1")[i % 4]
        data["jobs"] += [
            scenario.running(95000 + i, "user5", f"{p}.cpu", n, 8, 8, 0) for i, (p, n) in enumerate((("a30-1", "gpu2"), ("a30-2", "gpu6"), ("debug", "gpu6")))
        ]  # fmt: skip

    return scene("twins", edited(busy_cluster(), partitions=partitions, nodes=nodes, jobs=jobs))


def sized_cluster():
    """The waiting jobs of GPU partitions, each with its partition's CPUs for a GPU noted on it."""

    def jobs(data):
        for i, job in enumerate(data["jobs"]):
            if "gres/gpu" in (job["tres_req_str"] or ""):
                job["cpus_per_tres"] = ("gres/gpu:8", "gpu:16", "gres/gpu:5", "")[i % 4]

    return scene("sized", edited(busy_cluster(), jobs=jobs))


def value(n):
    return {"set": True, "infinite": False, "number": n}


UNSET = {"set": False, "infinite": False, "number": 0}
ENDLESS = {"set": False, "infinite": True, "number": 0}
NAMES = (
    "run",
    "학습 작업",
    "a\tb\x1b]0;x\x07",
    "é e\u0301 café",
    "x" * 60,
    "한글이름이아주아주긴작업이름",
    "日本語 job",
    "🙂 job",
    "",
    "a,b;c",
    "-n",
    "=",
)
STATES = (["RUNNING"],) * 6 + (["PENDING"],) * 6 + (
    ["RUNNING", "COMPLETING"], ["RUNNING", "CONFIGURING"], ["COMPLETED"], ["FAILED"], ["SUSPENDED"], ["CANCELLED"], ["TIMEOUT"], ["OUT_OF_MEMORY"],
    ["PREEMPTED"], ["STOPPED"], ["STAGE_OUT"], ["NEWSTATE"], ["running"], [])  # fmt: skip
NODE_STATES = (["IDLE"],) * 4 + (["MIXED"],) * 6 + (["ALLOCATED"],) * 3 + (
    ["MIXED", "DRAIN"], ["DOWN"], ["IDLE", "NOT_RESPONDING"], ["IDLE", "MAINTENANCE"], ["IDLE", "DRAIN", "MAINTENANCE"], ["IDLE", "POWERED_DOWN"],
    ["MIXED", "PLANNED"], ["ALLOCATED", "COMPLETING"], ["UNKNOWN"], ["FUTURE"], ["STRANGE"], [], ["IDLE", "REBOOT_REQUESTED"], ["DOWN", "REBOOT_ISSUED"])  # fmt: skip
REASONS = ("Priority", "Resources", "QOSGrpGRES", "QOSMaxGRESPerJob", "AssocMaxJobsLimit", "ReqNodeNotAvail", "Dependency", "JobHeldUser",
           "BadConstraints", "DependencyNeverSatisfied", "BeginTime", "None", "", "SomethingNew", "ReservationDeleted", "MaxCpuPerAccount")  # fmt: skip


def made_up(seed):
    """The replies of a cluster nobody has, in the shapes Slurm prints."""

    def make(path):
        r = random.Random(seed)
        types = r.sample(
            ["a10", "a30", "h100", "b200", "2080_ti", "rtx_8000", "odd-gpu", "T4", "l4"], r.randint(0, 4)
        )
        users = [f"user{i}" for i in range(1, r.randint(2, 12))] + r.choice(
            ([], ["김철수"], ["a.very-long.login-name"])
        )
        groups = r.sample(
            [
                "a",
                "b-short",
                "b-long",
                "gpu-1",
                "gpu-2",
                "gpu-big",
                "gpu-big-bf",
                "한글",
                "x-1-2",
                "-3",
                "cpu",
            ],
            r.randint(1, 7),
        )
        qos = r.sample(
            ["high_a", "high_b", "high", "medium", "low", "normal", "lab1", "urgent"], r.randint(1, 6)
        )
        hosts, nodes = [], []
        for i in range(r.choice((0, 1, 3, 8, 20))):
            host = r.choice(("gpu{}", "n{:02d}", "rack1-n{}", "node{}")).format(i + 1)
            if host in hosts:
                continue
            hosts.append(host)
            threads, cores = r.choice((1, 1, 2, 2, 4)), r.choice((8, 32, 56))
            cpus = threads * cores
            kind = r.choice([*types, None]) if types else None
            gpus = r.choice((1, 4, 7, 8)) if kind else 0
            used_gpus, used = r.randint(0, gpus), r.randint(0, cpus)
            nodes.append({
                "name": host, "state": r.choice(NODE_STATES), "partitions": r.sample(groups, r.randint(0, min(3, len(groups)))),
                "cpus": cpus, "effective_cpus": r.choice((cpus, cpus - threads, 0)), "alloc_cpus": used, "real_memory": r.choice((64000, 515072, 2063000)),
                "alloc_memory": r.randint(0, 64000), "specialized_memory": r.choice((0, 0, 8192)), "threads": threads,
                "res_cores_per_gpu": r.choice((0, 0, 3)), "gpu_spec": r.choice(("", "", "0-3,8", "junk")),
                "gres": f"gpu:{kind}:{gpus}(S:0-1)" if kind else r.choice(("", "shard:4")),
                "gres_used": f"gpu:{kind}:{used_gpus}(IDX:{f'0-{used_gpus - 1}' if used_gpus else 'N/A'})" if kind else "",
                "tres": f"cpu={cpus},mem=500G" + (f",gres/gpu={gpus},gres/gpu:{kind}={gpus}" if kind else ""),
                "tres_used": f"cpu={used},mem=1G" + (f",gres/gpu={used_gpus},gres/gpu:{kind}={used_gpus}" if kind and used_gpus else ""),
                "reason": "", "reason_set_by_user": "", "reason_changed_at": value(0),
                "address": host, "boot_time": value(NOW - 86400), "reservation": "",
            })  # fmt: skip
        r.shuffle(nodes)
        jobs, now = [], NOW
        for i in range(r.choice((0, 1, 5, 40))):
            state = r.choice(STATES)
            on = r.sample(nodes, min(len(nodes), r.choice((1, 1, 1, 2)))) if nodes else []
            cpu, gpu, kind = (
                r.choice((1, 4, 7, 96)),
                r.choice((0, 0, 1, 2, 8)),
                r.choice([*types, ""]) if types else "",
            )
            pending, array = "PENDING" in state, r.random() < 0.25
            asked = f"cpu={cpu},mem={r.choice(('4G', '1.50T', '900M', '512', '0'))},node={max(len(on), 1)},billing={cpu}"
            asked += (f",gres/gpu={gpu}" + (f",gres/gpu:{kind}={gpu}" if kind else "")) if gpu else ""
            spec = r.choice(("0-3", "1-100:7%4", "5,9,12-14", "0-9,...", "7")) if array and pending else ""
            jobs.append({
                "job_id": 100 + r.randint(0, 9) * 100 + i, "name": r.choice(NAMES), "user_name": r.choice(users), "account": r.choice(("lab", "lab-sub", "")),
                "partition": ",".join(r.sample(groups, r.randint(1, min(3, len(groups))))), "qos": r.choice([*qos, ""]), "job_state": state,
                "state_reason": r.choice(REASONS), "state_description": r.choice(("", "", "Reserved for maintenance, 유지 보수", "QOS x limit\nreached")),
                "nodes": "" if pending else ",".join(n["name"] for n in on), "node_count": value(max(len(on), 1)), "cpus": value(cpu),
                "tres_req_str": asked, "tres_alloc_str": "" if pending else asked, "tres_per_node": "",
                "array_job_id": value(100 + i if array else 0), "array_task_id": value(r.randint(0, 5)) if array and not pending else UNSET,
                "array_task_string": spec, "het_job_id": value(0), "het_job_offset": value(0),
                "time_limit": r.choice((value(60), value(4320), value(0), ENDLESS, UNSET)),
                "start_time": value(r.choice((0, now - 5000, now - 400000, now + 7200))), "submit_time": value(now - 9999),
                "priority": value(r.choice((0, 1, 500, 500, 4294901760))), "tasks": value(r.choice((1, 1, 3))), "cpus_per_task": value(r.choice((1, 2, 5))),
                "cpus_per_tres": r.choice(("", "", "gpu:3", "gres/gpu:12", "gpu:x")), "memory_per_cpu": value(9280), "licenses": "",
                "job_resources": r.choice((None, {"nodes": {"allocation": [{"name": n["name"], "cpus": {"count": cpu}} for n in on]}})),
                "gres_detail": [], "end_time": value(0), "suspend_time": value(0), "admin_comment": "",
            })  # fmt: skip
            # One that names several QoS, and an array whose list is longer than a label.
            if pending and i % 5 == 0:
                jobs[-1]["qos"] = ",".join(qos[:2]) or jobs[-1]["qos"]
            if spec and i % 3 == 0:
                jobs[-1]["array_task_string"] = ",".join(str(n) for n in range(1, 90 + i, 2)) + "%2"
        parts = [{
            "name": g, "partition": {"state": r.choice((["UP"], ["UP"], ["UP"], ["INACTIVE"], ["DRAIN"], ["DOWN"]))}, "nodes": {"configured": ""},
            "qos": {"allowed": "", "assigned": ""}, "maximums": {"time": value(60)}, "flags": r.choice(([], [], ["DEFAULT"], ["HIDDEN"])),
            "groups": {"allowed": r.choice(("", "", "ALL", "nobody-has-this"))},
        } for g in groups if r.random() < 0.9]  # fmt: skip

        def limits():
            total = [
                {"type": "gres", "name": f"gpu:{t}", "count": r.choice((0, 2, 8))}
                for t in types
                if r.random() < 0.6
            ]
            total += [{"type": "gres", "name": "gpu", "count": 12}] if r.random() < 0.2 else []
            return {"max": {"tres": {"total": total}}}

        qoses = [
            {
                "name": q,
                "description": q,
                "priority": value(r.choice((0, 0, 10, 100))),
                "preempt": {},
                "flags": [],
                "limits": limits(),
            }
            for q in qos
        ]
        chain = [("root", ""), ("lab", "root"), ("lab-sub", "lab"), ("other", "root")]
        assoc = [{"cluster": "made", "account": a, "parent_account": p, "user": "", "qos": r.sample(qos, r.randint(0, len(qos))), "default": {},
                  "is_default": False} for a, p in chain]  # fmt: skip
        assoc += [{"cluster": r.choice(("made", "made", "old")), "account": r.choice(chain)[0], "parent_account": "", "user": u, "qos": qos, "default": {},
                   "is_default": True} for u in users]  # fmt: skip
        select = r.choice(
            (
                ["CR_CORE_MEMORY"],
                ["CR_CORE_MEMORY", "CR_ONE_TASK_PER_CORE"],
                ["CR_CPU"],
                [],
                "CR_Socket",
                ["CR_CORE_DEFAULT_DIST_BLOCK"],
            )
        )
        meta = {"slurm": {"release": "26.05.6", "cluster": "made"}}
        replies = {"nodes": {"nodes": nodes}, "partitions": {"partitions": parts}, "jobs": {"jobs": jobs}, "qos": {"qos": qoses},
                   "assoc": {"associations": assoc},
                   "config": {"slurm_conf": {"SelectTypeParameters": select, "PreemptType": "", "PreemptMode": []}}}  # fmt: skip
        for name, data in replies.items():
            (path / f"{name}.json").write_text(
                json.dumps({"meta": meta, "errors": [], **data}, ensure_ascii=seed % 2 == 0)
            )
        complete(path)

    return make


def clusters(path):
    """The busy cluster with three more in its accounting database: one that answers, one that
    does not, one no controller serves."""
    busy = busy_cluster()
    shutil.copytree(busy, path, dirs_exist_ok=True)
    here = json.loads((busy / "nodes.json").read_text())["meta"]["slurm"]["cluster"]
    served = {"host": "ctl", "port": 6817}
    listed = [(here, served), ("other", served), ("retired", {"host": "", "port": 0}), ("gone", served)]
    data = {"clusters": [{"name": n, "controller": c} for n, c in listed], "errors": [], "meta": {}}
    (path / "clusters.json").write_text(json.dumps(data))
    other = path / "clusters/other"
    shutil.copytree(REPLIES / "slurm-26.05", other)
    (path / "clusters/gone").mkdir()


def live_series(replies, seed):
    """What a monitoring stack says of the GPUs of the nodes in REPLIES."""
    r = random.Random(seed)
    nodes = json.loads((replies / "nodes.json").read_text())["nodes"]
    series = {q: [] for q in (*gpu_live.SERIES.values(), gpu_live.OUTSIDE)}
    figures = {"busy": (0, 0.004, 0.005, 0.42, 0.995, 1), "memory": (0, 5e8, 2.5e10, 7.7e10), "capacity": (0, 8.5e10, 2.4e10), "power": (0, 71.5, 402.123, 700),
               "temperature": (30, 61.5, 72, 83, 95), "slowdown": (87, 0, 90)}  # fmt: skip
    for node in nodes:
        for i in range(9):
            labels = {"host": node["name"], "device": f"nvidia{i}"}
            for name, query in gpu_live.SERIES.items():
                if r.random() < 0.85:
                    series[query].append(stub.sample(str(r.choice(figures[name])), **labels))
            for _ in range(r.choice((0, 0, 0, 1, 3))):
                who = {
                    "user": r.choice(("user1", "user2", "", "이영희")),
                    "process": r.choice(("python", "vllm serve", "", "a\x1b[31mb")),
                }
                series[gpu_live.OUTSIDE].append(
                    stub.sample(str(r.choice((1e6, 3.2e9, 3.2e9))), **labels, **who)
                )
    series[gpu_live.OUTSIDE] += [
        stub.sample("1", host="x"),
        stub.sample("nonsense", host="gpu1", device="nvidia0"),
        {"metric": {}},
    ]
    return series


def cases():
    busy, drained, recorded = busy_cluster(), drained_cluster(), REPLIES / "slurm-26.05"
    several = scene("several", clusters)
    out = []

    def add(name, args, replies=busy, files=None, **kw):
        env = {"FIXTURES": "{dir}/slurm", **kw.pop("env", {})}
        if replies == several:
            kw.setdefault("abrupt", "one of its clusters gives no answer")
        out.append(Case(name, "sq", tuple(args), env, {"slurm": replies, **(files or {})}, **kw))

    for args in (*ARGS, *ORDERS):
        said = " ".join(args) or "plain"
        add(f"busy {said}", args)
        add(f"recorded {said}", args, recorded)
        add(f"drained {said}", args, drained, env={"COLUMNS": "120"})
    for args in WRONG:
        add(f"refused {' '.join(args)}", args)

    def loads(data):
        for node, used in zip(data["nodes"], (0, 49, 50, 79, 80, 81, 100)):
            node["effective_cpus"], node["alloc_cpus"] = 100, used

    for seed in range(12):
        for args in ((), ("--json",), ("--color", "always"), *(((("--no-teams",), ("--no-users", "--ascii"), ("--no-queue", "--color", "always", "--theme", "latte"), ("-a",))) if not seed else ())):  # fmt: skip
            env = {"COLUMNS": str((150, 100, 70)[seed % 3])}
            add(f"teams by account {seed} {' '.join(args)}", args, team_cluster(seed), env=env)
    for term in ("xterm-16color", "xterm-256color"):
        add(f"teams by account on {term}", (), team_cluster(), tty=(140, 40), env={"TERM": term})
    placed = placed_cluster()
    for args in (
        (), ("--json",), ("-a",), ("-a", "--json"), ("--no-group",), ("--sort=user",), ("--start",), ("-p", "a10*", "--json"),
        ("--pool-order", "nodes", "--json"),
    ):  # fmt: skip
        add(f"jobs in their places {' '.join(args)}", args, placed)

    for args in ((), ("--json",), ("--wide",)):
        add(f"partitions that are a GPU type each {' '.join(args)}", args, typed_cluster())

    twins = twin_cluster()
    for args in (
        (), ("--json",), ("-a", "--split", "-W", "-d"), ("-p", "a30-1"), ("-p", "a30-1.cpu"), ("-N",), ("--pool-order", "nodes", "--json"),
    ):  # fmt: skip
        add(f"partitions with a twin {' '.join(args)}", args, twins)

    # The colours of a load at each level and to either side of it.
    add("loads at their levels", ("-N", "--color", "always"), scene("loads", edited(busy, nodes=loads)))
    for cols in (1, 10, 30, 45, 60, 72, 80, 90, 100, 110, 130, 160, 250):
        for args in ((), ("-a", "-W", "-d", "--split"), ("-G", "--start"), ("--bogus",)):
            add(f"{cols} columns {' '.join(args)}", args, env={"COLUMNS": str(cols)})
            add(f"recorded {cols} columns {' '.join(args)}", args, recorded, env={"COLUMNS": str(cols)})
    for name, env in {
        "C locale": {"LANG": "C"}, "LC_ALL over LANG": {"LC_ALL": "C", "LANG": "ko_KR.UTF-8"}, "no locale": {"LANG": None}, "Korean": {"LANG": "ko_KR.utf8", "LANGUAGE": "ko"},
        "no USER": {"USER": None}, "another USER": {"USER": "user2"}, "bad COLUMNS": {"COLUMNS": "wide"}, "COLUMNS 0": {"COLUMNS": "0"}, "COLUMNS -4": {"COLUMNS": "-4"},
        "options": {"SQ_OPTIONS": "--no-users -W"}, "quoted options": {"SQ_OPTIONS": "-n 'x y' --ascii"}, "broken options": {"SQ_OPTIONS": "-n 'x"},
        "escaped end": {"SQ_OPTIONS": "-n x\\"}, "wrong options": {"SQ_OPTIONS": "--nope"}, "theme": {"CLUSTER_THEME": "latte", "SQUEUE_THEME": "frappe"},
        "own theme": {"SQUEUE_THEME": "FRAPPE"}, "unknown theme": {"CLUSTER_THEME": "x'y\""}, "true colour": {"COLORTERM": "truecolor"},
        "sixteen": {"TERM": "xterm"}, "no colour": {"NO_COLOR": "1"}, "vt100": {"TERM": "vt100"}, "unknown terminal": {"TERM": "nosuch-term"},
        "bad timeout": {"CLUSTER_TOOLS_TIMEOUT": "soon"}, "timeout 0": {"CLUSTER_TOOLS_TIMEOUT": "0"}, "timeout 9": {"CLUSTER_TOOLS_TIMEOUT": " 9 "},
        "UTC": {"TZ": "UTC"}, "New York": {"TZ": "America/New_York"}, "failing": {"FAKE_FAIL": "slurm_load_jobs error: Unable to contact slurm controller"},
        "failing in lines": {"FAKE_FAIL": "\n first\rsecond\nthird"}, "failing in Korean": {"FAKE_FAIL": "제어기 응답 없음"}, "no Slurm share": {"CLUSTER_TOOLS_SLURM_SHARE": "{dir}/none.sock"},
        "a file for a share": {"CLUSTER_TOOLS_SLURM_SHARE": "{dir}/slurm/nodes.json"},
    }.items():  # fmt: skip
        for args in ((), ("--color", "always", "-a", "--start"), ("--json", "-m")):
            add(f"{name} {' '.join(args)}", args, env=env)
    # A service whose unit allows no socket of the host's own kind, where the share is there.
    for args in ((), ("--json", "-m")):
        add(f"no socket allowed {' '.join(args)}", args, env={"CLUSTER_TOOLS_SLURM_SHARE": "{dir}/slurm/nodes.json"}, host=["sockets\t97"])  # fmt: skip
    add("silent Slurm", (), env={"FAKE_SLURM_SLEEP": "3", "CLUSTER_TOOLS_TIMEOUT": "1"})
    add("silent Slurm --json", ("--json",), env={"FAKE_SLURM_SLEEP": "3", "CLUSTER_TOOLS_TIMEOUT": "1"})
    add("silent database", (), env={"FAKE_DBD_SLEEP": "3", "CLUSTER_TOOLS_TIMEOUT": "1"})
    for args in ((), ("--json",), ("--help",), ("-i", "2")):
        add(f"no Slurm client {' '.join(args)}", args, fakes="")
    broken_replies(add)
    site_cases(add, several, recorded)
    live_cases(add, busy, recorded, several)
    terminal_cases(add)
    for seed in range(120):
        r = random.Random(1000 + seed)
        replies = scene(f"made-{seed}", made_up(seed))
        for turn in range(4):
            args = tuple(
                a
                for one in r.sample(ARGS[5:], r.randint(0, 3))
                for a in one
                if a not in ("--json", "--completion", "bash") or turn == 3
            )
            args = (
                ("--json", "-a") if turn == 0 else ("-a", "-W", "-d", "-r", "--split") if turn == 1 else args
            )
            env = {
                "COLUMNS": str(r.choice((50, 80, 100, 140, 220))),
                "USER": r.choice(("user1", "user2", "김철수")),
            }
            add(f"made up {seed}.{turn} {' '.join(args)}", args, replies, env=env)
    return out


def broken_replies(add):
    """Replies cut short, of another shape, or with an error in them."""
    busy = TOP / "busy"

    def without(kind, field):
        def edit(data):
            for record in data[kind][1:]:
                record.pop(field, None)

        return edit

    def put(**fields):
        return lambda data: data.update(fields)

    def names(data):
        for job, name in zip(data["jobs"], NAMES):
            job["name"] = name

    whole = (busy / "nodes.json").read_text()
    edits = {
        "no JSON": {"nodes": "{not json"}, "an empty reply": {"nodes": ""}, "a list": {"nodes": "[]"}, "cut short": {"nodes": whole[: len(whole) // 2]},
        "more after it": {"jobs": '{"jobs": []} x'}, "a trailing comma": {"jobs": '{"jobs": [],}'}, "a control character": {"jobs": '{"jobs": "a\tb"}'},
        "a wrong escape": {"jobs": '{"jobs": "\\x"}'}, "a word": {"partitions": "nil"}, "no quotes": {"partitions": "{a: 1}"},
        "Korean before the mistake": {"partitions": '{"파티션": "가\n'}, "a wrong number": {"partitions": '{"a": 1.}'},
        "NaN": {"config": '{"slurm_conf": {"SelectTypeParameters": [], "PreemptType": NaN, "PreemptMode": Infinity}}'},
        "no nodes": {"nodes": put(nodes=[])}, "no jobs": {"jobs": put(jobs=[])}, "no partitions": {"partitions": put(partitions=[])},
        "nodes null": {"nodes": put(nodes=None)}, "nodes an object": {"nodes": put(nodes={})}, "a node no object": {"nodes": put(nodes=[1])},
        "an error": {"nodes": put(errors=[{"description": "Unable to contact", "error": "down"}])},
        "an error's code": {"jobs": put(errors=[{"error": "Invalid \x1b[31mjob"}])}, "an error of nothing": {"jobs": put(errors=[{}])},
        "a missing field": {"nodes": without("nodes", "tres")}, "missing fields": {"jobs": lambda d: [j.pop(f) for j in d["jobs"] for f in ("qos", "cpus")]},
        "a partition's missing field": {"partitions": without("partitions", "qos")}, "no meta": {"nodes": put(meta=None)}, "odd names": {"jobs": names},
        "no gres_used": {"nodes": without("nodes", "gres_used")}, "no qos": {"qos": "{"}, "no associations": {"assoc": "[]"},
        "no database": {"qos": None, "assoc": None}, "no config": {"config": None}, "no list of clusters": {"clusters": None},
        "a job's GRES beside its nodes": {"jobs": lambda d: d["jobs"][0].update(gres_detail=["gpu:a10:1(IDX:0)", "gpu:a10:1(IDX:1)"])},
        "big numbers": {"jobs": lambda d: d["jobs"][0].update(priority=value(2**40), cpus=value(2**33))},
        "a whole-number field plain": {"jobs": lambda d: [j.update(priority=7, time_limit=90) for j in d["jobs"]]},
        "a repeated key": {"config": '{"slurm_conf": {}, "slurm_conf": {"SelectTypeParameters": ["CR_CORE"], "PreemptType": "", "PreemptMode": []}}'},
        "all partitions inactive": {"partitions": lambda d: [p["partition"].update(state=["INACTIVE"]) for p in d["partitions"]]},
        "hidden partitions": {"partitions": lambda d: [p.update(flags=["HIDDEN"]) for p in d["partitions"][::2]]},
        "closed partitions": {"partitions": lambda d: [p.update(groups={"allowed": "nobody-has-this,neither"}) for p in d["partitions"][1:]]},
        "jobs hidden": {"jobs": lambda d: d.update(jobs=d["jobs"][:1])},
        "gres of two kinds": {"nodes": lambda d: [n.update(tres=n["tres"] + ",gres/shard=8", gres=n["gres"] + ",shard:8") for n in d["nodes"][:3]]},
    }  # fmt: skip
    for name, edit in edits.items():
        replies = scene(f"broken-{name.replace(' ', '-').replace(chr(39), '')}", edited(busy, **edit))
        for args in ((), ("--json",), ("-a", "-W", "-G", "-p", "a10*,debug")):
            gone = "a reply that is not there" if None in edit.values() else ""
            if name in (
                "a missing field",
                "missing fields",
                "a partition's missing field",
                "a node no object",
                "nodes an object",
                "nodes null",
            ):
                gone = "a reply without its fields"
            if name == "no meta":
                gone = "a cluster that says no name is taken for another of its list"
            add(f"{name}: {' '.join(args)}", args, replies, abrupt=gone)


def site_cases(add, several, recorded):
    """The site facts, the cluster's own defaults, the rules file and other clusters."""
    here = json.loads((several / "nodes.json").read_text())["meta"]["slurm"]["cluster"]

    def site(name, args, facts, replies=TOP / "busy", rules=None, **env):
        files = {"site.json": facts if isinstance(facts, str) else json.dumps(facts)}
        env = {"CLUSTER_TOOLS_SITE": "{dir}/site.json", **env}
        if rules is not None:
            files["rules.json"] = rules if isinstance(rules, str) else json.dumps(person.rules_file(rules))
            env["CLUSTER_TOOLS_USAGE_CONFIG"] = "{dir}/rules.json"
        add(f"site: {name} {' '.join(args)}", args, replies, files, env=env)

    own = {"queue": "mine", "users": False, "teams": False, "cpu_nodes": False, "view": "nodes"}
    for args in (
        (),
        ("-a",),
        ("--help",),
        ("-h",),
        ("-a", "--no-users"),
        ("--queue", "all"),
        ("--view", "grouped"),
        ("--teams", "-U"),
    ):
        site("own defaults", args, {"command_defaults": {"sq": own}, "title": "Lab cluster"})
    for wrong in ("everyone", True, 3, None, ["mine"], {"a": 1.5}):
        site(f"a default refused {wrong}", (), {"command_defaults": {"sq": {"queue": wrong, "users": "yes"}}})
    site("no JSON", (), "{")
    site("a list", (), "[1]")
    site("hosts in order", ("-N",), {"hosts": ["gpu8", "gpu3", "gpu10"], "title": "김 cluster"})
    site("hosts in order", ("--json",), {"hosts": ["gpu8", "gpu3", "gpu10"]})
    # The site's own order of its hosts says which node of a pool is the first.
    site(
        "jobs by the site's order of its nodes",
        ("--json",),
        {"hosts": ["gpu3", "gpu4", "gpu2"]},
        placed_cluster(),
    )
    placing = {"submit_policy": {"cpu_partitions": "cpu", "gpu_partitions": {"a10": ["a10-1", "a10-2"]}}}
    for args in (("-P",), ("--json",), ("-a",), ("--view", "nodes")):
        site("a partition of the jobs without GPUs", args, placing)
    site("pools by their nodes", ("-P",), {"hosts": ["gpu8", "gpu3", "gpu10"], "command_defaults": {"sq": {"pool_order": "nodes"}}})  # fmt: skip
    site("pools by their nodes", ("--json",), {"hosts": ["gpu8"], "command_defaults": {"sq": {"pool_order": "nodes"}}})  # fmt: skip
    kinds = {"gpu_order": ["a30", "2080_ti", "a10"], "pool_order": "nodes"}
    for args in (
        (),
        ("-P",),
        ("--json",),
        ("-a", "-P", "--split"),
        ("--view", "gpus"),
        ("-P", "--pool-order", "nodes"),
    ):
        site("GPU types in the site's own order", args, kinds)
    chosen = {"hosts": ["gpu8", "gpu6", "gpu1"], "pools": ["debug", "a30-2", "a10-1"]}
    ranks = {"qos_order": ["high_t2", "low", "high_t1"], "account_order": ["t2", "acct5", "t1"]}
    for args in ((), ("--json",), ("-P",), ("-u", "user1")):
        site("jobs of a node", args, chosen)
        site("jobs of a node, placed", args, chosen, replies=placed_cluster(), rules={"prometheus_url": "", **ranks})  # fmt: skip
        site("teams in the site's own order", (*args, "--color", "always"), {}, replies=team_cluster(), rules={"prometheus_url": "", "account_order": ["t2", "acct4", "t1"]})  # fmt: skip
    # Partitions the site renamed or merged, beside twins of theirs, and a name none has now.
    merged = {"partitions_renamed": {"a10-1": "a10-2", "a30-2": "a30-1", "debug": "gone", "x": "a10-2"}}
    for args in ((), ("--json",), ("-a",), ("-P",), ("-p", "a10-2"), ("-p", "a10-1"), ("-N",)):
        site("partitions renamed", args, merged)
        site("partitions renamed, with twins", args, merged, replies=twin_cluster())
    # Nodes that give a GPU unlike numbers of CPUs, which slurm.conf alone shows.
    conf = (
        "NodeName=DEFAULT DefCpuPerGPU=8\nNodeName=gpu[1-3] DefCpuPerGPU=16\nNodeName=gpu8 DefCpuPerGPU=4\n"
    )
    for args in ((), ("--json",), ("-a", "--no-group"), ("--start",)):
        files = {"site.json": json.dumps(merged), "slurm.conf": conf}
        env = {"CLUSTER_TOOLS_SITE": "{dir}/site.json", "SLURM_CONF": "{dir}/slurm.conf"}
        add(f"CPUs by the node {' '.join(args)}", args, sized_cluster(), files, env=env)
    mixed = mixed_cluster()
    for by in ("nodes", "gpus"):
        for args in ((), ("--json",), ("-a", "--split")):
            site(f"a pool without GPUs by {by}", (*args, "--pool-order", by), chosen, replies=mixed, rules={"prometheus_url": "", **ranks, "account_order": ["acct10", "acct5", "acct4"]})  # fmt: skip
    site("an order of pools refused", (), {"command_defaults": {"sq": {"pool_order": "names"}}})
    order = {
        "prometheus_url": "",
        "qos_order": ["low", "high_t3", "high_t1"],
        "account_order": ["acct5", "t1"],
    }
    for name, rules in {
        "an order": order, "an unknown key": {**order, "x": 1}, "retired keys": {**order, "submit_policy": {}, "qos_renamed": {"low": "high_t1"}, "_comment": "x"}, "no url": {"prometheus_url": None},
        "a wrong kind": {**order, "qos_order": "low"}, "a flag for a number": {**order, "warn_fraction": True}, "no JSON": "{",
    }.items():  # fmt: skip
        site(f"rules, {name}", (), {}, rules=rules)
        site(f"rules, {name}, recorded", ("--json",), {}, replies=recorded, rules=rules)
    listed = [
        {"name": "other", "prometheus_url": ""},
        {"name": "elsewhere"},
        {"name": here, "prometheus_url": ""},
    ]
    for args in (
        ("-a",),
        ("-a", "--json"),
        ("-a", "--color", "always", "--no-users"),
        ("-a", "--ascii", "-G"),
        ("--json",),
        (),
    ):
        add(f"several clusters {' '.join(args)}", args, several)
        site("several clusters in order", args, {"clusters": listed}, replies=several)


def live_cases(add, busy, recorded, several):
    """The GPUs with the figures of a monitoring stack, and one that fails."""

    def live(name, args, url, replies=busy, **env):
        facts = {"site.json": json.dumps({"prometheus_url": url})}
        add(
            f"live: {name} {' '.join(args)}",
            args,
            replies,
            facts,
            env={"CLUSTER_TOOLS_SITE": "{dir}/site.json", **env},
        )

    for replies, name in ((busy, "busy"), (recorded, "recorded")):
        for seed in range(3):
            url = stub.url(f"{name}{seed}", series=live_series(replies, seed))
            for args in (
                ("-G",),
                ("-G", "--no-queue", "--color", "always"),
                ("--json",),
                ("-G", "--ascii", "-d"),
            ):
                for cols in (60, 90, 120, 160, 220):
                    live(f"{name} {seed} at {cols}", args, url, replies, COLUMNS=str(cols))
    answers = {
        "a refusal": {"status": 400, "body": '{"status": "error", "error": "parse error: x"}'}, "a refusal in words": {"status": 502, "body": "bad gateway"},
        "not found": {"status": 404, "body": ""}, "an error of 200": {"body": '{"status": "error", "error": "too many\\nseries"}'}, "a text": {"body": "OK then"},
        "broken JSON": {"body": '{"status": '}, "cut short": {"body": '{"status": "success"', "short": 50}, "no series": {"series": {}}, "slow": {"delay": 7, "series": {}},
    }  # fmt: skip
    for name, answer in answers.items():
        live(name, ("-G",), stub.url(name.replace(" ", "-"), **answer))
        live(name, ("--json", "-u", "user1"), stub.url(name.replace(" ", "-"), **answer))
    live("nobody there", ("-G",), "http://127.0.0.1:9/x")
    live("no such host", ("-G",), "http://no-such-host.invalid:9090")
    listed = [{"name": "other", "prometheus_url": "http://127.0.0.1:9/other"}]
    facts = {"site.json": json.dumps({"prometheus_url": "http://127.0.0.1:9/here", "clusters": listed})}
    for args in (("-a", "-G", "--ascii"), ("-a", "--json")):
        add(
            f"live: of each cluster {' '.join(args)}",
            args,
            several,
            facts,
            env={"CLUSTER_TOOLS_SITE": "{dir}/site.json"},
        )


def terminal_cases(add):
    """On a terminal: its width and colours, and the view kept up to date."""
    for term in (
        "xterm-256color",
        "xterm",
        "linux",
        "screen",
        "tmux-256color",
        "vt100",
        "dumb",
        "nosuch-term",
        "xterm-direct",
        "",
        "../x",
    ):
        add(f"terminal {term}", (), tty=(110, 40), env={"TERM": term})
    add("terminal, no TERM", (), tty=(110, 40), env={"TERM": None})
    add("terminal, true colour", ("-a",), tty=(90, 40), env={"COLORTERM": "24bit"})
    add("terminal, NO_COLOR", (), tty=(90, 40), env={"NO_COLOR": "x"})
    add("terminal, wide", ("--wide",), tty=(90, 40))
    add("terminal, refused", ("--bogus",), tty=(64, 40))
    redraw = r"q to stop"
    keys = [
        ("quit", (120, 200), [(redraw, "q")]), ("paged", (100, 12), [(redraw, " "), (redraw, "\x1b[6~"), (redraw, "k"), (redraw, "G"), (redraw, "g"), (redraw, "\x1b[Bq")]),
        ("ended by Ctrl-C", (100, 20), [(redraw, "\x03")]), ("ended from outside", (100, 20), [(redraw, SIGTERM)]), ("hung up", (100, 20), [(redraw, 1)]),
        ("drawn again", (100, 20), [(redraw, "x"), (redraw, "q")]),
    ]  # fmt: skip
    for name, size, typed in keys:
        add(f"watch, {name}", ("-i", "2"), tty=size, keys=tuple(typed))
    add("watch, Slurm fails", ("-i", "2"), tty=(100, 20), keys=((redraw, "q"),), env={"FAKE_FAIL": "down"})
    add("watch, no client", ("-i", "2"), tty=(100, 20), fakes="")
    add(
        "watch to a pipe",
        ("-i", "2", "-P", "--no-queue"),
        signal=(r"(?s)Ctrl-C to stop.*Ctrl-C to stop", SIGINT),
    )
    add(
        "watch to a pipe, Slurm fails",
        ("-i", "2"),
        signal=(r"next try in 4s", SIGINT),
        env={"FAKE_FAIL": "down"},
    )


# Where the proof breaks the Python: (module, what stands there once, what is put instead).
FEWER = (53, 49, "jobs have one order: by no priority, no GPU of theirs and no choice of a site")
BREAKS = [
    ("sq", '(self.qos, j["qos"].split(","))', '(self.qos, [j["qos"]])'),
    ("slurm", 'tasks[:LABEL_TASKS].rpartition(",")[0] + ",..."', 'tasks[:LABEL_TASKS] + "..."'),
    ("slurm", "if len(tasks) > LABEL_TASKS:", "if len(pending) > LABEL_TASKS:"),
    ("quota", 'teams = [r for r in rows if r["team"] in names]', "teams = rows"),
    ("sq", "with_nodes and (again or own != set()", "with_nodes and (True or own != set()"),
    ("sq", "plain, again=True)", "plain)"),
    ("sq", 'return max(0, n["gres_total"] - n["gres_used"]) if n["open"] else 0', 'return max(0, n["gres_total"] - n["gres_used"])'),
    ("sq", "(-u[\"gres\"], -len(u[\"nodes\"]), -u[\"cpu\"], -u[\"pending\"], u[\"user\"])", "(-u[\"gres\"], -len(u[\"nodes\"]), u[\"cpu\"], -u[\"pending\"], u[\"user\"])"),
    ("sq", "occ = max(occ, 1000 * n[\"gres_used\"] // n[\"gres_total\"])", "occ = 1000 * n[\"gres_used\"] // n[\"gres_total\"]"),
    ("pools", "return (spans, bool(found), min(((0, host(h))", "return (spans, bool(found), max(((0, host(h))"),
    ("sq", "pool_order=args.pool_order", 'pool_order="gpus"'),
    ("pools", "return (spans, bool(found), min(((0, host(h))", "return (False, bool(found), min(((0, host(h))"),
    ("pools", "return (spans, bool(found), min(((0, host(h))", "return (spans, False, min(((0, host(h))"),
    ("pools", "return (spans, bool(found), min(map(vocab.gpu_rank", "return (False, bool(found), min(map(vocab.gpu_rank"),
    ("pools", "return (spans, bool(found), min(map(vocab.gpu_rank", "return (spans, not found, min(map(vocab.gpu_rank"),
    ("vocab", "return (not gpu_type, place, *gpu_rank(gpu_type))", "return gpu_rank(gpu_type)"),
    ("sq", 'j["partitions"].sort(key=lambda p: rank.get(p, len(rank)))', "pass"),
    # Each part of how a partition's twin stands under its name.
    ("sq", 'by_name[host]["cpu_room"] = min(by_name[host]["cpu_room"], limit)', 'by_name[host]["cpu_room"] = limit'),
    ("slurm", 'for node in hostnames(twin["nodes"]):', 'for node in hostnames(twin["nodes"])[:1]:'),
    ("slurm", 'list(dict.fromkeys(own_partition(p, renamed) for p in n["partitions"] or []))', 'n["partitions"]'),
    ("slurm", "data[\"partitions\"] = [p for p in records if p not in twins and p not in gone]", "data[\"partitions\"] = [p for p in records if p not in twins]"),
    ("slurm", 'return ",".join(dict.fromkeys(renamed.get(n, n) for n in names))', 'return ",".join(dict.fromkeys(names))'),
    ("slurm", "return min(each), max(each)", "return min(each), min(each)"),
    ("slurm", 'each = [n.get("def_cpu_per_gpu") or noted for n in on if holds(n)]', 'each = [n.get("def_cpu_per_gpu") or noted for n in on]'),
    ("slurm", '"cpu_jobs": [*(most.get("cpu_jobs") or []), limit]}', '"cpu_jobs": [limit]}'),
    # Each part of what places a job in the list.
    ("sq", "return rank.get(partition, len(rank))", "return rank.get(partition, 0)"),
    ("order", "return min(map(place, partitions)", "return max(map(place, partitions)"),
    ("order", "place), not hosts, host(first)", "place), bool(hosts), host(first)"),
    ("order", "host(first), _qos(qos), user,", "host(first), user,"),
    ("order", "_qos(qos), user, natural(id))", "_qos(qos), natural(id))"),
    ("order", "first = min(hosts, key=host, default=\"\")", "first = max(hosts, key=host, default=\"\")"),
    ("order", "not hosts, host(first), _qos", "not hosts, _qos"),
    ("order", "user, natural(id))", "user)"),
    ("sq", "sorted(families[name], key=each.index)", "families[name]"),
    ("quota", "sorted(set(self._top.values()), key=order.account)", "sorted(set(self._top.values()))"),
    ("sq", "if not sort and not group:", "if not sort:"),
    ("sq", "MAX_BACKOFF = 60", "MAX_BACKOFF = 3"),
    ("sq", "return OK if model[\"nodes\"] else UNKNOWN", "return OK"),
    ("sq", 'return "crit" if margin <= TEMP_CRIT', 'return "crit" if margin < TEMP_CRIT - 1'),
    ("render", 'w += 2 if unicodedata.east_asian_width(c) in ("W", "F") else 1', "w += 1"),
    ("render", 'text = f"{n:.3g}"', 'text = f"{n:.4g}"'),
    ("render", "if pct >= 80:", "if pct > 80:"),
    ("render", 'return value\n        return "".join(c if c.isprintable() else " " if c.isspace() else "?" for c in value)', "return value\n        return value"),
    ("cli", "raise SystemExit(0)\n        missing = [", "raise SystemExit(1)\n        missing = ["),
    ("slurm", "int(m.group(3) or 1) or 1", "1"),
    ("slurm", "cpus = max(cpus, tasks * -(-per_task // threads) * threads)", "cpus = max(cpus, tasks * per_task)"),
    ("slurm", 'cmd = (cmd[0], f"--clusters={cluster}", *cmd[1:])', 'cmd = (cmd[0], *cmd[1:], f"--clusters={cluster}")'),
    ("vocab", 'for flag in ("COMPLETING", "CONFIGURING"):', 'for flag in ("CONFIGURING",):'),
    ("vocab", '"over",\n        (\n            "*PerJob*",', '"over",\n        ('),
    # What makes an account a team, whose its jobs and people are, and how a team is drawn.
    ("quota", "self._top[account] = above[-1]", "self._top[account] = above[0]"),
    ("quota", "if counted and self._parent[account]:", "if counted:"),
    ("quota", "max(found, key=len), name[len(max(found, key=len))", "min(found, key=len), name[len(min(found, key=len))"),
    ("quota", "and len(name) > len(q) + 1]", "]"),
    ("quota", "if account in self._top else self.of(user)", "if account in self._top else []"),
    ("quota", "several = len(tiers) > 1", "several = True"),
    ("quota", "self._parent[account] = a.get", "self._parent[account] = \"\" and a.get"),
    ("quota", "(order.qos(k[1]), order.account(k[0]))", "(order.account(k[0]), order.qos(k[1]))"),
    ("quota", 'if r["team"] in mine else ""', 'if mine else ""'),
    ("quota", "bar = bar - 1 if bar > BAR_MIN else 0", "bar = bar - 1"),
    ("quota", 'names.index(name)) if name in names else "text"', 'names.index(name)) if name in names else "sub"'),
    ("sq", 'if not (with_teams and model["team_names"]):', "if not with_teams:"),
    ("sq", 'in ([], [j["partition"]]) for j in jobs)', "in ([],) for j in jobs)"),
    # Each part of how a table takes the width there is.
    ("render", "WRAP_MIN, WORD_MAX, TALL = 8, 20, 3", "WRAP_MIN, WORD_MAX, TALL = 8, 20, 2"),
    ("render", "for n in range(len(self.drop) + 2):", "for n in range(len(self.drop) + 1):"),
    ("render", 'h.partition("(")[0]', "h"),
    ("render", 'r[4] if tail else "")', "r[4])"),
    ("gpu_live", 'g["outside"].sort(key=lambda p: (-p["bytes"], p["user"], p["process"]))', "pass"),
    ("live", '"page down": rows', '"page down": rows - 1'),
    ("site", "return (0, order.index(name), []) if name in order else", "return (0, 0, []) if name in order else"),
]  # fmt: skip
