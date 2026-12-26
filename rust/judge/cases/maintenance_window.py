"""maintenance_window from days before its start to days after its end, over a Slurm, a logind and
an SSH server that live on between the looks (SIM) and a Slack that holds what was posted: windows
confirmed, not confirmed, changed and called off, cut short between any two calls, met by a
silent Slurm, by people who change the reservation and by a clock that jumps. Whatever took
something is in the file `taken`, with its time.

A window without a person's go-ahead takes nothing, whatever its state file says (without()): there
each stand-in that takes something breaks the case itself, in either language, for two programs
that did it alike would be equal. The switch of the private directories runs as root of a host of
its own (world.py)."""

import json
import os
import random
import socket
import threading

import world
from judge import HOLDS, Case, unreadable
from slack_stub import Fault, World

HOUR, DAY = 3600, 86400
START, END = "2026-12-30T09:00", "2026-12-30T17:00"
AT = 1798588800  # the start, in seconds
LONG = 8 * HOUR  # from the start to the end
BEFORE = AT - 4400
GROUP = "/sys/fs/cgroup/user.slice"
PORTS = {}
MASKS = (HOLDS,
         (r"(line 1:) +\d+ Killed", r"\1 N Killed", "bash names the process that was killed"),
         (r"(whether it is another window's is not known: ).*", r"\1WHY", "each library's words for a file it cannot read"))  # fmt: skip
SIM = r"""
import datetime, json, os, signal, sys
now = int(open("now").read())
w = json.load(open("world.json"))
def save(): json.dump(w, open("world.json", "w"), sort_keys=True)
def when(text): return int(datetime.datetime.fromisoformat(text).timestamp())
def text(at): return datetime.datetime.fromtimestamp(at).isoformat()
num = lambda v: {"set": v is not None, "infinite": v is None, "number": v or 0}
if w["resv"] and now >= w["resv"][1]: w["resv"] = None; save()  # Slurm lets it go at its end
a = sys.argv[1:]
if a[0] == "event":
    for key, value in json.loads(a[1]).items():
        if key == "job": w["jobs"] = [j for j in w["jobs"] if j["id"] != value["id"]] + [value]
        else: w[key] = value
    save(); sys.exit()
words = " ".join(x for x in a if not x.startswith("--"))
def took(what):
    open("taken", "a").write(f"{now} {what}\n")
    if w["forbidden"]: open(os.environ["JUDGE_BROKEN"], "a").write(f"a window without its go-ahead took something: {what}\n")
KINDS = {"jobs": "show jobs", "resv": "show reservation", "end": "update ReservationName", "delete": "scontrol delete", "scancel": "scancel ", "users": "list-users", "terminate": "terminate-user", "sshd": "sshd -T",
         "failed": "is-failed", "runuser": "runuser", "reset": "reset-failed"}
word = next((k for k, v in KINDS.items() if v in words + " "), a[0])
left = w["opts"].get(word) or []
fate = left.pop(0) if left else ""
save()
if fate == "killed before": os.kill(os.getppid(), signal.SIGKILL); sys.exit(1)
if fate == "refused": print(f"{a[0]}: error: {word}: Access/permission denied", file=sys.stderr); sys.exit(1)
if fate == "silent": print("Unable to contact slurm controller (connect failure)", file=sys.stderr); sys.exit(1)
if word == "jobs":
    keep = lambda j: j["state"] != "RUNNING" or j["ends"] is None or j["ends"] > now
    out = [{**w["job"], "job_id": j["id"], "user_name": j["user"], "job_state": [j["state"]], "end_time": num(j["ends"]), "array_job_id": num(j.get("array", 0)), "array_task_id": num(j.get("task")) , "current_working_directory": j.get("cwd", "/home/x"),
            "command": j.get("command", ""), "standard_output": j.get("out", ""), "standard_error": j.get("err", ""), **j.get("record", {})} for j in w["jobs"] if keep(j)]
    json.dump({"jobs": out, "errors": [], "meta": {"slurm": {"release": "26.05.6", "cluster": "c"}}}, sys.stdout)
elif word == "resv":
    name = a[a.index("reservation") + 1]
    if not w["resv"]: print(f"Reservation {name} not found"); sys.exit(1)
    print(f"ReservationName={name} StartTime={text(w['resv'][0])} EndTime={text(w['resv'][1])} Duration=08:00:00 Nodes=n[1-4] Users=root State=ACTIVE")
elif word == "end":
    took(words); w["resv"][1] = when(next(x for x in a if x.startswith("EndTime=")).split("=")[1])
elif word == "delete": open("opened", "a").write(f"{now} {words}\n"); w["resv"] = None
elif word == "scancel":
    took(words); going = set(a[1:])
    of = lambda j: f"{j['array']}_{j['task']}" if j.get("array") else str(j["id"])
    if not w["lingering"]: w["jobs"] = [j for j in w["jobs"] if of(j) not in going]
elif word == "users": print("".join(f"{uid:>5} {login} no active\n" for uid, login in w["sessions"]), end="")
elif word == "terminate":
    took(words); uid = int(a[-1]); w["sessions"] = [s for s in w["sessions"] if s[0] != uid]
    if uid not in w["stuck"] and os.path.isdir(f"cgroup/user-{uid}.slice"):
        for g in os.listdir(f"cgroup/user-{uid}.slice"): open(f"cgroup/user-{uid}.slice/{g}/cgroup.events", "w").write("populated 0\nfrozen 0\n")
elif word == "sshd": print("".join(f"listenaddress {x}\n" for x in w["listens"]), end="")
elif word == "failed": print("failed" if any(f"user@{u}." in a[-1] for u in w["failed"]) else "active"); save(); sys.exit(0 if any(f"user@{u}." in a[-1] for u in w["failed"]) else 1)
elif word == "runuser": sys.exit(int(any(login in a for login in w["unreadable"])))
save()
if fate.startswith("takes "): open("now", "w").write(str(now + int(fate.split()[1])))
if fate == "killed after": os.kill(os.getppid(), signal.SIGKILL)
if fate == "taken in silence": print(f"{a[0]}: error: no answer", file=sys.stderr); sys.exit(1)
"""  # noqa: E501
REPLY = 'exec /usr/bin/python3 -I -B sim.py %s "$@"\n'
# Each round says the clock, what happened since, and which command the timer or a person runs.
ROUNDS = 'for round in rounds/*; do cmd=tick; . "$round"; echo "== ${round##*/} at $(<now): $cmd"; "$@" config.json $cmd; echo "status $?"; done'
EVENT = "/usr/bin/python3 -I -B sim.py event '%s'\n"
# One command over one state after another, the files as they were before each.
STATES = """for state in states/*; do /usr/bin/cp "$state" state/state.json; /usr/bin/cp world.0 world.json; echo "$1" >now; echo "== ${state##*/}"
"${@:3}" config.json $2; echo "status $?"; cat state/state.json; done"""


def port(kind):
    """A port of this host whose server greets as an SSH one ("ssh"), as another ("smtp"), or
    without a word and gone ("mute")."""
    if kind not in PORTS:
        server = socket.create_server(("127.0.0.1", 0), backlog=512)
        greeting = {"ssh": b"SSH-2.0-x\r\n", "smtp": b"220 mail\r\n", "mute": b""}[kind]

        def answer():
            while True:
                visitor = server.accept()[0]
                try:
                    visitor.sendall(greeting)
                except OSError:
                    pass
                visitor.close()

        threading.Thread(target=answer, daemon=True).start()
        PORTS[kind] = server.getsockname()[1]
    return PORTS[kind]


def move(**over):
    return {"kind": "move_to_owners", "source": "{dir}/data", "home_root": "{dir}/home", "subdir": "from-data", "logins": {str(os.getuid()): "alice"}, "home_mode": "0750", "remove_source": True, **over}  # fmt: skip


HAND = {"kind": "by_hand", "what": "a driver, a reboot"}


def config(*works, **over):
    cfg = {"name": "maintenance", "start": START, "end": END, "works": list(works), "armed": True, "state_file": "{dir}/state/state.json", "textfile": "{dir}/prom.d/window.prom", "title": "점검 `A`", "token_file": "{dir}/token", "channel": "#status",
           "admin_channel": "#admin", "admin_group_id": "S1", "members": {"user1": "U01", "user2": "user2@example.org"}, "email_domain": "example.org", "command": ["maintenance-window", "config.json"], "sshd_ports": [port("ssh")], "login_users": ["alice"], **over}  # fmt: skip
    return {k: v for k, v in cfg.items() if v is not None}


def job(number, user="user1", ends=AT + 2 * DAY, **more):
    return {"id": number, "user": user, "ends": ends, "state": "RUNNING", **more}


def given(cfg):
    """The go-ahead for the window of CFG as the tool records it."""
    labels = {"by_hand": lambda w: f"by_hand {w['what']}", "move_to_owners": lambda w: f"move_to_owners {w['source']}", "private_dirs": lambda w: "private_dirs"}  # fmt: skip
    return {"window": [cfg["start"], cfg["end"], [labels[w["kind"]](w) for w in cfg["works"]]], "by": "admin1", "at": "2026-12-25T10:00"}  # fmt: skip


class Cases:
    def __init__(self):
        from cases.gpu_diag_idle import JOB

        self.job = {k: v for k, v in JOB.items() if k not in ("array_job_id", "array_task_id")} | {
            "nodes": "n1"
        }
        self.out = []

    def world(self, *jobs, **over):
        return {"jobs": list(jobs), "resv": [AT, AT + LONG], "opts": {}, "sessions": [[2001, "alice"]], "stuck": [], "failed": [], "listens": [f"127.0.0.1:{port('ssh')}"], "unreadable": [], "lingering": False, "forbidden": False, "job": self.job, **over}  # fmt: skip

    def add(self, name, args=("config.json", "tick"), cfg=None, state=None, live=None, files=None, slack=None, now=BEFORE, users=None, hosts=(), **kw):  # fmt: skip
        slack = slack if slack is not None else World(users={"user2@example.org": "U02", "user3@example.org": "U03"})  # fmt: skip
        cfg = config(HAND) if cfg is None else cfg
        made = {
            "config.json": cfg if isinstance(cfg, str) else json.dumps(cfg), "world.json": json.dumps(self.world() if live is None else live), "sim.py": SIM, "now": str(now), "token": "xoxb-1\n", "prom.d/x": "", "login.defs": "UID_MIN 1000\nUID_MAX 60000\n",
            "passwd": f"root:x:0:0:root:/root:/bin/bash\nadmin1:x:4001:4001::/home/admin1:/bin/bash\nalice:x:{os.getuid()}:1::{{dir}}/home/alice:/bin/bash\nbob:x:3002:3002::{{dir}}/home/bob:/bin/bash\n",
            "home/alice/.ssh/authorized_keys": "k", "data/set/a.tar": "x", "data/notes": "n", "no.cgroup": "0::/system.slice/maintenance-window.service\n",
            **{f"replies/{name}": REPLY % name for name in ("scontrol", "scancel", "loginctl", "sshd", "runuser", "systemctl")},
        }  # fmt: skip
        if state is not None:
            made["state/state.json"] = state if isinstance(state, (str, bytes)) else json.dumps({"window": START, **state})  # fmt: skip
        made.update(files or {})
        host = ["?passwd\t{dir}/passwd", "?path\t/etc/login.defs\t{dir}/login.defs", "?path\t/proc/self/cgroup\t{dir}/no.cgroup", f"?path\t{GROUP}\t{{dir}}/cgroup", *hosts]  # fmt: skip
        kw = {"fakes": "operations", "masks": MASKS, "host": host, "server": slack, **kw}
        kw["env"] = {"JUDGE_NOW": "{dir}/now", "SUDO_USER": "admin1", **slack.env, **kw.get("env", {})}  # fmt: skip
        self.out.append(Case(name, "maintenance_window", args, files={k: v for k, v in made.items() if v is not None}, **kw))  # fmt: skip

    def rounds(self, name, steps, cfg=None, **kw):
        """STEPS: [(seconds from the window's start, what happens first, the command or none)], what
        happens a change of the world, or a config the site writes in place of the one before."""
        made = {}
        for i, (at, event, *cmd) in enumerate(steps):
            said = ""
            if isinstance(event, dict) and "start" in event:
                made[f"config.{i:02}"], said = json.dumps(event), f"/usr/bin/cp config.{i:02} config.json\n"
            elif isinstance(event, str):
                said = event
            elif event:
                said = EVENT % json.dumps(event)
            made[f"rounds/{i:02}"] = f"echo {AT + at} >now\n{said}{f'cmd={cmd[0]!r}' if cmd else ''}\n"
        self.add(
            name, (), cfg, files={**made, **kw.pop("files", {})}, through=("bash", "-c", ROUNDS, "x"), **kw
        )


GO = (-3 * DAY, None, "confirm")
# The looks of a window's life: days before, an hour before, its start, its end and after.
LIFE = (
    (-2 * DAY, None),
    (-DAY, None),
    (-DAY + 1800, None),
    (-HOUR, None),
    (0, None),
    (60, None),
    (HOUR, None),
)
AFTER = ((LONG - 60, None), (LONG, None), (LONG + 60, None), (LONG + DAY, None))


def lives(c):
    jobs = (job(1), job(2, "user2"), job(3, "user2", AT - HOUR), job(4, "user3", None, cwd="{dir}/data/set/run"), job(5, "user1", AT + DAY, out="{dir}/data/notes"), job(6, "user1", state="PENDING"), job(7, "user3", state="PENDING", command="{dir}/data/set/x.sh"),
            job(8, "user2", state="SUSPENDED"), job(9, "nobody"), job(10, "user1", array=10, task=3), job(11, "user3", AT - 60, cwd="{dir}/data/set"), job(12, "user3", AT), job(13, "user2", AT + 1))  # fmt: skip
    works = {"a move": [move()], "by hand": [HAND], "a move, then by hand": [move(), HAND], "two moves": [move(), move(source="{dir}/other")], "nothing": []}  # fmt: skip
    for name, own in works.items():
        cfg = config(*own)
        more = {"files": {"other/b": "b"}, "live": c.world(*jobs)}
        c.rounds(f"{name}: confirmed", [GO, *LIFE, *AFTER], cfg, **more)
        c.rounds(f"{name}: never confirmed", [*LIFE, *AFTER], cfg, **more)
        c.rounds(f"{name}: not armed", [GO, *LIFE, (2 * HOUR, None, "works"), *AFTER], {**cfg, "armed": False}, **more)  # fmt: skip
        c.rounds(f"{name}: not armed, and nobody comes", [GO, *LIFE, *AFTER], {**cfg, "armed": False}, **more)
        c.rounds(f"{name}: on report", [*LIFE, (2 * HOUR, None, "works"), *AFTER, (LONG + 2 * DAY, None, "works")], {**cfg, "mode": "report"}, **more)  # fmt: skip
        c.rounds(f"{name}: nobody is told", [GO, *LIFE, *AFTER], {**cfg, "notify_medium": "none"}, **more)
        c.rounds(f"{name}: nobody is told, a record is kept", [GO, *LIFE, *AFTER], {**cfg, "notify_medium": "none", "dm_log_channel": "#alerts"}, **more)  # fmt: skip
        c.rounds(f"{name}: works, by an administrator, at any time", [(-DAY, None, "works"), GO, (-DAY, None, "works"), (300, None, "works"), (400, None, "works"), (LONG + DAY, None, "works")], cfg, **more)  # fmt: skip
        c.rounds(f"{name}: works before the timer came", [GO, (600, None, "works"), (700, None), *AFTER], cfg, **more)  # fmt: skip
        c.rounds(f"{name}: works on a window nobody confirmed", [(-60, None, "works"), (600, None, "works"), (700, None), (800, None, "works")], cfg, **more)  # fmt: skip
        c.rounds(f"{name}: works past the end", [GO, (LONG, None, "works"), (LONG + 60, None), (LONG + 90, None, "works")], cfg, **more)  # fmt: skip
        c.rounds(f"{name}: called off before", [GO, (-DAY, None, "call-off"), *LIFE[3:], *AFTER[-2:], (LONG + DAY, None, "call-off")], cfg, **more)  # fmt: skip
        c.rounds(f"{name}: called off under way", [GO, *LIFE[3:], (2 * HOUR, None, "call-off"), *AFTER], cfg, **more)  # fmt: skip
        c.rounds(f"{name}: extended", [GO, (-60, None, "extend 60"), *LIFE[3:], (LONG - 300, None, "extend 90"), (LONG, None), (LONG + HOUR, None, "extend 5"), (LONG + 2 * HOUR, None), (LONG + 3 * HOUR, None, "extend 5")], cfg, **more)  # fmt: skip
    c.rounds("confirmed late", [(-1200, None), (-900, None, "confirm"), (-840, None), (-60, None), (0, None)])
    c.rounds("confirmed after its start", [(300, None, "confirm"), (360, None)])
    c.rounds("confirmed twice, and after", [GO, GO, (0, None), (60, None, "confirm"), (LONG + 60, None), (LONG + 90, None, "confirm")])  # fmt: skip
    c.rounds(
        "begun near its end", [GO, (LONG - 300, None), (LONG, None), (LONG + HOUR, None)], config(move())
    )
    c.rounds("no window", [(0, None, x) for x in ("tick", "confirm", "works", "needs", "check", "call-off", "extend 5")], config(start="", end=""))  # fmt: skip
    c.rounds("another window after this one", [GO, *LIFE, (LONG + DAY, config(HAND, start="2027-01-02T09:00", end="2027-01-02T10:00")), (3 * DAY - HOUR, None), (3 * DAY, None)])  # fmt: skip


def placed(c):
    """Every list of jobs in the site's order, however Slurm gives them and whatever their numbers."""

    def on(number, nodes, partition, qos, gpus="", **more):
        record = {"nodes": nodes, "partition": partition, "qos": qos, "gres_detail": [f"gpu:a30:1(IDX:{gpus})"] if gpus else []}  # fmt: skip
        return job(number, record=record, cwd="{dir}/data/set", **more)

    jobs = (on(31, "n10", "big", "low"), on(4, "n9", "big", "low", "3"), on(30, "n9", "big", "high", "5"), on(12, "n9", "big", "high", "4"), on(5, "n2", "small", "high"), on(2, "n1", "cpu", "low"), on(9, "x", "", "low"),
            on(40, "", "big", "low", state="PENDING"), on(41, "", "small,cpu", "low", state="PENDING"), on(3, "", "small", "low", state="PENDING"), on(6, "n2", "small", "low", ends=AT - HOUR))  # fmt: skip
    facts = {"pools": ["cpu", "small", "big"], "hosts": ["n10", "n9", "n2"]}
    rules = json.dumps({"qos_order": ["low", "high"]})
    env = {"CLUSTER_TOOLS_SITE": "{dir}/site.json", "CLUSTER_TOOLS_USAGE_CONFIG": "{dir}/rules.json"}
    steps = [GO, (-2 * DAY, None), (-DAY, None), (0, None), (60, None), (LONG, None)]
    for name, site in {"by QoS": facts, "by GPU": {**facts, "job_order": "gpus"}, "of no list": {}}.items():
        files = {"site.json": json.dumps(site), "rules.json": rules}
        for what, works in {"a move": [move()], "by hand": [HAND]}.items():
            for mode in ("enforce", "report"):
                c.rounds(f"jobs {name}, {what}, {mode}", steps, config(*works, mode=mode), files=files, env=env, live=c.world(*jobs))  # fmt: skip
            c.rounds(f"jobs {name}, {what}, that outlive the wait", steps, config(*works), files=files, env=env, live=c.world(*jobs, lingering=True))  # fmt: skip


def without(c):
    """No state file stands for the go-ahead: the timer, `works` and `extend` take nothing."""
    cfg = config(HAND, move(), sshd_ports=[], channel="", admin_channel="")
    records = {"none": None, "a word": "yes", "true": True, "another end": {"window": [START, "2026-12-30T16:00", given(cfg)["window"][2]]}, "other works": {"window": [START, END, ["by_hand x"]]}, "nothing in it": {"window": None, "by": "admin1"}}  # fmt: skip
    for phase in ("idle", "running", "waiting", "done", "skipped", "held", "unconfirmed", "?"):
        states = {}
        for prepared in (False, True):
            for carried in (False, True):
                for name, record in records.items():
                    key = f"{name}{', prepared' if prepared else ''}{', carried' if carried else ''}"
                    states[f"states/{key}"] = json.dumps({"window": START, "phase": phase, "prepared": prepared, "carried": carried, "confirmed": record})  # fmt: skip
        live = json.dumps(c.world(job(1), forbidden=True))
        for when, at in {"in the window": 600, "at its last minutes": LONG - 300, "past its end": LONG + 60, "days before": -5 * DAY}.items():  # fmt: skip
            for command in ("tick", "works", "extend 5"):
                c.add(f"without a go-ahead, {phase}, {when}: {command}", (), cfg, files={**states, "world.0": live, "state/x": ""}, through=("bash", "-c", STATES, "x", str(AT + at), command))  # fmt: skip


def changed(c):
    """The config changes under way: the go-ahead was for another window."""
    first = config(HAND)
    for name, new in {
        "a work more": config(HAND, move()), "another work": config(move()), "a later end": config(HAND, end="2026-12-30T19:00"), "an earlier end": config(HAND, end="2026-12-30T12:00"), "an end gone by": config(HAND, end="2026-12-30T09:30"),
        "other words": config({**HAND, "what": "firmware"}), "no work": config(), "another start": config(HAND, start="2026-12-30T11:00"), "report": config(HAND, mode="report"), "no window": config(start="", end=""),
    }.items():  # fmt: skip
        head = [GO, (0, None), (HOUR, new), (HOUR + 60, None)]
        c.rounds(f"changed under way: {name}", [*head, (2 * HOUR, None, "works"), (2 * HOUR, None, "extend 5"), *AFTER], first)  # fmt: skip
        c.rounds(f"changed under way: {name}, confirmed again", [*head, (2 * HOUR, None, "confirm"), (2 * HOUR + 60, None), (3 * HOUR, None, "works"), *AFTER, (12 * HOUR, None)], first)  # fmt: skip
        c.rounds(f"changed under way: {name}, called off", [*head, (2 * HOUR, None, "call-off"), *AFTER[1:]], first)  # fmt: skip
        c.rounds(f"changed before the start: {name}", [GO, (-DAY, new), (0, None), (60, None), *AFTER], first)
        c.rounds(f"changed before the start: {name}, confirmed again", [GO, (-DAY, new, "confirm"), (0, None), (60, None), *AFTER], first)  # fmt: skip
    c.rounds("held, then changed", [GO, (0, None), (60, config(HAND)), (HOUR, None), *AFTER, (2 * DAY, None)], config(move()), live=c.world(unreadable=["alice"]))  # fmt: skip


def hindered(c):
    """What fails or ends the program between any two calls, what people change, and the clock."""
    works = {"a move": [move()], "by hand": [HAND]}
    steps = [GO, (-HOUR, None), (0, None), (60, None), (120, None), (180, None, "works"), (240, None), (LONG, None), (LONG + 60, None), (LONG + 120, None)]  # fmt: skip
    for name, own in works.items():
        jobs = (job(1, cwd="{dir}/data/set"), job(2, "user2", out="{dir}/data/notes"))
        for word, calls in {"jobs": 4, "resv": 6, "scancel": 1, "delete": 1, "sshd": 1, "runuser": 1}.items():  # fmt: skip
            for nth in range(1, calls + 1):
                for fate in ("refused", "silent", "taken in silence", "killed before", "killed after"):
                    c.rounds(f"{name}: {word}, call {nth}: {fate}", steps, config(*own), live=c.world(*jobs, opts={word: [""] * (nth - 1) + [fate]}))  # fmt: skip
            c.rounds(f"{name}: {word}: silent for long", steps, config(*own), live=c.world(*jobs, opts={word: [""] + ["silent"] * 40}))  # fmt: skip
        for word in ("resv", "end"):
            for fate in ("refused", "taken in silence", "killed before", "killed after"):
                c.rounds(f"{name}: an extension: {word}: {fate}", [GO, (0, {"opts": {}}), (HOUR, {"opts": {word: [fate]}}, "extend 30"), (HOUR + 60, None, "extend 30"), *AFTER, (LONG + 2 * HOUR, None)], config(*own), live=c.world(unreadable=["alice"]))  # fmt: skip
        for what, event in {
            "deletes the reservation": {"resv": None}, "moves its end": {"resv": [AT, AT + 20 * HOUR]}, "ends it now": {"resv": [AT, AT + 90]}, "makes one of its own": {"resv": [AT + HOUR, AT + 9 * DAY]}, "starts a job": {"job": job(50, "user3", cwd="{dir}/data/set")},
            "closes the logins": {"unreadable": ["alice"]}, "opens another SSH port": {"listens": ["0.0.0.0:22"]},
        }.items():  # fmt: skip
            for at in (-60, 30, 150, LONG - 30):
                late = sorted([*steps, (at, event)], key=lambda step: step[0])
                c.rounds(
                    f"{name}: somebody {what}, {at} s from the start", late, config(*own), live=c.world(*jobs)
                )
        for jump, by in {"a day ahead": DAY, "a day back": -DAY, "an hour back": -HOUR, "a year ahead": 365 * DAY, "to 1970": 5 - AT}.items():  # fmt: skip
            for i in range(2, 7):
                c.rounds(f"{name}: the clock jumps {jump} at look {i}", [(at + (by if n == i else 0), *rest) for n, (at, *rest) in enumerate(steps)], config(*own), live=c.world(*jobs))  # fmt: skip
        c.rounds(
            f"{name}: jobs that outlive the wait", steps, config(*own), live=c.world(*jobs, lingering=True)
        )
        c.rounds(f"{name}: a host down over the start", [GO, (LONG - HOUR, None), (LONG, None)], config(*own), live=c.world(*jobs))  # fmt: skip
        c.rounds(f"{name}: a host down over the window", [GO, (LONG + DAY, None), (LONG + DAY + 60, None, "works")], config(*own), live=c.world(*jobs))  # fmt: skip
        for cut in ({"phase": "running"}, {"phase": "running", "prepared": True}, {"phase": "running", "prepared": True, "carried": True}, {"phase": "waiting", "prepared": True}, {"phase": "held", "prepared": True, "carried": True}, {"phase": "held"}, {"prepared": True}):  # fmt: skip
            for at, words in {60: "goes on", LONG + DAY: "is back days later"}.items():
                state = {"phase": "idle", **cut, "confirmed": given(config(*own))}
                c.rounds(f"{name}: cut short at {', '.join(cut)} {cut.get('phase', '')}, {words}", [(at, None), (at + 60, None), (at + 120, None, "works"), (at + 180, None)], config(*own), state=state, live=c.world(*jobs))  # fmt: skip


def slow(c):
    """A call so slow that the window is over once it answers: each step asks again."""
    for name, own in {"a move": [move()], "by hand": [HAND], "two moves": [move(), move(source="{dir}/other")]}.items():  # fmt: skip
        for word, calls in {"resv": 5, "jobs": 4, "scancel": 1}.items():
            for nth in range(1, calls + 1):
                late = {word: [""] * (nth - 1) + [f"takes {LONG}"]}
                c.rounds(f"{name}: {word}, call {nth}, takes the whole window", [GO, (0, {"opts": late}), (LONG + 60, None), (LONG + 120, None)], config(*own), live=c.world(job(1, cwd="{dir}/data/set"), job(2, "user2", cwd="{dir}/data")), files={"other/b": "b"})  # fmt: skip
    # Slurm answers a look begun before the last day within it: told once, as of that day.
    waits = {"jobs": ["takes 1200"]}
    c.rounds("told: jobs that are read over the last day's begin", [GO, (-DAY - 600, {"opts": waits}), (-DAY + 700, None), (-DAY + 2300, None), (-DAY + 2500, None)], live=c.world(job(1), job(2, "user2")))  # fmt: skip
    later = config(HAND, end="2026-12-30T19:00")
    c.rounds("a later end confirmed once the one before is past", [GO, (0, None), (HOUR, later), (LONG + 60, None, "confirm"), (LONG + 90, None)])  # fmt: skip
    told = {"phase": "running", "confirmed": given(config(HAND)), "told": {f"{START}|cancelled|user1": AT}}
    c.rounds("a start cut short once people were told", [(60, None), (120, None)], state=told, live=c.world(job(1), job(2, "user2")))  # fmt: skip


def held(c):
    shut = {"unreadable": ["alice"]}
    hold = [GO, (0, None), (HOUR, None), (11 * HOUR, None), (13 * HOUR, None), (30 * HOUR, None)]
    c.rounds("held, for as long as it is held, then finished", [*hold, (40 * HOUR, {"unreadable": []}, "works"), (41 * HOUR, None)], config(move()), live=c.world(**shut))  # fmt: skip
    c.rounds("held, and works while it cannot finish", [*hold, (40 * HOUR, None, "works"), (40 * HOUR + 60, None)], config(move()), live=c.world(**shut))  # fmt: skip
    c.rounds("held, the host down until it is over", [GO, (0, None), (5 * DAY, None), (5 * DAY + 60, None), (5 * DAY + 120, {"unreadable": []})], config(move()), live=c.world(**shut))  # fmt: skip
    c.rounds("held, then called off", [GO, (0, None), (HOUR, None, "call-off"), (2 * HOUR, None)], config(move()), live=c.world(**shut))  # fmt: skip
    c.rounds("a hold past the end", [GO, (0, None), (LONG, {"unreadable": ["alice"]}), (LONG + 60, None), (LONG + 120, {"unreadable": []})])  # fmt: skip
    # What stands between people and a login.
    for name, over, listens in (
        ("no port", {"sshd_ports": []}, []), ("a port nobody names", {"sshd_ports": [22]}, []), ("another server", {"sshd_ports": [port("smtp")]}, [f"127.0.0.1:{port('smtp')}"]), ("a server without a word", {"sshd_ports": [port("mute")]}, [f"127.0.0.1:{port('mute')}"]),
        ("nobody at the port", {"sshd_ports": [9]}, ["127.0.0.1:9"]), ("a wildcard", {}, [f"0.0.0.0:{port('ssh')}", f"[::]:{port('ssh')}"]), ("two addresses, one shut", {}, [f"127.0.0.1:{port('ssh')}", f"127.0.0.2:{port('ssh')}"]), ("a login nobody has", {"login_users": ["zoe", "bob"]}, None), ("no login", {"login_users": []}, None),
        ("a port in words", {"sshd_ports": [str(port("ssh"))]}, None),
    ):  # fmt: skip
        live = c.world() if listens is None else c.world(listens=listens)
        for command in ("check", "tick"):
            c.add(f"logins: {name}: {command}", ("config.json", command), config(move(), **over), {"phase": "idle", "confirmed": given(config(move()))}, live, now=AT + 60)  # fmt: skip


def moves(c):
    """The move under a window: what stays, and what `check` and `needs` say."""
    for name, (over, files) in {
        "nobody's entry": ({"logins": {}}, {}), "a destination that exists": ({}, {"home/alice/from-data/notes": "mine"}), "no source": ({}, {"data/set/a.tar": None, "data/notes": None}), "the source kept": ({"remove_source": False}, {}), "no home": ({"logins": {str(os.getuid()): "zoe"}}, {}),
        "a source that is a file": ({"source": "{dir}/token"}, {}), "homes that are not there": ({"home_root": "{dir}/nowhere"}, {}), "a source of nothing": ({}, {"data/set/a.tar": None, "data/notes": None, "data": lambda path: path.mkdir()}),
    }.items():  # fmt: skip
        cfg = config(move(**over), move(source="{dir}/other"))
        files = {"other/b": "b", **files}
        c.rounds(f"move: {name}", [GO, (-HOUR, None), (0, None, "check"), (0, None, "needs"), (0, None), (60, None, "check"), (60, None, "needs"), (LONG + 60, None)], cfg, files=files, live=c.world(job(1, cwd="{dir}/data"), job(2, cwd="{dir}/database")))  # fmt: skip
    for name, path in {"the source itself": "{dir}/data", "below it": "{dir}/data/set/x/y", "beside it": "{dir}/data2", "none": "", "root": "/"}.items():  # fmt: skip
        for key in ("cwd", "command", "out", "err"):
            c.rounds(f"a job whose {key} is {name}", [GO, (-HOUR, None), (0, None)], config(move()), live=c.world(job(1, **{key: path}), job(2, "user2", state="PENDING", **{key: path}), job(3, "user2", state="COMPLETING", **{key: path}), job(4, "user2", state="COMPLETED", **{key: path})))  # fmt: skip


def told(c):
    """Slack that refuses, is silent or away, and people it does not know."""
    steps = [GO, (-2 * DAY, None), (-2 * DAY + 60, None), (-DAY, None), (-DAY + 1700, None), (-DAY + 1800, None), (0, None), (60, None), (LONG, None)]  # fmt: skip
    jobs = (job(1), job(2, "user2"), job(3, "user3"), job(4, "zoe"), job(12, "user1"), job(101, "user1"))
    people = {"user2@example.org": "U02", "user3@example.org": "U03"}
    for name, faults in {
        "every post refused": [Fault("chat.postMessage", 0, error="not_in_channel")], "the first post refused": [Fault("chat.postMessage", 1, error="ratelimited")], "no one found": [Fault("users.lookupByEmail", 0, error="users_not_found")], "nobody's DM opens": [Fault("conversations.open", 0, error="user_disabled")],
        "the second post lost": [Fault("chat.postMessage", 2, how="gone", done=True)], "a server that fails": [Fault("chat.postMessage", 3, status=500)], "history refused": [Fault("conversations.history", 0, error="missing_scope")],
    }.items():  # fmt: skip
        c.rounds(f"Slack: {name}", steps, live=c.world(*jobs), slack=World(users=people, faults=faults))
    for name, over in {"no token": {"token_file": "{dir}/none"}, "an empty token": {"token_file": "{dir}/prom.d/x"}, "no token file": {"token_file": None}, "no channels": {"channel": "", "admin_channel": ""}, "no group": {"admin_group_id": ""}, "a channel nobody has": {"channel": "#nowhere"}, "a record": {"dm_log_channel": "#alerts"},
                       "no title": {"title": None}, "no members": {"members": None, "email_domain": ""}, "a day of another length": {"notify_day_hours": 3}, "a short wait": {"job_wait_seconds": 7}, "a short extension": {"extend_minutes": 1, "hold_hours": 1}, "no command": {"command": None}}.items():  # fmt: skip
        c.rounds(f"told: {name}", steps, config(HAND, **over), live=c.world(*jobs, lingering=True))
    c.rounds("told: jobs that come between", [*steps[:3], (-DAY + 1700, {"job": job(77, "user3")}), (-DAY + 3600, {"job": job(78, "user2")}), (-2 * HOUR, None), (0, None)], live=c.world(job(1)))  # fmt: skip


def states(c):
    """A state file that is damaged, foreign or cannot be written, a go-ahead for it or not."""
    go = given(config(HAND))
    good = {"window": START, "phase": "idle", "confirmed": go}
    for name, state in {
        "none": None, "cut short": '{"window": "2026-', "of nothing": "", "of a list": "[]", "of null": "null", "of zeros": "\0" * 30, "of bytes": b'{"window": "\xff"}', "of another window": {**good, "window": "2026-12-20T09:00", "phase": "done", "told": {"x": 1.5}, "work": {"private_dirs": 5}, "end": "2026-12-20T10:00"},
        "good": good, "with an end of its own": {**good, "end": "2026-12-30T20:00"}, "with keys nobody reads": {**good, "x": 1}, "reminded before": {**good, "reminded": [86400]}, "looked just now": {**good, "looked": BEFORE - 60}, "looked a while ago": {**good, "looked": BEFORE - 1800},
        "told before": {**good, "told": {f"{START}|set|maintenance-cancel|user1": BEFORE - DAY}},
    }.items():  # fmt: skip
        state = json.dumps(state) if isinstance(state, dict) else state
        for command, now in (("tick", BEFORE), ("tick", AT + 60), ("works", AT + 60), ("confirm", BEFORE), ("needs", BEFORE), ("call-off", AT + 60), ("extend 5", AT + 60)):  # fmt: skip
            c.add(f"a state {name}, {now - AT} s: {command}", ("config.json", *command.split()), state=state, live=c.world(job(1), job(2, "user2")), now=now)  # fmt: skip
    for command, now in (("tick", AT + 60), ("works", AT + 60), ("confirm", BEFORE), ("needs", BEFORE), ("call-off", AT + 60), ("check", BEFORE)):  # fmt: skip
        c.add(f"a state that cannot be read: {command}", ("config.json", *command.split()), files={"state/state.json": unreadable}, live=c.world(job(1)), now=now)  # fmt: skip
    c.add("a state directory nobody may write in", state=good, files={"state/state.json.lock": lambda p: p.mkdir()})  # fmt: skip
    c.add("metrics that cannot be written", state=good, files={"prom.d/x": None, "prom.d": "x"})  # fmt: skip


def words(c):
    for args in ((), ("--help",), ("config.json",), ("config.json", "stop"), ("config.json", "tick", "x"), ("config.json", "extend"), ("config.json", "extend", "0"), ("config.json", "extend", "-5"), ("config.json", "extend", "five"), ("config.json", "extend", "5", "6"), ("config.json", "works", "--force"), ("none.json", "tick")):  # fmt: skip
        c.add(f"words: {' '.join(args) or 'none'}", args)
    for key in ("name", "start", "end", "works", "armed", "state_file", "textfile"):
        c.add(f"config: without {key}", ("config.json", "needs"), config(HAND, **{key: None}))
    for name, over in {
        "a start in words": {"start": "tomorrow"}, "a start with seconds": {"start": START + ":00"}, "a day nobody has": {"start": "2026-02-30T09:00"}, "no end": {"end": ""}, "no start": {"start": ""}, "an end before": {"end": "2026-12-30T08:00"}, "an end at the start": {"end": START}, "a wrong mode": {"mode": "off"}, "a wrong medium": {"notify_medium": "mail"},
        "the retired key": {"dry_run": True}, "a key nobody reads": {"x": 1}, "a wrong kind": {"extend_minutes": "60"}, "a work of no kind": {"works": [{}]}, "a work that is a word": {"works": ["move"]}, "a work nobody knows": {"works": [{"kind": "reboot"}]}, "by hand without words": {"works": [{"kind": "by_hand"}]}, "by hand, a blank": {"works": [{"kind": "by_hand", "what": " "}]},
        "by hand, a number": {"works": [{"kind": "by_hand", "what": 5}]}, "by hand, a key more": {"works": [{**HAND, "y": 1, "x": 2}]}, "a move without a source": {"works": [{k: v for k, v in move().items() if k != "source"}]}, "a move of a relative source": {"works": [move(source="data")]}, "a move, a key more": {"works": [move(x=1)]}, "a move, a mode in words": {"works": [move(home_mode="rwx")]},
        "a move of a wrong kind": {"works": [move(logins=[])]}, "private: no settings": {"works": [{"kind": "private_dirs"}]}, "private: a relative file": {"works": [private(conf_file="x")]}, "private: no text": {"works": [private(conf_text=" ")]}, "private: no paths": {"works": [private(paths=[])]}, "private: a relative path": {"works": [private(paths=["tmp"])]},
        "private: excluded a word": {"works": [private(excluded="root")]}, "private: nested elsewhere": {"works": [private(nested=["/var/x"])]}, "private: a key more": {"works": [private(x=1)]}, "private": {"works": [private()]}, "two works that need all and one": {"works": [HAND, move(), private()]}, "two moves": {"works": [move(source="{dir}/z"), move()]},
    }.items():  # fmt: skip
        c.add(f"config: {name}", ("config.json", "needs"), config(**over))
    # A rehearsal, and what is none.
    live = {
        "name": "maintenance",
        "state_file": "{dir}/live/state.json",
        "textfile": "{dir}/live.prom",
        "works": [],
    }
    own = {"rehearsal": True, "name": "rehearsal", "state_file": "{dir}/state.json"}
    paths = ["?path\t/etc/cluster-tools/maintenance-window.json\t{dir}/live.json"]
    tree = "{dir}/tree/"
    inside = {
        "state_file": tree + "state.json",
        "textfile": tree + "x.prom",
        "rehearsal": True,
        "name": "rehearsal",
    }
    good = [move(source=tree + "data", home_root=tree + "home")]
    files = {"tree/data/set": "x", "tree/home/alice/x": ""}
    for name, (over, other) in {
        "a good one": ({}, live), "no live window": ({}, None), "its state elsewhere": ({"state_file": "{dir}/live/x.json"}, live), "its metrics elsewhere": ({"textfile": "{dir}/x.prom"}, live), "a source elsewhere": ({"works": [move(home_root=tree + "home")]}, live), "homes elsewhere": ({"works": [move(source=tree + "data")]}, live),
        "a source by a link": ({"works": [move(source=tree + "link/set", home_root=tree + "home")]}, live), "the live one's name": ({"name": "maintenance"}, live), "the live one's state": ({}, {**live, "state_file": tree + "live.json"}), "the live one's metrics": ({}, {**live, "textfile": tree + "live.prom"}), "over the live one's source": ({}, {**live, "works": [move(source=tree + "data/set")]}),
        "in the live one's source": ({}, {**live, "works": [move(source="{dir}/tree")]}), "a live config cut short": ({}, "{"), "a live config of a list": ({}, "[]"), "a live config of no works": ({}, {"name": "x"}), "private, its text elsewhere": ({"works": [private(conf_file=tree + "ns.conf", paths=[tree + "tmp"], conf_text="/tmp /tmp-inst/ user root\n")]}, live),
        "private, over other settings": ({"works": [private(conf_file="{dir}/token", paths=[tree + "tmp"], conf_text="# x\n")]}, live), "private, the live one's settings": ({"works": [private(conf_file="{dir}/ns", paths=[tree + "tmp"], conf_text="# x\n")]}, {**live, "works": [private(conf_file="{dir}/ns")]}), "its state at the root": ({"state_file": "/state.json"}, live),
    }.items():  # fmt: skip
        made = {**files, "tree/link": lambda path: path.symlink_to("../data")}
        if other is not None:
            made["live.json"] = other if isinstance(other, str) else json.dumps(other)
        for command in ("works", "check", "tick", "extend 5"):
            c.add(f"a rehearsal, {name}: {command}", ("config.json", *command.split()), config(**{"works": good, **inside, **over}), files=made, live=c.world(job(1), forbidden=True), hosts=paths)  # fmt: skip
    for name, over in {"held": {"unreadable": ["alice"]}, "held, and then not": {"opts": {"runuser": ["refused"]}}}.items():  # fmt: skip
        steps = [(60, None, "works"), (120, None, "works"), (LONG + 60, None, "works")]
        made = {**files, "tree/link": lambda path: path.symlink_to("../data"), "live.json": json.dumps(live)}
        c.rounds(f"a rehearsal that is {name}", steps, config(**{"works": good, **inside}), files=made, live=c.world(job(1), forbidden=True, **over), hosts=paths)  # fmt: skip
    c.add("the live window as a rehearsal: works", ("config.json", "works"), config(move(), **{**own, "name": "maintenance"}), files={"live.json": json.dumps({**live, "works": [move()]})}, live=c.world(job(1), forbidden=True), hosts=paths)  # fmt: skip


def private(**over):
    return {"kind": "private_dirs", "conf_file": "/etc/security/namespace.d/own.conf", "conf_text": "/tmp /tmp-inst/ user root\n", "paths": ["/tmp"], "excluded": ["root", "admin1"], "session_stack": "/etc/pam.d/common-session", **over}  # fmt: skip


def switched(c):
    """The private directories turned on in a window, as root of a host of its own: whose sessions
    end, whose processes outlive that, and what is taken back."""
    passwd = "root:x:0:0:root:/root:/bin/bash\nnobody:x:65534:65534::/:/usr/sbin/nologin\nadmin1:x:1900:1900::/home/admin1:/bin/bash\nalice:x:1001:1001::/home/alice:/bin/bash\nbob:x:1002:1002::/home/bob:/bin/bash\nsvc:x:1500:1500::/:/bin/bash\n"  # fmt: skip
    su = 'path=${!#}; path=${path#stat -c %i }; if [ -e /etc/security/namespace.d/own.conf ] && [ ! -e /broken ]; then mkdir -p "$path-inst/$3"; path=$path-inst/$3; fi; stat -c %i "$path"'  # fmt: skip
    ends = """case "$1" in list-users) cat /users; exit "$(cat /list-status 2>/dev/null || echo 0)" ;; esac
uid=${!#}; [ ! -e "/stop-$uid" ] || { kill "-$(cat "/stop-$uid")" $PPID; exec sleep 5; }; [ ! -e "/refuse-$uid" ] || { echo no >&2; exit 1; }
sed -i "/^$uid /d" /users; [ -e "/stuck-$uid" ] || for g in /sys/fs/cgroup/user.slice/user-$uid.slice/*/; do echo "populated 0" >"$g/cgroup.events"; done"""
    programs = {"su": su, "loginctl": ends, "scontrol": 'case "$*" in *"show res"*) echo "Reservation maintenance not found"; exit 1 ;; *) echo \'{"jobs": [], "errors": [], "meta": {}}\' ;; esac', "scancel": "exit 0", "systemctl": '[ "$1" != is-failed ] || { cat /failed 2>/dev/null || echo active; }', "sshd": "exit 0"}  # fmt: skip

    def session(uid, *pids, name="session-1.scope"):
        at = f"{GROUP}/user-{uid}.slice/{name}"
        return [[at, "dir", {}], [f"{at}/cgroup.procs", "file", {"text": "".join(f"{p}\n" for p in pids)}], [f"{at}/cgroup.events", "file", {"text": "populated 1\nfrozen 0\n"}], [f"{at}/cgroup.kill", "file", {"text": ""}]]  # fmt: skip

    tree = [
        ["/tmp-inst", "dir", {"mode": 0}], ["/tmp/of-alice", "file", {"text": "a", "uid": 1001}], ["/tmp/of-bob", "dir", {"uid": 1002}], ["/tmp/of-admin", "file", {"text": "x", "uid": 1900}], ["/tmp/of-root", "file", {"text": "r"}],
        ["/etc/pam.d/common-session", "file", {"text": "session optional pam_namespace.so\n"}], ["/etc/security/namespace.d", "dir", {}], ["/users", "file", {"text": "1001 alice\n1002 bob\n1900 admin1\n1500 svc\n120 gdm\nx y\n"}], *session(1001, 2), *session(1002, 3), *session(1002, 4, name="user@1002.service"), *session(1900, 5),
    ]  # fmt: skip
    beside = {
        "all ends": ([], {}, {}), "a process that ends late": ([["/stuck-1001", "file", {"text": ""}]], {}, {}), "loginctl silent": ([["/list-status", "file", {"text": "1"}]], {}, {}), "loginctl refuses one": ([["/refuse-1002", "file", {"text": ""}]], {}, {}), "settings that do not take": ([["/broken", "file", {"text": ""}]], {}, {}),
        "nobody to prove it with": ([], {}, {"login_users": ["admin1"]}), "no login at all": ([], {}, {"login_users": []}), "no stack": ([["/etc/pam.d/common-session", "file", {"text": "# pam_namespace.so\n"}]], {}, {}), "a manager that failed": ([["/failed", "file", {"text": "failed\n"}]], {}, {}), "settings there already": ([["/etc/security/namespace.d/own.conf", "file", {"text": private()["conf_text"]}]], {}, {}),
        "other settings there": ([["/etc/security/namespace.d/own.conf", "file", {"text": "# else\n"}]], {}, {}), "an entry in the way": ([["/tmp-inst/alice", "dir", {"uid": 1001}], ["/tmp-inst/alice/of-alice", "file", {"text": "mine", "uid": 1001}]], {}, {}), "no parent": ([["/tmp-inst", "gone", {}]], {}, {}), "a parent others read": ([["/tmp-inst", "dir", {"mode": 0o755}]], {}, {}),
        "one the directory does not name": ([["/users", "file", {"text": "1001 alice\n1002 1002\n1900 admin1\n"}]], {}, {}),
        "nested": ([["/tmp/enroot", "dir", {}], ["/tmp/enroot/user-1001", "dir", {"uid": 1001}]], {}, {"works": [private(nested=["/tmp/enroot"])]}), "a move before it that fails": ([], {}, {"works": [move(source="/etc/passwd", home_root="/home"), private()]}),
        "no site facts": ([], {}, {}), "broken site facts": ([], {}, {}),
        "stopped at the second session": ([["/stop-1002", "file", {"text": "TERM"}]], {}, {}), "interrupted at the second session": ([["/stop-1002", "file", {"text": "INT"}]], {}, {}), "killed at the second session": ([["/stop-1002", "file", {"text": "KILL"}]], {}, {}),
    }  # fmt: skip
    settings = ["/etc/security/namespace.d/own.conf", "file", {"text": private()["conf_text"]}]
    cut = {"phase": "running", "prepared": True, "carried": True, "work": {"private_dirs": AT + 5}}
    # What a run that was killed left: its mark and the settings; and settings nobody can remove.
    left = {
        "cut off before, the settings on": ([settings], cut, ()), "cut off before, the settings off": ([], cut, ()), "carried before, the settings on": ([settings], {**cut, "work": {}}, ()),
        "cut off before, waiting": ([settings], {**cut, "phase": "waiting"}, ()), "settings that stay, cut off before": ([settings], cut, ("at\tunlink\town.conf\t1\terrno\t30",)),
        "settings that stay, loginctl silent": ([["/list-status", "file", {"text": "1"}]], {}, ("at\tunlink\town.conf\t1\terrno\t30",)),
    }  # fmt: skip
    looks = (("tick", 0), ("tick", LONG - 100), ("check", 0), ("works", 60))
    after = (("tick", 60), ("tick", LONG + 60), ("works", 60), ("call-off", 60))
    every = [(name, *made, {}, (), looks) for name, made in beside.items()]
    every += [
        (name, more, {}, {}, before, hosts, after if before else looks[:1])
        for name, (more, before, hosts) in left.items()
    ]
    for name, more, spec, over, before, hosts, commands in every:
        gone = {path for path, *_ in more}
        whole = [entry for entry in tree if entry[0] not in gone] + [
            entry for entry in more if entry[1] != "gone"
        ]
        cfg = config(**{"works": [private()], "sshd_ports": [], "login_users": ["alice", "admin1"], "state_file": "/var/state/state.json", "textfile": "/var/prom/x.prom", "token_file": None, **over})  # fmt: skip
        state = {"window": START, "phase": "idle", "confirmed": given(cfg), **before}
        processes = [{"uid": uid, "term": term} for uid, term in ((1001, "ignore" if "late" in name else "die"), (1002, "die"), (1002, "ignore"), (1900, "die"), (1002, "die"))]  # fmt: skip
        spec = {"ids": "range", "root": True, "etc": {"passwd": passwd}, "programs": programs, "processes": processes, "tree": [*whole, ["/var/prom", "dir", {}], ["/var/state/state.json", "file", {"text": json.dumps(state)}]], **spec}  # fmt: skip
        for command, at in commands:
            files = world.files(spec, **{"c.json": json.dumps(cfg), "now": str(AT + at), "site.json": "{" if name == "broken site facts" else '{"service_uids": [1500]}'})  # fmt: skip
            c.out.append(Case(f"private dirs, {name}, {at} s: {command}", "maintenance_window", ("{dir}/c.json", command), files=files, fakes="", through=world.THROUGH, masks=MASKS, host=["?chown\treal", *hosts], abrupt="a signal ends it" if " at the second session" in name else "",
                              env={"CLUSTER_TOOLS_SITE": "{dir}/none.json" if name == "no site facts" else "{dir}/site.json", "JUDGE_NOW": "{dir}/now", "SUDO_USER": "admin1", "PATH": "/usr/sbin:/usr/bin"}))  # fmt: skip


def made_up(c):
    """Windows whose looks, people, faults and clock are drawn."""
    for seed in range(70):
        r = random.Random(seed)
        works = r.choice(([move()], [HAND], [move(), HAND], [move(), move(source="{dir}/other")]))
        fates = [""] * 12 + ["refused", "silent", "taken in silence", "killed before", "killed after"]
        words_ = ("jobs", "resv", "end", "scancel", "delete", "sshd", "runuser")
        opts = {w: [r.choice(fates) for _ in range(14)] for w in words_ if r.random() < 0.4}
        events = [None] * 9 + [{"resv": None}, {"resv": [AT, AT + r.randint(1, 30) * HOUR]}, {"unreadable": ["alice"]}, {"unreadable": []}, {"job": job(60 + seed, "user3", AT + DAY, cwd="{dir}/data")}, config(*works, end="2026-12-30T18:00"), config(HAND, move()), config(*works)]  # fmt: skip
        at, steps = -r.choice((3 * DAY, HOUR, 600)), []
        for _ in range(16):
            command = r.choice(("tick",) * 9 + ("works", "confirm", "confirm", "extend 45", "call-off", "check", "needs"))  # fmt: skip
            steps.append((at, r.choice(events), command))
            at += r.choice((60, 60, 1800, HOUR, 4 * HOUR, DAY)) if at < -HOUR or r.random() < 0.6 else 60
            if r.random() < 0.04:
                at += r.choice((-DAY, -HOUR, 2 * DAY))
        jobs = [job(i, r.choice(("user1", "user2", "zoe")), r.choice((AT - HOUR, AT + HOUR, AT + 3 * DAY, None)), cwd=r.choice(("{dir}/data/set", "/home/x")), state=r.choice(("RUNNING", "RUNNING", "PENDING"))) for i in range(1, r.randint(2, 7))]  # fmt: skip
        c.rounds(f"made up, {seed}", steps, config(*works, armed=r.random() < 0.7), live=c.world(*jobs, opts=opts, lingering=r.random() < 0.15), files={"other/b": "b"})  # fmt: skip


def cases():
    c = Cases()
    for part in (
        lives,
        placed,
        without,
        changed,
        hindered,
        slow,
        held,
        moves,
        told,
        states,
        words,
        switched,
        made_up,
    ):
        part(c)
    return c.out


BREAKS = [
    ('maintenance_window', '            and not unnamed(login)\n', ''),
    # The go-ahead, and each step that asks for it.
    ("maintenance_window", "return self.given() == self.window_id()", "return bool(self.given())"),
    ("maintenance_window", "        if not self.confirmed():\n            return f\"it is not", "        if False:\n            return f\"it is not"),
    ("maintenance_window", "        if self.host.now() < self.start:\n            return f\"it starts", "        if False:\n            return f\"it starts"),
    ("maintenance_window", "        if self.host.now() >= self.end():\n            return f\"it ended", "        if False:\n            return f\"it ended"),
    ("maintenance_window", "        if self.state[\"phase\"] in FINAL:\n            return f\"it is over", "        if False:\n            return f\"it is over"),
    ("maintenance_window", "        if self.acts and not self.confirmed():\n            return self.call_off()", "        if False:\n            return self.call_off()"),
    ("maintenance_window", "        elif self.acts and not self.confirmed():\n            status = self.lost()\n", ""),
    ("maintenance_window", "        self.take(f\"keep the cluster closed until {stamp(until)}\", by=\"scontrol\")\n", ""),
    ("maintenance_window", "            self.take(\"close the cluster\")\n", "            pass\n"),
    ("maintenance_window", "                self.take(f\"carry {work.label}\")\n", ""),
    ("maintenance_window", "run.state[\"phase\"] in FINAL or (run.acts and not run.only_finishes())", "False"),
    ("maintenance_window", "        elif now >= self.end():  # Slurm", "        elif phase == \"waiting\" and now >= self.end():  # Slurm"),
    ("maintenance_window", "if self.under_way() and before[1:2] != [self.cfg[\"end\"]]:", "if False:"),
    ("maintenance_window", "min(when(end), when(self.cfg[\"end\"]))", "when(self.cfg[\"end\"])"),
    ("maintenance_window", "            state[\"end\"] = self.cfg[\"end\"]  # one", "            pass  # one"),
    ("maintenance_window", "if self.state.get(\"lost\") != self.window_id():", "if True:"),
    # What Slurm says, and does not.
    ("maintenance_window", "if rc != 0 and f\"Reservation {self.cfg['name']} not found\" in out:", "if rc != 0:"),
    ("maintenance_window", "            there = {} if rc == 0 else self.reservation()", "            there = {}"),
    ("maintenance_window", "                return False\n        self.state[\"end\"]", "                pass\n        self.state[\"end\"]"),
    ("maintenance_window", "            if left is not None and not affected(", "            if not affected("),
    ("maintenance_window", "        if jobs is None:\n            return \"Slurm did not answer", "        if jobs is None:\n            return \"\"\n            return \"Slurm did not answer"),
    ("maintenance_window", "path == root or path.startswith(root.rstrip(\"/\") + \"/\")", "path.startswith(root)"),
    ("maintenance_window", "RUNNING = (\"RUNNING\", \"SUSPENDED\", \"COMPLETING\")", "RUNNING = (\"RUNNING\", \"COMPLETING\")"),
    ("maintenance_window", "(end is not None and end <= start)", "(end is not None and end < start)"),
    # The run.
    ("maintenance_window", "resumed = finish_only or self.only_finishes()", "resumed = finish_only"),
    ("maintenance_window", "                if running:\n                    raise Skip(f\"not carried: {running}\")\n", ""),
    ("maintenance_window", "                return [(work.label, str(e))]\n", "                pass\n"),
    ("maintenance_window", "if self.host.now() >= self.end() - 600:", "if False:"),
    ("maintenance_window", "if now >= self.end() - hours / 2 and not self.may_take():", "if False:"),
    ("maintenance_window", "        if problems:\n            raise Hold(\"; \".join(problems))\n", ""),
    ("maintenance_window", "raise Unanswered(", "raise Hold("),
    ("maintenance_window", "        self.state[\"skipped\"] = [[*s] for s in skipped]\n", ""),
    ("maintenance_window", "        if text not in self.state[\"notes\"]:\n", "        if True:\n"),
    ("maintenance_window", "        if not self.cfg[\"armed\"] or hand:", "        if hand:"),
    ("maintenance_window", "if self.state[\"phase\"] in FINAL:\n            return {\"jobs\": [], \"sessions\": None}", "if False:\n            return {\"jobs\": [], \"sessions\": None}"),
    # What people hear.
    ("maintenance_window", "NOTIFY_EVERY = 1800", "NOTIFY_EVERY = 1801"),
    ("maintenance_window", "        point = \"day\" if self.host.now() >=", "        point = \"day\" if self.state[\"looked\"] - 1200 >="),
    ("maintenance_window", "REMIND_BEFORE = (24 * 3600, 3600)", "REMIND_BEFORE = (24 * 3600, 3500)"),
    ("maintenance_window", "if (user, j) not in spoken", "if True"),
    ("maintenance_window", "            if told_key in told:\n                continue\n", ""),
    ("maintenance_window", "return text if self.acts else f\"{text}\\n{tr(enforcement.REPORT_ONLY)}\"", "return text"),
    # The private directories.
    ("maintenance_window", "            if activated and not through:", "            if False:"),
    ("maintenance_window", "            if wrong:\n", "            if False:\n"),
    ("maintenance_window", "            if not run.end_sessions(self.work[\"excluded\"]):", "            if not (run.end_sessions(self.work[\"excluded\"]) or True):"),
    ("maintenance_window", "            and uid not in services\n", ""),
    ("maintenance_window", "                        self.host.end_group(group, inode, force=True)\n", "                        pass\n"),
    ("maintenance_window", "        cleared = [login for login in logins if self.host.manager_failed(uids[login])]", "        cleared = []"),
    ("maintenance_window", '        if self.label in run.state["work"] and private_dirs.active', "        if False and private_dirs.active"),
    ("maintenance_window", '        if self.label in run.state["work"] and private_dirs.active', "        if private_dirs.active"),
    ("maintenance_window", "            try:\n                work.finish(self)\n", "            try:\n                pass\n"),
    ("maintenance_window", "    with proc.unwound():  # a work", "    if True:  # a work"),
    ("maintenance_window", "        except OSError as e:\n            run.note(", "        except ZeroDivisionError as e:\n            run.note("),
    # What the administrators hear, and Slurm of the cancel.
    ("maintenance_window", "        except Unreadable as e:\n", "        except ZeroDivisionError as e:\n"),
    ("maintenance_window", 'self.may_take(by="scontrol")', "self.may_take()"),
    ("maintenance_window", ", rule_cancel_comment(CANCEL_RULE))", ")"),
    ("maintenance_window", "                except OSError as e:\n                    self.host.log(", "                except OSError as e:\n                    str("),
    ("maintenance_window", "for j in sorted(jobs, key=order.record) if str", "for j in jobs if str"),
    ("maintenance_window", "        for job in sorted(jobs, key=order.record):\n            states", "        for job in jobs:\n            states"),
    ("maintenance_window", "    for job in sorted(jobs, key=order.record):\n        end", "    for job in jobs:\n        end"),
    ("maintenance_window", '"warning" if undone else "info"', '"info"'),
    ("maintenance_window", 'if self.start else ""', 'if False else ""'),
    ("maintenance_window", "*mentioning(self.admin_mention(), text, blocks)", "text, blocks"),
    ("maintenance_window", "hashlib.sha256(said.encode())", "hashlib.sha256(text.encode())"),
    # A rehearsal, and the proof of logins.
    ("maintenance_window", "        check_rehearsal(cfg, path)\n", "        pass\n"),
    ("maintenance_window", "        if not under(place, [tree]):", "        if False:"),
    ("maintenance_window", "wildcard = {\"0.0.0.0\": \"127.0.0.1\", \"::\": \"::1\"}", "wildcard = {}"),
    ("maintenance_window", "startswith(b\"SSH-\")", "startswith(b\"\")"),
    ("maintenance_window", "        except FileNotFoundError:\n            state = {}\n        except ValueError as e:", "        except OSError:\n            state = {}\n        except ValueError as e:"),
]  # fmt: skip
