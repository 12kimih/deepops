"""The messages the cluster's code posts in a channel, each made by its renderer from the
same generic data, for the tests that hold every one of them to a rule (its words, its
title, its look).

    CASES       {name: case() -> [message {"text", "blocks"}]}
    posted()    {name: [message]} as they are posted: laid out as every post is
                (rich.message: the dividers only between parts), the host's own site facts
                left out

A case builds its data through the code's own readers (Slurm's JSON through
usage_report.parse_jobs, the metrics through a fake Prometheus). Generic names only (the
repository is public). Run under TZ=Asia/Seoul: a card's time is local time.
"""

import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
for files in ("roles/cluster_bot/files", "roles/cluster_tools_lib/files"):
    if str(ROOT / files) not in sys.path:
        sys.path.insert(0, str(ROOT / files))
from cluster_bot import bans_blocks, blocks, data_blocks, remove  # noqa: E402
from cluster_bot import scopes as bot_scopes  # noqa: E402
from cluster_tools import cards, disk_report, rich, site, slack, usage_report  # noqa: E402

# The moment every case stands at: 1970-01-08 14:00 in Asia/Seoul.
NOW = 7 * 86400 + 5 * 3600
HOUR = 3600
# When the cases' announced disk limit starts: 1970-01-17 00:00 in Asia/Seoul. Every
# limit the earlier messages announced started with its day, so they say the day alone,
# as today's code says a limit that starts at a day's first minute (disk_report.starts_at).
LIMIT_FROM = NOW + 9 * 86400 - 14 * HOUR
DASHBOARD = "https://grafana.example/d/gpu"

# Slurm's JSON (scontrol --json show jobs, -d): bob's two GPUs idle for 5 hours, carol's
# one idle for 6, alice's busy array task, dave's pending array and job.
JOBS = {
    "jobs": [
        {"job_id": 101, "user_name": "bob", "job_state": ["RUNNING"], "partition": "p", "qos": "q",
         "start_time": NOW - 5 * HOUR, "nodes": "n1", "gres_detail": ["gpu:typea:2(IDX:0-1)"],
         "tres_req_str": "gres/gpu=2"},
        {"job_id": 203, "array_job_id": 200, "array_task_id": 3, "user_name": "alice", "job_state": ["RUNNING"],
         "partition": "p", "qos": "q", "start_time": NOW - 2 * HOUR, "nodes": "n2",
         "gres_detail": ["gpu:typea:1(IDX:0)"], "tres_req_str": "gres/gpu=1"},
        {"job_id": 300, "user_name": "carol", "job_state": ["RUNNING"], "partition": "p", "qos": "q",
         "start_time": NOW - 6 * HOUR, "nodes": "n1", "gres_detail": ["gpu:typea:1(IDX:2)"],
         "tres_req_str": "gres/gpu=1"},
        {"job_id": 400, "array_job_id": 400, "array_task_string": "0-3", "user_name": "dave",
         "job_state": ["PENDING"], "state_reason": "Priority", "submit_time": NOW - 3 * HOUR,
         "tres_req_str": "cpu=4,gres/gpu=1"},
        {"job_id": 410, "user_name": "dave", "job_state": ["PENDING"], "state_reason": "Resources",
         "submit_time": NOW - HOUR, "tres_req_str": "cpu=8,gres/gpu=2"},
    ]
}  # fmt: skip
NODES = {
    "nodes": [
        {"name": "n1", "gres": "gpu:typea:4", "state": ["MIXED"]},
        {"name": "n2", "gres": "gpu:typea:4", "state": ["MIXED"]},
        {"name": "n3", "gres": "gpu:typea:4", "state": ["IDLE", "DRAIN"], "reason": "maintenance",
         "reason_set_by_user": "root", "reason_changed_at": NOW - 26 * HOUR},
    ]
}  # fmt: skip
# Each GPU's utilisation (percent) at most in the window, and now; memory in GiB.
BUSY = {("n2", 0): 80.0}
GPUS = [("n1", 0), ("n1", 1), ("n1", 2), ("n2", 0)]
CFG = {
    "idle_util_threshold": 5, "idle_hours": 4,
    "repeat_weeks": 2, "repeat_idle_gpu_hours": 50, "repeat_idle_share": 0.5,
    "channel": "#status", "admin_channel": "#admin", "admin_mention": "", "people": ["alice", "bob", "carol"],
    "stale_days": 60, "holds_on": False,
}  # fmt: skip
# The GPU-hours by person of any window (collect_hours, collect_week): the weekly
# summary's, the day message's and the day's summary's alike (restyle's Context.hours).
WEEK = [{"user": "bob", "held": 120.0, "idle": 90.0}, {"user": "alice", "held": 100.0, "idle": 40.0},
        {"user": "carol", "held": 30.0, "idle": 0.0}]  # fmt: skip

T, G = 1024**4, 1024**3
# The disk quota metrics (host m1 unless named): /home on m1 90% full, bob past his hard limit and alice past a
# warning level (a limit announced, enforced from a later day), a project past one, and
# the folders worth cleaning; /scratch on m2 calm.
DISK = {
    "disk_quota_used_bytes": [({"filesystem": "/home", "user": "bob"}, 12 * T, 11 * T),
                              ({"filesystem": "/home", "user": "alice"}, 9.5 * T, 9.5 * T),
                              ({"filesystem": "/home", "user": "root"}, 1 * T, 1 * T),
                              ({"filesystem": "/scratch", "user": "carol", "host": "m2"}, 2 * T, None)],
    "disk_quota_limit_bytes": [({"filesystem": "/home", "user": u, "kind": k}, v, None)
                               for u in ("bob", "alice") for k, v in (("warn", 9 * T), ("hard", 10 * T))],
    "disk_quota_limit_from_timestamp_seconds": [({"filesystem": "/home", "user": u}, LIMIT_FROM, None)
                                                for u in ("bob", "alice")],
    "disk_quota_used_inodes": [({"filesystem": "/home", "user": "bob"}, 1000, None)],
    "disk_quota_project_used_bytes": [({"filesystem": "/home", "project": "shared"}, 5 * T, 4 * T)],
    "disk_quota_project_limit_bytes": [({"filesystem": "/home", "project": "shared", "kind": "warn"}, 4 * T, None),
                                       ({"filesystem": "/home", "project": "shared", "kind": "hard"}, 6 * T, None)],
    "node_filesystem_size_bytes": [({"mountpoint": "/home"}, 100 * T, 100 * T),
                                   ({"mountpoint": "/scratch", "host": "m2"}, 50 * T, 50 * T)],
    "node_filesystem_avail_bytes": [({"mountpoint": "/home"}, 10 * T, 12 * T),
                                    ({"mountpoint": "/scratch", "host": "m2"}, 40 * T, 40 * T)],
    "disk_quota_last_success_timestamp_seconds": [({}, NOW - 600, None), ({"host": "m2"}, NOW - 2 * HOUR, None)],
    "disk_cleanup_candidate_bytes": [({"filesystem": "/home", "path": "/home/bob/old", "user": "bob"}, 800 * G, None)],
    "disk_cleanup_candidate_unused_days": [({"filesystem": "/home", "path": "/home/bob/old", "user": "bob"}, 90, None)],
}  # fmt: skip


class Prom:
    """A Prometheus that answers each query with the series of the metrics it names: the
    GPUs' (per_gpu) and the disks' (DISK), host m1 unless a series says otherwise."""

    def query(self, expr, at=None, **_):
        if "DCGM" in expr or "dcgm" in expr:
            return self._gpus(expr)
        name = min((n for n in DISK if n in expr), key=expr.index, default=None)
        if name is None:
            return []
        out = []
        for labels, now, before in DISK[name]:
            value = before if at is not None and at < NOW - 3600 else now
            if value is None:
                continue
            kind = labels.get("kind")
            if kind and f'kind="{kind}"' not in expr and "kind=" in expr:
                continue
            metric = {"host": "m1", "instance": "m1:9100", **labels}
            out.append({"metric": metric, "value": [NOW, str(value)]})
        return out

    def _gpus(self, expr):
        out = []
        for host, i in GPUS:
            if "FB_USED" in expr:
                value = 10.0
            elif "count_over_time" in expr:
                value = 1e6  # measured in every minute of the window
            elif "max_over_time" in expr:
                value = BUSY.get((host, i), 0.0)
            else:
                value = BUSY.get((host, i), 0.0) / 2
            out.append({"metric": {"host": host, "instance": f"{host}:9400", "gpu": str(i), "device": f"nvidia{i}",
                                   "Hostname": host}, "value": [NOW, str(value)]})  # fmt: skip
        return out


def messages(out):
    """[message] of a renderer's output: (text, blocks), or [(text, blocks)] (pages)."""
    if isinstance(out, tuple) and len(out) == 2 and isinstance(out[0], str):
        return [{"text": out[0], "blocks": out[1]}]
    return [{"text": t, "blocks": b} for t, b, *_ in out]  # an entry's copy may carry its origin


def report(now=NOW):
    """The hourly report's data at NOW, made as report_once makes it."""
    ur = usage_report
    with mock.patch.object(ur, "load", lambda kind: JOBS if "job" in kind else NODES):
        rep = ur.collect_slurm(now)
    window = int(CFG["idle_hours"] * 3600)
    gpu = ur.collect_gpus(Prom(), window)
    rep.update(now=now, dashboard_url=DASHBOARD, total_gpus=sum(rep["nodes"].values()),
               idle=ur.analyze(rep["jobs"], gpu, window, CFG["idle_util_threshold"]))  # fmt: skip
    rep.update(hours=WEEK)
    return rep


def cancelled(rep):
    return [j for j in rep["idle"] if j["user"] == "carol"]


HOT = [("n1", ["bob"])]


def status_card():
    return messages(usage_report.status_card(report(), CFG))


def hour_record():
    rep = report()
    return messages(usage_report.hour_record(rep, CFG, cancelled(rep), HOT))


def hour_record_quiet():
    """An hour with no job leaving its GPUs idle, nothing cancelled and no I/O load."""
    with mock.patch.dict(BUSY, {g: 80.0 for g in GPUS}):
        rep = report()
    return messages(usage_report.hour_record(rep, CFG, [], []))


def day_summary():
    samples = []
    for hour in (2, 1, 0):
        rep = report(NOW - hour * HOUR)
        samples.append(usage_report.day_sample(rep, cancelled(rep) if hour == 0 else []))
    return messages(usage_report.day_summary("1970-01-08", samples, DASHBOARD, WEEK))


def day_summary_empty():
    return messages(usage_report.day_summary("1970-01-08", [], DASHBOARD))


def hour_record_empty():
    """An hour with no job at all and every node up."""
    up = [n for n in NODES["nodes"] if n["name"] != "n3"]
    with mock.patch.dict(JOBS, jobs=[]), mock.patch.dict(NODES, nodes=up):
        rep = report()
    return messages(usage_report.hour_record(rep, CFG, [], []))


def weekly(rows=WEEK):
    return messages(usage_report.render_week(rows, 5, now=NOW))


def weekly_empty():
    """A week without a GPU job."""
    return weekly([])


def repeaters():
    weeks = {
        "bob": [
            {"end": NOW - 7 * 86400, "held": 100.0, "idle": 80.0},
            {"end": NOW, "held": 120.0, "idle": 90.0},
        ]
    }
    return messages(usage_report.render_repeaters(["bob"], weeks, report()["jobs"], CFG))


def disk():
    data = disk_report.collect(Prom(), NOW)
    card, thread = disk_report.render(
        data, "1970-01-07", people=set(CFG["people"]), stale_days=CFG["stale_days"]
    )
    return messages(card) + [{**m, "thread": True} for m in messages(thread)]


def fold(language="ko"):
    """The notice that folds an hour's further posts into its thread (slack.Slack._fold),
    posted at 14:xx: its key names the hour."""
    text = slack.FOLD_TEXT[language].format(n=20, until="15:00")
    return [{**rich.message(text), "metadata": slack.marked("fold 1970-01-08 14")}]


def fold_en():
    return fold("en")


# The bot's (cluster_bot) records and requests in the administrators' channel.
BANS = [{"ip": "192.0.2.7", "host": "login1", "jail": "sshd", "since": "1970-01-08 12:00"},
        {"ip": "198.51.100.9", "host": "login1", "jail": "sshd", "since": "1970-01-08 13:00"}]  # fmt: skip


def line(text):
    return [{"text": rich.plain(text), "blocks": rich.blocks(text)}]


WHAT = "a project folder `p1` for bob"


def held():
    """A request held for the administrators (blocks.held_admin)."""
    return messages(blocks.held_admin("bob", WHAT, "k1"))


def decided():
    """The held request once approved: the request kept, the line below."""
    outcome = type("Outcome", (), {"request": {"key": "k1"}, "data": {}})()
    text, shown = blocks.held_admin("bob", WHAT, "k1")
    return messages(
        blocks.decided({"text": text, "blocks": shown}, blocks.decided_admin(outcome, True, "alice"))
    )


def bans_logged():
    """The records of new and lifted bans; the list itself is kept, its round draws it anew."""
    return messages(bans_blocks.new_bans(BANS[:1])) + messages(bans_blocks.lifted_bans(BANS[1:]))


def day_log(key, count):
    """The day message of the day log KEY with COUNT entries."""
    return messages(cards.day_log(key, "1970-01-08", count))


def dm_log():
    """The DM log's day message (slack.DmLog)."""
    return day_log("dm-log", 2)


def dm_log_entry():
    """An entry of the DM log: its line, then the DM as sent."""
    return messages(slack.dm_log_entry("idle", "bob", rich.message("y")))


def delete_log():
    """The delete log's day message (cluster_bot.remove)."""
    return day_log("delete-log", 1)


def delete_log_entry():
    """An entry of the delete log: who deleted what, then the message as it showed."""
    return messages(remove.log_entry("alice", "C0STATUS", [({"text": "x", "blocks": rich.blocks("x")}, [])]))


def data_log():
    """The shared data's removal log: its day message, a removal, a removal that failed."""
    return [*day_log("data-log", 1), *line(data_blocks.removed_admin("/data/x", 90, 14)),
            *line(data_blocks.failed_removal_admin("/data/x", "busy"))]  # fmt: skip


def data_preview():
    """The shared data's removal preview (a cleanup on report): its day message, an entry."""
    return [*day_log("data-would-log", 2), *line(data_blocks.would_remove_admin("/data/x", 90, 14))]


def scopes():
    """The administrators' notice of the scopes the bot's token lacks (cluster_bot.scopes)."""
    return line(bot_scopes.message(["pins:write", "bookmarks:read"], [], "/etc/m.json"))


CASES = {
    "status": status_card,
    "hour": hour_record,
    "hour-quiet": hour_record_quiet,
    "hour-empty": hour_record_empty,
    "day": day_summary,
    "day-empty": day_summary_empty,
    "weekly": weekly,
    "weekly-empty": weekly_empty,
    "repeaters": repeaters,
    "disk": disk,
    "fold": fold,
    "fold-en": fold_en,
    "held": held,
    "decided": decided,
    "bans-logged": bans_logged,
    "dm-log": dm_log,
    "dm-log-entry": dm_log_entry,
    "delete-log": delete_log,
    "delete-log-entry": delete_log_entry,
    "data-log": data_log,
    "data-preview": data_preview,
    "scopes": scopes,
}


def posted():
    """{case: [message]} of every case, as today's code posts them."""
    with mock.patch.object(site, "info", lambda path=None: {}):
        return {
            case: [{**m, "blocks": rich.dividers(m["blocks"])} for m in make()]
            for case, make in CASES.items()
        }
