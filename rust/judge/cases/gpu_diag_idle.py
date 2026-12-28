"""gpu_diag_idle over a Slurm that each case writes down, and over a made-up one that lives on
between the looks (SIM): jobs end early or late, nodes are drained, boot and are reserved by
others, a hold over a job that runs on is refused, and the diagnosis passes, fails or breaks."""

import json
import random

from judge import HOLDS, NOW, Case, held_by_another

HOUR, DAY = 3600, 86400
MASKS = (HOLDS,)
FIELDS = {"partitions": ["p"], "cpus": 8, "alloc_cpus": 0, "effective_cpus": 8, "real_memory": 1000, "alloc_memory": 0, "specialized_memory": 0, "threads": 1,
          "res_cores_per_gpu": 0, "gpu_spec": "", "tres": "", "tres_used": "", "reason_changed_at": 0, "address": ""}  # fmt: skip
JOB = {"name": "j", "user_name": "user1", "account": "a", "partition": "p", "qos": "q", "state_reason": "", "state_description": "", "node_count": 1, "cpus": 1, "tres_req_str": "", "tres_alloc_str": "", "tres_per_node": "",
       "array_job_id": 0, "array_task_id": 0, "array_task_string": "", "het_job_id": 0, "het_job_offset": 0, "time_limit": 60, "start_time": 0, "submit_time": 0, "priority": 1, "tasks": 1, "cpus_per_task": 1, "cpus_per_tres": "", "memory_per_cpu": 0,
       "licenses": "", "job_resources": None, "suspend_time": 0, "admin_comment": ""}  # fmt: skip


def number(value):
    """VALUE as Slurm writes a number, None for one that is not set and inf for no end."""
    return {"set": value is not None and value != float("inf"), "infinite": value == float("inf"), "number": int(value) if value not in (None, float("inf")) else 0}  # fmt: skip


def config(**over):
    return {"level": 2, "timeouts": {"2": 1200, "3": 5000}, "period_days": 7, "reserved_nodes": 1, "overdue_days": 28, "hostengine": "", "program": "dcgmi", "drain_on_failure": True, "reservation_prefix": "gpu-diag", "textfile_dir": "prom",
            "textfile": "diag.prom", "metrics_file": "kept/diag.prom", "state_file": "state/state.json", "raw_dir": "raw", **over}  # fmt: skip


def node(name, *flags, gres="gpu:a10:4(S:0-1)", reason="", reservation="", boot=NOW - 90 * DAY):
    return {"name": name, "state": list(flags) or ["IDLE"], "gres": gres, "reason": reason, "reason_set_by_user": "", "reservation": reservation, "boot_time": number(boot), **FIELDS}  # fmt: skip


def job(number_, nodes, end=NOW + HOUR, state="RUNNING"):
    return {**JOB, "job_id": number_, "nodes": nodes, "end_time": number(end), "job_state": [state]}


def hold(name, start, end=None, nodes=None):
    """A reservation of the program's own for a node, or another one."""
    return {"name": name, "node_list": nodes or name.removeprefix("gpu-diag-"), "start_time": number(start), "end_time": number(end or start + 60 * HOUR)}  # fmt: skip


def slurm(kind, records):
    return json.dumps(
        {kind: records, "errors": [], "meta": {"slurm": {"release": "26.05.6", "cluster": "c"}}}
    )


def diag(*tests, **more):
    """What `dcgmi diag -j` prints: each test's name with the statuses of its results."""
    tests = [
        {"name": name, "results": [{"entity_id": i, "status": s} for i, s in enumerate(said)]}
        for name, *said in tests
    ]
    return json.dumps(
        {"DCGM Diagnostic": {"test_categories": [{"category": "Hardware", "tests": tests}], **more}}
    )


PASS = diag(("software", "Pass"), ("pcie", "Pass", "Skip"))
FAIL = diag(("memory", "Pass", "Fail"), ("pcie", "Pass"), ("diagnostic", "Fail"))
SCONTROL = """case "$*" in
*"show nodes "*) cat "again.json" 2>/dev/null || cat nodes.json ;;
*"show nodes") cat nodes.json ;;
*"show reservations") cat reservations.json ;;
*"show jobs") cat jobs.json ;;
*) echo "$*" >>slurm; case "$1" in %s *) ;; esac ;;
esac
"""
SRUN = "echo \"srun $*\" >>slurm; cat <<'END'\n%s\nEND\nexit %d\n"
RUN = ("run", "config.json")


def srun(said, status=0, error=""):
    return (f"printf '%s\\n' {error!r} >&2\n" if error else "") + SRUN % (said, status)


def kept(nodes=None, seen=None, reserved=None, looked=NOW - 300):
    return {"looked": looked, "seen": seen or {}, "reserved": reserved or {}, "nodes": nodes or {}}


def record(ago, result="pass", failed=(), drained=False, attempted=None, **more):
    return {"result": result, "failed": list(failed), "why": "", "drained": drained, "attempted": NOW - ((ago or 0) if attempted is None else attempted), "diagnosed": NOW - ago if ago is not None else 0, **more}  # fmt: skip


SIM = r"""
import json, os, sys
now = int(open("now").read())
w = json.load(open("world.json"))
def save(): json.dump(w, open("world.json", "w"))
num = lambda v: {"set": v is not None, "infinite": v is None, "number": v or 0}
def when(text):
    if text == "now": return now
    import datetime
    return int(datetime.datetime.fromisoformat(text).timestamp())
def on(n): return [j for j in w["jobs"] if j["node"] == n and j["start"] <= now < j["ends"]]
# A hold nobody used for a quarter of an hour goes, as PURGE_COMP has it.
w["holds"] = [h for h in w["holds"] if now < h["end"] and not (h["start"] + 900 <= now and h["name"].startswith("gpu-diag-"))]
a = sys.argv[1:]
if a[0] == "srun":
    n = next(x for x in a if x.startswith("--nodelist=")).split("=")[1]
    if on(n): print("a job was on the node", file=sys.stderr); sys.exit(66)
    open("now", "w").write(str(now + w["takes"]))
    said = w["said"].pop(0) if w["said"] else "pass"
    save(); sys.stdout.write(w["texts"][said][0]); sys.exit(w["texts"][said][1])
if "show" in a:
    kind = next(x for x in a if x in ("nodes", "jobs", "reservations"))
    if kind == "jobs": out = [{**w["job"], "job_id": i, "nodes": j["node"], "end_time": num(j["limit"]), "job_state": ["RUNNING"]} for i, j in enumerate(w["jobs"]) if j["start"] <= now < j["ends"]]
    elif kind == "reservations": out = [{"name": h["name"], "node_list": h["node"], "start_time": num(h["start"]), "end_time": num(h["end"])} for h in w["holds"]]
    else:
        out = []
        for n, d in w["nodes"].items():
            held = [h for h in w["holds"] if h["node"] == n and h["start"] <= now]
            state = (["MIXED"] if on(n) else ["IDLE"]) + (["RESERVED", "MAINTENANCE"] if held else []) + (["DRAIN"] if d["reason"] else []) + d["flags"]
            out.append({**w["node"], "name": n, "state": state, "gres": d["gres"], "reason": d["reason"], "reservation": held[0]["name"] if held else "", "boot_time": num(d["boot"])})
        if a[-1] != "nodes": out = [n for n in out if n["name"] == a[-1]]
    json.dump({kind: out, "errors": [], "meta": {"slurm": {"release": "x", "cluster": "c"}}}, sys.stdout); sys.exit()
open("slurm", "a").write(f"{now} {' '.join(a)}\n")
f = dict(x.split("=", 1) for x in a if "=" in x)
def no(why): print(why, file=sys.stderr); sys.exit(1)
busy = lambda n, start: any(j["limit"] is None or j["limit"] > start for j in on(n))
if a[0] == "create":
    if busy(f["Nodes"], when(f["StartTime"])): no("Error creating the reservation: Requested nodes are busy")
    start = when(f["StartTime"]); w["holds"].append({"name": f["ReservationName"], "node": f["Nodes"], "start": start, "end": start + 60 * int(f["Duration"])})
elif a[0] == "delete": w["holds"] = [h for h in w["holds"] if h["name"] != f["ReservationName"]]
elif "ReservationName" in f:
    h = next(h for h in w["holds"] if h["name"] == f["ReservationName"]); start = when(f["StartTime"])
    if busy(h["node"], start): no("slurm_update error: Requested nodes are busy")
    h["end"] += start - h["start"]; h["start"] = start
elif f.get("state") == "drain": w["nodes"][f["nodename"]]["reason"] = f["reason"]
save()
"""
LOOKS = (
    'for look in looks/*; do . "$look"; echo "== ${look##*/} at $(<now)"; "$@" $more; echo "status $?"; done'
)


def cases():
    out = []

    def add(
        name,
        nodes=None,
        jobs=(),
        holds=(),
        state=None,
        args=RUN,
        cfg=None,
        said=(PASS,),
        refuse="",
        files=None,
        **kw,
    ):
        cfg = config() if cfg is None else cfg
        made = {"config.json": cfg if isinstance(cfg, str) else json.dumps(cfg), "nodes.json": slurm("nodes", nodes if nodes is not None else [node("gpu1"), node("gpu2")]), "jobs.json": slurm("jobs", list(jobs)),
                "reservations.json": slurm("reservations", list(holds)), "replies/scontrol": SCONTROL % refuse}  # fmt: skip
        for i, text in enumerate(said, 1):
            made[f"replies/srun.{i}"] = (
                text if text.startswith(("echo", "printf", "exec", "kill")) else srun(text)
            )
        if state is not None:
            made["state/state.json"] = state if isinstance(state, (str, bytes)) else json.dumps(state)
        out.append(Case(name, "gpu_diag_idle", args, files={k: v for k, v in {**made, **(files or {})}.items() if v is not None}, **{"fakes": "operations", "masks": MASKS, **kw}))  # fmt: skip

    fresh = kept(
        {"gpu1": record(DAY), "gpu2": record(2 * DAY)}, {"gpu1": NOW - 9 * DAY, "gpu2": NOW - 9 * DAY}
    )
    add("the first look, all idle")
    add("nobody due", state=fresh)
    add("the one that waited longest", state=kept({"gpu1": record(9 * DAY), "gpu2": record(10 * DAY)}))
    add("no nodes with GPUs", [node("cpu1", gres=""), node("cpu2", gres="shard:3")])
    add("GPUs of two types", [node("gpu1", gres="gpu:h100:2(S:0),gpu:a10:4,shard:8")])
    ranked = {"files": {"site.json": json.dumps({"hosts": ["gpu10", "gpu9", "gpu1"], "gpu_order": ["h100", "a10"]})}, "env": {"CLUSTER_TOOLS_SITE": "{dir}/site.json"}}  # fmt: skip
    several = [node(f"gpu{i}") for i in (9, 1, 10, 2)]
    for name, how in {"by their numbers": {}, "by the site's list": ranked}.items():
        add(f"GPUs of two types, {name}", [node("gpu1", gres="gpu:a10:4,gpu:h100:2,gpu:x:1")], **how)
        add(f"several idle, {name}", several, **how)
        add(f"several idle, {name}, one that waited longer", several, state=kept({"gpu2": record(9 * DAY), "gpu9": record(10 * DAY), "gpu1": record(10 * DAY), "gpu10": record(10 * DAY)}), **how)  # fmt: skip
        busy = [node(f"gpu{i}", "MIXED") for i in (9, 1, 10, 2)]
        until = [job(i, f"gpu{i}", NOW + 5 * HOUR) for i in (1, 2, 9, 10)]
        add(f"several busy, {name}", busy, until, cfg=config(reserved_nodes=2), **how)
        holds = [hold(f"gpu-diag-gpu{i}", NOW + 9 * HOUR) for i in (1, 2, 9, 10)]
        add(f"several holds moved up, {name}", busy, until, holds, cfg=config(reserved_nodes=4), **how)
    broken = {"files": {"site.json": "{"}, "env": {"CLUSTER_TOOLS_SITE": "{dir}/site.json"}}
    for name, nodes in {"no GPUs": [node("cpu1", gres="")], "one idle": [node("gpu1")], "one busy": [node("gpu1", "MIXED")]}.items():  # fmt: skip
        add(f"broken site facts, {name}", nodes, [job(1, "gpu1")], **broken)
        add(f"broken site facts, {name}, asked for", nodes, [job(1, "gpu1")], args=(*RUN, "--node", "gpu1"), **broken)  # fmt: skip
    add("GPUs of no type", [node("gpu1", gres="gpu:8")])
    for ago in (7 * DAY - 1, 7 * DAY, 7 * DAY + 1):
        add(f"diagnosed {ago} s ago", [node("gpu1")], state=kept({"gpu1": record(ago)}))
    for ago in (DAY - 1, DAY):
        add(
            f"tried in vain {ago} s ago",
            [node("gpu1")],
            state=kept({"gpu1": record(30 * DAY, "error", attempted=ago)}),
        )
        add(
            f"tried in vain {ago} s ago, booted since",
            [node("gpu1", boot=NOW - 60)],
            state=kept({"gpu1": record(30 * DAY, "error", attempted=ago)}),
        )
    add("booted since its diagnosis", [node("gpu1", boot=NOW - DAY)], state=kept({"gpu1": record(2 * DAY)}))
    add(
        "back from its drain",
        [node("gpu1")],
        state=kept({"gpu1": record(DAY, "fail", ["memory"], drained=True)}),
    )
    add("a boot never said", [node("gpu1", boot=None)], state=kept({"gpu1": record(DAY)}))
    for flags in (("IDLE", "PLANNED"), ("IDLE", "DRAIN"), ("DOWN",), ("IDLE", "REBOOT_REQUESTED"), ("IDLE", "POWERING_UP"), ("IDLE", "POWERED_DOWN"), ("IDLE", "RESERVED"), ("IDLE", "MAINTENANCE", "RESERVED"), ("IDLE", "COMPLETING"), ("MIXED",), ("ALLOCATED",), ("IDLE", "NOT_RESPONDING"), ("UNKNOWN",)):  # fmt: skip
        add(f"a node {'+'.join(flags)}", [node("gpu1", *flags)], [job(1, "gpu1")])
        add(f"a node {'+'.join(flags)}, asked for", [node("gpu1", *flags, reason="점검" if "DRAIN" in flags else "")], [job(1, "gpu1")], args=(*RUN, "--node", "gpu1"))  # fmt: skip
        add(
            f"a node {'+'.join(flags)}, held",
            [node("gpu1", *flags, reservation="gpu-diag-gpu1")],
            [job(1, "gpu1")],
            [hold("gpu-diag-gpu1", NOW - 60)],
        )

    # Busy nodes.
    two = [node("gpu1", "MIXED"), node("gpu2", "ALLOCATED")]
    ends = [
        job(1, "gpu1", NOW + 9 * HOUR),
        job(2, "gpu[1-2]", NOW + 5 * HOUR),
        job(3, "gpu2", NOW + 6 * HOUR),
        job(4, "gpu2", NOW + 90 * HOUR, "PENDING"),
        job(5, "gpu2", NOW + 90 * HOUR, "COMPLETED"),
    ]
    add("busy nodes", two, ends)
    add(
        "busy nodes, one that waited longer",
        two,
        ends,
        state=kept({"gpu2": record(8 * DAY)}, {"gpu1": NOW - 30 * DAY}),
    )
    add("busy nodes, none to be reserved", two, ends, cfg=config(reserved_nodes=0))
    add("busy nodes, both to be reserved", two, ends, cfg=config(reserved_nodes=5))
    add(
        "busy nodes, none to be reserved, one asked for",
        two,
        ends,
        cfg=config(reserved_nodes=0),
        args=(*RUN, "--node", "gpu1"),
    )
    add("busy nodes, one asked for that is not due", two, ends, state=fresh, args=(*RUN, "--node", "gpu1"))
    endless = [job(1, "gpu1", float("inf")), job(2, "gpu2", None)]
    add("jobs without an end", two, endless)
    add("jobs without an end, asked for", two, endless, args=(*RUN, "--node", "gpu1"))
    add("a job past its end", two, [job(1, "gpu1", NOW - 60), job(2, "gpu2", NOW)])
    add("a busy node with no job on record", two)
    add(
        "Slurm refuses the hold",
        two,
        ends,
        refuse="create) echo 'Error creating the reservation: Requested nodes are busy' >&2; exit 1 ;;",
    )
    add(
        "Slurm refuses the first hold of idle ones",
        refuse="create) [ -e once ] || { : >once; echo no >&2; exit 1; } ;;",
    )
    add("an end on another day", two, [job(1, "gpu1", NOW + 30 * HOUR), job(2, "gpu2", NOW + 40 * HOUR)])
    others = [hold("maint", NOW + 5 * HOUR, NOW + 7 * HOUR, "gpu[1-2]")]
    add("another's reservation in the way", two, ends, others)
    add(
        "another's reservation in the way, asked for",
        two,
        ends,
        [*others, hold("b", NOW, None, "gpu1")],
        args=(*RUN, "--node", "gpu1"),
    )
    add(
        "another's reservation after it",
        two,
        ends,
        [hold("maint", NOW + 6 * HOUR + 55 * 60 + 300, None, "gpu2")],
    )
    add(
        "another's reservation that touches it",
        two,
        ends,
        [hold("maint", NOW + 6 * HOUR + 59 * 60 + 60, None, "gpu2")],
    )
    add(
        "another's reservation over an idle one",
        holds=[hold("maint", NOW + 60, None, "gpu1"), hold("past", NOW - 9 * HOUR, NOW - 60, "gpu2")],
    )
    add(
        "another's reservation without an end",
        holds=[{**hold("maint", NOW + 60, None, "gpu1"), "end_time": number(None)}],
    )

    # Holds of earlier looks.
    own = [hold("gpu-diag-gpu1", NOW + 9 * HOUR)]
    add("a hold not begun, its jobs as before", two, ends, own)
    add("a hold moved up", two, [job(1, "gpu1", NOW + 2 * HOUR)], own)
    add(
        "a hold moved up, refused",
        two,
        [job(1, "gpu1", NOW + 2 * HOUR)],
        own,
        refuse="update) echo busy >&2; exit 1 ;;",
    )
    add("a hold whose node is empty now", [node("gpu1")], (), own)
    add(
        "a hold whose node is empty now, refused",
        [node("gpu1")],
        (),
        own,
        refuse="update) echo busy >&2; exit 1 ;;",
    )
    add("a hold whose jobs run longer now", two, [job(1, "gpu1", NOW + 20 * HOUR)], own)
    add("a hold of a node nobody has jobs of", two, (), own)
    began = [hold("gpu-diag-gpu1", NOW - 300)]
    held = node("gpu1", "IDLE", "RESERVED", "MAINTENANCE", reservation="gpu-diag-gpu1")
    add("a hold that began, empty", [held, node("gpu2")], (), began)
    add(
        "a hold that began, still busy",
        [node("gpu1", "MIXED", "RESERVED", "MAINTENANCE", reservation="gpu-diag-gpu1"), node("gpu2")],
        [job(1, "gpu1", NOW - 5)],
        began,
    )
    add(
        "a hold of a node drained since",
        [node("gpu1", "IDLE", "DRAIN", reason="disk"), node("gpu2", "MIXED")],
        [job(1, "gpu2")],
        own,
    )
    add(
        "a hold of a node drained since, not let go",
        [node("gpu1", "IDLE", "DRAIN", reason="disk")],
        (),
        own,
        refuse="delete) echo no >&2; exit 1 ;;",
    )
    add("a hold another reservation overlaps", two, ends, [*own, hold("maint", NOW + 9 * HOUR, None, "gpu1")])
    add("a hold of a node not looked at", two, ends, own, args=(*RUN, "--node", "gpu2"))
    add(
        "a hold of the monthly update",
        [node("gpu1", "IDLE", "RESERVED", reservation="gpu-diag-update-gpu1")],
        (),
        [hold("gpu-diag-update-gpu1", NOW - 5, None, "gpu1")],
    )

    # The diagnosis.
    one = [node("gpu1")]
    broken = "echo 'srun: error: gpu1: task 0: Killed' >&2; echo 'srun: last' >&2; exit 137\n"
    said = {
        "fails twice": (FAIL, FAIL), "fails, then passes": (FAIL, PASS), "fails, then cannot run": (FAIL, broken), "fails otherwise": (FAIL, diag(("nvbandwidth", "Fail"))), "cannot run": (broken,), "says nothing": ("exec true\n",),
        "is killed": ("kill -KILL $$\n",), "says no JSON": ("printf 'Error: unable to connect\\n'\n",), "says JSON after words": ("echo 'Successfully ran'; " + srun(PASS),), "says more after it": (srun(PASS) .replace("END\nexit", "more\nEND\nexit"),),
        "says no tests": ('{"DCGM Diagnostic": {}}',), "says tests of nothing": (diag(),), "says a runtime error": (diag(("pcie", "Fail"), runtime_error="Error: host engine\nnot running"),), "says a runtime error that is empty": (diag(("pcie", "Pass"), runtime_error=""),),
        "says a warning": (diag(("pcie", "Warn", "Pass"), ("b", "it's", None, 3)),), "passes with an exit": (srun(PASS, 1),), "fails with an exit": (srun(FAIL, 226), srun(FAIL, 226)), "passes with words": (srun(PASS, 0, "srun: job 5 queued"),), "cannot run, in words": (srun("{", 1, "one\ntwo"),),
        "says it in its summary": ('{"tests": [{"name": "a", "test_summary": {"status": "Fail"}}, {"name": 5, "results": null}, {"results": []}, "x"], "more": [[{"tests": {"name": "no"}}]]}',) * 2,
        "says it in Korean": ('{"tests": [{"name": "메모리", "results": [{"status": "Fail"}, {}, 5]}]}',) * 2, "hangs": ("exec sleep 30\n",),
    }  # fmt: skip
    for name, texts in said.items():
        slow = {"cfg": config(timeouts={"2": -119})} if name == "hangs" else {}
        add(f"the diagnosis {name}", one, said=texts, **slow)
        add(
            f"the diagnosis {name}, after one before",
            one,
            said=texts,
            state=kept({"gpu1": record(9 * DAY, more="kept?")}),
            **(slow or {"cfg": config(drain_on_failure=False)}),
        )
    ctrl_c, stopped = "kill -INT $PPID; exec sleep 5\n", "Ctrl-C ends it"
    add("Ctrl-C in the diagnosis", one, said=(ctrl_c,), abrupt=stopped)
    add("Ctrl-C in the second run", one, said=(FAIL, ctrl_c), abrupt=stopped)
    add("Ctrl-C as it is freed", one, refuse="delete) kill -INT $PPID; exec sleep 5 ;;", abrupt=stopped)
    add(
        "Ctrl-C as it is drained",
        one,
        said=(FAIL, FAIL),
        refuse="update) kill -INT $PPID; exec sleep 5 ;;",
        abrupt=stopped,
    )
    twice = (FAIL, FAIL)
    add(
        "failed, and somebody drained it meanwhile",
        one,
        said=twice,
        files={"again.json": slurm("nodes", [node("gpu1", "IDLE", "DRAIN", reason="a person's")])},
    )
    add(
        "failed, with a reason of its own",
        one,
        said=twice,
        files={"again.json": slurm("nodes", [node("gpu1", reason="gpu-diag: memory")])},
    )
    add("failed, and Slurm forgot it", one, said=twice, files={"again.json": slurm("nodes", [node("gpu10")])})
    add("failed, and Slurm does not answer", one, said=twice, files={"again.json": "{"})
    add(
        "failed, and Slurm refuses the drain",
        one,
        said=twice,
        refuse="update) echo 'Invalid user id' >&2; exit 1 ;;",
    )
    add("the hold stays", one, refuse="delete) echo 'Reservation is in use' >&2; exit 1 ;;")
    add(
        "another level, engine and program",
        one,
        cfg=config(level=3, hostengine="unix:///run/x.sock", program="/usr/local/bin/dcgm-diag"),
    )
    add("a time in text", one, cfg=config(timeouts={"2": "61"}))
    add("a time with a fraction", one, cfg=config(timeouts={"2": 61.9}))

    # The state, and what it cannot write.
    add("a damaged state and no node to take", two, [job(1, "gpu1"), job(2, "gpu2")], cfg=config(reserved_nodes=0), state="{")  # fmt: skip
    for name, state in {
        "damaged": "{", "a list": "[]", "empty": "{}", "of before": {"nodes": {"gpu1": {"result": "pass", "diagnosed": NOW - 5}}}, "of keys nobody reads": {**fresh, "x": 1}, "of nodes gone": kept({"old": record(5), "gpu1": record(9 * DAY)}, {"old": 5, "gpu1": 7}, {"old": 9}),
        "with fractions": kept({"gpu1": {**record(9 * DAY), "diagnosed": NOW - 8 * DAY + 0.5}}, {"gpu2": NOW - 0.5}, {"gpu1": NOW + 0.5}, NOW - 0.5), "of a result without a word": kept({"gpu1": {"diagnosed": NOW}, "gpu2": record(9 * DAY)}),
        "cut short": '{"looked": 1, "nod', "of nothing": "", "of zeros": "\0" * 64, "of null": "null", "of a number": "3", "of bytes": b'{"looked": "\xff"}', "with nodes in a list": '{"nodes": []}', "with nodes null": '{"nodes": null}',
        "of a time in words": '{"looked": "then"}', "of a time that is none": '{"looked": NaN, "seen": {"gpu1": Infinity, "gpu2": 7}}', "of a time that is true": '{"looked": true}', "of a node in a word": {"nodes": {"gpu1": "pass", "gpu2": record(DAY)}},
        "of a diagnosis in words": {"nodes": {"gpu1": {**record(DAY), "diagnosed": "then"}}}, "of an attempt null": {"nodes": {"gpu1": {**record(DAY), "attempted": None}}}, "of a failed test in digits": {"nodes": {"gpu1": {**record(DAY), "failed": [3]}}},
        "of failed tests null": {"nodes": {"gpu1": {**record(DAY), "failed": None}}}, "of a result in digits": {"nodes": {"gpu2": {"result": 1}, "gpu1": {"result": None}, "old": record(DAY)}}, "of a result nobody knows": {"nodes": {"gpu1": record(DAY, "maybe")}},
        "damaged in every part": {"looked": None, "seen": 3, "reserved": {"gpu1": "soon"}, "nodes": {"gpu2": []}}, "of reserved words": {"reserved": {"gpu2": None, "gpu1": "x"}, "nodes": {"gpu1": record(DAY)}},
    }.items():  # fmt: skip
        state = state if isinstance(state, (str, bytes)) else json.dumps(state)
        add(f"a state {name}", state=state)
        add(f"a dry run over a state {name}", state=state, args=(*RUN, "--dry-run"))
        add(
            f"publish a state {name}",
            state=state,
            args=("publish", "config.json"),
        )
    add("publish without a state", args=("publish", "config.json"))
    add(
        "publish with everything",
        state=kept(
            {
                "gpu1": record(DAY, "fail", ["memory", 'a"b'], True),
                "gpu2": record(None, "error"),
                "노드": record(3),
            },
            {"gpu1": 5, "gpu2": 6, "x": 7},
            {"gpu2": NOW + 60},
        ),
        args=("publish", "config.json"),
    )
    add("metrics nobody may write", files={"prom": "x"})
    add("no place for what was said", files={"raw": "x"})
    look = '/usr/bin/mkdir state; printf "%s" "$HELD" >state/state.json.look.lock; (exec 9<>state/state.json.look.lock; /usr/bin/flock 9; : >held; while [ ! -e over ]; do sleep 0.02; done) & while [ ! -e held ]; do sleep 0.02; done; "$@"; s=$?; : >over; wait; exit $s'
    add("another has the records for good", **held_by_another("state/state.json.lock", 10))
    for args in (RUN, (*RUN, "--node", "gpu1"), (*RUN, "--dry-run"), ("publish", "config.json")):
        add(
            f"another look is under way: {' '.join(args)}",
            args=args,
            through=("bash", "-c", look, "x"),
            env={"HELD": "`gpu-diag-idle`, PID 7, since 2026-12-26 07:00"},
        )

    # A dry run, the words and the config.
    for name, more in {"idle": {}, "busy": {"nodes": two, "jobs": ends}, "a hold to move": {"nodes": two, "jobs": [job(1, "gpu1", NOW + 2 * HOUR)], "holds": own}, "a hold to let go": {"nodes": [node("gpu1", "DOWN")], "holds": own}, "nobody due": {"state": fresh}}.items():  # fmt: skip
        add(f"a dry run: {name}", args=(*RUN, "--dry-run"), **more)
        add(f"a dry run of one node: {name}", args=("--dry-run", "--node=gpu1", *RUN), **more)
    add("a node nobody knows", args=(*RUN, "--node", "gpu9"))
    add("a node without GPUs", [node("cpu1", gres="")], args=(*RUN, "--node", "cpu1"))
    add("no Slurm client", fakes="")
    add("Slurm fails", files={"nodes.json": "{"})
    add("Slurm fails at the reservations", files={"reservations.json": "{"})
    add(
        "Slurm fails at the jobs",
        two,
        files={"jobs.json": '{"jobs": [{}]}'},
        abrupt="a job without its fields",
    )
    for args in (
        (),
        ("--help",),
        ("look", "config.json"),
        ("run",),
        (*RUN, "--node"),
        ("run", "none.json"),
        (*RUN, "--dry"),
    ):
        add(f"words: {' '.join(args) or 'none'}", args=args)
    for key in config():
        add(
            f"config: no {key}",
            args=("publish", "config.json"),
            cfg={k: v for k, v in config().items() if k != key},
        )
    for name, over in {"a level without a time": {"level": 4}, "level 0": {"level": 0, "timeouts": {"0": 5}}, "no period": {"period_days": 0}, "a period past the overdue": {"period_days": 28}, "a fraction of a day": {"period_days": 0.5, "overdue_days": 1.25}, "fewer than no nodes": {"reserved_nodes": -1},
                       "a retired key": {"budget_seconds": 5}, "a key nobody reads": {"x": 1}, "a wrong kind": {"hostengine": 5}}.items():  # fmt: skip
        add(f"config: {name}", args=("publish", "config.json"), cfg=config(**over))
    for seed in range(50):
        many_looks(add, seed)
    return sorted(out, key=lambda case: "hangs" in case.name)


def many_looks(add, seed):
    """A day or two of looks at nodes that live on."""
    r = random.Random(seed)
    names = [f"gpu{i}" for i in range(1, r.randint(2, 7))]
    begin = NOW - 3 * DAY
    jobs = []
    for n in names:
        t = begin - r.randint(0, 5) * HOUR
        while t < NOW + 3 * DAY:
            length = r.choice((HOUR, 5 * HOUR, 20 * HOUR, 48 * HOUR))
            lasts = int(length * r.choice((0.1, 0.5, 0.9, 1)))
            jobs.append(
                {"node": n, "start": t, "ends": t + lasts, "limit": None if r.random() < 0.05 else t + length}
            )
            t += lasts + r.choice((0, 0, 60, 600, 3 * HOUR, 12 * HOUR))
    nodes = {n: {"gres": r.choice(("gpu:a10:4", "gpu:h100:8(S:0-1)", "gpu:2")), "reason": r.choice(("", "", "", "", "a person's")), "flags": r.choice(([], [], [], [], ["REBOOT_ISSUED"])), "boot": begin - r.randint(0, 9) * DAY} for n in names}  # fmt: skip
    texts = {"pass": (PASS, 0), "fail": (FAIL, 0), "error": ("no", 3)}
    world = {"jobs": jobs, "nodes": nodes, "holds": [{"name": "maint", "node": r.choice(names), "start": NOW + r.randint(-9, 30) * HOUR, "end": NOW + 40 * HOUR}] if r.random() < 0.4 else [], "job": JOB, "node": {k: v for k, v in node("x").items() if k not in ("name", "state", "gres", "reason", "reservation", "boot_time")},
             "takes": r.choice((60, 900, 2400)), "said": [r.choice(("pass", "pass", "pass", "fail", "fail", "error")) for _ in range(20)], "texts": texts}  # fmt: skip
    now, looks = NOW, {}
    for i in range(24):
        now += r.choice((300, 300, 300, 600, HOUR, 4 * HOUR))
        # Somebody clears a drain, now and then.
        clear = (
            '/usr/bin/sed -i \'s/"reason": "gpu-diag[^"]*"/"reason": ""/\' world.json\n'
            if r.random() < 0.15
            else ""
        )
        looks[f"looks/{i:02}"] = (
            f"[ $(<now) -gt {now} ] || echo {now} >now\nmore='{'--node ' + r.choice(names) if r.random() < 0.1 else ''}'\n{clear}"
        )
    state = kept(
        {n: record(r.randint(1, 12) * DAY) for n in names if r.random() < 0.7}, {n: begin for n in names}
    )
    live = {
        "replies/scontrol": 'exec /usr/bin/python3 -I -B sim.py "$@"\n',
        "replies/srun": 'exec /usr/bin/python3 -I -B sim.py srun "$@"\n',
        "sim.py": SIM,
        "world.json": json.dumps(world),
        "now": str(NOW),
        **looks,
    }
    add(
        f"many looks, {seed}",
        state=state,
        cfg=config(reserved_nodes=r.randint(0, 3)),
        said=(),
        files=live,
        through=("bash", "-c", LOOKS, "x"),
        env={"JUDGE_NOW": "{dir}/now"},
    )


BREAKS = [
    ("gpu_diag_idle", 'diagnosed <= now - cfg["period_days"] * DAY', 'diagnosed < now - cfg["period_days"] * DAY'),
    ("gpu_diag_idle", "now - tried < RETRY and boot <= tried", "now - tried < RETRY"),
    ("gpu_diag_idle", "or boot > diagnosed", ""),
    ("gpu_diag_idle", 'or bool(record.get("drained"))', ""),
    ("gpu_diag_idle", 'r["start"] < end and start < r["end"]', 'r["start"] <= end and start < r["end"]'),
    ("gpu_diag_idle", "if other != own and name", "if name"),
    ("gpu_diag_idle", 'flags <= (FREE | RESERVED if ours else FREE)', "flags <= (FREE | RESERVED)"),
    ("gpu_diag_idle", '"POWERING_UP"))', '"POWERING"))'),
    ("gpu_diag_idle", "key=lambda g: order.gpu_type(g[0])", "key=lambda g: g[0]"),
    ("gpu_diag_idle", "key=lambda n: order.host(n[0])", "key=lambda n: n[0]"),
    ("gpu_diag_idle", "waiting_since(kept, n, now), order.host(n))", "waiting_since(kept, n, now), n)"),
    ("gpu_diag_idle", "key=lambda n: (last(n), order.host(n))", "key=lambda n: (last(n), n)"),
    ("gpu_diag_idle", "until[n] + waiting_since(kept, n, now)", "until[n]"),
    ("gpu_diag_idle", "if start == math.inf:\n", "if False:\n"),
    ("gpu_diag_idle", "            room -= 1\n", ""),
    ("gpu_diag_idle", 'max(cfg["reserved_nodes"], 1 if asked else 0)', 'cfg["reserved_nodes"]'),
    ("gpu_diag_idle", 'if hold["start"] > now and start < hold["start"] and', 'if hold["start"] > now and start != hold["start"] and'),
    ("gpu_diag_idle", 'if empty(node, own) and hold["start"] <= now:', "if empty(node, own):"),
    ("gpu_diag_idle", "                del booked[own]\n", "                pass\n"),
    ("gpu_diag_idle", '"pass": "flaky"', '"pass": "pass"'),
    ("gpu_diag_idle", 'NOT_FAILING = frozenset(("Pass", "Skip"))', 'NOT_FAILING = frozenset(("Pass", "Skip", "Warn"))'),
    ("gpu_diag_idle", "    if returncode != 0:\n        return \"error\"", "    if False:\n        return \"error\""),
    ("gpu_diag_idle", "elif not own_reason(theirs):", "elif False:"),
    ("gpu_diag_idle", 'if record["result"] == "fail" and cfg["drain_on_failure"]:', 'if record["result"] == "fail":'),
    ("gpu_diag_idle", 'else previous.get("diagnosed", 0)', "else 0"),
    ("gpu_diag_idle", "if r and n != name}", "if r}"),
    ("gpu_diag_idle", "PURGE_MINUTES = 15", "PURGE_MINUTES = 20"),
    ("gpu_diag_idle", "if n in found}\n", "}\n"),
    ("gpu_diag_idle", 'int(cfg["overdue_days"] * DAY)', "28 * DAY"),
    ("gpu_diag_idle", "if holder and args.node:", "if holder:"),
    ("gpu_diag_idle", "read_state(cfg, holding=True)\n        kept[\"looked\"]", "read_state(cfg)\n        kept[\"looked\"]"),
    ("gpu_diag_idle", "read_state(cfg, holding=True)\n        previous", "read_state(cfg)\n        previous"),
    ("gpu_diag_idle", "and math.isfinite(value)", ""),
    ("gpu_diag_idle", "and all(isinstance(t, str) for t in value.get(\"failed\", []))", ""),
    ("gpu_diag_idle", "if whole(value)}", "}"),
    ("gpu_diag_idle", "    if not is_time(kept[\"looked\"]):", "    if False:"),
    ("gpu_diag_idle", "        if not isinstance(found, dict):", "        if False:"),
    ("gpu_diag_idle", "else None\n    except ValueError:", "else {}\n    except ValueError:"),
]  # fmt: skip
