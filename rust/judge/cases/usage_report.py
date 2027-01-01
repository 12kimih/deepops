"""usage_report: each of its runs through the whole program, over a Slack, a Prometheus and a Slurm
whose jobs change as they are cancelled (cluster.Cluster).

What ends people's jobs is judged hardest: the job judged is the job cancelled, whatever happens
between the look and the scancel; no data never means idle; nobody is told twice, nor told of what
did not go; and on report nothing is cancelled whatever else is set."""

import itertools
import json
import os
import sys

import stub
from cases import disk_report, idle, io_report, person_alerts, site_usage, usage_bill
from cluster import Cluster
from hosts import Host
from judge import NOW, ROOT, Case
from slack_stub import Fault, message

sys.path[:0] = [str(ROOT / "roles/cluster_tools_lib/files"), str(ROOT / "tests/lib")]
from cluster_tools import usage_report  # noqa: E402
from cluster_tools.person_alerts import COUNTS_MASK  # noqa: E402
from tool_config import REPORT  # noqa: E402

H = 3600
DAY = 86400
REPLIES = ROOT / "rust/judge/replies/slurm-26.05"
NODE = json.loads((REPLIES / "nodes.json").read_text())["nodes"][0]
CONFIG = {
    **REPORT, "reports": ["hourly", "weekly", "monthly", "disk"], "slack_token": "xoxb-1", "channel": "#status", "idle_hours": 6, "idle_util_threshold": 0, "user_map": {"ann": "UANN", "bob": "bob@example.org"}, "email_domain": "example.org",
    "state_file": "{dir}/state/state.json", "admin_channel": "#admin", "admin_mention": "<!subteam^S1>", "repeat_idle_gpu_hours": 50, "repeat_idle_share": 0.5, "repeat_weeks": 2, "people": ["ann", "bob"],
    "holds_on": False, "stale_days": 60, "idle_cancel": "enforce", "actions_file": "{dir}/state/actions.json", "actions_textfile": "{dir}/actions.prom", "success_textfile": "{dir}/ok-{{run}}.prom", "dm_metrics": "{dir}/dm.prom",
}  # fmt: skip
USERS = {"bob@example.org": "UBOB", "eve@example.org": "UEVE"}
MASKS = ((r"PID \d+", "PID N", "a process's own number"),)
# How the nodes are asked that end the processes of their logins; n1 is the one the report runs on.
WAY = {"argv": ["io-logins", "/etc/io.json", "serve"], "key": "k", "user": "u", "known_hosts": "kh", "hosts": {"n1": ""}}  # fmt: skip


def node(name, gpus=2, state=("MIXED",), **more):
    return {**NODE, "name": name, "gres": f"gpu:h100:{gpus}" if gpus else "", "state": list(state), "reason": "", "reason_set_by_user": "",
            "reason_changed_at": idle.value(0), **more}  # fmt: skip


NODES = [node("n1"), node("n2"), node("n9", 8), node("n10", 0)]
ONE = {"n1 0": idle.gpu(), "n1 1": idle.gpu(highest="93.5", recent="80")}


# What a file of the state is after a full disk or a power cut.
BROKEN = ("", "{", "[1]")


class Cases:
    def __init__(self):
        self.found = []

    def add(self, name, args=(), config=None, series=None, slurm=None, state=None, files=None, site=None, now=NOW,
            env=None, abrupt="", says="", sites=None, broken=None, on=None, stopped=None, changed=None, **slack):  # fmt: skip
        """CONFIG over CONFIG (None: without the key); SLURM {jobs, nodes, events, ...}; STATE {name:
        what a run of before left}; STOPPED (file, n): the run is killed as it writes that state for the
        n-th time; CHANGED: how many seconds ago slurm.conf was written, None for a host without one; ON the made-up host (hosts.Host) it runs on, with its processes."""
        here = Cluster(series, sites, broken, channels=("status", "admin", "log"), users=USERS, **slack)
        given = {
            **CONFIG,
            "prometheus_url": here.prometheus(),
            **(config(here) if callable(config) else config or {}),
        }
        given = {k: v for k, v in given.items() if v is not None}
        slurm = {"nodes": NODES, **(slurm or {})}
        made = {
            "config.json": json.dumps(given).replace("{{run}}", "{run}"),
            "site.json": json.dumps({"hosts": ["n9", "n2", "n10"], **(site or {})}),
            "rules.json": json.dumps({"qos_order": ["high", "low"]}),
            "now": str(now),
            **{f"slurm/{k}.json": json.dumps(v) for k, v in slurm.items()},
            **{
                f"state/{k}.json": v if isinstance(v, str) else json.dumps(v)
                for k, v in (state or {}).items()
            },
            **(files or {}),
        }
        made = {k: v for k, v in made.items() if v is not None}
        # The host the judge runs on has a slurm.conf of its own.
        more = {"host": ["?path\t/etc/slurm\t{dir}/etc-slurm"]}
        if changed is not None:
            made["etc-slurm/slurm.conf"] = ""
            more["prepare"] = lambda top: os.utime(top / "etc-slurm/slurm.conf", (now - changed + 0.5,) * 2)
        if on is not None:
            on.spec["beside"] = True
            more = on.case(env=env or {})
            made, env = {**more.pop("files"), **made}, more.pop("env")
            more = {
                "through": more["through"],
                "host": more["host"] if "host" in more else ["?path\t/etc/slurm\t{dir}/etc-slurm"],
            }
        if stopped is not None:
            abrupt = "the run is killed between two people"
            # What it was writing has a name of chance.
            left_ = f"/usr/bin/rm {{dir}}/state/.{stopped[0]}-*; kill -KILL $PPID"
            more["host"] = [*more["host"], f"at\trename\t{stopped[0]}\t{stopped[1]}\trun\t{left_}"]
        self.found.append(Case(name, "usage_report", ("--config", "{dir}/config.json", *args), fakes="cluster", server=here, files=made, abrupt=abrupt, says=says, masks=MASKS, **more,
                               env={**here.env, "CLUSTER_TOOLS_SITE": "{dir}/site.json", "CLUSTER_TOOLS_USAGE_CONFIG": "{dir}/rules.json", **(env or {})}))  # fmt: skip


def left(*jobs):
    """The hourly state after a cancel begun of JOBS whose run was killed: [(id, user, start)]."""
    return {
        str(n): {"t": NOW - 3000, "id": str(n), "label": str(n), "user": user, "run": [start, 0], "runtime": 7.5 * H, "gpus": [["n1", 0], ["n1", 1]],
                 "idle_on": [["n1", 0]], "util_peak": 0.0, "since": NOW - 3000 - 6 * H}
        for n, user, start in jobs
    }  # fmt: skip


def hourly(add):
    """The jobs that leave their GPUs idle, and the day's message."""
    series = idle.series_of(ONE)
    ours = [idle.job(1), idle.job(2, "bob", gres=("gpu:h100:1(IDX:1)",))]
    add("hourly: nothing runs", slurm={"jobs": []})
    # A login the I/O rule took is said by the processes that went, never beside them.
    went = {"n1 process 70 ann /home": {"label": "process rsync"}, "n1 login ann /home": {"label": "logins on n1", "login": True}}  # fmt: skip
    add("hourly: logins ended by the I/O rule", slurm={"jobs": []},
        state={"io": {"cancelled": {k: {"t": NOW - 60, "user": "ann", **v} for k, v in went.items()}}})  # fmt: skip
    add("hourly: a job leaving its GPU idle", series=series, slurm={"jobs": ours})
    # A person's jobs stand as every list has them, those an earlier run cancelled after them.
    held = {"n1 0": 4, "n1 1": 1, "n2 0": 3, "n2 1": 3, "n9 0": 2, "n9 1": 100}
    several = [idle.job(100, nodes="n9", gres=("gpu:h100:1(IDX:1)",)), idle.job(2, nodes="n9"), idle.job(3, nodes="n2", gres=("gpu:h100:2(IDX:0-1)",), partition="cpu,gpu"),
               idle.job(4, qos="low"), idle.job(1, qos="low", gres=("gpu:h100:1(IDX:1)",), partition="big"), idle.job(5, "bob", nodes="n2", partition="big")]  # fmt: skip
    many = idle.series_of({k: idle.gpu() for k in held})
    for name, facts in {"no order of its own": {}, "pools in its order": {"pools": ["big", "gpu", "cpu"]}, "nodes in its order": {"hosts": ["n9", "n2"]}}.items():  # fmt: skip
        for args in ((), ("--dry-run",)):
            add(f"hourly: one person leaves several GPUs idle, {name} {args}", args, series=many, slurm={"jobs": several}, site=facts)  # fmt: skip
    marked = {"job_state": ["CANCELLED"], "admin_comment": "cluster-rule-cancel gpu-idle"}
    before = [{**idle.job(n, ran=30 * H), **marked} for n in (20, 9)]
    begun = left(*((n, "ann", before[0]["start_time"]["number"]) for n in (20, 9)))
    add("hourly: jobs cancelled now and by a run that was killed", series=many, slurm={"jobs": [*several, *before]}, state={"state": {"idle_cancels": begun}})  # fmt: skip
    for mode in ("report", "off", None):
        add(f"hourly: idle_cancel {mode}", series=series, slurm={"jobs": ours}, config={"idle_cancel": mode})
        told = {"state": {"idle": {"1": {"since": NOW - 9 * H, "seen": NOW - H, "reported": NOW - H}}}}
        add(
            f"hourly: idle_cancel {mode}, said before",
            series=series,
            slurm={"jobs": ours},
            config={"idle_cancel": mode},
            state=told,
        )
    for args in (("--dry-run",), ("--to", "#admin"), ("--to", "UOPS"), ("--dry-run", "--to", "#admin")):
        add(f"hourly: a preview {args}", args, series=series, slurm={"jobs": ours})
        add(
            f"hourly: a preview {args}, no channel",
            args,
            series=series,
            slurm={"jobs": ours},
            config={"channel": ""},
        )
    # Between the look and the scancel: what is there is not what was judged.
    was = idle.job(1)
    for name, new in {
        "requeued": {"start_time": idle.value(NOW - 5)}, "requeued and waiting": {"job_state": ["PENDING"], "nodes": "", "gres_detail": []}, "suspended": {"job_state": ["SUSPENDED"], "suspend_time": idle.value(NOW - 5)},
        "suspended, at no time it says": {"job_state": ["SUSPENDED"]},
        "resumed": {"suspend_time": idle.value(NOW - 5)}, "on another GPU": {"gres_detail": ["gpu:h100:1(IDX:1)"]}, "on more GPUs": {"gres_detail": ["gpu:h100:2(IDX:0-1)"]}, "on another node": {"nodes": "n2"},
        "ended": {"job_state": ["COMPLETED"]}, "ending": {"job_state": ["COMPLETED", "COMPLETING"]}, "another's": {"user_name": "eve"}, "an array's now": {"array_job_id": idle.value(1), "array_task_id": idle.value(4)},
        "completing while it runs": {"job_state": ["RUNNING", "COMPLETING"]}, "without a start": {"start_time": idle.value(None)}, "marked by an administrator": {"admin_comment": "a note"},
    }.items():  # fmt: skip
        events = [{"on": "jobs", "at": 2, "set": {"1": new}}]
        add(f"hourly: judged, then {name}", series=series, slurm={"jobs": [was], "events": events})
        add(f"hourly: {name} at the first look", series=series, slurm={"jobs": [{**was, **new}]})
    add(
        "hourly: judged, then gone",
        series=series,
        slurm={"jobs": [was], "events": [{"on": "jobs", "at": 2, "gone": [1]}]},
    )
    # What Slurm says of the scancel.
    for name, event in {
        "refused": {"fail": "Access/permission denied"}, "timed out, done all the same": {"fail": "timed out", "done": True}, "done, the job completing": {"after": True, "set": {"1": {"job_state": ["CANCELLED", "COMPLETING"]}}},
        "done, the job going on": {"after": True, "set": {"1": {"job_state": ["RUNNING"]}}}, "done, the job ended by itself": {"after": True, "set": {"1": {"job_state": ["COMPLETED"]}}}, "done, the job forgotten": {"after": True, "gone": [1]},
        "done, the job requeued": {"after": True, "set": {"1": {"job_state": ["PENDING"]}}},
    }.items():  # fmt: skip
        add(
            f"hourly: scancel {name}",
            series=series,
            slurm={"jobs": ours, "events": [{"on": "scancel", **event}]},
        )
    for nth in (1, 2, 3):
        add(
            f"hourly: Slurm silent at call {nth} for jobs",
            series=series,
            slurm={"jobs": ours, "events": [{"on": "jobs", "at": nth, "fail": "timed out"}]},
        )
    add(
        "hourly: Slurm silent on nodes",
        series=series,
        slurm={"jobs": ours, "events": [{"on": "nodes", "at": 0, "fail": "timed out"}]},
    )
    two = [idle.job(n, user) for n, user in ((3, "bob"), (1, "ann"), (2, "ann"))]
    add("hourly: three jobs of two people", series=series, slurm={"jobs": two})
    add(
        "hourly: one of three refused",
        series=series,
        slurm={"jobs": two, "events": [{"on": "scancel", "at": 2, "fail": "no"}]},
    )
    tasks = [idle.job(100 + t, array_job_id=idle.value(100), array_task_id=idle.value(t)) for t in (0, 3)]
    add(
        "hourly: an array's tasks, one idle",
        series=series,
        slurm={"jobs": [tasks[0], {**tasks[1], "nodes": "n2"}]},
    )
    parts = [
        idle.job(50 + n, het_job_id=idle.value(50), het_job_offset=idle.value(n), nodes=f"n{n + 1}")
        for n in (0, 1)
    ]
    add("hourly: the first part of a heterogeneous job", series=series, slurm={"jobs": parts})
    young = {"state": {"idle": {"1": {"since": NOW - 60, "seen": NOW - 60}}}}
    add("hourly: idle, by a clock begun a minute ago", series=series, slurm={"jobs": ours}, state=young)
    # No data never means idle.
    for name, figures in {
        "no samples": {"minutes": None}, "no health": {"healthy": None}, "no fault answered": {"fault": None}, "a fault": {"fault": "1"}, "nothing of now": {"recent": None}, "no use": {"highest": None}, "seen just enough": {"minutes": "324"},
        "seen too little": {"minutes": "323"}, "busy an hour before": {"busy": "25000"}, "idle for the window alone": {"busy": "21600"}, "a use of no number": {"highest": "NaN"},
    }.items():  # fmt: skip
        add(f"hourly: {name}", series=idle.series_of({"n1 0": idle.gpu(**figures)}), slurm={"jobs": [was]})
    for name, answer in {"away": (503, "busy"), "silent on why": (500, ""), "no JSON": (200, "{"), "an error of its own": (422, '{"status": "error", "error": "parse error"}')}.items():  # fmt: skip
        add(f"hourly: Prometheus {name}", slurm={"jobs": [was]}, broken={"": answer})
    # A run that was killed between the scancel and the message.
    done = {**was, "job_state": ["CANCELLED"], "admin_comment": "cluster-rule-cancel gpu-idle"}
    start = was["start_time"]["number"]
    for name, now_is, accounting in (
        ("cancelled by the rule", [done], []), ("cancelled by its owner", [{**done, "admin_comment": ""}], []), ("running on", [{**was, "nodes": "n2"}], []), ("another run of it", [{**done, "start_time": idle.value(NOW - 60)}], []),
        ("forgotten, in the accounting", [], [("CANCELLED", start, "cluster-rule-cancel gpu-idle")]), ("forgotten, ended by itself", [], [("COMPLETED", start, "")]), ("forgotten, ended by itself, marked", [], [("COMPLETED", start, "cluster-rule-cancel gpu-idle")]), ("running on, marked", [{**done, "job_state": ["RUNNING"], "nodes": "n2"}], []), ("forgotten, of another start", [], [("CANCELLED", start - 1, "cluster-rule-cancel gpu-idle")]),
        ("forgotten, no mark", [], [("CANCELLED", start, "")]), ("forgotten by both", [], []),
    ):  # fmt: skip
        kept = [
            {
                **ACCOUNTING,
                "job_id": 1,
                "state": {"current": [s], "reason": "None"},
                "time": {**ACCOUNTING["time"], "start": at},
                "comment": {"administrator": c, "job": "", "system": ""},
            }
            for s, at, c in accounting
        ]
        for mode in ("enforce", "report"):
            add(
                f"hourly: a cancel begun, {name}, {mode}",
                slurm={"jobs": now_is, "accounting": kept},
                state={"state": {"idle_cancels": left((1, "ann", start))}},
                config={"idle_cancel": mode},
            )
    add(
        "hourly: a cancel begun, Slurm silent",
        series=series,
        slurm={"jobs": ours, "events": [{"on": "jobs", "at": 2, "fail": "timed out"}]},
        state={"state": {"idle_cancels": left((9, "ann", start))}},
    )
    old = {"9": {**left((9, "ann", start))["9"], "t": NOW - 2 * DAY}}
    add(
        "hourly: a cancel begun a day and a half ago, Slurm silent",
        series=series,
        slurm={"jobs": ours, "events": [{"on": "jobs", "at": 2, "fail": "timed out"}]},
        state={"state": {"idle_cancels": {"9": {**old["9"], "t": NOW - 1.5 * DAY}}}},
    )
    add(
        "hourly: a cancel begun days ago, Slurm silent",
        series=series,
        slurm={"jobs": ours, "events": [{"on": "jobs", "at": 2, "fail": "timed out"}]},
        state={"state": {"idle_cancels": old}},
    )
    add(
        "hourly: a cancel begun, damaged",
        series=series,
        slurm={"jobs": ours},
        state={"state": {"idle_cancels": {"1": {"id": "1"}, "2": 5}}},
    )
    # Slack away, a person nobody knows, a cluster that tells nobody.
    for name, faults in {"posts fail": [Fault("chat.postMessage", 0, status=500)], "no DM opens": [Fault("conversations.open", 0, error="cannot_dm_bot")], "no history": [Fault("conversations.history", 0, error="missing_scope")], "pins fail": [Fault("pins.add", 0, error="too_many_pins")]}.items():  # fmt: skip
        add(f"hourly: {name}", series=series, slurm={"jobs": ours}, faults=faults)
    add("hourly: a person not in Slack", series=series, slurm={"jobs": [idle.job(1, "zed")]})
    for medium, log, token in itertools.product(("slack", "none"), ("", "#log"), ("xoxb-1", "")):
        cfg = {"notify_medium": medium, "dm_log_channel": log, "slack_token": token}
        add(
            f"hourly: medium {medium}, log {log or 'none'}, {'a' if token else 'no'} token",
            series=series,
            slurm={"jobs": ours},
            config=cfg,
        )
        add(
            f"hourly: the same without a channel, {medium} {log} {token}",
            series=series,
            slurm={"jobs": ours},
            config={**cfg, "channel": ""},
        )
    # What the messages show.
    many = [
        idle.job(n, u, nodes=h, gres=(f"gpu:{t}:{k}(IDX:0-{k - 1})",), qos=q)
        for n, u, h, t, k, q in (
            (1, "ann", "n9", "h100", 8, "high"),
            (2, "bob", "n2", "a100", 2, "low"),
            (3, "a<b", "n1", "h100", 1, "high"),
        )
    ]
    waits = [
        idle.job(
            n,
            u,
            state=("PENDING",),
            nodes="",
            gres=(),
            ran=None,
            state_reason=r,
            submit_time=idle.value(NOW - s),
            array_task_string=t,
            array_job_id=idle.value(n if t else 0),
        )
        for n, u, r, s, t in (
            (10, "ann", "Priority", 90, ""),
            (11, "bob", "Resources", 7000, "1-9%2"),
            (12, "bob", "None", 5, ""),
            (13, "eve", "ReqNodeNotAvail, UnavailableNodes:n9", 5, ""),
        )
    ]
    down = [
        *NODES[:2],
        node(
            "n9",
            8,
            ("DOWN", "DRAIN"),
            reason="bad disk",
            reason_set_by_user="root",
            reason_changed_at=idle.value(NOW - DAY),
        ),
        node("n10", 0, ("IDLE", "DRAIN"), reason=""),
    ]
    figures = {
        "n9 0": idle.gpu(highest="50", recent="40"),
        "n9 1": idle.gpu(),
        "n2 0": idle.gpu(recent=None),
        "n1 0": idle.gpu(recent="1.5"),
    }
    add(
        "hourly: many jobs, nodes out",
        series=idle.series_of(figures),
        slurm={"jobs": [*many, *waits], "nodes": down},
        site={"dashboard_url": "https://g.example/d"},
        config={"idle_cancel": "report"},
    )
    hot = {"io": {"recent": {"ann /home": {"t": NOW - 60, "mount": "/home", "said": "I/O share ann 71%"}, "busy /data": {"t": NOW - 60, "mount": "/data", "said": "disk busy 99%"}, "old": {"t": NOW - 2 * H, "mount": "/x", "said": "y"}, "bad": 5},
                  "cancelled": {"78": {"t": NOW - 60, "user": "bob", "label": "process tar"}, "77": {"t": NOW - 60, "user": "ann", "label": "77"}}},
           "alerts": {"cancelled": {"79": {"t": NOW - 5, "user": "eve", "label": "79", "rule": "gpu-per-node"}, "80": {"t": NOW - 5, "user": "eve", "label": "80", "rule": "unrunnable-job"}}}}  # fmt: skip
    add("hourly: what other rules did", state=hot, slurm={"jobs": []})
    add(
        "hourly: what other rules did, told of one",
        state={**hot, "state": {"io_recorded": {"77": NOW - 60, "gone": 5}}},
        slurm={"jobs": []},
    )
    yesterday = {
        "t": NOW - DAY,
        "alloc": 3,
        "total": 12,
        "util": 41.5,
        "pending": 2,
        "idle_jobs": ["1", "2"],
        "cancelled": [["ann", "1"]],
    }
    for name, day in {
        "one sample": {"samples": [yesterday]}, "several": {"samples": [yesterday, {**yesterday, "alloc": 12, "util": None, "idle_jobs": ["2", "3"], "cancelled": []}, {**yesterday, "alloc": 7}]}, "none": {"samples": []},
        "from before cancels were kept": {"samples": [{k: v for k, v in yesterday.items() if k != "cancelled"}]}, "kept in Slack": {"samples": [yesterday], "kept": {"channel": "CSTATUS", "ts": f"{NOW - DAY}.000100", "replies": [], "sums": {"card": "x", "replies": []}}},
    }.items():  # fmt: skip
        day = {"date": "2026-12-25", "kept": None, **day}
        add(
            f"hourly: a new day after {name}",
            state={"state": {"day": day}},
            slurm={"jobs": ours},
            series=series,
            messages=[message("Daily GPU usage 2026-12-25", ago=DAY, channel="CSTATUS")],
        )
    # The states of other runs, which the hour's record names: refused, and no cancel held back.
    for other in ("io", "alerts"):
        for text in BROKEN:
            add(f"hourly: a damaged state of {other} {text!r}", state={other: text}, slurm={"jobs": ours}, series=series)  # fmt: skip
    for name, text in {
        "damaged": "{",
        "no object": "[1]",
        "odd entries": json.dumps(
            {
                "idle": {"1": {"since": True}, "2": {"since": "x"}, "3": 4},
                "users": {"ann": {"id": 5}},
                "day": {"date": 5},
                "io_recorded": {"x": "y"},
            }
        ),
    }.items():
        add(f"hourly: a state {name}", state={"state": text}, slurm={"jobs": ours}, series=series)


def configs(add):
    """What is refused before anything runs."""
    for name, change in {
        "no idle hours": {"idle_hours": 0}, "idle hours of a text": {"idle_hours": "6"}, "a key missing": {"people": None}, "a key nobody knows": {"nothing": 1}, "io minutes": {"io_minutes": 4}, "io busy": {"io_busy": 1.5},
        "a medium": {"notify_medium": "mail"}, "a cancel after the window": {"io_cancel_after_hours": 4}, "a window of days": {"io_cancel_window_hours": 25}, "a mode": {"idle_cancel": "yes"}, "a mode that is not off": {"gpu_per_node": "off"},
        "mounts of no path": {"io_mounts": ["home"]}, "mounts in a map": {"io_mounts": {"/home": {}}}, "a mode of true": {"unrunnable": True}, "no reports named": {"reports": None}, "mounts of a number": {"io_mounts": 5}, "a bill": {"bill": {"x": 1}}, "sources": {"sources": [{"name": "a"}]},
        "a pattern of mounts": {"disk_mounts": "/(home"}, "what a cleanup removed": {"scratch_removed": {"record": "x"}}, "whole days": {"stale_days": 1.5},
        "logins asked of no way": {"io_logins": {"hosts": {"n1": ""}}}, "logins at an address of a number": {"io_logins": {**WAY, "hosts": {"n1": 5}}}, "logins asked by a text": {"io_logins": {**WAY, "argv": "x"}},
    }.items():  # fmt: skip
        add(f"config: {name}", ("--dry-run",), config=change, slurm={"jobs": []})
    add("config: none", ("--config", "{dir}/none.json"))
    for args in (
        ("--day", "2026-12-20"), ("--day", "yesterday", "--disk"), ("--day", "2026-12-26", "--disk"), ("--day", "2026-12-9", "--disk"), ("--day", "2026-02-30", "--disk"), ("--day", "", "--disk"), ("--morning", "--disk"), ("--force",), ("--settle", "x"), ("--settle", "x", "--weekly"), ("--settle", "x", "--bill", "--force"), ("--settle", "x", "--bill", "--dry-run"), ("--bill",), ("--weekly", "--disk"), ("--nothing",), ("--help",), ("--bill", "--to", "#x"), ("--to", "UX"), ("extra",), ("--to",),
    ):  # fmt: skip
        add(f"asked {args}", args, slurm={"jobs": []})
    quiet = {"notify_medium": "none", "channel": "", "slack_token": ""}
    for args in (
        (),
        ("--weekly",),
        ("--monthly",),
        ("--disk",),
        ("--morning",),
        ("--ssh",),
        ("--alerts",),
        ("--io",),
        ("--to", "#x"),
        ("--to", "UX"),
        ("--io", "--to", "#x"),
        ("--alerts", "--to", "#x"),
    ):
        add(f"a cluster that tells nobody: {args}", args, config=quiet, slurm={"jobs": []})
    for said in ("active", "inactive", "failed", "", "odd"):
        for args in ((), ("--weekly",), ("--monthly",), ("--disk",), ("--morning",), ("--dry-run",)):
            add(
                f"the target of one host is {said or 'unsaid'}: {args}",
                args,
                config={"posts_with": "one.target"},
                files={"systemctl.txt": said + "\n"},
                slurm={"jobs": []},
            )


ACCOUNTING = json.loads((ROOT / "tests/cluster-tools/fixtures/slurm-26.05/accounting.json").read_text())[
    "jobs"
][0]


def held(rows, start, end, match="", threshold="0"):
    """What Prometheus says of the GPU-hours from START to END: [(labels, minutes held, idle)], the
    minutes of each spread over the days, an odd number left to the first."""
    by = "user, gpu_type, qos, job_id, account, host, device"
    util, days, series = usage_report.held_util(match), list(usage_report.day_windows(start, end)), {}
    for day, (first, last) in enumerate(days):
        minutes = max(round((last - first) / 60), 1)
        for query, n in ((f"{util}[{minutes}m:1m]", 1), (f"({util} <= {threshold})[{minutes}m:1m]", 2)):
            shares = [r[n] // len(days) + (r[n] % len(days) if day == 0 else 0) for r in rows]
            series[f"sum by ({by}) (count_over_time({query}))", float(last)] = [
                stub.sample(str(n), **r[0]) for r, n in zip(rows, shares) if n or day == 0
            ]
    return series


def of(user, minutes, idle_=0, gpu="h100", qos="high", job="7", account="lab", **more):
    labels = {
        "user": user,
        "gpu_type": gpu,
        "qos": qos,
        "job_id": job,
        "account": account,
        "host": "n1",
        "device": "nvidia0",
        **more,
    }
    return {k: v for k, v in labels.items() if v is not None}, minutes, idle_


# The GPU-hours of made-up people: several types and QoS, a GPU outside Slurm, one with no type, one
# of a type since renamed, and a tie.
HOURS = [of("ann", 90000, 6000), of("ann", 60 * 30, 60 * 30, "a100", "low", "8"), of("bob", 90000, 0), of("bob", 5), of("eve", 60 * 9.5, 100, None), of("root", 3000, 10, "h100", "unmanaged", ""),
         of("a<b", 600, 599, "old", "odd"), of("bob", 700, 30, qos="high_a", job="77"), of("bob", 300, 0, qos="gone", job="78"), of("dan", 2, 1), of("", 77), of("kim", 1440, 720, "h100", "(no job)")]  # fmt: skip
NAMED = {usage_report.RENAMED: [stub.sample("1", gpu_type="old", to="a100"), stub.sample("1", gpu_type="", to="x"), stub.sample("1", qos="high_a", to="high"), stub.sample("1", qos="gone", to="")],
         usage_report.CARD_TYPES: [stub.sample("1", host="n1", device="nvidia0", gpu_type="v100")]}  # fmt: skip
MONTH = (1796050800 - 30 * DAY, 1796050800)  # November in Seoul
TODAY = 1798210800  # 2026-12-26 00:00 there
MONDAY = TODAY - 5 * DAY
WEEK = (MONDAY - 7 * DAY, MONDAY)  # the calendar week before it


def periods(add):
    """The week and the month, and who idles week after week."""
    week, month = {**NAMED, **held(HOURS, *WEEK)}, {**NAMED, **held(HOURS, *MONTH)}
    for args in (
        ("--weekly",),
        ("--weekly", "--dry-run"),
        ("--weekly", "--to", "#admin"),
        ("--weekly", "--to", "UOPS"),
    ):
        add(f"weekly {args[1:]}", args, series=week)
    for args in (("--monthly",), ("--monthly", "--dry-run"), ("--monthly", "--to", "#admin")):
        add(f"monthly {args[1:]}", args, series=month)
    # Each is of the calendar's own days, whenever it runs, and one message: those that end next, in
    # the days the stand-ins' certificates are of.
    monday, first = TODAY + 2 * DAY, TODAY + 6 * DAY
    next_week = {**NAMED, **held(HOURS, TODAY - 5 * DAY, monday)}
    december = {**NAMED, **held(HOURS, MONTH[1], first)}
    for when, at in {"right after": 0, "at three in the morning": 3 * H, "six days on": 7 * DAY - 60}.items():
        for what, start, series in (("week", monday, next_week), ("month", first, december)):
            key = {"week": "gpu-week 2026-12-28", "month": "gpu-month 2026-12-01"}[what]
            about = {"event_type": "cluster_kept", "event_payload": {"key": key, "part": 0}}
            for had in ((), (message("x", ago=NOW - start, channel="CSTATUS", metadata=about),)):
                add(
                    f"{what}ly: {when}, {len(had)} there",
                    (f"--{what}ly",),
                    series=series,
                    now=start + at,
                    messages=list(had),
                )
    # A site's QoS: one that is gone reads as earlier, and a cluster without any has no column.
    plain = [of("ann", 9000, 60, qos=""), of("ann", 600, 6, "a100", "", "8"), of("bob", 90, 0, qos="")]
    unnamed = [*plain, of("root", 300, 1, "h100", "unmanaged", "")]
    for name, rules in {"names none": {}, "names two": {"qos_order": ["high", "low"]}, "names what is no QoS": {"qos_order": ["unmanaged"]}, "names one": {"qos_order": ["high"]}}.items():  # fmt: skip
        files = {"rules.json": json.dumps(rules)}
        for hours, rows in {"several": HOURS, "none": plain, "none, and some outside Slurm": unnamed}.items():
            add(f"weekly: a site that {name}, QoS held: {hours}", ("--weekly",), series=held(rows, *WEEK), files=files)  # fmt: skip
    add("weekly: nothing held", ("--weekly",))
    add("weekly: a minute held", ("--weekly",), series=held([of("dan", 2, 1)], *WEEK))
    minute = [of("ann", 600, 60), of("root", 2, 1, "h100", "unmanaged", "")]
    add("weekly: a minute outside Slurm", ("--weekly",), series=held(minute, *WEEK))
    add("monthly: nothing held", ("--monthly",))
    add("monthly: Prometheus away", ("--monthly",), broken={"": (503, "busy")})
    add(
        "weekly: another threshold",
        ("--weekly",),
        series={**NAMED, **held(HOURS, *WEEK, threshold="0.05")},
        config={"idle_util_threshold": 5},
    )
    add("weekly: a top of two", ("--weekly",), series=week, site={"status_top": 2})
    many = [
        of(f"user{n:02}", 6000 - n, n, "h100" if n % 3 else "a100", ("high", "low", "medium")[n % 3], str(n))
        for n in range(30)
    ]
    add("weekly: many people", ("--weekly",), series=held(many, *WEEK))
    add(
        "weekly: not posted",
        ("--weekly",),
        series=week,
        faults=[Fault("chat.postMessage", 0, error="channel_not_found")],
    )
    add(
        "weekly: posted before",
        ("--weekly",),
        series=week,
        messages=[
            message(
                "Weekly GPU usage",
                ago=100,
                channel="CSTATUS",
                metadata={
                    "event_type": "cluster_kept",
                    "event_payload": {"key": "gpu-week 2026-12-21", "part": 0},
                },
            )
        ],
    )
    # A job whose series lacks the QoS, by the accounting: one, several, or none.
    lacking = [
        of("ann", 600, 60, qos=""),
        of("bob", 300, 30, qos="", job="9_1"),
        of("eve", 100, 0, qos="", job="11"),
        of("dan", 60, 0, qos=None, job="12"),
    ]
    usage = [{**ACCOUNTING, "job_id": n, "user": u, "account": "lab", "qos": q, "cluster": c, "time": {**ACCOUNTING["time"], "start": s, "end": e}}
             for n, u, q, s, e, c in ((7, "ann", "high", WEEK[1] - 5 * H, WEEK[1] - 2 * H, "c"), (7, "ann", "low", WEEK[1] - 2 * H, 0, "c"), (11, "eve", "low", WEEK[1] - H, 0, "c"), (12, "dan", "", WEEK[1] - H, 0, "c"))]  # fmt: skip
    runs = {}
    for start, end in ((WEEK[1] - 5 * H, WEEK[1] - 2 * H), (WEEK[1] - 2 * H, WEEK[1])):
        runs |= held(
            [of("ann", 100, 10, qos=""), of("ann", 7, 7, qos="medium")],
            start,
            end,
            'job_id="7",user="ann",account="lab"',
        )
    add(
        "weekly: no QoS in the series",
        ("--weekly",),
        series={**held(lacking, *WEEK), **runs},
        slurm={"accounting": usage},
    )
    add(
        "weekly: no QoS in the series, one of an old name in the accounting",
        ("--weekly",),
        series={**held(lacking, *WEEK), **NAMED},
        slurm={"accounting": [{**usage[2], "qos": "high_a"}]},
    )
    # One that began before the week: its minutes of the week alone.
    long = [{**usage[0], "job_id": 20, "user": "kim", "qos": q, "time": {**ACCOUNTING["time"], "start": s, "end": e}} for q, s, e in (("high", WEEK[1] - 9 * DAY, WEEK[1] - 2 * H), ("low", WEEK[1] - 2 * H, 0))]  # fmt: skip
    both = {}
    for start, end in ((WEEK[0], WEEK[1] - 2 * H), (WEEK[1] - 2 * H, WEEK[1])):
        both |= held(
            [of("kim", 100, 10, qos="", job="20")], start, end, 'job_id="20",user="kim",account="lab"'
        )
    add(
        "weekly: no QoS, begun before the week",
        ("--weekly",),
        series={**held([of("kim", 600, 60, qos="", job="20")], *WEEK), **both},
        slurm={"accounting": long},
    )
    add(
        "weekly: no QoS, no accounting",
        ("--weekly",),
        series=held(lacking, *WEEK),
        slurm={"events": [{"on": "sacct", "at": 0, "fail": "away"}]},
    )
    heavy = held(
        [of("ann", 60 * 100, 60 * 60), of("bob", 60 * 100, 60 * 49), of("eve", 60 * 200, 60 * 99)], *WEEK
    )
    jobs = [idle.job(1), idle.job(2, "ann", gres=("gpu:h100:2(IDX:0-1)",)), idle.job(3, "bob")]

    def weeks(*idled, end=MONDAY):
        """The weeks a person idled so many hours of a hundred in, the last ended at END."""
        return [
            {"end": end - 7 * DAY * (len(idled) - 1 - n), "held": 100.0, "idle": float(h)}
            for n, h in enumerate(idled)
        ]

    before = MONDAY - 7 * DAY
    for name, state in {
        "the first week": {}, "a second in a row": {"ann": weeks(60, end=before), "eve": weeks(120, end=before)}, "a week between": {"ann": weeks(60, 0, end=before)}, "eight already": {"ann": weeks(*[60] * 9, end=before)}, "the same week again": {"ann": weeks(60)},
        "again after two": {"ann": [*weeks(70, 60, end=before), {"end": MONDAY, "held": 1.0, "idle": 1.0}]}, "kept later in its day": {"ann": weeks(60, 60, end=MONDAY + 9 * H)}, "one gone since": {"zed": weeks(60, end=before), "yan": [{"end": NOW - 60 * DAY, "held": 0.0, "idle": 0.0}]},
    }.items():  # fmt: skip
        for args in (("--weekly",), ("--weekly", "--to", "#admin")):
            add(
                f"weekly: idle GPUs, {name} {args[1:]}",
                args,
                series=heavy,
                state={"weekly": {"weeks": state}},
            )
    add("weekly: a damaged state", ("--weekly",), series=heavy, state={"weekly": "["})
    # Whom the administrators are told of, in the morning.
    twice = {"ann": weeks(60, 60)}
    gone = {"events": [{"on": "jobs", "at": 0, "fail": "away"}]}
    refused = {"faults": [Fault("chat.postMessage", 0, error="channel_not_found")]}
    for name, state, more in (
        ("nobody", {}, {}), ("one", twice, {}), ("two, one without a job", {**twice, "eve": weeks(0, 70, 99)}, {}), ("one week alone", {"ann": weeks(0, 60)}, {}), ("one week kept", {"ann": weeks(60)}, {}), ("most of a few hours", {"dan": [{**w, "held": 60.0} for w in weeks(49, 49)]}, {}),
        ("less than half", {"ann": [{**w, "held": 121.0} for w in weeks(60, 60)]}, {}), ("the last week not kept yet", {"ann": weeks(60, 60, end=before)}, {}), ("told already", twice, {"told": MONDAY}), ("told of the week before", twice, {"told": before}), ("told and changed since", {**twice, "bob": weeks(60, 60)}, {"told": MONDAY}),
        ("no administrators", twice, {"config": {"admin_channel": ""}}), ("nobody mentioned", twice, {"config": {"admin_mention": ""}}), ("never", twice, {"config": {"repeat_weeks": 0}}), ("Slurm away", twice, {"slurm": gone}), ("Slack refuses", twice, refused),
        ("no medium", twice, {"config": {"notify_medium": "none"}}),
    ):  # fmt: skip
        told = {"disk": {"repeated": {"end": more.pop("told")}}} if "told" in more else {}
        for args in (("--morning",), ("--morning", "--to", "#admin"), ("--morning", "--dry-run")):
            add(
                f"morning: idle GPUs, {name} {args[1:]}",
                args,
                **{"slurm": {"jobs": jobs}, **more},
                state={"weekly": {"weeks": state}, **told},
            )
    add("morning: a damaged state of the weeks", ("--morning",), state={"weekly": "["}, slurm={"jobs": jobs})
    ends = {"weekly": {"weeks": {"ann": weeks(60, 60, end=TODAY + 2 * DAY)}}}
    for day in range(9):
        at = TODAY + (2 + day) * DAY + 9 * H
        add(f"morning: day {day} after a week", ("--morning",), now=at, state=ends, slurm={"jobs": jobs})


TEAMS = {"max by (user, teams) (slurm_user_teams)": [stub.sample("1", user="ann", teams="l, k"), stub.sample("1", user="bob", teams="v"), stub.sample("1", user="eve")]}  # fmt: skip


def days(add):
    """The hours of the day message."""
    today = {**NAMED, **held(HOURS, TODAY, NOW), **idle.series_of(ONE)}
    for args in (("--to", "#admin"), ("--weekly",), ("--monthly",), ("--weekly", "--dry-run")):
        over = {"--weekly": WEEK, "--monthly": MONTH}.get(args[0], (TODAY, NOW))
        add(f"each person with their team {args}", args, series={**today, **held(HOURS, *over), **TEAMS}, slurm={"jobs": [idle.job(1)]})  # fmt: skip
    add("each person's team, which nothing answers", ("--to", "#admin"), series={**today, **{q: (503, "busy") for q in TEAMS}}, slurm={"jobs": [idle.job(1)]})  # fmt: skip
    add("hourly: today's hours", series=today, slurm={"jobs": [idle.job(1)]})
    add("hourly: today's hours, a preview", ("--to", "#admin"), series=today, slurm={"jobs": [idle.job(1)]})
    day = {
        "date": "2026-12-25",
        "kept": None,
        "samples": [
            {
                "t": NOW - DAY,
                "alloc": 3,
                "total": 12,
                "util": 41.5,
                "pending": 2,
                "idle_jobs": ["1"],
                "cancelled": [["ann", "1"]],
            }
        ],
    }
    add(
        "hourly: yesterday's hours",
        series={**today, **held(HOURS, TODAY - DAY, TODAY)},
        slurm={"jobs": []},
        state={"state": {"day": day}},
    )

    # What a message lacks is a part of its own: the hours, the hours of the day without a record.
    at = 1798210800 - DAY
    silent = {**{q: (503, "busy") for q, _ in (*held([], TODAY, NOW), *held([], TODAY - DAY, TODAY))}, **idle.series_of(ONE)}  # fmt: skip
    hour = day["samples"][0]
    for name, seen in {"no hour": [], "every hour": range(24), "all but one": range(1, 24), "some twice": [0, 0, 5]}.items():  # fmt: skip
        samples = [{**hour, "t": at + H * n + 300} for n in seen]
        for hours, series in {
            "told": {**today, **held(HOURS, TODAY - DAY, TODAY)},
            "not told": silent,
        }.items():
            add(f"hourly: a day with {name}, its GPU-hours {hours}", series=series, slurm={"jobs": []}, state={"state": {"day": {**day, "samples": samples}}}, site={"dashboard_url": "https://g.example/d"})  # fmt: skip


def pins(add):
    """What the status channel has pinned: the newest of each report."""

    def kept(key, ago, **more):
        about = {"event_type": "cluster_kept", "event_payload": {"key": key, "part": 0}}
        return message(key, ago=ago, channel="CSTATUS", metadata=about, **more)

    told = [kept("gpu-day 2026-12-25", DAY), kept("gpu-day 2026-12-24", 2 * DAY), kept("disk-day 2026-12-25", DAY - 60), kept("disk-day 2026-12-20", 6 * DAY),
            kept("gpu-week 2026-12-21", 5 * DAY), kept("gpu-week 2026-12-14", 12 * DAY), kept("gpu-month 2026-11-01", 25 * DAY), kept("gpu-month 2026-09-01", 71 * DAY)]  # fmt: skip
    old = {told[n]["ts"] for n in (1, 3, 5)}
    for args in ((), ("--weekly",), ("--monthly",), ("--disk",)):
        quiet = disk_report.series_of(disk_report.disk("n1:/home", 1000 * 2**30, 400 * 2**30, 500 * 2**30), quiet=True)  # fmt: skip
        series = quiet if args == ("--disk",) else None
        for name, config in {"all run": None, "two run": {"reports": ["hourly", "monthly"]}, "none runs": {"reports": []}}.items():  # fmt: skip
            add(f"pins: {args}, {name}", args, series=series, slurm={"jobs": []}, config=config, messages=told, pins=old)  # fmt: skip
        add(f"pins: {args}, none can be set", args, series=series, slurm={"jobs": []}, messages=told, pins=old, faults=[Fault("pins.add", 0, error="too_many_pins")])  # fmt: skip


def begun_by(rule, of="7", t=NOW - 300, user="ann", **more):
    """The state after a cancel of RULE begun on KEY whose run was killed."""
    if rule in ("gpu-per-node", "unrunnable-job"):  # an alert's: the notice's key, and whether it is told
        more = {"key": f"k{of}", "told": rule != "unrunnable-job", **more}
    return {of: {"t": t, "user": user, "rule": rule, "label": of, "said": f"said of {of}", **more}}


def killed(run, rule, **more):
    """What a run finds of the cancel an earlier one began: RUN is told a name, Slurm's side and
    the cancels begun."""
    mark = f"cluster-rule-cancel {rule}"
    job = {**idle.job(7), "job_state": ["CANCELLED"], "admin_comment": mark}
    listed = {
        "cancelled by the rule": job, "cancelled by its owner": {**job, "admin_comment": ""}, "cancelled by another rule": {**job, "admin_comment": "cluster-rule-cancel gpu-idle"},
        "running on": idle.job(7), "running on, marked": {**job, "job_state": ["RUNNING"]},
    }  # fmt: skip
    left_ = begun_by(rule, **more)
    for name, one in listed.items():
        run(f"a cancel begun, {name}", {"jobs": [one]}, left_)

    def forgotten(state="CANCELLED", comment=mark, job_id=7, **array):
        return {**ACCOUNTING, "job_id": job_id, "state": {"current": [state], "reason": "None"}, "comment": {"administrator": comment, "job": "", "system": ""}, **array}  # fmt: skip

    for name, kept in {
        "in the accounting": [forgotten()], "ended by itself": [forgotten("COMPLETED")], "no mark": [forgotten(comment="")], "of another number": [forgotten(job_id=8)], "by both": [],
    }.items():  # fmt: skip
        run(f"a cancel begun, forgotten, {name}", {"jobs": [], "accounting": kept}, left_)
    # An array's task goes by its label; tasks not started by a list the cancel empties.
    array = {"array_job_id": idle.value(100)}
    for name, one in {
        "a task": {**job, **array, "job_id": 103, "array_task_id": idle.value(3)}, "another task": {**job, **array, "job_id": 104, "array_task_id": idle.value(4)},
    }.items():  # fmt: skip
        run(f"a cancel begun, {name}", {"jobs": [one]}, begun_by(rule, "100_3", **more))
    pending = {**job, **array, "job_id": 100, "array_task_id": idle.value(4294967294)}
    for name, jobs in {"went": [pending], "wait on": [{**pending, "job_state": ["PENDING"], "admin_comment": ""}]}.items():  # fmt: skip
        run(
            f"a cancel begun, the tasks not started {name}",
            {"jobs": jobs},
            begun_by(rule, "100_[1-9%2]", **more),
        )
    for name, array_ in {"a task": {"job_id": 100, "task_id": idle.value(3)}, "another task": {"job_id": 100, "task_id": idle.value(4)}}.items():  # fmt: skip
        kept = [forgotten(job_id=103, array={**ACCOUNTING["array"], **array_})]
        for label in ("100_3", "100_[1-9%2]"):
            run(
                f"a cancel begun, forgotten, {name} for {label}",
                {"jobs": [], "accounting": kept},
                begun_by(rule, label, **more),
            )
    # Slurm silent: asked again at the next run, for two days.
    silent = {"jobs": [job], "events": [{"on": "jobs", "at": 1, "fail": "timed out"}]}
    for name, ago in {"": 300, " a day and a half ago": 1.5 * DAY, " two days ago": 2 * DAY}.items():
        run(f"a cancel begun{name}, Slurm silent", silent, begun_by(rule, t=NOW - ago, **more))
    # What only its own run knew, and what it still wrote down.
    run("a cancel begun and gone", {"jobs": [idle.job(7)]}, begun_by(rule, went=True, **more))
    for went_ in ({}, {"went": True}):
        run(f"a login process begun on {went_}", {}, begun_by(rule, "n1 7:1", process=True, **more, **went_))
    # Two of one person and one of another, in one message each.
    several = {**begun_by(rule, "9", user="bob", went=True), **begun_by(rule, "8", went=True), **left_}
    run("several cancels begun", {"jobs": [job]}, several)
    run("a cancel begun, of nobody on Slack", {"jobs": [job]}, begun_by(rule, user="zed", went=True, **more))
    # Slack does not say who a person is: that is said once, not at every run from then on.
    silent = [Fault("users.lookupByEmail", 0, status=500)]
    run("a cancel begun, Slack silent on who it is of", {"jobs": [job]}, begun_by(rule, user="zed", went=True, **more), faults=silent)  # fmt: skip
    # With nobody to tell they leave the record before anything else that may end the run.
    kept = "alerts.json" if more else "io.json"
    run("several cancels begun, nobody told, stopped at 2", {"jobs": [job]}, several, config={"slack_token": ""}, stopped=(kept, 2))  # fmt: skip
    # Stopped before the first is told, and between the two: the next run tells who is left.
    kept = "alerts.json" if more else "io.json"
    for nth in range(1, 5 if more else 3):
        run(f"several cancels begun, stopped at {nth}", {"jobs": [job]}, several, stopped=(kept, nth))
    damaged = {
        "1": 5,
        "2": {"t": NOW},
        "3": {**left_["7"], "t": "now"},
        "4": {**left_["7"], "said": 5},
        "5": {**left_["7"], "t": True},
    }
    run("cancels begun, damaged", {"jobs": [job]}, damaged)
    run("cancels begun, a list", {"jobs": [job]}, [1])


def left_behind(fired, on, bad, hog):
    """A job that could run until the cluster changed: moved, or told of."""
    whole = json.loads(usage_bill.slurm()["slurm/scontrol.partitions"])["partitions"][0]

    def partition(name, allowed="", most=None):
        limit = {} if most is None else {"cpus_per_node": idle.value(most)}
        return {**whole, "name": name, "qos": {**whole["qos"], "allowed": allowed}, "maximums": {**whole["maximums"], **limit},
                "nodes": {**whole["nodes"], "total": 2}}  # fmt: skip

    parts = [partition("cpu"), partition("gpu", "ALL"), partition("gpu.cpu", "ALL", 4), partition("gpu.cpu2", "ALL", 12), partition("big", "low,normal"), partition("other", "high"), partition("guests")]  # fmt: skip
    policy = {"cpu_partitions": "cpu,gpu,other,guests", "gpu_partitions": {"a10": ["gpu", "big"]},
              "partition_access": {"guests": {"lee": ""}}, "named_partitions": []}  # fmt: skip
    cpu = {**bad, "qos": "normal", "partition": "gpu", "tres_req_str": "cpu=20,mem=80G,node=1,billing=20", "restart_cnt": idle.value(0)}  # fmt: skip
    over = {**cpu, "state_reason": "PartitionCpuLimit", "priority": idle.value(10)}
    alert = [person_alerts.alert("unrunnable-job", job_id="88")]

    def run(name, job, asked=None, changed=5 * H, site=None, events=(), **more):
        state = {**on, **({"asked": {"88": {"t": NOW - 600, "user": "ann", "host": "n1", **asked}}} if asked is not None else {})}  # fmt: skip
        slurm = {"jobs": [job, hog], "partitions": more.pop("partitions", parts), "events": list(events)}
        site = {"submit_policy": policy} if site is None else site
        fired(f"left behind: {name}", alert, state={"alerts": state}, slurm=slurm, changed=changed, site=site, **more)  # fmt: skip

    jobs = {
        "a CPU job": cpu,
        "one its twin would hold": {**cpu, "tres_req_str": "cpu=12,mem=80G,node=1"},
        "a GPU job": {**cpu, "tres_req_str": "cpu=1,mem=4G,node=1,billing=1,gres/gpu=2,gres/gpu:a10=2"},
        "one requeued since": {**cpu, "submit_time": idle.value(NOW), "restart_cnt": idle.value(1)},
        "one submitted since": {**cpu, "submit_time": idle.value(NOW - H)},
        "one of a partition named alone": {**cpu, "partition": "guests"},
        "over a limit that fell": over,
        "over a limit that fell, as 26.05 says it": {**over, "state_reason": "PartitionConfig"},
        "within the limit after all": {**over, "tres_req_str": "cpu=12,mem=80G,node=1"},
        "over a limit, submitted since": {**over, "submit_time": idle.value(NOW - H)},
    }
    for name, job in jobs.items():
        run(name, job)
        run(f"{name}, where no slurm.conf is read", job, changed=None)
    run("no submit policy", cpu, site={})
    run("the partitions are not told", cpu, events=[{"on": "partitions", "at": 1, "fail": "timed out"}])
    run(
        "over a limit, the partitions are not told",
        over,
        events=[{"on": "partitions", "at": 1, "fail": "no"}],
    )
    for name, asked in {
        "two to go": {"left": True, "to": ["cpu", "gpu"]}, "one to go": {"left": True, "to": ["gpu.cpu,cpu"]}, "none to go": {"left": True, "to": []},
        "not left behind": {}, "asked a while ago": {"left": True, "to": ["cpu"], "t": NOW - 7201},
    }.items():  # fmt: skip
        for reason, job in {
            "judged": cpu,
            "over a limit": over,
            "runs": {**cpu, "job_state": ["RUNNING"]},
        }.items():
            run(f"{name}, {reason}", job, asked)
    two = {"left": True, "to": ["cpu", "gpu"]}
    for at in (0, 1):
        run(f"refused {'everywhere' if not at else 'once'}", cpu, two, events=[{"on": "update", "at": at, "fail": "Requested node configuration is not available"}])  # fmt: skip
        run(f"over a limit, refused {'everywhere' if not at else 'once'}", over, events=[{"on": "update", "at": at, "fail": "no"}])  # fmt: skip
    gone = {"left": True, "to": []}
    run("within its limit again right before the scancel", over, gone, events=[{"on": "jobs", "at": 2, "set": {"88": {"tres_req_str": "cpu=2"}}}])  # fmt: skip
    # A cancel of it whose run was killed is told as that run judged it.
    marked = {**cpu, "job_state": ["CANCELLED"], "admin_comment": "cluster-rule-cancel unrunnable-job"}
    for told in ({"told": True}, {"told": False}):
        begun = {**on, "begun": begun_by("unrunnable-job", "88", key="unrunnable-job n1 ann 88", **told)}
        for found in ([], alert):
            fired(f"left behind: a cancel begun {told}, its alert {bool(found)}", found, state={"alerts": begun}, slurm={"jobs": [marked, hog], "partitions": parts}, changed=5 * H)  # fmt: skip
    fired("left behind: stopped as it is told", alert, state={"alerts": {**on, "asked": {"88": {"t": NOW - 600, "user": "ann", "host": "n1", **gone}}}},
          slurm={"jobs": [cpu, hog], "partitions": parts}, changed=5 * H, stopped=("alerts.json", 4))  # fmt: skip


def alerts(add):
    """The jobs that go for what an alert says of them, and the messages of a run."""
    never = {
        "state": ("PENDING",),
        "state_reason": "BadConstraints",
        "priority": idle.value(0),
        "nodes": "",
        "gres": (),
        "ran": None,
    }
    bad, hog = idle.job(88, **never), idle.job(7, gres=("gpu:h100:3(IDX:0-2)",))
    both = [person_alerts.alert("unrunnable-job", job_id="88"), person_alerts.alert("gpu-per-node")]
    figures = person_alerts.figures(containers=3, outside=12, gpus=3, own=8 * 2**30, rate=30, burst=60)

    def fired(name, found, args=(), slurm=None, state=None, series=None, **more):
        given = {person_alerts.firing(): found, **figures, **(series or {})}
        config = {
            "unrunnable": "enforce",
            "gpu_per_node": "enforce",
            "rejudged_textfile": "{dir}/rejudged.prom",
            **more.pop("config", {}),
        }
        add(
            f"alerts: {name}",
            ("--alerts", *args),
            config=config,
            series=given,
            slurm={"jobs": [bad, hog], **(slurm or {})},
            state=state,
            **more,
        )

    on = {"enforced": {"unrunnable": NOW - DAY, "gpu_per_node": NOW - DAY}}
    asked = {**on, "asked": {"88": {"t": NOW - 600, "user": "ann", "host": "n1"}}}

    def went_on(name, slurm, begun, **more):
        fired(name, [], state={"alerts": {**on, "begun": begun}}, slurm=slurm, **more)

    killed(went_on, "gpu-per-node", key="gpu-per-node n1 ann 7")
    for rule in ("unrunnable-job", "gpu-per-node"):
        marked = {**hog, "job_state": ["CANCELLED"], "admin_comment": f"cluster-rule-cancel {rule}"}
        begun = begun_by(rule, "7", key=f"{rule} n1 7")
        for args in ((), ("--dry-run",), ("--to", "#admin")):
            fired(
                f"a cancel of {rule} begun {args}",
                both,
                args,
                state={"alerts": {**on, "begun": begun}},
                slurm={"jobs": [bad, marked]},
            )
        went_on(
            f"a cancel of {rule} begun, nobody told", {"jobs": [marked]}, begun, config={"slack_token": ""}
        )
        went_on(
            f"a cancel of {rule} begun, its DM fails",
            {"jobs": [marked]},
            begun,
            faults=[Fault("chat.postMessage", 0, status=500)],
        )
    # One nobody can tell the outcome of is not cancelled again meanwhile.
    fired(
        "a cancel begun of a job an alert names, Slurm silent",
        both,
        state={"alerts": {**on, "begun": begun_by("gpu-per-node")}},
        slurm={"events": [{"on": "jobs", "at": 1, "fail": "timed out"}]},
    )
    fired(
        "a cancel nobody can tell the outcome of",
        [person_alerts.alert("gpu-per-node", job_id="7")],
        state={"alerts": on},
        slurm={"events": [{"on": "scancel", "at": 1, "fail": "timed out"}, {"on": "jobs", "at": 2, "fail": "timed out"}]},
    )  # fmt: skip
    fired(
        "a level Prometheus does not give",
        both,
        state={"alerts": on},
        series={COUNTS_MASK: (503, "busy")},
    )
    fired("nothing", [])
    fired("the first run on enforce", both)
    fired("the next one", both, state={"alerts": on})
    for modes in itertools.product(("enforce", "report"), repeat=2):
        cfg = dict(zip(("unrunnable", "gpu_per_node"), modes))
        fired(f"modes {modes}", both, state={"alerts": asked}, config=cfg)
        fired(f"modes {modes}, a preview", both, ("--dry-run",), state={"alerts": asked}, config=cfg)
    fired("a preview elsewhere", both, ("--to", "#admin"), state={"alerts": asked})
    for ago in (0, 300, 599, 600, 601, 7199, 7200, 7201, DAY):
        fired(
            f"asked {ago} s ago",
            both,
            state={"alerts": {**on, "asked": {"88": {"t": NOW - ago, "user": "ann", "host": "n1"}}}},
        )
    left_behind(fired, on, {**bad, "submit_time": idle.value(NOW - 6 * H)}, hog)
    # What Slurm says of the job it was asked to judge anew.
    for name, new in {
        "waits again": {"state_reason": "Priority", "priority": idle.value(9)}, "waits at a priority": {"priority": idle.value(1)}, "is held by its owner": {"state_reason": "JobHeldUser"}, "is held by an administrator": {"state_reason": "JobHeldAdmin"},
        "runs": {"job_state": ["RUNNING"], "state_reason": "None"}, "ended": {"job_state": ["COMPLETED"]}, "was cancelled": {"job_state": ["CANCELLED"]}, "is another's": {"user_name": "eve"}, "has a note": {"admin_comment": "seen by an admin"},
    }.items():  # fmt: skip
        fired(f"asked, the job {name}", both, state={"alerts": asked}, slurm={"jobs": [{**bad, **new}, hog]})
        fired(
            f"asked, the job {name} right before the scancel",
            both,
            state={"alerts": asked},
            slurm={"events": [{"on": "jobs", "at": 2, "set": {"88": new}}]},
        )
        fired(
            f"to be asked, the job {name}", both, state={"alerts": on}, slurm={"jobs": [{**bad, **new}, hog]}
        )
    fired("asked, the job forgotten", both, state={"alerts": asked}, slurm={"jobs": [hog]})
    fired("asked, its alert gone", [], state={"alerts": asked})
    fired(
        "asked and back, counted before",
        both,
        state={"alerts": asked},
        slurm={"jobs": [{**bad, "job_state": ["RUNNING"]}, hog]},
        files={"rejudged.prom": "slurm_usage_report_jobs_rejudged_total{} 4\n"},
    )
    fired(
        "nothing asked, counted before",
        both,
        state={"alerts": on},
        files={"rejudged.prom": "slurm_usage_report_jobs_rejudged_total{} 4\n"},
    )
    several = {str(n): {"t": NOW - 700, "user": "ann", "host": "n1"} for n in (88, 9, 100)}
    fired(
        "asked of several",
        both,
        state={"alerts": {**on, "asked": several}},
        slurm={"jobs": [bad, hog, {**bad, "job_id": 9}, {**bad, "job_id": 100, "job_state": ["RUNNING"]}]},
    )
    tasks = idle.job(100, **never, array_job_id=idle.value(100), array_task_string="1-9%2")
    for name, job, label in (
        ("the tasks not started", tasks, "100_[1-9%2]"),
        ("a list of tasks cut short", {**tasks, "array_task_string": "1-9,..."}, "100_[1-9,...]"),
        ("tasks by the array's number", tasks, "100"),
    ):
        for state in (on, {**on, "asked": {label: {"t": NOW - 600, "user": "ann", "host": "n1"}}}):
            fired(
                f"{name}, {'asked' if 'asked' in state else 'to be asked'}",
                [person_alerts.alert("unrunnable-job", job_id=label)],
                state={"alerts": state},
                slurm={"jobs": [job]},
            )
    task = [idle.job(103 - t, array_job_id=idle.value(100), array_task_id=idle.value(t)) for t in (0, 3)]
    fired(
        "an array's task",
        [person_alerts.alert("gpu-per-node", job_id="100_3")],
        state={"alerts": on},
        slurm={"jobs": task},
    )
    # What holds a cancel back.
    hold = {
        "name": "w",
        "node_list": "n[2,9]",
        "start_time": idle.value(NOW - 9),
        "end_time": idle.value(NOW + 9),
        "flags": ["MAINT", "IGNORE_JOBS"],
    }
    for name, change in {
        "of maintenance over two nodes": {}, "of two nodes": {"flags": []}, "of one node, in maintenance": {"node_list": "n2"}, "of every node": {"node_list": "n[1-2,9-10]", "flags": []}, "to come": {"start_time": idle.value(NOW + 1)}, "just begun": {"start_time": idle.value(NOW)},
        "just over": {"end_time": idle.value(NOW)}, "without an end": {"end_time": idle.value(None)}, "without flags": {"flags": None}, "of no node": {"node_list": ""},
    }.items():  # fmt: skip
        fired(
            f"a reservation {name}",
            both,
            state={"alerts": asked},
            slurm={"reservations": [{**hold, **change}]},
        )
    fired("a window at the first run", both, slurm={"reservations": [hold]})
    for booted in (
        "2026-12-26T07:06:41",
        "2026-12-26T07:06:40",
        "2026-12-26T08:06:39",
        "2026-12-26T07:30:00",
        "soon",
        "2026-12-26",
    ):
        fired(
            f"slurmctld started {booted}",
            both,
            state={"alerts": asked},
            slurm={"config": f"Configuration data\nBOOT_TIME               = {booted}\nX = 1\n"},
        )
    fired("a start nobody says", both, state={"alerts": asked}, slurm={"config": "X = 1\n"})
    for what, at in itertools.product(("jobs", "config", "reservations", "scancel", "update"), (0, 1, 2)):
        silent = {"events": [{"on": what, "at": at, "fail": "timed out"}]}
        fired(
            f"Slurm silent on {what} at {at}",
            both,
            state={
                "alerts": {
                    **on,
                    "asked": {**asked["asked"], "9": {"t": NOW - 7300, "user": "ann", "host": "n1"}},
                }
            },
            slurm=silent,
        )
        fired(f"Slurm silent on {what} at {at}, to be asked", both, state={"alerts": on}, slurm=silent)
    fired(
        "Slurm silent on nodes",
        both,
        state={"alerts": asked},
        slurm={
            "reservations": [{**hold, "flags": []}],
            "events": [{"on": "nodes", "at": 0, "fail": "timed out"}],
        },
    )
    gone = {"told": {"tunnel n1 ann p nvidia0 7 ended": NOW - 60}}
    fired("one told a minute ago, gone since", [], state={"alerts": gone})
    refused = {"events": [{"on": "scancel", "at": 0, "fail": "no"}]}
    fired(
        "a cancel refused, by the record",
        both,
        state={"alerts": asked},
        slurm=refused,
        config={"dm_log_channel": "#log"},
    )
    # The messages.
    found = [
        person_alerts.alert(rule, user, outcome=o)
        for rule, user, o in (
            ("tunnel", "ann", "ended"),
            ("container-outside-slurm", "ann", "ended"),
            ("outbound-connections", "bob", None),
            ("process-outside-job", "eve", None),
            ("login-limits", "zed", None),
        )
    ]
    fired("several people", found)
    keys = {
        "told": {
            "tunnel n1 ann p nvidia0 7 ended": NOW - 60,
            "process-outside-job n1 eve p nvidia0 7": NOW - 900,
            "exposed-port n1 ann": 5,
            "login-load n1 bob": NOW - 9999,
        }
    }
    fired("several people, told before", found, state={"alerts": keys})
    fired(
        "several people, no DM opens", found, faults=[Fault("conversations.open", 0, error="cannot_dm_bot")]
    )
    for medium, log, token in itertools.product(("slack", "none"), ("", "#log"), ("xoxb-1", "")):
        fired(
            f"medium {medium}, log {log or 'none'}, {'a' if token else 'no'} token",
            found + both,
            state={"alerts": asked},
            config={"notify_medium": medium, "dm_log_channel": log, "slack_token": token},
        )
    fired(
        "the record cannot be written",
        found,
        config={"dm_log_channel": "#log"},
        faults=[Fault("chat.postMessage", 0, error="channel_not_found")],
    )
    fired(
        "cancelled before",
        both,
        state={
            "alerts": {
                **on,
                "cancelled": {
                    "7": {"t": NOW - 60, "user": "ann", "label": "7", "rule": "gpu-per-node"},
                    "6": {"t": NOW - 7200, "user": "ann", "label": "6"},
                    "5": 4,
                },
            }
        },
    )
    removed = {
        "scratch_space_purge_user_removed_timestamp_seconds": NOW - 60,
        "scratch_space_purge_user_removed_files": 12,
        "scratch_space_purge_user_removed_bytes": 3 * 2**30,
    }
    rows = {metric: [stub.sample(str(v), host="n1", user="ann")] for metric, v in removed.items()}
    fired("files removed", [], series=rows)
    fired(
        "files removed, told before",
        [],
        series=rows,
        state={
            "purged": {"told": {f"purged n1 ann {NOW - 60}": NOW - 30, "purged n1 bob 5": NOW - 91 * DAY}}
        },
    )
    record = {"at": NOW - 60, "people": {"ann": [["a/b", 2**30, 5], ["c", 2**31, 7]]}}
    reached = {
        "record": "{dir}/removed.json",
        "key": "k",
        "user": "u",
        "known_hosts": "kh",
        "hosts": {"n1": ""},
    }
    for name, text in {
        "whole": json.dumps(record),
        "of another run": json.dumps({**record, "at": 5}),
        "of no time": json.dumps({"people": {}}),
        "damaged": "{",
        "missing": None,
    }.items():
        fired(
            f"files removed, the record {name}",
            [],
            series=rows,
            config={"scratch_removed": reached},
            files={"removed.json": text},
        )
    fired(
        "files removed on a host nobody reaches",
        [],
        series=rows,
        config={"scratch_removed": {**reached, "hosts": {}}},
    )
    fired("files removed and an alert, in one message", found, series=rows)


def ssh(add):
    """The people whose new logins are refused."""

    def refused(name, people, args=(), state=None, **more):
        rows = {
            m: []
            for m in (
                "new_sessions",
                "refuse_sessions",
                "window_seconds",
                "block_start_seconds",
                "blocked_until_seconds",
            )
        }
        for host, user, count, start, until in people:
            for metric, v in (
                ("new_sessions", count),
                ("block_start_seconds", start),
                ("blocked_until_seconds", until),
            ):
                if v is not None:
                    rows[metric].append(stub.sample(str(v), host=host, user=user))
        for host in sorted({p[0] for p in people} - {"n0"}):
            rows["refuse_sessions"].append(stub.sample("60", host=host))
            rows["window_seconds"].append(stub.sample("600", host=host))
        series = {f"ssh_rate_{m}": v for m, v in rows.items()}
        add(
            f"ssh: {name}",
            ("--ssh", *args),
            config={"ssh_rate": True, **more.pop("config", {})},
            series=series,
            state=state,
            **more,
        )

    some = [
        ("login2", "ann", 75, NOW - 60, NOW + 540),
        ("login1", "ann", 20, NOW - 60, NOW + DAY),
        ("login1", "bob", None, NOW - 5.5, None),
        ("n0", "eve", 3, NOW, NOW + 60),
    ]
    add("ssh: no such rule here", ("--ssh",))
    refused("nobody", [])
    refused("three people", some)
    for args in (("--dry-run",), ("--to", "#admin"), ("--to", "UOPS")):
        refused(f"a preview {args}", some, args)
    refused(
        "told before",
        some,
        state={
            "ssh": {
                "told": {
                    "ssh block login1 ann": NOW - 60,
                    "ssh block gone zed": NOW - 899,
                    "ssh block long zed": NOW - 900,
                },
                "users": {"bob": {"id": "UOLD", "checked": NOW - 60}},
            }
        },
    )
    many = [
        (h, u, 75, NOW - 60, NOW + 540) for h in ("login2", "login10", "n9", "n2") for u in ("bob", "ann")
    ]
    refused("many hosts", many)
    for nth in (1, 2, 3):
        refused(f"three people, stopped at {nth}", some, stopped=("ssh.json", nth))
    refused("no DM opens", some, faults=[Fault("conversations.open", 0, error="cannot_dm_bot")])
    refused("a cluster that tells nobody", some, config={"notify_medium": "none", "dm_log_channel": "#log"})
    for text in BROKEN:
        for args in ((), ("--dry-run",), ("--to", "#admin")):
            refused(f"a damaged state {text!r} {args}", some, args, state={"ssh": text})


def disks(add):
    """The day's storage message, and the messages to people about their files."""
    G = 2**30
    full = [disk_report.person("n1:/home", "ann", 210 * G, 200 * G, warn=180 * G, hard=200 * G), disk_report.person("n1:/home", "bob", 190 * G, warn=180 * G, hard=200 * G), disk_report.person("n2:/data", "eve", 5 * G),
            disk_report.disk("n1:/home", 1000 * G, 400 * G, 500 * G), disk_report.folder("n1:/home", "/home/bob/old", "bob", 9 * G, 400), disk_report.project("n1:/home", "team", 60 * G, owners=("bob", "ann"), parts=[("a", "ann", "own", 40 * G)], warn=30 * G, hard=50 * G)]  # fmt: skip
    quiet, now_ = (
        disk_report.series_of(*full, quiet=True, since=float(TODAY - DAY)),
        disk_report.series_of(*full),
    )

    def purge(user, next_=NOW + 3 * DAY, **more):
        given = {"due_files": 5, "due_bytes": 7 * G, "next_timestamp_seconds": next_, **more}
        listed = {
            f"scratch_space_purge_{k}": [stub.sample(str(v), host="n1", user=user)] for k, v in given.items()
        }
        return {**listed, "scratch_space_purge_enforced": [stub.sample("1", host="n1")]}

    for args in (
        (),
        ("--dry-run",),
        ("--to", "#admin"),
        ("--day", "2026-12-20"),
        ("--day", "2026-12-25"),
        ("--day", "2026-12-20", "--to", "UOPS"),
    ):
        add(f"disk: {args}", ("--disk", *args), series={**quiet, **purge("ann")})
        add(f"disk: nothing counted {args}", ("--disk", *args), series=purge("ann"))
    # One day's is one message, whenever its run comes.
    about = {"event_type": "cluster_kept", "event_payload": {"key": "disk-day 2026-12-25", "part": 0}}
    for when, at in {"right after": 0, "five past": 300, "at three in the morning": 3 * H, "at the day's end": DAY - 1}.items():  # fmt: skip
        for had in ((), (message("x", ago=NOW - TODAY - 10, channel="CSTATUS", metadata=about),)):
            add(f"disk: {when}, {len(had)} there", ("--disk",), series=quiet, now=TODAY + at, messages=list(had))  # fmt: skip
    add(
        "disk: posts fail",
        ("--disk",),
        series={**quiet, **purge("ann")},
        faults=[Fault("chat.postMessage", 1, error="channel_not_found")],
    )
    for nth in (1, 2, 3):
        two = {k: v + purge("bob")[k] for k, v in purge("ann").items()}
        add(
            f"morning: files of two to go, stopped at {nth}",
            ("--morning",),
            series=two,
            stopped=("disk.json", nth),
        )
    for text in BROKEN:
        for args in ((), ("--dry-run",), ("--to", "#admin")):
            add(f"morning: a damaged state {text!r} {args}", ("--morning", *args), series=purge("ann"), state={"disk": text})  # fmt: skip
    for run in ("disk", "morning"):
        add(f"{run}: Prometheus away", (f"--{run}",), broken={"": (503, "x")})
    date = "2026-12-29"
    for name, more, state, slack in (
        ("told before", {}, {"purge_told": {f"purge n1 ann {date}": NOW - DAY}}, {}), ("told of another date", {}, {"purge_told": {"purge n1 ann 2026-12-20": NOW - 9 * DAY, "purge n1 old 2026-01-01": 5}}, {}), ("missed though told", {}, {"purge_missed": {f"purge n1 ann {date}": "no"}, "purge_told": {f"purge n1 ann {date}": NOW - DAY}}, {}), ("missed before", {}, {"purge_missed": {f"purge n1 ann {date}": "no", "purge n1 gone 2026-12-20": "no"}}, {}),
        ("grew since", {"listed_timestamp_seconds": NOW - 60}, {"purge_told": {f"purge n1 ann {date}": NOW - 8 * DAY}}, {}), ("grew since, not told again", {"listed_timestamp_seconds": NOW - 60}, {"purge_told": {f"purge n1 ann {date}": NOW - 8 * DAY}}, {"faults": [Fault("conversations.open", 0, status=500)]}),
        ("grew within a week", {"listed_timestamp_seconds": NOW - 60}, {"purge_told": {f"purge n1 ann {date}": NOW - 6 * DAY}}, {}), ("no DM opens", {}, {}, {"faults": [Fault("conversations.open", 0, error="cannot_dm_bot")]}), ("Slack silent", {}, {}, {"faults": [Fault("conversations.open", 0, how="gone")]}),
    ):  # fmt: skip
        add(
            f"morning: files to go, {name}",
            ("--morning",),
            series=purge("ann", **more),
            state={"disk": state},
            config={"purge_told_textfile": "{dir}/told.prom"},
            **slack,
        )
    add(
        "morning: files to go, a person not in Slack",
        ("--morning",),
        series=purge("zed"),
        config={"purge_told_textfile": "{dir}/told.prom"},
    )
    add(
        "morning: files to go on report",
        ("--morning",),
        series={**purge("ann"), "scratch_space_purge_enforced": [stub.sample("0", host="n1")]},
    )
    for medium, log, token in itertools.product(("slack", "none"), ("", "#log"), ("xoxb-1", "")):
        cfg = {
            "notify_medium": medium,
            "dm_log_channel": log,
            "slack_token": token,
            "purge_told_textfile": "{dir}/told.prom",
        }
        for run in ("disk", "morning"):
            add(
                f"{run}: medium {medium}, log {log or 'none'}, {'a' if token else 'no'} token",
                (f"--{run}",),
                series={**quiet, **purge("ann")},
                config=cfg,
            )
        add(
            f"alerts: the disk limits, medium {medium}, log {log or 'none'}, {'a' if token else 'no'} token",
            ("--alerts",),
            series=now_,
            config=cfg,
        )
    for name, state in {
        "new": {},
        "told": {
            "disk-notices": {
                "told": {
                    "n1 /home ann hard": NOW - 60,
                    "n1 /home project team bob hard": 5,
                    "n9 /x zed hard": NOW - 9999,
                }
            }
        },
    }.items():
        for holds in (True, False):
            add(
                f"alerts: the disk limits, {name}, holds {holds}",
                ("--alerts",),
                series=now_,
                state=state,
                config={"holds_on": holds},
            )


def shared(add):
    """The rule on a disk whose clients are slow, and the one on a filesystem."""
    at, rule = (
        io_report.at,
        {"io_mounts": ["/home", "/data"], "io_cancel_after_hours": 1, "io_cancel_window_hours": 3},
    )
    judged = {
        "max(deepops_io_heavy_share)": [stub.sample("0.4")],
        "max(deepops_io_heavy_slow_nodes)": [stub.sample("2")],
    }

    def rows(user="ann", jobs=(("7", 0.4), ("8", 0.1)), held_=7200, share=0.7, mount="/home", proven=None):
        out = [("job", at("n1", user, mount, job_id=j), s) for j, s in jobs] + [
            ("proven", at("n1", user, mount, job_id=j), s) for j, s in (jobs if proven is None else proven)
        ]
        return out + [
            ("share", at(user=user, mount=mount), share),
            ("held", at(user=user, mount=mount), held_),
            ("lately", at(user=user, mount=mount), 60),
        ]

    slow = [
        ("total", at(), 0.8),
        ("busy", at(), 0.97),
        ("slow_at", at(), 0.1),
        *(("slow", at(h, operation="READ"), 0.3) for h in ("n1", "n2")),
        ("busy", at(mount="/data"), 0.95),
        ("total", at(mount="/data"), 0.8),
    ]

    def run(name, found, args=(), config=None, slurm=None, state=None, series=None, **more):
        given = {**judged, **io_report.series_of([*found, *slow], window=10800), **(series or {})}
        jobs = [idle.job(n, user) for n, user in ((7, "ann"), (8, "ann"), (9, "bob"))]
        add(
            f"io: {name}",
            ("--io", *args),
            config={**rule, **(config or {})},
            series=given,
            slurm={"jobs": jobs, **(slurm or {})},
            state=state,
            **more,
        )

    def went_on(name, slurm, begun, **more):
        run(name, [], state={"io": {"begun": begun}}, slurm=slurm, **more)

    run("the people of teams", rows(), series=TEAMS)
    killed(went_on, "io-heavy")
    marked = {**idle.job(7), "job_state": ["CANCELLED"], "admin_comment": "cluster-rule-cancel io-heavy"}
    for args in ((), ("--dry-run",), ("--to", "#admin")):
        run(
            f"a cancel begun {args}, and one to come",
            rows(jobs=(("8", 0.4),)),
            args,
            state={"io": {"begun": begun_by("io-heavy")}},
            slurm={"jobs": [marked, idle.job(8)]},
        )
    went_on(
        "a cancel begun, nobody told", {"jobs": [marked]}, begun_by("io-heavy"), config={"slack_token": ""}
    )
    went_on(
        "a cancel begun, its DM fails",
        {"jobs": [marked]},
        begun_by("io-heavy"),
        faults=[Fault("chat.postMessage", 0, status=500)],
    )
    refused = {"on": "scancel", "at": 1, "fail": "timed out"}
    run("a scancel that fails", rows(), slurm={"events": [refused]})
    run(
        "a cancel nobody can tell the outcome of",
        rows(),
        slurm={"events": [refused, {"on": "jobs", "at": 2, "fail": "timed out"}]},
    )
    add("io: no mounts", ("--io",))
    run("nobody", [])
    run("a person who holds it", rows())
    run("a person not long enough", rows(held_=3599))
    run("just long enough", rows(held_=3600))
    run("long before, not now", [r for r in rows() if r[0] != "lately"])
    run("no share judged", rows(), series={q: [] for q in judged})
    run("never cancelled", rows(), config={"io_cancel_after_hours": 0})
    run("no proven part known", rows(proven=()))
    run("a part of it proven", rows(proven=(("8", 0.1),)))
    run(
        "two people, two mounts",
        rows()
        + rows("bob", (("9", 0.5),), mount="/data", share=0.6)
        + rows("bob", (("9", 0.2),), share=0.45),
    )
    for args in (("--dry-run",), ("--to", "#admin"), ("--to", "UOPS")):
        run(f"a preview {args}", rows(), args)
    for modes in itertools.product(("enforce", "report"), repeat=2):
        run(f"modes {modes}", rows(), config=dict(zip(("io_cancel_jobs", "io_end_processes"), modes)))
    said = {"7": {"t": NOW - 60, "user": "ann", "mount": "/home", "share": 0.5, "what": "job 7"}}
    old = {
        "5": {"t": NOW - DAY, "user": "a<b", "mount": "/home", "share": 0.51234, "what": "job 5"},
        "6": {
            "t": NOW - DAY - 60,
            "user": "bob",
            "mount": "/data",
            "share": 0.6,
            "what": "process tar (PID 5) on n1",
        },
        "x": 5,
    }
    for day in ("2026-12-26", "2026-12-25", ""):
        for more in ({}, {"admin_channel": ""}, {"notify_medium": "none", "slack_token": ""}):
            run(
                f"on report, said before, the list of {day or 'no day'} {more}",
                rows(),
                config={"io_cancel_jobs": "report", **more},
                state={"io": {"would": {**said, **old}, "would_day": {"day": day}}},
            )
    run(
        "on report, the list not posted",
        rows(),
        config={"io_cancel_jobs": "report"},
        state={"io": {"would": old, "would_day": {"day": "2026-12-25"}}},
        faults=[Fault("chat.postMessage", 0, error="channel_not_found")],
    )
    run(
        "cancelled before",
        rows(),
        state={
            "io": {
                "cancelled": {
                    "7": {"t": NOW - 60, "user": "ann", "label": "7"},
                    "6": {"t": NOW - 7200, "user": "ann", "label": "6"},
                },
                "holders": {
                    "ann /home": {"since": NOW - 9, "seen": NOW - 300},
                    "bob /home": {"since": 5, "seen": NOW - 10801},
                },
                "recent": {
                    "zed /home": {"t": NOW - 60, "mount": "/home", "said": "x"},
                    "old": {"t": NOW - 7200},
                    "odd": 5,
                },
            }
        },
    )
    half = {"cancelled": {"7": {"t": NOW - 1800, "user": "ann", "label": "7"}}}
    run("cancelled half an hour ago", rows(), state={"io": half})
    run("a job that ended", rows(), slurm={"jobs": [idle.job(8)]})
    run("a job another's by now", rows(), slurm={"jobs": [idle.job(7, "eve"), idle.job(8)]})
    run("Slurm silent on what runs", rows(), slurm={"events": [{"on": "squeue", "at": 1, "fail": "away"}]})
    run(
        "one cancel refused",
        rows(jobs=(("7", 0.3), ("8", 0.3))),
        slurm={"events": [{"on": "scancel", "at": 1, "fail": "no"}]},
    )
    run("no DM opens", rows(), faults=[Fault("conversations.open", 0, error="cannot_dm_bot")])
    for medium, log, token in itertools.product(("slack", "none"), ("", "#log"), ("xoxb-1", "")):
        run(
            f"medium {medium}, log {log or 'none'}, {'a' if token else 'no'} token",
            rows(),
            config={"notify_medium": medium, "dm_log_channel": log, "slack_token": token},
        )
    login = [("login", at("n1", "ann"), 0.5), *rows(jobs=())]
    run("a login on a node that ends none", login, config={"io_logins": {**WAY, "hosts": {"login1": ""}}})
    run("a login of nobody known here", login, config={"io_logins": WAY})


def logins(add):
    """The logins that hold a disk: their node is asked, here by its command or over the key, and what
    it says it ended is told as a cancelled job is."""
    at, mount = io_report.at, "/data"
    whose, both = at(user="user1", mount=mount), ("n1", "n2")

    def held_by(*sources, share=0.7, user="user1"):
        of = at(user=user, mount=mount)
        rows = [*sources, ("share", of, share), ("held", of, 7200), ("lately", of, 60), ("total", at(mount=mount), 0.9), ("busy", at(mount=mount), 0.97),
                *(("slow", at(h, mount=mount, operation="READ"), 0.3) for h in both)]  # fmt: skip
        return {
            "max(deepops_io_heavy_share)": [stub.sample("0.4")],
            **io_report.series_of(rows, window=10800),
        }

    def does(value, *hosts, measure="disk", user="user1"):
        pick = f'user="{user}",mountpoint="{mount}"'
        query = f"host_user_mount:login_read_bytes:rate5m{{{pick}}} + host_user_mount:login_write_bytes:rate5m{{{pick}}}" if measure == "disk" else f'host_user_mount_measure:fs_login_load:rate5m{{{pick},measure="{measure}"}}'  # fmt: skip
        return {query: [stub.sample(str(value), host=h) for h in hosts]}

    def row(pid=70, comm="rsync", part=0.9, done="ended"):
        return {"pid": pid, "comm": comm, "part": part, "done": done}

    def run(
        name,
        *rows,
        why="",
        args=(),
        config=None,
        series=None,
        slurm=None,
        says=None,
        over="",
        before=None,
        load=5e6,
    ):
        """ROWS: what the node answers, or SAYS, a script in its place; OVER the same over the key."""
        h = Host()
        answer = json.dumps({"mode": "enforce", "rows": list(rows), "why": why})
        for program, script in (("io-logins", says or f"echo '{answer}'"), ("ssh", over)):
            if script:
                h.program(program, f'echo "$SSH_ORIGINAL_COMMAND" >> asked-{program}\n{script}\n')
        # Of two asked at once either may be first: this host's is then no call the judge writes down.
        h.put("n1.sh", f"echo \"$SSH_ORIGINAL_COMMAND\" >> asked-n1\necho '{answer}'\n")
        rule = {"io_mounts": [mount], "io_cancel_after_hours": 1, "io_cancel_window_hours": 3, "io_logins": WAY, "user_map": {"user1": "U1"}, **(config or {})}  # fmt: skip
        one = held_by(("login", at("n1", "user1", mount), 0.7))
        add(f"io: a login, {name}", ("--io", *args), config=rule, series={**(series or one), **does(load, "n1", "n2")},
            state={"io": before or {}}, slurm=slurm, on=h)  # fmt: skip

    job = at("n1", "user1", mount, job_id="7")
    parts = (("login", at("n1", "user1", mount), 0.6), ("job", job, 0.4), ("proven", job, 0.4))
    run(
        "and a job after it", row(), series=held_by(*parts, share=1.0), slurm={"jobs": [idle.job(7, "user1")]}
    )
    run("one process ended", row())
    run("two processes ended", row(part=0.5), row(71, "`<!here>`_x_", 0.4))
    run("one still there", row(done="still there after SIGKILL"))
    run("one ended, one not", row(part=0.5), row(71, "cp", 0.4, "not ended: Permission denied"))
    run("on report", row(done="would"), config={"io_end_processes": "report"})
    said = {"n1 process 70 user1 /data": {"t": NOW - 60, "user": "user1", "mount": mount, "share": 0.5, "what": "x"}}  # fmt: skip
    run("on report, said before", row(done="would"), config={"io_end_processes": "report"}, before={"would": said, "would_day": {"day": "2026-12-26"}})  # fmt: skip
    run("nothing material", why="no login process does a material part of it now")
    run("not measured", why="not measured: this host runs no filesystem probe (roles/fs_usage)")
    run("that does nothing any more", row(), load=0)
    for name, says in {"no answer": "echo 'first' >&2; echo 'no: x' >&2; echo >&2; exit 2", "a silent failure": "exit 3", "a list": "echo '[1]'", "no rows": "echo '{}'", "no JSON": "echo '{'"}.items():  # fmt: skip
        run(name, says=says)
    for args in (("--dry-run",), ("--to", "#admin")):
        run(f"a preview {args}", row(), args=args)
    two = held_by(*(("login", at(h, "user1", mount), 0.5) for h in both), share=1.0)
    far = {"io_logins": {**WAY, "argv": ["/bin/sh", "{dir}/n1.sh"], "hosts": {"n1": "", "n2": "192.0.2.2"}}}
    there = json.dumps({"mode": "enforce", "rows": [row(80, "tar")], "why": ""})
    run("on two nodes", row(), series=two, config=far, over=f"echo '{there}'")
    run("on two nodes, one away", row(), series=two, config=far, over="echo 'ssh: no route' >&2; exit 255")
    run("on two nodes, one that ends none", row(), series=two)
    for ago in (600, 1200):
        gone = {
            "n1 login user1 /data": {"t": NOW - ago, "user": "user1", "label": "logins on n1", "login": True}
        }
        run(f"ended {ago} s ago", row(), before={"cancelled": gone})
    for measure in ("bytes", "meta"):
        judged = {"user_mount_measure:fs_share:judged": [stub.sample("1", measure=measure, **whose)]}
        run(f"by {measure}", row(), series={**held_by(("login", at("n1", "user1", mount), 0.7)), **judged, **does(9000, "n1", measure=measure)})  # fmt: skip


def sites(add):
    """The messages of a site of several clusters, of which some may be away."""
    MATCH = 'account=~"t1.*"'
    window = 6 * H

    def vectors(answer):
        return {q: [stub.sample(str(v), **labels) for labels, v in rows] for q, rows in answer.items()}

    own = {**vectors(site_usage.OWN), **NAMED, **held(HOURS, TODAY, NOW), **held(HOURS, TODAY - DAY, TODAY), **held(HOURS, *WEEK), **held(HOURS, *MONTH), **idle.series_of(ONE),
           "max by (job_id, node, gpu) (slurm_gpu_allocated)": [stub.sample("1", job_id="7", node="n1", gpu="0"), stub.sample("1", job_id="8", node="n1", gpu="1")], f"max by (job_id) (slurm_gpu_allocated offset {window}s)": [stub.sample("1", job_id="7")]}  # fmt: skip
    theirs = {
        **vectors(site_usage.SHARE),
        **held([of("ann", 600, 60, qos="high_t1"), of("zoe", 60, 0, qos="")], TODAY, NOW, MATCH),
        **held([of("ann", 600, 60)], *WEEK, MATCH),
    }

    def two(here):
        return {
            "sources": [
                {"name": "own", "url": here.prometheus("own")},
                {
                    "name": "share",
                    "url": here.prometheus("share"),
                    "match": MATCH,
                    "qos": {"high_t1": "high"},
                    "token": "secret",
                },
            ],
            "disk_mounts": "/|/media/.*",
        }

    def run(name, args=(), config=None, **more):
        def made(here):
            return {**two(here), **(config or {})}

        add(f"site: {name}", args, config=made, sites={"own": own, "share": theirs}, **more)

    away = {"broken": {"own": (503, "x")}}
    ours = {"jobs": [idle.job(1)]}
    kept = {
        "channel": "CSTATUS",
        "ts": f"{NOW - DAY}.000100",
        "replies": [],
        "sums": {"card": "x", "replies": []},
    }
    sample = {
        "t": NOW - DAY,
        "alloc": 3,
        "total": 16,
        "util": 41.5,
        "pending": 2,
        "pending_gpus": 5,
        "down": 0,
        "outside": 1,
        "cancelled": None,
        "idle_jobs": ["own:7"],
    }
    for name, more in {
        "all answer": {},
        "one is away": away,
        "both are away": {"broken": {"own": (503, "x"), "share": (500, "")}},
    }.items():
        for args in (
            (),
            ("--dry-run",),
            ("--to", "#admin"),
            ("--weekly",),
            ("--monthly",),
            ("--disk",),
            ("--disk", "--day", "2026-12-20"),
            ("--morning",),
        ):
            run(f"{name} {args}", args, slurm=ours, series=idle.series_of(ONE), **more)
        for day in (
            {"date": "2026-12-26", "samples": [sample], "kept": None},
            {"date": "2026-12-25", "samples": [sample, sample], "kept": kept},
            {"date": "2026-12-24", "samples": [], "kept": None},
        ):
            run(
                f"{name}, a day kept: {day['date']}",
                slurm=ours,
                state={"state": {"site_day": day}},
                messages=[message("x", ago=DAY, channel="CSTATUS")],
                **more,
            )

    def lacks(key, ago, *names):
        return message(
            key,
            ago=ago,
            channel="CSTATUS",
            metadata={
                "event_type": "cluster_kept",
                "event_payload": {"key": key, "part": 0, "lacks": list(names)},
            },
        )

    late = [lacks("gpu-day 2026-12-25", DAY, "own"), lacks("gpu-day 2026-12-24", 2 * DAY, "own"), lacks("gpu-day 2026-12-26", 600, "own"), lacks("disk-day 2026-12-26", 900, "own"), lacks("disk-day 2026-12-22", 4 * DAY, "own"),
            lacks("gpu-week 2026-12-21", 5 * DAY, "share"), lacks("gpu-month 2026-11-01", 6 * DAY, "own", "share"), lacks("gpu-day 2026-12-10", 16 * DAY, "own"), lacks("other 1", 700, "own"), lacks("gpu-day 2026-12-23", 3 * DAY, "gone")]  # fmt: skip
    past = {"state": {"site_past": {"2026-12-25": [sample], "2026-12-01": [sample], "2026-12-20": 5}}}
    for name, more in {"it is back": {}, "it is away yet": away}.items():
        run(f"messages that lack one, {name}", slurm=ours, messages=late, state=past, **more)
    # No month but the last is there to be taken for it.
    run("a month before the last that lacks one", slurm=ours, messages=[lacks("gpu-month 2026-10-01", 6 * DAY, "own")])  # fmt: skip
    for said in ("active", "inactive"):
        run(
            f"yesterday's kept by another host, this one is {said}",
            config={"posts_with": "one.target"},
            files={"systemctl.txt": said + "\n"},
            slurm=ours,
            messages=[lacks("gpu-day 2026-12-25", DAY)],
        )


def bills(add):
    """The bill of the period that ended, by the way of the reports."""
    parts = json.loads(usage_bill.slurm()["slurm/scontrol.partitions"])["partitions"]
    given = {**usage_bill.BILL, "smtp": {**usage_bill.SMTP, "host": "127.0.0.1", "port": 9}}
    runs = [
        usage_bill.run(1, "alice", "2026-11-20 00:00", "2026-11-20 10:00", 8, 2),
        usage_bill.run(2, "bob", "2026-11-09 12:00", "2026-11-10 12:00", 2),
    ]
    slurm = {"accounting": runs, "partitions": parts}
    sent = json.dumps({"2026-11-10": "2026-12-10T09:00:00"})
    for args in (("--dry-run",), (), ("--force",), ("--force", "--dry-run")):
        for name, files in (
            ("", {}),
            (", sent before", {"bills/state.json": sent}),
            (", a damaged record", {"bills/state.json": "{"}),
        ):
            add(
                f"bill: {args}{name}",
                ("--bill", *args),
                config={"bill": given},
                slurm=slurm,
                files={"bills/readme": "", **files},
            )
    add(
        "bill: no accounting",
        ("--bill", "--dry-run"),
        config={"bill": given},
        files={"bills/readme": ""},
        slurm={**slurm, "events": [{"on": "sacct", "at": 0, "fail": "away"}]},
    )


def cases():
    made = Cases()
    configs(made.add)
    hourly(made.add)
    days(made.add)
    pins(made.add)
    periods(made.add)
    alerts(made.add)
    ssh(made.add)
    disks(made.add)
    shared(made.add)
    logins(made.add)
    sites(made.add)
    bills(made.add)
    return made.found


U = "usage_report"
U = "usage_report"
U = "usage_report"
U = "usage_report"
U = "usage_report"
U = "usage_report"
U = "usage_report"
U = "usage_report"
U = "usage_report"
U = "usage_report"
U = "usage_report"
FEWER = (201, 200, "the filesystem rule's minutes are gone with it")
BREAKS = [
    ("cards", "PEOPLE = (\"user\", \"owner\")", "PEOPLE = (\"owner\",)"),
    ("cards", 'return f"{login} ({team})" if team else login', 'return f"{login} ({team})"'),
    (U, "f\"{cards.person(r['user'])} {hours_cell(r['held'])}\"", "f\"{r['user']} {hours_cell(r['held'])}\""),
    (U, "{cards.person(user)} {io_report.percent(share)}", "{user} {io_report.percent(share)}"),
    (U, '(j["user"], "order" not in j, j.get("order", order.natural(j["label"])))', '(j["user"], j["label"])'),
    (U, '"order" not in j, j.get', '"order" in j, j.get'),
    (U, 'key=lambda r: (order.gpu_type(r["gpu_type"]), order.qos(r["qos"]))', 'key=lambda r: (r["gpu_type"], order.qos(r["qos"]))'),
    (U, 'names = sorted({r["qos"] for r in mine}, key=order.qos)', 'names = sorted({r["qos"] for r in mine})'),
    (U, 'found["running"] and found["run"] == j["run"]', 'found["running"]'),
    (U, 'if found["running"] and found["run"]', 'if found["run"]'),
    (U, ' and set(j["idle_on"]) <= set(found["gpus"])', ''),
    (U, '                return True\n        journal(f"left', '                return True\n        return True\n        journal(f"left'),
    (U, 'j["state"], now, cfg["idle_hours"] * 3600', 'j["state"], now, 1'),
    (U, 'return cfg["idle_cancel"] != enforcement.OFF and', 'return'),
    (U, '            if not j["state"].get("reported"):', '            if True:'),
    (U, '        ends = []\n', '        pass\n'),
    (U, '        cancels[j["id"]] = begun(j, now)\n', ''),
    (U, '        if gone is False:\n            del cancels[j["id"]]\n', ''),
    (U, '        for j in cancelled:\n            del cancels[j["id"]]\n', ''),
    (U, 'BEGUN_DAYS = 2', 'BEGUN_DAYS = 1'),
    (U, '"since": r["since"] + now - r["t"]', '"since": r["since"]'),
    (U, 'if isinstance(v, dict) and set(v) == set(BEGUN)', 'if isinstance(v, dict)'),
    (U, 'and comment == mark', ''),
    (U, '"CANCELLED" in (state or [])\n            and comment', 'comment'),
    (U, '(tasks or name in (label, str(job_id)))', 'name in (label, str(job_id))'),
    (U, '(tasks or name in (label, str(job_id)))', 'True'),
    (U, 'and (start is None or num(began) == start)', ''),
    (U, '    if jobs if tasks else slurm.named(name, jobs):', '    if jobs:'),
    (U, 'kept = name.split("_")[0] if tasks else name', 'kept = name'),
    (U, 'r.get("went") or (not r.get("process") and went(', '(not r.get("process") and went('),
    (U, 'r.get("went") or (not r.get("process") and went(key, r["rule"]))', 'r.get("went") or went(key, r["rule"])'),
    (U, '            if now - r["t"] < BEGUN_DAYS * 86400:\n                continue\n            gone = False\n        if gone:', '            gone = False\n        if gone:'),
    (U, '            gone = False\n        if gone:', '            gone = True\n        if gone:'),
    (U, '            continue\n        del begun[key]\n', '            continue\n'),
    (U, '            continue\n        del begun[key]\n', '        del begun[key]\n'),
    (U, '    if [begun.pop(k) for k in keys if k in begun]:\n        save()\n', '    pass\n'),
    (U, '    if [begun.pop(k) for k in keys if k in begun]:\n        save()\n', '    [begun.pop(k) for k in keys if k in begun]\n'),
    (U, '        telling(begun, [k for _, keys in got for k in keys], save)\n    recent', '    recent'),
    (U, '        telling(begun, [job for *_, job in got], save)\n    if not', '    if not'),
    (U, '            save()  # as each is told, so a run that ends here tells nobody again\n        except', '        except'),
    (U, '            save()  # as each is told, so a run that ends here tells nobody again\n            save_others()\n', '            save_others()\n'),
    (U, '        save()\n        if error is not None and not isinstance', '        if error is not None and not isinstance'),
    (U, 'read_state(path, SENDER, refuse=True) or {}\n    idle', 'read_state(path, SENDER) or {}\n    idle'),
    (U, 'read_state(path, SENDER, refuse=True) or {}\n    return', 'read_state(path, SENDER) or {}\n    return'),
    (U, 'not in {n[5] for n in new}]', ']'),
    (U, 'if args.settle is not None and (not args.bill or args.force or args.dry_run):', 'if args.settle is not None and not args.bill:'),
    (U, '            failures.append(f"what the other rules cancelled: {e}")\n', '            pass\n'),
    (U, '        and all(isinstance(v.get(n), str) for n in texts)\n', ''),
    (U, '        and isinstance(v.get("t"), (int, float))\n', ''),
    (U, 'late = {} if preview else left_over(begun, now, failures)', 'late = left_over(begun, now, failures)'),
    (U, 'late = {} if preview else left_over(begun, now, failures)', 'late = {}'),
    (U, '        cancelled[key] = {"t": int(r["t"]), "user"', '        cancelled[key] = {"t": int(now), "user"'),
    (U, '        cancels.setdefault(r["user"], []).append((r["said"], [key]))\n', '        pass\n'),
    (U, '            **({} if "job" in j else {"process": True}),\n', ''),
    (U, '                save()\n                done = io_cancel(', '                done = io_cancel('),
    (U, '                begun[one]["went"] = True\n', ''),
    (U, '                elif done is False:\n                    del begun[one]\n', ''),
    (U, '                elif done is False:\n                    del begun[one]\n', '                else:\n                    del begun[one]\n'),
    (U, '            del begun[key]\n        save()\n', '            del begun[key]\n'),
    (U, '        failures.append(f"the level of {rule}: {e}")\n', '        raise\n'),
    (U, '    save()\n    gone = ladder.cancel(', '    gone = ladder.cancel('),
    (U, '        begun[job]["went"] = True\n', ''),
    (U, '    elif gone is False:\n        del begun[job]\n', ''),
    (U, '    elif gone is False:\n        del begun[job]\n', '    else:\n        del begun[job]\n'),
    (U, 'if (job := i["labels"].get("job_id")) in went_now else None', 'if (job := i["labels"].get("job_id")) else None'),
    (U, 'or job in begun:', ':'),
    (U, '        late = left_over(begun, now, failures)\n        for job', '        for job'),
    (U, '            del begun[job]\n        save()\n', '            del begun[job]\n'),
    (U, 'r["said"], r["key"],', 'r["said"], job,'),
    (U, 'r.get("told"), job)', 'r["rule"] not in person_alerts.QUIET, job)'),
    (U, 'r.get("told"), job)', 'True, job)'),
    (U, '"told": person_alerts.told(done)', '"told": True'),
    (U, 'policy_since() or now', 'policy_since()'),
    (U, '"to": slurm.elsewhere(record, partitions, policy)', '"to": []'),
    (U, '        except slurm.Error as e:\n            journal(f"job {job} of {a[\'user\']} was refused in {to}: {e}")\n            continue\n', '        except slurm.Error as e:\n            journal(f"job {job} of {a[\'user\']} was refused in {to}: {e}")\n            return False\n'),
    (U, 'asked[job] = {**a, "t": int(now)}', 'asked[job] = a'),
    (U, 'if slurm.job_unrunnable(record):  # Slurm', 'if True:  # Slurm'),
    (U, '            failures.append(f"reading the partitions: {e}")\n', '            pass\n'),
    (U, '{person_alerts.LEFT: "yes"} if a.get("left") else {}', '{}'),
    (U, 'ASKED_FOR, ASKED_UNTIL = 600, 7200', 'ASKED_FOR, ASKED_UNTIL = 601, 7200'),
    (U, 'ASKED_FOR, ASKED_UNTIL = 600, 7200', 'ASKED_FOR, ASKED_UNTIL = 600, 7201'),
    (U, 'ASKED_FOR, ASKED_UNTIL = 600, 7200', 'ASKED_FOR, ASKED_UNTIL = 600, 7199'),
    (U, '{"same": functools.partial(slurm.job_unrunnable, partitions=partitions), "waiting": True}', '{"waiting": True}'),
    (U, 'back += "CANCELLED" not in record["job_state"]', 'back += 1'),
    (U, 'if record is None or now - a["t"] > ASKED_UNTIL:', 'if record is None:'),
    (U, '        if not slurm.job_unrunnable(record, partitions):\n', '        if False:\n'),
    (U, '        if not slurm.job_unrunnable(record, partitions):\n', '        if not slurm.job_unrunnable(record):\n'),
    (U, 'functools.partial(slurm.job_unrunnable, partitions=partitions)', 'slurm.job_unrunnable'),
    (U, '                    and record.get("user_name") == item["user"]\n', ''),
    (U, '                    and slurm.job_unrunnable(record, partitions)\n', ''),
    (U, '                    slurm.judge_again(record, run)\n', ''),
    (U, 'or not os.path.exists(cfg["rejudged_textfile"])', 'or True'),
    (U, 'STARTED = 3600', 'STARTED = 3601'),
    (U, 'STARTED = 3600', 'STARTED = 3599'),
    (U, 'and len(held) > 1', 'and len(held) > 0'),
    (U, 'maintenance = "MAINT" in (r.get("flags") or []) and', 'maintenance ='),
    (U, 'maintenance or held >= nodes', 'maintenance'),
    (U, 'maintenance or held >= nodes', 'held >= nodes'),
    (U, '(num(r["start_time"]) or 0) <= now <', '(num(r["start_time"]) or 0) < now <'),
    (U, 'num(r["end_time"]) or now + 1', 'num(r["end_time"]) or 0'),
    (U, '    out = [] if why else judged_again(', '    out = judged_again('),
    (U, '        elif why or JOB_CANCELS[rule] in begins:', '        elif JOB_CANCELS[rule] in begins:'),
    (U, '        elif why or JOB_CANCELS[rule] in begins:', '        elif why:'),
    (U, '        elif job in cancelled or job in asked or', '        elif job in cancelled or'),
    (U, '        elif job in cancelled or job in asked or', '        elif job in asked or'),
    (U, '    for key in set(enforced) - on:\n        del enforced[key]\n', ''),
    (U, '        asked.clear()\n', '        pass\n'),
    (U, '            elif len(failures) > before:\n                out.append(item)', '            elif False:\n                out.append(item)'),
    (U, 'if isinstance(v, dict) and now - v.get("t", 0) < RECENT_HOURS * 3600}  # fmt: skip\n    failures', 'if isinstance(v, dict)}\n    failures'),
    (U, '        if load <= 0:\n', '        if load < 0:\n'),
    (U, '    if answer.get("why", "").startswith(io_logins.UNMEASURED):', '    if False:'),
    (U, '        if r["done"] not in (io_logins.ENDED, io_logins.WOULD):', '        if False:'),
    (U, ' or item.get("login")):', '):'),
    (U, 'if not v.get("login") or now - v.get("t", 0)', 'if now - v.get("t", 0)'),
    (U, 'logins=cfg["io_logins"].get("hosts", ())', 'logins=()'),
    (U, '                failures += wrong\n', ''),
    (U, '                only += listed\n', ''),
    (U, '                if there:\n                    cancelled[one] = {', '                if False:\n                    cancelled[one] = {'),
    ("bot_serve", "[-1][:200]", "[0][:200]"),
    (U, '    if not cfg["ssh_rate"]:\n', '    if False:\n'),
    (U, 'sorted(starts.items(), key=lambda r: (order.host(r[0][0]), r[0][1]))', 'sorted(starts.items())'),
    (U, 'due = set(notices.due(keys, told, now, clear=0))', 'due = set(notices.due(keys, told, now))'),
    (U, 'kind=kinds.pop() if len(kinds) == 1 else "alerts"', 'kind=kinds.pop()'),
    (U, '        if not is_told:', '        if False:'),
    (U, 'if round(r["held"], 1) > 0][: top or cards.top()]', 'if r["held"] > 0][: top or cards.top()]'),
    (U, 'peak = max(s["alloc"] for s in samples)', 'peak = samples[-1]["alloc"]'),
    (U, '"act" if cancelled else "ok")] if told else [])', '"act" if cancelled else "ok")] if True else [])'),
    (U, 'if day.get("date") and day["date"] != today:', 'if False:'),
    (U, 'if jid not in recorded and isinstance(item, dict)', 'if isinstance(item, dict)'),
    (U, '    for jid in [k for k in recorded if k not in cancelled]:\n        del recorded[jid]\n', ''),
    (U, 'item.get("rule") in person_alerts.QUIET or', 'False or'),
    (U, 'and item.get("t", 0) >= since and item.get("mount")', 'and item.get("mount")'),
    (U, 'sorted(cancelled.items())', 'cancelled.items()'),
    (U, 'key=lambda kv: -kv[1]["gpus"]', 'key=lambda kv: kv[1]["gpus"]'),
    (U, "{r.split(',')[0][:32]}", '{r[:32]}'),
    (U, '                if labelled:\n                    continue\n', ''),
    (U, 's, e = max(run_start, start), min(run_end or end, end)', 's, e = run_start, min(run_end or end, end)'),
    (U, 'labels["gpu_type"] = labels.get("gpu_type") or card_type(labels)', 'labels["gpu_type"] = labels.get("gpu_type") or ""'),
    (U, 'if labels.get(label) and labels.get("to"):', 'if label != "qos" and labels.get(label) and labels.get("to"):'),
    (U, 'retired["qos"].get(q, q)) for s, e, q in r]', 'q) for s, e, q in r]'),
    (U, 'RETIRED_OUTSIDE_SLURM = ("(no job)", "outside_slurm")', 'RETIRED_OUTSIDE_SLURM = ("outside_slurm",)'),
    (U, 'if round(held, 1) <= 0:\n        return []', 'if held <= 0:\n        return []'),
    (U, 'f"{hours:,.0f}h" if hours >= 10', 'f"{hours:,.0f}h" if hours > 10'),
    (U, 'KIND_PEOPLE = 3', 'KIND_PEOPLE = 4'),
    (U, 'len({q for _, _, q in r}) == 1', 'True'),
    (U, 'if w["end"] < end]', ']'),
    (U, '    end -= timedelta(days=end.weekday())\n', ''),
    (U, 'WEEKS_KEPT = 8', 'WEEKS_KEPT = 9'),
    (U, 'w["idle"] >= cfg["repeat_idle_gpu_hours"] and', 'True and'),
    (U, 'and share >= cfg["repeat_idle_share"]', ''),
    (U, 'n > 0 and len(ws) >= n and', 'n > 0 and'),
    (U, 'if not any(w["held"] for w in weeks[user]):', 'if False:'),
    (U, 'for k, e in purge["due"].items() if e.get("enforced", True)', 'for k, e in purge["due"].items()'),
    (U, 'told.pop(key, None) if key in again else None', 'None'),
    (U, '        if error is not None and earlier is not None:\n            told[key] = earlier\n', ''),
    (U, '    keys |= again | (set(missed) & set(entries))', '    keys |= again'),
    (U, '    for key in set(missed) - set(entries):\n        del missed[key]\n', ''),
    (U, 'known = {*order.site_qos(), OUTSIDE_SLURM, ""}', 'known = {*order.site_qos()}'),
    (U, 'if len(known) == 2:', 'if False:'),
    (U, 'if names == [""]:', 'if False:'),
    (U, 'if body and all(row[1] == "-" for row in body):', 'if False:'),
    (U, 'if seen < DAY_HOURS:', 'if False:'),
    (U, 'lacks = [] if hours is not None else [NO_HOURS]', 'lacks = []'),
    (U, 'lacks = [] if report.get("hours") is not None else [NO_HOURS]', 'lacks = []'),
    (U, 'run_ in runs', 'True'),
    (U, 'days=WEEK_DAYS)).timestamp()', 'days=WEEK_DAYS + 1)).timestamp()'),
    (U, 'for name in site_usage.silent(missing)])', 'for name in site_usage.silent(missing)[:1]])'),
    (U, 'PIN_LOOKBACK = 70 * 86400', 'PIN_LOOKBACK = 20 * 86400'),
    (U, 'day = args.day or dates.day(last_day()[0])', 'day = dates.day(last_day()[0])'),
    (U, 'end, since=start)', 'time.time(), since=start)'),
    (U, 'end, since=start)', 'end)'),
    (U, 'missing, at = [], day_window(day)[1]', 'missing, at = [], time.time()'),
    (U, 'if weeks[u][-1]["end"] == end]', ']'),
    (U, ' or state.get("repeated", {}).get("end") == end:', ':'),
    (U, '    state["repeated"] = {"end": end}\n', ''),
    (U, '("weekly", "monthly", "disk", "morning")', '("weekly", "monthly")'),
    (U, '        failures.append(f"the notice of repeated idle GPU use: {e}")\n', '        pass\n'),
    (U, '        failures.append(f"the scratch cleanup\'s notices: {e}")\n', '        pass\n'),
    (U, '        if made(cfg):\n            failures += purge', '        if True:\n            failures += purge'),
    (U, 'if day_window(text)[1] > time.time():', 'if False:'),
    (U, 'and not posts and not args.to:\n        ap.error("this cluster has no status', 'and False:\n        ap.error("this cluster has no status'),
    (U, 'if now - v.get("t", 0) >= RECENT_HOURS * 3600]:\n        del cancelled', 'if False]:\n        del cancelled'),
    (U, '            ended = {job for p in now_held.values() for _, job, _ in p["jobs"]} - running', '            ended = set()'),
    (U, '            failures.append(f"asking Slurm which jobs run, so nothing was cancelled: {e}")\n            cancels = False\n', '            failures.append(f"asking Slurm which jobs run, so nothing was cancelled: {e}")\n'),
    (U, 'due = {k for k, r in records.items() if jobs[k] and ladder.cancel_due(r, now, after)}', 'due = {k for k, r in records.items() if jobs[k]}'),
    (U, 'going = set() if preview else due', 'going = due'),
    (U, '            if "job" in j and not enforced(j):\n                continue\n', ''),
    (U, '            if io_report.source_id(j) not in would:', '            if True:'),
    (U, 'isinstance(v, dict) and io_day(v) >= today}', 'isinstance(v, dict)}'),
    (U, '                today = said_day  # the next run tries again\n', ''),
    (U, 'if missing:  # drawn again with these once they answer (complete)', 'if False:'),
    (U, 'own = {name: v for name, v in now_figures.items() if v["configured"]}', 'own = now_figures'),
    (U, 'or not any(back.get(n) for n in names):', 'or False:'),
    (U, 'if k >= dates.day(now - COMPLETE_WITHIN)}', 'if True}'),
    (U, 'week_message(slack, cfg, args, day_window(stamp)[0])', 'week_message(slack, cfg, args, now)'),
    (U, '*last_month(day_window(stamp)[0] + 31 * 86400)', '*last_month(now)'),
    (U, 'if cfg["posts_with"] and day.get("date") != yesterday:', 'if False:'),
    (U, '    if not cfg["posts_with"] or args.dry_run or args.to:', '    if not cfg["posts_with"]:'),
    (U, '    return out != "active"', '    return out == "inactive"'),
    (U, 'if cfg["idle_hours"] <= 0:', 'if cfg["idle_hours"] < 0:'),
    (U, "while end - start > 86400:", "while end - start >= 86400:"),
    (U, "yield start, start + 86400\n", "yield start, start + 86400 - 60\n"),
    (U, "out[key][field] +=", "out[key][field] ="),
    (U, 'if cfg["io_minutes"] < 5 or', 'if cfg["io_minutes"] < 4 or'),
]  # fmt: skip
