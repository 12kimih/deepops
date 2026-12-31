"""rolling_updates over a made-up cluster that lives on between the steps (SIM): nodes run jobs, take
a reboot once they are empty, come back updated, come back broken, or never; people drain, resume
and cancel meanwhile; Slurm refuses, falls silent, or takes what it never answered; the program is
killed between any two of its calls; the clock jumps. Every request that reached Slurm is in the
file `slurm`, with the time, and `most-out` holds the most nodes that were out at once."""

import json
import random
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from judge import HOLDS, NOW, Case, held_by_another

HOUR, DAY = 3600, 86400
MASKS = (
    HOLDS,
    (r"(line 1:) +\d+ Killed", r"\1 N Killed", "bash names the process that was killed"),
)
REASON, PROGRAM = "deepops rolling update", "/usr/local/libexec/deepops-reboot"
FACTS = ("os_updates_pending_packages", "os_updates_reboot_required", "os_updates_apt_ok", "os_updates_metrics_timestamp_seconds", "os_updates_lists_last_success_timestamp_seconds",
         "os_updates_lists_max_age_seconds")  # fmt: skip
IMAGE, BEHIND, REPORTS = "warewulf_node_image_info", "deepops:node_image_behind:info", "os_updates_packages_digest_info"  # fmt: skip
SIM = r"""
import json, os, signal, sys
now = int(open("now").read())
w = json.load(open("world.json"))
opts = w["opts"]
def save(): json.dump(w, open("world.json", "w"), sort_keys=True)
num = lambda v: {"set": v is not None, "infinite": v is None, "number": v or 0}
def busy(n): return [j for j in w["jobs"] if j["node"] == n and j["start"] <= now < j["ends"]]
def held(n): return [h for h in w["holds"] if h["node"] == n and h["start"] <= now < h["end"]]
def settle():
    # What time did: a node asked for reboots once its last job has ended.
    for n, d in w["nodes"].items():
        ask = d.get("asked")
        if not ask or busy(n): continue
        begun = max([ask["at"], *(j["ends"] for j in w["jobs"] if j["node"] == n and j["start"] <= now)])
        d["flags"] = ["DOWN", "DRAIN", "REBOOT_ISSUED"]
        if ask["fate"] == "never" and now >= begun + w["resume"]:
            d.update(flags=["DOWN", "DRAIN"], reason=d["reason"] + " : reboot timed out", asked=None)
        elif ask["fate"] != "never" and now >= begun + ask["takes"]:
            d.update(flags=[], boot=begun + ask["takes"], reason="", asked=None)
            if ask["fate"] == "unbooted": d["boot"] = 5
            if ask["fate"] == "broken": d.update(flags=["DRAIN"], reason="NHC: check_nv_gpu_count: 7 of 8 GPUs")
            if ask["fate"] == "slow": d.update(flags=["DRAIN"], reason=ask["reason"])
    out = [n for n, d in w["nodes"].items() if d["flags"] or d["reason"] or held(n)]
    open("most-out", "a").close()
    most = int(open("most-out").read() or 0)
    if len(out) > most: open("most-out", "w").write(str(len(out)))
settle()
a = sys.argv[1:]
if a[0] == "event":
    for n, change in json.loads(a[1]).items():
        if n in w: w[n] = change
        elif change is None: del w["nodes"][n]
        else: w["nodes"].setdefault(n, {"gres": "", "reason": "", "flags": [], "boot": 7}).update(change)
    settle(); save(); sys.exit()
def ends(word):
    # How this call goes: opts[word] is a list of fates, one a call.
    left = opts.get(word) or []
    fate = left.pop(0) if left else ""
    save()
    return fate
word = next((x for x in ("srun", "config", "nodes", "jobs", "reboot", "requeue", "create", "delete", "update") if x in a), a[0])
fate = ends(word)
if fate == "killed before": os.kill(os.getppid(), signal.SIGKILL); sys.exit(1)
if fate == "refused": print(f"scontrol: error: {word}: Requested nodes are busy", file=sys.stderr); sys.exit(1)
if fate == "silent": print("Unable to contact slurm controller (connect failure)", file=sys.stderr); sys.exit(1)
f = dict(x.split("=", 1) for x in a if "=" in x)
def reply(kind, out): json.dump({kind: out, "errors": [], "meta": {"slurm": {"release": "26.05.6", "cluster": "c"}}}, sys.stdout)
if word == "config": sys.stdout.write(w["config"])
elif word == "jobs": reply("jobs", [{**w["job"], "job_id": i, "nodes": j["node"], "end_time": num(j["limit"]), "job_state": ["RUNNING"], **j.get("own", {})} for i, j in enumerate(w["jobs"]) if j["start"] <= now < j["ends"]])
elif word == "nodes":
    out = []
    for n, d in w["nodes"].items():
        h = held(n)
        state = d["flags"] if d["flags"][:1] == ["DOWN"] else [("MIXED" if busy(n) else "IDLE"), *(["RESERVED", "MAINTENANCE"] if h else []), *d["flags"]]
        out.append({**w["node"], "name": n, "state": state, "gres": d["gres"], "reason": d["reason"], "reservation": h[0]["name"] if h else "", "boot_time": num(d["boot"])})
    if a[-1] != "nodes": out = [n for n in out if n["name"] == a[-1]]
    reply("nodes", out)
else:
    open("slurm", "a").write(f"{now} {' '.join(a)}\n")
    if word == "srun":
        n = f["--nodelist"]
        inside = any(h["name"] == f["--reservation"] for h in held(n))
        said = (w["said"].pop(0) if w["said"] else "pass") if inside else "error"
        save(); sys.stdout.write(w["texts"][said][0])
        if fate == "killed after": os.kill(os.getppid(), signal.SIGKILL)
        sys.exit(w["texts"][said][1])
    if word == "create":
        w["holds"].append({"name": f["ReservationName"], "node": f["Nodes"], "start": now, "end": now + 60 * int(f["Duration"])})
    elif word == "delete":
        if not any(h["name"] == f["ReservationName"] for h in w["holds"]): print("slurm_delete_reservation error: Requested reservation is invalid", file=sys.stderr); sys.exit(1)
        w["holds"] = [h for h in w["holds"] if h["name"] != f["ReservationName"]]
    elif word == "requeue":
        for i in a[-1].split(","): w["jobs"][int(i.partition("_")[0])]["ends"] = now + 60
    elif word == "reboot":
        how = w["fates"].pop(0) if w["fates"] else "back"
        w["nodes"][a[-1]].update(flags=["DRAIN", "REBOOT_REQUESTED"], reason=f["reason"], asked={"at": now, "takes": w["takes"], "fate": how, "reason": f["reason"]})
    elif word == "update": w["nodes"][f["nodename"]].update(flags=["DRAIN"], reason=f["reason"])
    settle(); save()
if fate == "killed after": os.kill(os.getppid(), signal.SIGKILL)
if fate == "taken in silence": print("scontrol: error: no answer", file=sys.stderr); sys.exit(1)
"""  # noqa: E501
# Each round says the clock, what happened since, and which command the timer or a person runs.
ROUNDS = 'for round in rounds/*; do cmd=step; . "$round"; echo "== ${round##*/} at $(<now): $cmd"; "$@" $cmd; echo "status $?"; done'
EVENT = "/usr/bin/python3 -I -B sim.py event '%s'\n"


class Prometheus:
    """A Prometheus for each case, at one port: what it answers is the file `facts` of the run's
    directory (its first line a status), nothing without one."""

    port, at = None, {}

    def __init__(self, key):
        self.key, self.calls = f"c{key}", []
        if Prometheus.port is None:

            class Handler(BaseHTTPRequestHandler):
                def do_GET(self):
                    parts = urlsplit(self.path)
                    of = Prometheus.at[parts.path.split("/")[1]]
                    of.calls.append(f"{parts.path} {parse_qs(parts.query)}".encode())
                    try:
                        status, _, body = (of.inside / "facts").read_bytes().partition(b"\n")
                    except FileNotFoundError:
                        status, body = b"503", b"nobody here"
                    self.send_response(int(status))
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def log_message(self, *args):
                    pass

            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            Prometheus.port = server.server_port
        Prometheus.at[self.key] = self
        self.url = f"http://127.0.0.1:{Prometheus.port}/{self.key}"

    def begin(self, inside):
        self.inside, self.calls = inside, []

    def asked(self):
        return list(self.calls)


def samples(hosts, now=NOW):
    """Prometheus' answer: HOSTS {host: [its facts in the order of FACTS, None for no sample]}."""
    rows = []
    for host, facts in hosts.items():
        for name, value in zip(FACTS, facts):
            if value is not None:
                rows.append({"metric": {"__name__": name, "host": host, "kind": "all"}, "value": [now, str(value)]})  # fmt: skip
    return "200\n" + json.dumps({"status": "success", "data": {"resultType": "vector", "result": rows}})


def facts(pending=0, reboot=0, apt=1, measured=NOW - HOUR, lists=NOW - 6 * HOUR, age=3 * DAY):
    return [pending, reboot, apt, measured, lists, age]


def conf(program=PROGRAM, resume="3600 sec"):
    return f"Configuration data as of 2026-12-26T07:46:40\nClusterName             = c\nRebootProgram           = {program}\nResumeTimeout           = {resume}\n"  # fmt: skip


def cases():
    from cases.gpu_diag_idle import FAIL, JOB, PASS
    from cases.gpu_diag_idle import config as its_config
    from cases.gpu_diag_idle import node as a_node

    def diag_config(**over):
        # Not the round's own: a step holds that while the diagnosis keeps its record.
        return its_config(state_file="diag/state.json", **over)

    out = []
    plain = {k: v for k, v in a_node("x").items() if k not in ("name", "state", "gres", "reason", "reservation", "boot_time")}  # fmt: skip

    def world(nodes=("g1", "g2", "g3"), jobs=(), **over):
        nodes = nodes if isinstance(nodes, dict) else {n: {} for n in nodes}
        return {"nodes": {n: {"gres": "gpu:a10:4", "reason": "", "flags": [], "boot": NOW - 9 * DAY, **d} for n, d in nodes.items()}, "holds": [], "opts": {}, "fates": [], "said": [], "takes": 1200, "resume": 3600, "config": conf(), "node": plain, "job": JOB,
                "jobs": [{"node": n, "start": NOW - DAY, "ends": e, "limit": e if limit == "same" else limit} for n, e, limit in jobs], "texts": {"pass": [PASS, 0], "fail": [FAIL, 0], "error": ["no", 3]}, **over}  # fmt: skip

    def low(node, end, **own):
        return {"node": node, "start": NOW - DAY, "ends": end, "limit": end, "own": {"qos": "low", "requeue": True, "batch_flag": True, **own}}  # fmt: skip

    def config(diag=True, **over):
        cfg = {"nodes": ["g1", "g2", "g3"], "reason": REASON, "reboot_program": PROGRAM, "resume_timeout": 3600, "diag_config": "diag.json" if diag else "", "state": "state/state.json", "textfile": "prom.d/rolling.prom",
               "textfile_kept": "kept/rolling.prom", **over}  # fmt: skip
        return {k: v for k, v in cfg.items() if v is not None}

    def add(name, args=("config.json", "step"), cfg=None, state=None, live=None, files=None, prom=None, **kw):
        server = Prometheus(len(out))
        cfg = config() if cfg is None else cfg
        if isinstance(cfg, dict) and "prometheus_url" not in cfg:
            cfg = {**cfg, "prometheus_url": server.url}
        made = {"config.json": cfg if isinstance(cfg, str) else json.dumps(cfg), "diag.json": json.dumps(diag_config()), "world.json": json.dumps(live if live is not None else world()), "sim.py": SIM, "now": str(NOW), "prom.d/x": "",
                "replies/scontrol": 'exec /usr/bin/python3 -I -B sim.py "$@"\n', "replies/srun": 'exec /usr/bin/python3 -I -B sim.py srun "$@"\n'}  # fmt: skip
        if prom is not None:
            made["facts"] = prom
        if state is not None:
            made["state/state.json"] = state if isinstance(state, (str, bytes)) else json.dumps(state)
        made.update(files or {})
        kw = {"fakes": "operations", "masks": MASKS, "server": server, **kw, "env": {"JUDGE_NOW": "{dir}/now", **kw.get("env", {})}}  # fmt: skip
        out.append(Case(name, "rolling_updates", args, files={k: v for k, v in made.items() if v is not None}, **kw))  # fmt: skip

    def begun(pending=("g1", "g2", "g3"), current=None, **over):
        return {"round": "2026-12", "started": NOW - DAY, "pending": list(pending), "passed_over": {}, "done": [], "up_to_date": [], "skipped": [], "current": current, "failed": None, **over}  # fmt: skip

    def taken(node="g1", ago=2 * HOUR, held=True, why="3 packages pending"):
        return {"node": node, "issued": NOW - ago, "why": why, "held": held}

    def rounds(name, steps, live=None, **kw):
        """STEPS: [(seconds since the one before, what happens first, the command)]."""
        now, made = NOW, {}
        for i, (after, event, *cmd) in enumerate(steps):
            now += after
            said = event if isinstance(event, str) else EVENT % json.dumps(event) if event else ""
            made[f"rounds/{i:02}"] = f"echo {now} >now\n{said}{f'cmd={cmd[0]}' if cmd else ''}\n"
        add(name, ("config.json",), live=live, files={**made, **kw.pop("files", {})}, through=("bash", "-c", ROUNDS, "x"), **kw)  # fmt: skip

    hours = [(HOUR, None)]

    # Whole rounds.
    rounds("a round of three idle nodes", [(0, None, "start"), *hours * 8])
    rounds("a round without a diagnosis", [(0, None, "start"), *hours * 8], cfg=config(diag=False))
    rounds("a round whose diagnosis is not deployed", [(0, None, "start"), *hours * 5], files={"diag.json": None})  # fmt: skip
    rounds("a round over CPU nodes", [(0, None, "start"), *hours * 5], live=world({"g1": {"gres": ""}, "g2": {"gres": "shard:4"}, "g3": {}}))  # fmt: skip
    busy = [("g1", NOW + 30 * HOUR, "same"), ("g2", NOW + 2 * HOUR, NOW + 9 * HOUR), ("g3", NOW + HOUR, None)]
    rounds("a round over busy nodes", [(0, None, "start"), *hours * 5, (10 * HOUR, None), *hours * 4, (20 * HOUR, None), *hours * 4], live=world(jobs=busy))  # fmt: skip
    # Jobs that go back to the queue instead of being waited for.
    mixed = world(jobs=[("g1", NOW + 3 * HOUR, "same"), ("g2", NOW + 9 * HOUR, "same"), ("g3", NOW + 9 * HOUR, "same")])  # fmt: skip
    mixed["jobs"] += [
        low("g1", NOW + 5 * DAY),
        low("g1", NOW + 5 * DAY),
        low("g2", NOW + 4 * DAY),
        low("g3", NOW + 5 * DAY, requeue=False),
    ]
    # A task of an array, whose own number is the array's: the number alone would name every task.
    number = lambda n: {"set": True, "infinite": False, "number": n}  # noqa: E731
    task = world(jobs=[("g1", NOW + 5 * HOUR, "same")])
    task["jobs"].append(low("g1", NOW + 5 * DAY, array_job_id=number(1), array_task_id=number(4)))
    apart = world(jobs=[("g1", NOW + 5 * HOUR, "same")])
    apart["jobs"].append(low("g1", NOW + 9 * HOUR, het_job_id=number(1)))  # fmt: skip
    alone = world()
    alone["jobs"] = [low("g1", NOW + 5 * DAY), low("g2", NOW + 5 * DAY, batch_flag=False), low("g3", NOW + 2 * DAY, qos="lower"), low("g1", NOW + DAY, job_state=["COMPLETING"]), low("g1", NOW + DAY, job_state=["COMPLETED"])]  # fmt: skip
    for name, live in {"a task of an array": task, "a part of a heterogeneous job": apart}.items():
        rounds(
            f"{name} of a low QoS",
            [(0, None, "start"), *hours * 14],
            live=live,
            cfg=config(requeue_qos=["low"]),
        )
    for name, live in {"beside others": mixed, "alone": alone}.items():
        for requeue in (["low"], ["low", "lower"], [], None):
            rounds(f"jobs of a low QoS {name}, requeued {requeue}", [(0, None, "start"), *hours * 14], live=live, cfg=config(requeue_qos=requeue))  # fmt: skip
        for fate in ("refused", "silent", "taken in silence", "killed before", "killed after"):
            killed = {"abrupt": "it is killed on the way"} if fate.startswith("killed") else {}
            rounds(f"jobs of a low QoS {name}, a requeue {fate}", [(0, None, "start"), *hours * 7], live={**live, "opts": {"requeue": [fate]}}, cfg=config(requeue_qos=["low"]), **killed)  # fmt: skip
    rounds("a start in the middle of a round", [(0, None, "start"), *hours, (60, None, "start"), *hours * 2])
    rounds("a start a month later", [(0, None, "start"), *hours * 8, (31 * DAY, None, "start"), *hours * 2])
    # What a node comes back as.
    for fate in ("broken", "never", "unbooted", "slow"):
        rounds(f"a node that comes back {fate}", [(0, None, "start"), *hours * 5, (0, None, "status"), (DAY, None, "start"), *hours * 2], live=world(fates=[fate]))  # fmt: skip
        rounds(f"the second node comes back {fate}", [(0, None, "start"), *hours * 7], live=world(fates=["back", fate], jobs=[("g2", NOW + 5 * HOUR, "same")]))  # fmt: skip
    for said in (["fail", "fail"], ["fail", "pass"], ["error"], ["fail", "error"]):
        rounds(f"a diagnosis that says {', then '.join(said)}", [(0, None, "start"), *hours * 5], live=world(said=said))  # fmt: skip
        rounds(f"a diagnosis that says {', then '.join(said)}, drained by nobody", [(0, None, "start"), *hours * 3], live=world(said=said), files={"diag.json": json.dumps(diag_config(drain_on_failure=False))})  # fmt: skip
    # What people do meanwhile.
    drained = {"flags": ["DRAIN"], "reason": "bad fan"}
    for what, event in {
        "drains the node in the round": {"g1": drained}, "cancels its reboot": {"g1": {"flags": [], "reason": "", "asked": None}}, "takes the node out of Slurm": {"g1": None}, "drains the next one": {"g2": drained}, "drains every other": {"g2": drained, "g3": drained},
        "boots the next one by hand": {"g2": {"boot": NOW + HOUR}}, "deletes every reservation": {"holds": []}, "reserves the next one": {"holds": [{"name": "theirs", "node": "g2", "start": NOW, "end": NOW + 9 * DAY}]}, "sets another program": {"config": conf("/bin/systemctl reboot", "900 sec")},
        "sets no program": {"config": "ClusterName = c\n"}, "gives the node another reason": {"g1": {"reason": "mine now"}}, "adds a node": {"g9": {}},
    }.items():  # fmt: skip
        rounds(f"somebody {what}", [(0, None, "start"), (HOUR, None), (600, event), *hours * 5], live=world(takes=5000))  # fmt: skip
        rounds(f"somebody {what} before the first step", [(0, None, "start"), (HOUR, event), *hours * 4])
    rounds("a drain lifted while the round runs", [(0, {"g1": drained}, "start"), *hours * 3, (0, {"g1": {"flags": [], "reason": ""}}), *hours * 4])  # fmt: skip
    # Slurm that refuses, says nothing, or takes what it never answered; a kill at every call.
    words = ("config", "nodes", "jobs", "create", "delete", "reboot", "srun")
    for word in words:
        for fate in ("refused", "silent", "taken in silence", "killed before", "killed after"):
            for nth in (1, 2, 3) if word in ("nodes", "delete") else (1, 2):
                killed = {"abrupt": "it is killed on the way"} if fate.startswith("killed") else {}
                rounds(f"{word}, call {nth}: {fate}", [(0, None, "start"), *hours * 6], live=world(opts={word: [""] * (nth - 1) + [fate]}), **killed)  # fmt: skip
        rounds(f"{word}: silent for long", [(0, None, "start"), *hours * 6], live=world(opts={word: [""] + ["silent"] * 4}))  # fmt: skip
    endless = [("g1", NOW + 40 * DAY, None), ("g2", NOW + 40 * DAY, None), ("g3", NOW + 40 * DAY, None)]
    rounds("a refused reboot of nodes whose jobs have no end", [(0, None, "start"), *hours * 4], live=world(jobs=endless, opts={"reboot": ["refused"]}))  # fmt: skip
    # The clock.
    for name, jump in {"a day ahead": DAY, "a day back": -DAY, "a year ahead": 365 * DAY, "to 1970": 5 - NOW}.items():  # fmt: skip
        rounds(f"the clock jumps {name} with a node in the round", [(0, None, "start"), (HOUR, None), (jump, None), *hours * 4], live=world(takes=5000))  # fmt: skip
        rounds(f"the clock was wrong at the request, {name}", [(0, None, "start"), (HOUR + jump, None), (HOUR - jump, None), *hours * 4])  # fmt: skip

    # What Prometheus says of the updates.
    level = facts()
    for name, hosts in {
        "nothing to do": {"g1": level, "g2": level, "g3": level}, "only the last has any": {"g1": level, "g2": level, "g3": facts(7)}, "a reboot asked for": {"g1": level, "g2": facts(0, 1), "g3": facts(1)}, "both": {"g1": facts(12, 1)}, "no sample of one": {"g1": level, "g3": level},
        "a part of the samples": {"g1": [0, 0, 1, None, None, 9], "g2": level, "g3": level}, "apt could not plan": {"g1": facts(apt=0), "g2": facts(apt=0.5), "g3": level}, "measured long ago": {"g1": facts(measured=NOW - 2 * DAY - 1), "g2": facts(measured=NOW - 2 * DAY), "g3": level},
        "measured ages ago": {"g1": facts(measured=5)}, "measured to come": {"g1": facts(measured=NOW + 9 * DAY), "g2": level, "g3": level}, "lists never refreshed": {"g1": facts(lists=0), "g2": level, "g3": level}, "lists too old": {"g1": facts(lists=NOW - 3 * DAY - 1), "g2": facts(lists=NOW - 3 * DAY), "g3": level},
        "lists half a day too old": {"g1": facts(lists=NOW - 2 * DAY, age=1.5 * DAY)}, "a value that is none": {"g1": ["NaN", 0, 1, NOW, NOW, 9], "g2": level, "g3": level}, "fractions": {"g1": facts(2.5), "g2": facts(0.4), "g3": level}, "below nothing": {"g1": facts(-1, -1), "g2": level, "g3": level}, "an endless count": {"g1": facts("+Inf")},
    }.items():  # fmt: skip
        add(f"updates: {name}", state=begun(), prom=samples(hosts))
    row = {"metric": {"__name__": FACTS[0], "instance": "g1:9100"}, "value": [NOW, "4"]}
    whole = json.loads(samples({"g1": level, "g2": level, "g3": level}).split("\n", 1)[1])
    two = json.loads(json.dumps(whole))
    two["data"]["result"].append(row)
    other = json.loads(json.dumps(whole))
    other["data"]["result"].append({"metric": {"host": "g2"}, "value": [NOW, "4"]})
    for name, body in {"two targets of a host": "200\n" + json.dumps(two), "a series of another name": "200\n" + json.dumps(other), "a refusal": '400\n{"status": "error", "error": "parse error"}', "an error with success's status": '200\n{"status": "error", "error": "no"}', "no JSON": "200\nhello", "half of it": "200\n{"}.items():  # fmt: skip
        add(f"updates: {name}", state=begun(), prom=body)

    # Nodes that boot an image: their server says which, a rule which are behind.
    def imaged(*rows):
        body = json.loads(json.dumps(whole))
        body["data"]["result"] += [
            {"metric": {"__name__": n, **labels}, "value": [NOW, "1"]} for n, labels in rows
        ]
        return "200\n" + json.dumps(body)

    image = lambda node, name="rocky-9": (IMAGE, {"node": node, "image": name, "host": "head"})  # noqa: E731
    says = lambda node: (REPORTS, {"host": node, "digest": "d"})  # noqa: E731
    behind = lambda node: (BEHIND, {"host": node, "image": "rocky-9", "digest": "d"})  # noqa: E731
    for name, rows in {
        "all at their last build": [r for n in ("g1", "g2", "g3") for r in (image(n), says(n))], "one behind": [image("g2"), says("g2"), behind("g2")], "one that says nothing of its packages": [image("g3")],
        "one that says nothing, and is behind": [image("g1"), behind("g1")], "behind, of no image": [says("g1"), behind("g1")], "an image without a name": [image("g1", ""), behind("g1")], "two servers' images": [image("g1"), image("g1", "rocky-10")],
        "a node only its server knows": [image("g8"), says("g8")], "a server that says it of others": [(IMAGE, {"node": "g9", "image": "x", "host": "g1"})],
    }.items():  # fmt: skip
        add(f"updates: {name}", state=begun(), prom=imaged(*rows))
    add("updates: images alone", state=begun(), prom=samples({}).replace('"result": []', '"result": ' + json.dumps([{"metric": {"__name__": n, **labels}, "value": [NOW, "1"]} for n, labels in (image("g1"), says("g1"), image("g2"))])))  # fmt: skip
    add("updates: no Prometheus set", cfg=config(prometheus_url=""), state=begun())
    add("updates: no key for Prometheus", cfg=json.dumps(config()), state=begun())
    add("updates: nobody listens", cfg=config(prometheus_url="http://127.0.0.1:9"), state=begun())
    add("broken site facts", state=begun(), live=world(jobs=busy), files={"site.json": "{"}, env={"CLUSTER_TOOLS_SITE": "{dir}/site.json"})  # fmt: skip
    add("the first whose jobs end soonest", state=begun(), live=world(jobs=busy))
    add("the first in the config's order", state=begun(("g3", "g1", "g2")), live=world(jobs=[(n, NOW + HOUR, "same") for n in ("g1", "g2", "g3")]))  # fmt: skip
    add("jobs past their end", state=begun(), live=world(jobs=[(n, NOW + HOUR, NOW - HOUR) for n in ("g1", "g2", "g3")]))  # fmt: skip
    # Nodes out of service.
    for flags_ in (["DRAIN"], ["DOWN"], ["FAIL"], ["MAINTENANCE"], ["REBOOT_ISSUED"], ["REBOOT_REQUESTED"], ["POWERED_DOWN"], ["NOT_RESPONDING"], ["PLANNED"], ["RESERVED"], ["COMPLETING"], ["DYNAMIC_NORM"]):  # fmt: skip
        out_ = {n: {"flags": flags_} for n in ("g1", "g2", "g3")}
        add(f"every node {flags_[0]}", state=begun(), live=world(out_))
        add(f"the first node {flags_[0]}, with a reason", state=begun(), live=world({"g1": {"flags": flags_, "reason": "why : not"}, "g2": {}, "g3": {}}))  # fmt: skip
    add("a node Slurm does not know", state=begun(("g7", "g1")))
    # The node in the round, as it is found.
    for name, now_ in {
        "back": {"boot": NOW - HOUR}, "back at the very second": {"boot": NOW - 2 * HOUR}, "drained by its reboot yet": {"boot": NOW - HOUR, "flags": ["DRAIN"], "reason": REASON + " 2026-12"}, "drained for no reason": {"boot": NOW - HOUR, "flags": ["DRAIN"]}, "still to reboot": {"flags": ["DRAIN", "REBOOT_REQUESTED"], "reason": REASON},
        "booted, and to reboot again": {"boot": NOW - HOUR, "flags": ["REBOOT_REQUESTED"]}, "timed out": {"flags": ["DOWN"], "reason": REASON + " : reboot timed out"}, "timed out, and booted late": {"boot": NOW - 60, "flags": ["DOWN"], "reason": "reboot timed out"}, "in service, not booted": {}, "down": {"flags": ["DOWN"]},
        "failing": {"boot": NOW - HOUR, "flags": ["FAILING"], "reason": "x"}, "never booted by Slurm's word": {"boot": None},
    }.items():  # fmt: skip
        for held in (True, False):
            holds = [{"name": "gpu-diag-update-g1", "node": "g1", "start": NOW - HOUR, "end": NOW + DAY}]
            add(f"the node in the round is {name}{'' if held else ', not held'}", state=begun(("g2",), taken(held=held)), live=world({"g1": now_, "g2": {}}, holds=holds if held else []))  # fmt: skip
    add("the node in the round is not Slurm's", state=begun(("g2",), taken("g8")))
    add("the last node is back", state=begun((), taken()), live=world({"g1": {"boot": NOW - HOUR}}))
    old = {k: v for k, v in taken().items() if k != "held"}
    add("a state from before the diagnosis", state={k: v for k, v in begun(("g2",), old).items() if k != "up_to_date"}, live=world({"g1": {"boot": NOW - HOUR}, "g2": {}}))  # fmt: skip
    # A request on record whose answer never came.
    for name, now_ in {"taken": {"flags": ["DRAIN", "REBOOT_REQUESTED"]}, "taken, its reason alone": {"flags": ["DRAIN"], "reason": REASON + " 2026-12"}, "taken and back": {"boot": NOW - 60}, "not taken": {}, "not taken, drained since": drained, "not Slurm's any more": None}.items():  # fmt: skip
        for held in (True, False):
            nodes = {"g1": now_, "g2": {}, "g3": {}} if now_ is not None else {"g2": {}, "g3": {}}
            holds = [{"name": "gpu-diag-update-g1", "node": "g1", "start": NOW - HOUR, "end": NOW + DAY}]
            add(f"a request {name}{'' if held else ', not held'}", state=begun(asking=taken(held=held)), live=world(nodes, holds=holds if held else []))  # fmt: skip
    # The state file.
    for name, state in {"cut short": '{"round": "2026-', "of nothing": "", "of zeros": "\0" * 40, "of a list": "[]", "of null": "null", "of bytes": b'{"round": "\xff"}', "of no round": "{}", "that failed": begun(failed={"node": "g1", "reason": "NHC: x"}), "with a key nobody reads": begun(x=1)}.items():  # fmt: skip
        for command in ("step", "start", "status", "check"):
            add(f"a state {name}: {command}", ("config.json", command), state=state)
    add("no state: status", ("config.json", "status"))
    add("no state: step")
    shut = {"state/x": "", "state": lambda path: (path.mkdir(exist_ok=True), path.chmod(0o500))}
    for word in ("start", "step"):
        add(
            f"another run has the state for good: {word}",
            ("config.json", word),
            state=begun(),
            **held_by_another("state/state.json.lock", 500),
        )
    add("a state that cannot be written", state=begun(), files={k: v for k, v in shut.items() if k == "state/lock"} | {"state/state.json.lock": lambda p: p.mkdir()})  # fmt: skip
    add("a round under way: start", ("config.json", "start"), state=begun(("g2",), taken()))
    add("a round at its end: start", ("config.json", "start"), state=begun((), done=["g1"]))
    # The program the round is armed on.
    for name, text in {"another": conf("/bin/systemctl reboot"), "unset": conf("(null)"), "a short time": conf(resume="900 sec"), "no end": conf(resume="INFINITE"), "no number": conf(resume="soon"), "neither": "", "with a blank": conf(PROGRAM + " -f"), "twice": conf("/x") + conf(), "a digit of another script": conf(resume="٣٦٠٠ sec")}.items():  # fmt: skip
        for command in ("check", "start", "step"):
            add(f"the reboot program {name}: {command}", ("config.json", command), state=begun() if command == "step" else None, live=world(config=text))  # fmt: skip
    for over in ({"reboot_program": None}, {"reboot_program": ""}, {"resume_timeout": None}, {"resume_timeout": 0}, {"resume_timeout": 10**12}):  # fmt: skip
        for command in ("check", "step"):
            add(f"armed on {over}: {command}", ("config.json", command), cfg=config(**over), state=begun())
    # The words and the config.
    for args in ((), ("--help",), ("config.json",), ("config.json", "stop"), ("config.json", "step", "x"), ("none.json", "step"), ("none.json", "bogus")):  # fmt: skip
        add(f"words: {' '.join(args) or 'none'}", args)
    for key in ("nodes", "reason", "state", "textfile"):
        add(f"config: no {key}", ("config.json", "status"), cfg=config(**{key: None}))
    for name, over in {"an empty list of nodes": {"nodes": []}, "a node of no text": {"nodes": ["g1", 5]}, "a node without a name": {"nodes": [""]}, "the retired key": {"scontrol": "x"}, "a key nobody reads": {"x": 1}, "a wrong kind": {"resume_timeout": "1"}, "no kept copy": {"textfile_kept": None}}.items():  # fmt: skip
        add(f"config: {name}", ("config.json", "start"), cfg=config(**over))
    add("a config of the diagnosis that is wrong", state=begun(), files={"diag.json": "{}"})
    add("metrics that cannot be written", state=begun(), files={"prom.d/x": None, "prom.d": "x"})
    add("no Slurm client", state=begun(), fakes="", abrupt="nothing of Slurm's is here")
    for seed in range(60):
        months(rounds, world, seed)
    return out


def months(rounds, world, seed):
    """A round of made-up nodes over some days, with whatever happens."""
    r = random.Random(seed)
    names = ["g1", "g2", "g3"]
    jobs = []
    for n in names:
        at = NOW - r.randint(0, 9) * HOUR
        for _ in range(r.randint(0, 4)):
            at += r.choice((HOUR, 5 * HOUR, DAY))
            jobs.append((n, at, r.choice(("same", "same", at + 3 * HOUR, None))))
    fates = ["", "", "", "", "", "", "refused", "silent", "taken in silence", "killed before", "killed after"]
    opts = {w: [r.choice(fates) for _ in range(12)] for w in ("nodes", "jobs", "create", "delete", "reboot", "srun", "config") if r.random() < 0.4}  # fmt: skip
    events = [None] * 8 + [{"g2": {"flags": ["DRAIN"], "reason": "a person's"}}, {"g2": {"flags": [], "reason": "", "asked": None}}, {"g3": {"flags": ["DOWN"], "reason": "Not responding"}}, {"g1": {"boot": NOW}}, {"holds": []}]  # fmt: skip
    steps = [(0, None, "start")]
    for _ in range(18):
        jump = r.choice((-DAY, 3 * DAY)) if r.random() < 0.04 else 0
        event = r.choice(events)
        steps.append((r.choice((HOUR, HOUR, HOUR, 6 * HOUR)) + jump, event, "start" if r.random() < 0.05 else "step"))  # fmt: skip
    live = world(jobs=jobs, opts=opts, fates=[r.choice(("back", "back", "back", "back", "slow", "broken", "never")) for _ in range(6)], said=[r.choice(("pass", "pass", "pass", "error", "fail")) for _ in range(9)], takes=r.choice((600, 1800, 5000)))  # fmt: skip
    rounds(f"some days, {seed}", steps, live=live, abrupt="a round may be killed on the way")


BREAKS = [
    ("rolling_updates", '{"DRAIN", "DRAINED", "DRAINING", "DOWN", "FAIL", "FAILING"}', '{"DRAIN", "DRAINED", "DRAINING", "DOWN", "FAIL"}'),
    ("rolling_updates", 'if vocab.node_schedulable(node["state"]) and not flags(node) & REBOOTING:', 'if vocab.node_schedulable(node["state"]):'),
    ("rolling_updates", "if vocab.node_schedulable(node[\"state\"]) and not", "if not"),
    ("rolling_updates", 'if facts["apt_ok"] != 1:', "if False:"),
    ("rolling_updates", "    if age > FRESH:", "    if age >= FRESH:"),
    ("rolling_updates", 'if not facts["lists"]:', "if False:"),
    ("rolling_updates", 'if age > facts["lists_max_age"]:', 'if age >= facts["lists_max_age"]:'),
    ("rolling_updates", 'if facts["reboot"] > 0 else []', "if False else []"),
    ("rolling_updates", '"pending": max,', '"pending": min,'),
    ("rolling_updates", "if fact and not math.isnan(value):", "if fact:"),
    ("rolling_updates", 'if image := facts.get("image"):', "if image := None:"),
    ("rolling_updates", 'if not facts.get("reports"):', "if False:"),
    ("rolling_updates", 'if facts.get("behind"):', "if False:"),
    ("rolling_updates", 'out.setdefault(r["metric"]["node"], {})["image"]', 'out.setdefault(host_of(r["metric"]), {})["image"]'),
    ("rolling_updates", 'if settings["RebootProgram"] != want:', "if False:"),
    ("rolling_updates", 'if settings["ResumeTimeout"] < at_least:', 'if settings["ResumeTimeout"] <= at_least:'),
    ("rolling_updates", 'math.inf if word.upper() == "INFINITE" else', ""),
    ("rolling_updates", 'if TIMED_OUT in node["reason"]:', "if False:"),
    ("rolling_updates", 'if booted and node["reason"].startswith(reason):', "if False:"),
    ("rolling_updates", "if not booted and not f & NOT_BACK:", "if False:"),
    ("rolling_updates", 'flags(node) & REBOOTING or node["reason"].startswith(reason) or node["boot"] > asking["issued"]', "flags(node) & REBOOTING"),
    ("rolling_updates", 'or node["boot"] > asking["issued"]', ""),
    ("rolling_updates", '            if asking.get("held") and diagnosis:', "            if False:"),
    ("rolling_updates", "                nodes = cluster.nodes()  # without its hold\n", ""),
    ("rolling_updates", 'booted = node["boot"] > current["issued"]', 'booted = node["boot"] >= current["issued"]'),
    ("rolling_updates", '            if current.get("held") and diagnosis:\n                diagnosis.release(current["node"])\n', ""),
    ("rolling_updates", "if not booted or flags(node) & (NOT_BACK | REBOOTING):", "if not booted:"),
    ("rolling_updates", 'if rec["result"] == "fail":', "if False:"),
    ("rolling_updates", "    if name in ends or not jobs:", "    if not jobs:"),
    ("rolling_updates", '([] if booted else clear(cluster, current["node"], requeue))', "[]"),
    ("rolling_updates", "    said += clear(cluster, name, requeue)\n", ""),
    ("rolling_updates", 'job.get("requeue") and job.get("batch_flag")', 'job.get("batch_flag")'),
    ("rolling_updates", 'job.get("requeue") and job.get("batch_flag")', 'job.get("requeue")'),
    ("rolling_updates", ' and not slurm.num(job.get("het_job_id"))', ""),
    ("slurm", '",".join(address(j) for j in jobs))', '",".join(str(j["job_id"]) for j in jobs))'),
    ("rolling_updates", 'elif vocab.job_holds(job["job_state"]):', "else:"),
    ("rolling_updates", "        said.append(f\"{current['node']}: updated and back\")\n        keep(state)\n", "        said.append(f\"{current['node']}: updated and back\")\n"),
    ("rolling_updates", 'key=lambda n: (ends.get(n, 0), state["pending"].index(n))', 'key=lambda n: state["pending"].index(n)'),
    ("rolling_updates", "    cluster.reboot(name, f", "    keep({**state, 'asking': None})\n    cluster.reboot(name, f"),
    ("rolling_updates", '{**asked, "held": True} if diagnosis else asked', "asked"),
    ("rolling_updates", "wait = HELD_NO_END if end == math.inf else max(end - now, 0)", "wait = 0"),
    ("rolling_updates", "HELD_MARGIN = 3 * 3600", "HELD_MARGIN = 2 * 3600"),
    ("rolling_updates", 'and not state.get("failed")', ""),
    ("rolling_updates", "    if under_way:\n        return state\n", ""),
    ("rolling_updates", 'holding=argv[2] != "check"', "holding=False"),
    ("rolling_updates", 'if argv[2] == "check" or refused:', 'if argv[2] == "check":'),
    ("rolling_updates", "        return 1 if refused else 0\n\n    return run_main", "        return 0\n\n    return run_main"),
    ("gpu_diag_idle", '        slurm.run("scontrol", "delete", f"ReservationName={reservation}")\n    except slurm.Error:\n        pass', "        pass\n    except slurm.Error:\n        pass"),
    ("gpu_diag_idle", '"MAINT,IGNORE_JOBS"', '"MAINT"'),
    ("gpu_diag_idle", "(seconds + 2 * timeout_of(cfg) + 300)", "(seconds + timeout_of(cfg) + 300)"),
]  # fmt: skip
