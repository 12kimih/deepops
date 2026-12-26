"""The idle GPU rule (usage_report parse_jobs, collect_gpus, analyze, idle_for, idle_now): which jobs
are due their cancel. Its edges are the cases: what is not known of a GPU counts for its job."""

import json
import random

import stub
from judge import NOW, Case
from records import JOB

H = 3600
WINDOW = 6 * H
REACH = 7 * H
SITE = json.dumps({"hosts": ["n9", "n2", "n10"]})


def value(number, infinite=False):
    return {"set": number is not None, "infinite": infinite, "number": number or 0}


def job(n, user="ann", state=("RUNNING",), nodes="n1", gres=("gpu:h100:1(IDX:0)",), ran=20 * H, **more):
    """A record as `scontrol --json` gives it, started RAN seconds ago."""
    return {
        **JOB,
        "job_id": n,
        "job_state": list(state),
        "user_name": user,
        "nodes": nodes,
        "gres_detail": list(gres),
        "partition": "gpu",
        "qos": "high",
        "start_time": value(NOW - ran if ran is not None else None),
        "suspend_time": value(0),
        "array_job_id": value(0),
        "array_task_id": value(None),
        "het_job_id": value(0),
        "tres_req_str": "cpu=8,mem=64G,node=1,billing=8,gres/gpu=1",
        **more,
    }


def mapped(expression):
    """The query of a measure, by the GPU's number in Slurm."""
    return (
        f"max by (host, gpu) ({expression}) * on (host, gpu) group_left (device) "
        "host_gpu:dcgm_slurm_device:info"
    )


def measures(window=WINDOW, reach=REACH, threshold="0"):
    used = "max by (host, gpu) (DCGM_FI_DEV_GPU_UTIL_RATIO)"
    return {
        "minutes": f"count_over_time(({used})[{window}s:1m])",
        "highest": f"100 * max_over_time(DCGM_FI_DEV_GPU_UTIL_RATIO[{window}s])",
        "healthy": f"count_over_time((host_gpu:fault:bool == 0)[{window}s:1m])",
        "fault": f"max_over_time(host_gpu:fault:bool[{window}s])",
        "recent": "100 * avg_over_time(DCGM_FI_DEV_GPU_UTIL_RATIO[10m])",
        "memory": "DCGM_FI_DEV_FB_USED_BYTES / 2^30",
        "known": f"count_over_time(({used})[{reach}s:1m])",
        "busy": f"time() - max_over_time(timestamp({used} > {threshold})[{reach}s:1m])",
    }


def gpu(**figures):
    """What Prometheus holds of a GPU nobody used, with FIGURES otherwise (None: no series)."""
    usual = {"minutes": "360", "highest": "0", "healthy": "360", "fault": "0", "recent": "0", "memory": "0.5", "known": "420"}  # fmt: skip
    return {**usual, **figures}


_names = iter(range(10**9))


def series_of(gpus, labels=None, extra=None, **asked):
    """What a Prometheus that has GPUS ({"n1 0": gpu()}) answers."""
    queries = measures(**asked)
    series = {mapped(expression): [] for expression in queries.values()}
    for place, figures in gpus.items():
        host, index = place.rsplit(" ", 1)
        for name, figure in figures.items():
            if figure is not None:
                known = labels(host, index) if labels else {"host": host, "device": f"nvidia{index}"}
                series[mapped(queries[name])].append(stub.sample(figure, gpu="7", **known))
    return {**series, **(extra or {})}


def prometheus(*args, **kw):
    return stub.url(f"idle-{next(_names)}", series=series_of(*args, **kw))


def cases():
    out = []

    def add(name, *calls, **kw):
        lines = "".join(json.dumps(call, ensure_ascii=False) + "\n" for call in calls)
        out.append(Case(name, "idle", stdin=lines, driver="ct-usage", files={"site.json": SITE},
                        env={"CLUSTER_TOOLS_SITE": "{dir}/site.json"}, **kw))  # fmt: skip

    def hourly(name, jobs, gpus, now=NOW, window=WINDOW, threshold=0, reach=REACH, over="0", abrupt="", **kw):
        url = prometheus(gpus, window=window, reach=reach, threshold=over, **kw)
        add(f"judged: {name}", ["idle", {"jobs": jobs}, now, url, window, threshold, reach], abrupt=abrupt)

    one = {"n1 0": gpu()}
    hourly("a job leaving its GPU idle", [job(1)], one)
    hourly("no jobs", [], one)
    hourly("nothing measured at all", [job(1)], {})
    # What is not known of a GPU is no idleness.
    for name, figures in {
        "no samples": {"minutes": None}, "just enough samples": {"minutes": "324"}, "one sample short": {"minutes": "323"}, "no use known": {"highest": None},
        "no health known": {"healthy": None}, "just enough health": {"healthy": "324"}, "health known too late": {"healthy": "323"}, "a fault in the window": {"fault": "1"}, "a fault nobody records": {"fault": None},
        "a fault of no number": {"fault": "NaN"}, "a use of no number": {"highest": "NaN"}, "a use without end": {"highest": "+Inf"}, "a use of minus nothing": {"highest": "-0"}, "a little use": {"highest": "0.4"}, "a use in powers": {"highest": "4e-1"},
        "no figure of now": {"recent": None, "memory": None}, "no use of now": {"recent": None}, "used only now": {"highest": "0", "recent": "97.25"},
        "a minute known less": {"known": "378"}, "too little known before": {"known": "377"}, "nothing known before": {"known": None},
        "busy an hour before": {"busy": "25000"}, "busy within the window": {"busy": "300"}, "busy a part of a second ago": {"busy": "21700.75"}, "busy after now": {"busy": "-5"}, "a last use of no number": {"busy": "NaN"},
    }.items():  # fmt: skip
        hourly(name, [job(1)], {"n1 0": gpu(**figures)})
        hourly(f"{name}, beside a busy one", [job(1, gres=("gpu:h100:2(IDX:0-1)",))],
               {"n1 0": gpu(**figures), "n1 1": gpu(highest="93.5", recent="80")})  # fmt: skip
        hourly(f"{name}, beside an idle one", [job(1, gres=("gpu:h100:2(IDX:0-1)",))],
               {"n1 0": gpu(**figures), "n1 1": gpu(busy="22000")})  # fmt: skip
    # When a job could first have used its GPUs.
    for ran in (0, 1, WINDOW - 1, WINDOW, WINDOW + 1, REACH, REACH + 1, -60, None, 400 * 86400):
        hourly(f"a job started {ran} s ago", [job(1, ran=ran)], one)
    for ago in (0, 1, 60, WINDOW - 1, WINDOW, WINDOW + 1, REACH - 1, 20 * H, 30 * H, -60):
        resumed = {"suspend_time": value(NOW - ago), "pre_sus_time": value(H)}
        hourly(f"a job resumed {ago} s ago", [job(1, **resumed)], one)
    hourly("a job Slurm says nothing of a resume of", [{k: v for k, v in job(1).items() if k not in ("suspend_time", "pre_sus_time")}], one,
           abrupt="a job without its fields")  # fmt: skip
    hourly("a job with an unset resume", [job(1, suspend_time=value(None))], one)
    hourly("a clock between two seconds", [job(1, ran=WINDOW), job(2, ran=WINDOW - 1)], one, now=NOW + 0.75)
    hourly("a clock just before the hour is full", [job(1, ran=WINDOW)], one, now=NOW - 0.25)
    for state in (("SUSPENDED",), ("RUNNING", "COMPLETING"), ("COMPLETING",), ("COMPLETING", "RUNNING"), ("CONFIGURING",), ("RUNNING", "CONFIGURING"), ("running",), ("STOPPED",), ("CANCELLED", "COMPLETING"),
                  ("COMPLETED",), ("PENDING",), ("PENDING", "REQUEUED"), ("NODE_FAIL",), ("RESIZING",), ("STAGE_OUT",), ()):  # fmt: skip
        hourly(f"a job in state {'+'.join(state)}", [job(1, state=state)], one)
    # Which GPU is whose.
    idle_two = {"n1 0": gpu(), "n1 1": gpu(), "n2 0": gpu(), "n10 3": gpu(highest="55"), "n9 12": gpu(), "n9 2": gpu()}  # fmt: skip
    for name, record in {
        "two nodes": job(1, nodes="n[1-2]", gres=("gpu:h100:2(IDX:0-1)", "gpu:h100:1(IDX:0)")), "a node without a GPU of it": job(1, nodes="n[1-2]", gres=("gpu:0(IDX:N/A)", "gpu:h100:1(IDX:0)")),
        "nodes in the site's order": job(1, nodes="n[1-2,9-10]", gres=("gpu:a:1(IDX:0)", "gpu:b:1(IDX:0)", "gpu:a100:2(IDX:2,12)", "gpu:h100:1(IDX:3)")), "details that do not fit the nodes": job(1, nodes="n[1-2]"),
        "no details": job(1, gres=()), "a GPU twice": job(1, gres=("gpu:h100:1(IDX:0),gpu:h100:1(IDX:0)",)), "no type": job(1, gres=("gpu:1(IDX:0)",)), "a GPU nobody measures": job(1, gres=("gpu:h100:2(IDX:0,5)",)),
        "another GPU than the idle one": job(1, gres=("gpu:h100:1(IDX:5)",)), "other resources": job(1, gres=("gpu:h100:1(IDX:0),shard:4(IDX:0),nvme:1(IDX:1)",)), "a job without a node": job(1, nodes=""),
        "an array's task": job(12, array_job_id=value(10), array_task_id=value(0)), "a name of Korean": job(1, user="김", partition="가", qos=""), "no partition said": job(1, partition="", qos=""),
    }.items():  # fmt: skip
        hourly(name, [record], idle_two)
    hourly("each job by its own GPUs", [job(1), job(2, "bob", gres=("gpu:h100:1(IDX:1)",)), job(3, nodes="n10", gres=("gpu:h100:1(IDX:3)",)), job(4, ran=60, nodes="n2")], idle_two)  # fmt: skip
    hourly("two jobs of one GPU", [job(1), job(2, "bob", ran=WINDOW + 5)], one)
    # The names Prometheus gives a GPU.
    for name, labels in {
        "a device of another kind": lambda h, i: {"host": h, "device": f"card{i}"}, "no device": lambda h, i: {"host": h}, "a device without a number": lambda h, i: {"host": h, "device": "nvidia"},
        "a device with more after its number": lambda h, i: {"host": h, "device": f"nvidia{i}p1"}, "a device with a newline": lambda h, i: {"host": h, "device": f"nvidia{i}\n"}, "a number with noughts": lambda h, i: {"host": h, "device": f"nvidia00{i}"},
        "a number in other digits": lambda h, i: {"host": h, "device": "nvidia٠"}, "an instance alone": lambda h, i: {"instance": f"{h}:9400", "device": f"nvidia{i}"}, "an instance without a port": lambda h, i: {"instance": h, "device": f"nvidia{i}"},
        "an empty host": lambda h, i: {"host": "", "instance": f"{h}:9400", "device": f"nvidia{i}"}, "nobody's": lambda h, i: {"device": f"nvidia{i}"}, "another host": lambda h, i: {"host": f"{h}.x", "device": f"nvidia{i}"},
    }.items():  # fmt: skip
        hourly(f"GPUs named by {name}", [job(1)], one, labels=labels)
    for threshold, over in ((5, "0.05"), (0.5, "0.005"), (12.3456789, "0.123457"), (100, "1"), (0.00001, "1e-07"), (-1, "-0.01")):  # fmt: skip
        gpus = {f"n1 {i}": gpu(highest=str(highest), busy="24000") for i, highest in enumerate((0, 0.5, 5, 5.0000001, 12.4, 100))}  # fmt: skip
        hourly(f"a threshold of {threshold}", [job(i + 1, gres=(f"gpu:h100:1(IDX:{i})",)) for i in range(6)], gpus, threshold=threshold, over=over)  # fmt: skip
    for window, reach in ((36, 3636), (59, 3659), (60, 3660), (119, 3719), (H, 2 * H), (WINDOW, WINDOW), (WINDOW, H), (90 * 60, 9000)):  # fmt: skip
        for minutes in ("0", "1", "2", "54", "81", "360"):
            hourly(f"a window of {window} s, {reach} back, {minutes} samples", [job(1)], {"n1 0": gpu(minutes=minutes, healthy=minutes, known=minutes)}, window=window, reach=reach)  # fmt: skip
    # What Prometheus may answer.
    broken = {"refused": {"status": 422, "body": '{"status": "error", "error": "parse error"}'}, "an error": {"status": 500, "body": "oops"}, "no JSON": {"body": '{"status"'}, "words": {"body": "Prometheus is starting"},
              "cut short": {"body": '{"status": "success"}', "short": 50}, "a failure told": {"body": '{"status": "error", "error": "too many samples"}'}}  # fmt: skip
    for name, answer in broken.items():
        url = stub.url(f"idle-{next(_names)}", **answer)
        add(f"Prometheus answers {name}", ["idle", {"jobs": [job(1)]}, NOW, url, WINDOW, 0, REACH], ["gpus", url, WINDOW], ["idle_now", url, WINDOW, 0])  # fmt: skip
    for window in (WINDOW, H, 30):
        add(f"the figures over {window} s", ["gpus", prometheus({**idle_two, "n3 1": gpu(minutes="50"), "가 0": gpu(memory="79.123456789")}, window=window), window])  # fmt: skip
    waiting(add)
    elsewhere(add)
    for hours in (6, 0.5, 1.1, 0.35, 12, 1e6, 0.0001, 1234567.8):
        add(f"the words of {hours} hours", *(["rule", hours, t, lang] for t in (0, 5, 0.25, 12.3456789, 0.0) for lang in ("ko", "en")))  # fmt: skip
    for seed in range(120):
        made_up(add, seed, random.Random(seed))
    return out


def waiting(add):
    """The jobs that wait, by person."""
    pending = {"state": ("PENDING",), "ran": None, "nodes": "", "gres": ()}
    records = {
        "one": [job(1, **pending, state_reason="Priority", submit_time=value(NOW - 600))],
        "several, of two people": [
            job(1, **pending, state_reason="Priority", submit_time=value(NOW - 600)),
            job(2, **pending, state_reason="Resources", submit_time=value(NOW - 60)),
            job(3, "bob", **pending),
            job(4, **pending, state_reason="", submit_time=value(None)),
            job(5, **pending, state_reason=None, submit_time=value(0)),
            job(6, **pending, state_reason="Priority", submit_time=value(NOW + 60)),
        ],
        "an array": [
            job(
                1,
                **pending,
                array_job_id=value(1),
                array_task_string="0-9%2",
                tres_req_str="cpu=1,gres/gpu=2,gres/gpu:a10=2",
            )
        ],  # fmt: skip
        "of no GPU": [job(1, **pending, tres_req_str="cpu=1")],
        "a job held": [job(1, **pending, state_reason="JobHeldAdmin", hold=True, priority=value(0))],
        "beside running ones": [job(1), job(2, **pending, state_reason="None")],
    }
    for name, jobs in records.items():
        add(f"waiting: {name}", ["jobs", {"jobs": jobs}, NOW], ["jobs", {"jobs": jobs}, NOW + 0.5])
    add("waiting: nothing", ["jobs", {"jobs": []}, NOW], ["jobs", {"jobs": []}, 0])


def elsewhere(add):
    """The jobs idle on a cluster known by its series alone."""
    held = "max by (job_id, node, gpu) (slurm_gpu_allocated)"
    gpus = {"n1 0": gpu(), "n1 1": gpu(highest="40"), "n2 0": gpu(minutes="10")}

    def allocated(*rows):
        return [stub.sample("1", job_id=j, node=n, gpu=g) for j, n, g in rows]

    now = (("10", "n1", "0"), ("9", "n1", "1"), ("9", "n1", "0"), ("8", "n2", "0"), ("7", "n1", "1"), ("100", "n1", "0"))  # fmt: skip
    for name, rows, before in (
        ("some", now, ("10", "9", "8", "7", "100")), ("one started since", now, ("9", "8")), ("none then", now, ()), ("none now", (), ("9",)), ("all gone since", now[:1], ("5",)),
    ):  # fmt: skip
        extra = {held: allocated(*rows), f"max by (job_id) (slurm_gpu_allocated offset {WINDOW}s)": [stub.sample("1", job_id=j) for j in before]}  # fmt: skip
        url = prometheus(gpus, extra=extra)
        add(f"elsewhere: {name}", ["idle_now", url, WINDOW, 0], ["idle_now", url, WINDOW, 40])


def made_up(add, seed, r):
    hosts = ["n1", "n2", "n9", "n10", "가1"]
    window = r.choice((H, WINDOW, 2 * H))
    reach, full = window + H, window // 60
    threshold, over = r.choice(((0, "0"), (5, "0.05"), (1, "0.01")))
    gpus = {}
    for host in hosts:
        for index in range(4):
            enough = r.choice((full, full, full, int(0.9 * full), int(0.9 * full) - 1, 3))
            gpus[f"{host} {index}"] = gpu(
                minutes=str(enough), healthy=str(r.choice((full, full, full, enough, 1))), fault=r.choice(("0", "0", "0", "0", "1", None)), known=str(r.choice((full + 60, full + 60, full))),
                highest=r.choice(("0", "0", "0", "0.7", "3", "5", "88", None)), recent=r.choice(("0", "0.1", "33.3333333333", "99", None)), memory=r.choice(("0", "1.25", "78.90123", None)), busy=r.choice((None, None, str(r.uniform(0, reach)))),
            )  # fmt: skip
    jobs = []
    for n in range(r.randint(1, 25)):
        on = sorted(r.sample(hosts, r.choice((1, 1, 1, 2, 3))))
        detail = [f"gpu:{r.choice(('h100', 'a100', 'rtx_8000'))}:2(IDX:{r.choice(('0-1', '2-3', '0,3', '1', '0-3'))})" for _ in on]  # fmt: skip
        ran = r.choice((r.randint(0, 3 * window), window, window - 1, window + 1))
        resumed = r.choice((0, 0, 0, 0, NOW - r.randint(0, 2 * window), NOW - window, NOW - window + 1))
        state = r.choice((("RUNNING",), ("RUNNING",), ("RUNNING",), ("RUNNING",), ("SUSPENDED",), ("RUNNING", "COMPLETING"), ("PENDING",), ("FAILED",)))  # fmt: skip
        jobs.append(job(n + 1, r.choice(("ann", "bob", "김")), state, ",".join(on), detail, ran, suspend_time=value(resumed), submit_time=value(NOW - r.randint(1, 10**6))))  # fmt: skip
    url = prometheus(gpus, window=window, reach=reach, threshold=over)
    now = NOW + r.choice((0, 0, 0.5))
    add(f"made up {seed}", ["idle", {"jobs": jobs}, now, url, window, threshold, reach], ["jobs", {"jobs": jobs}, now])  # fmt: skip


BREAKS = [
    ("usage_report", "SEEN = 0.9", "SEEN = 0.89"),
    ("usage_report", ">= SEEN * max(window // 60, 1)\n", "> SEEN * max(window // 60, 1)\n"),
    ("usage_report", ">= SEEN * max(window // 60, 1)\n", ">= SEEN * (window // 60)\n"),
    ("usage_report", "min(minutes.get(g, 0), healthy.get(g, 0))", "minutes.get(g, 0)"),
    ("usage_report", "min(minutes.get(g, 0), healthy.get(g, 0))", "healthy.get(g, 0)"),
    ("usage_report", "            and fault.get(g) == 0\n", ""),
    ("usage_report", "and fault.get(g) == 0\n", "and not fault.get(g)\n"),
    ("usage_report", "            and g in recent\n", ""),
    ("usage_report", '"run": [start, resumed]', '"run": [start, 0]'),
    ("usage_report", '"run": [start, resumed]', '"run": [now, resumed]'),
    ("usage_report", "and awake(j) >= window and", "and awake(j) > window and"),
    ("usage_report", "and awake(j) >= window and", 'and j["runtime"] >= window and'),
    ("usage_report", 'j["idle"] = j["running"] and', 'j["idle"] ='),
    ("usage_report", "if v <= threshold)", "if v < threshold or not v)"),
    ("usage_report", "and bool(j[\"idle_on\"])", "and len(j[\"idle_on\"]) == len(j[\"gpus\"])"),
    ("usage_report", "min(busy.get(g, reach), awake(j))", "busy.get(g, reach)"),
    ("usage_report", "min(busy.get(g, reach), awake(j))", 'min(busy.get(g, reach), j["runtime"])'),
    ("usage_report", "min(busy.get(g, reach), awake(j))", "min(busy.get(g, window), awake(j))"),
    ("usage_report", "if g in known else window", "if True else window"),
    ("usage_report", "if n >= SEEN * (reach // 60)}", "if n >= SEEN * (window // 60)}"),
    ("usage_report", '"running": "RUNNING" in state', '"running": state[0] == "RUNNING"'),
    ("usage_report", "resumed = num(job.get(\"suspend_time\")) or 0", "resumed = 0"),
    ("usage_report", "max(0, now - max(start, resumed))", "now - max(start, resumed)"),
    ("usage_report", "key=lambda g: (order.host(g[0]), g[1])", "key=lambda g: g"),
    ("usage_report", 're.fullmatch(r"nvidia(\\d+)", m.get("device", ""))', 're.match(r"nvidia(\\d+)", m.get("device", ""))'),
    ("usage_report", 'm.get("host") or m.get("instance", "").rsplit(":", 1)[0]', 'm.get("host", "")'),
    ("usage_report", "for i, gpus in held.items() if i in whole", "for i, gpus in held.items()"),
    ("usage_report", "sum(recent) / len(recent) if recent", "sum(recent) if recent"),
    ("usage_report", 'entry["reasons"][job.get("state_reason") or "None"] += tasks', 'entry["reasons"][job.get("state_reason") or "None"] += 1'),
    ("usage_report", '+ 3600\n', '+ 1800\n'),
    ("slurm", "if details and len(details) != len(hosts):", "if False:"),
]  # fmt: skip
