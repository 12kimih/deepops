"""The messages the cluster's code posts in a channel, each made by its renderer from
the same generic data, so what one commit wrote and what today's code writes can be
compared (cluster_bot.restyle: an earlier message, restyled, reads as today's).

    CASES                   {name: case(pkg) -> [message {"text", "blocks"}]}
    run(root)               every case under the code at ROOT (a tree with the
                            cluster_tools package, or clustertools before 2026-11-22),
                            {name: [message] or {"error": why}}
    python3 -I restyle_cases.py ROOT     the same as JSON, for restyle_fixtures.py

A case builds its data through the code's own readers (Slurm's JSON through
usage_report.parse_jobs, the metrics through a fake Prometheus), so an earlier commit
shapes the same facts its own way; where a renderer's arguments changed, the case
tries each signature it had. Generic names only (the repository is public). Run under
TZ=Asia/Seoul: a card's time is local time.
"""

import importlib
import json
import sys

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
    "idle_util_threshold": 5, "idle_hours": 4, "notify_repeat_hours": 24, "cancel_after_hours": 8,
    "repeat_weeks": 2, "repeat_idle_gpu_hours": 50, "repeat_idle_share": 0.5,
    "channel": "#status", "admin_channel": "#admin", "admin_mention": "", "people": ["alice", "bob", "carol"],
    "disk_fill": 0.8, "disk_fill_top": 5, "stale_days": 60, "holds_on": False,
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


def attempt(*calls):
    """The first of CALLS (no-argument functions) that does not fail on its signature."""
    errors = []
    for call in calls:
        try:
            return call()
        except (TypeError, KeyError) as e:
            errors.append(repr(e))
    raise RuntimeError("; ".join(errors))


def report(pkg, now=NOW):
    """The hourly report's data at NOW, made as report_once makes it."""
    ur = pkg.usage_report
    ur.load = lambda kind, *names: JOBS if "job" in kind else NODES
    rep = attempt(lambda: ur.collect_slurm(now), lambda: ur.collect_slurm())
    window = int(CFG["idle_hours"] * 3600)
    gpu = ur.collect_gpus(Prom(), window)
    rep.update(now=now, dashboard_url=DASHBOARD, total_gpus=sum(rep["nodes"].values()),
               idle=ur.analyze(rep["jobs"], gpu, window, CFG["idle_util_threshold"]))  # fmt: skip
    rep.update(due=[], told={}, hours=WEEK)  # hours: today's day message (2026-12-03 on)
    return rep


def cancelled(rep):
    return [j for j in rep["idle"] if j["user"] == "carol"]


HOT = [("n1", ["bob"])]
# Each person's Slack member: a report mentioned people until 2026-11-28 (decision 12).
MEMBERS = {u: f"U0{u.upper()}" for u in ("alice", "bob", "carol", "dave")}


def who(user, mention=True):
    """The name a report showed before 2026-11-28 (usage_report.namer): a mention, the
    login after it."""
    return f"<@{MEMBERS[user]}> ({user})" if mention and user in MEMBERS else user


def status_card(pkg):
    ur = pkg.usage_report
    return messages(ur.status_card(report(pkg), CFG))


def hour_record(pkg):
    ur, rep = pkg.usage_report, report(pkg)
    return messages(attempt(lambda: ur.hour_record(rep, CFG, cancelled(rep), HOT),
                            lambda: ur.hour_record(rep, CFG, cancelled(rep))))  # fmt: skip


def hour_record_quiet(pkg):
    """An hour with no job leaving its GPUs idle, nothing cancelled and no I/O load."""
    ur = pkg.usage_report
    saved = dict(BUSY)
    BUSY.update({g: 80.0 for g in GPUS})
    try:
        rep = report(pkg)
    finally:
        BUSY.clear()
        BUSY.update(saved)
    return messages(attempt(lambda: ur.hour_record(rep, CFG, [], []), lambda: ur.hour_record(rep, CFG, [])))


def hour_line(pkg):
    """The hour's line, a reply of its own in the day message's thread (a page, redrawn
    every hour) from 2026-11-28 to 29, beside details(); today the first line of the
    hour's record (hour_record)."""
    ur = pkg.usage_report
    if not hasattr(ur, "details"):
        raise LookupError("the hour's line is in the hour's record")
    rep = report(pkg)
    line = ur.hour_line(rep, cancelled(rep), HOT)
    return [{"text": pkg.rich.plain(line), "blocks": pkg.rich.blocks(line)}]


def details(pkg):
    """The state now in full, the day message's last pages from 2026-11-28 to 29; today
    the hour's record after its line."""
    return messages(pkg.usage_report.details(report(pkg), CFG))


def todays_hour_line(pkg):
    rep = report(pkg)
    line = pkg.usage_report.hour_line(rep, cancelled(rep), HOT)
    return [{"text": pkg.rich.plain(line), "blocks": pkg.rich.blocks(line)}]


def todays_details(pkg):
    """The hour's record, its first block (the hour's line) left out."""
    first, *rest = hour_record(pkg)
    return [{**first, "blocks": first["blocks"][1:]}, *rest]


def day_summary(pkg):
    ur = pkg.usage_report
    samples = []
    for hour in (2, 1, 0):
        rep = report(pkg, NOW - hour * HOUR)
        samples.append(ur.day_sample(rep, cancelled(rep) if hour == 0 else []))
    return messages(attempt(lambda: ur.day_summary("1970-01-08", samples, DASHBOARD, WEEK),
                            lambda: ur.day_summary("1970-01-08", samples, DASHBOARD),
                            lambda: ur.day_summary("1970-01-08", samples)))  # fmt: skip


def day_summary_empty(pkg):
    ur = pkg.usage_report
    return messages(attempt(lambda: ur.day_summary("1970-01-08", [], DASHBOARD),
                            lambda: ur.day_summary("1970-01-08", [])))  # fmt: skip


def hour_record_empty(pkg):
    """An hour with no job at all and every node up."""
    ur = pkg.usage_report
    saved = JOBS["jobs"], NODES["nodes"]
    JOBS["jobs"], NODES["nodes"] = [], [n for n in NODES["nodes"] if n["name"] != "n3"]
    try:
        rep = report(pkg)
    finally:
        JOBS["jobs"], NODES["nodes"] = saved
    return messages(attempt(lambda: ur.hour_record(rep, CFG, [], []), lambda: ur.hour_record(rep, CFG, [])))


def weekly(pkg, rows=WEEK):
    ur = pkg.usage_report
    # Today's: as many people as every GPU message shows (cards.TOP); earlier ones were drawn with 2.
    if hasattr(ur, "hours_part"):
        return messages(ur.render_week(rows, 5, now=NOW))
    return messages(attempt(lambda: ur.render_week(rows, 5, top=2, now=NOW),
                            lambda: ur.render_week(rows, 5, top=2),
                            lambda: ur.render_week(rows, who, 5, top=2)))  # fmt: skip


def weekly_empty(pkg):
    """A week without a GPU job."""
    return weekly(pkg, [])


def repeaters(pkg):
    ur = pkg.usage_report
    weeks = {
        "bob": [
            {"end": NOW - 7 * 86400, "held": 100.0, "idle": 80.0},
            {"end": NOW, "held": 120.0, "idle": 90.0},
        ]
    }
    rep = report(pkg)
    return messages(ur.render_repeaters(["bob"], weeks, rep["jobs"], CFG))


def hidden(pkg):
    """The places ("host:/filesystem") today's disk report leaves out of DISK."""
    dr = pkg.disk_report
    return tuple(dr.where(*k) for k in dr.collect(Prom(), NOW)["hidden"])


def disk(pkg):
    dr = pkg.disk_report
    data = dr.collect(Prom(), NOW)
    # The fuller filesystem's largest people, until the owner retired them (2026-12-01).
    fill = (
        {"fill": attempt(lambda: dr.fill_rows(data, CFG["disk_fill"], set(CFG["people"]), CFG["disk_fill_top"]),
                         lambda: dr.fill_rows(data, CFG["disk_fill"]))}
        if hasattr(dr, "fill_rows") else {}
    )  # fmt: skip
    out = attempt(
        lambda: dr.render(data, people=set(CFG["people"]), stale_days=CFG["stale_days"], **fill),
        lambda: dr.render(data, people=set(CFG["people"]), **fill),
        lambda: dr.render(data, who, people=set(CFG["people"]), stale_days=CFG["stale_days"], **fill),
        lambda: dr.render(data, who, people=set(CFG["people"]), **fill),
        lambda: dr.render(data, who, people=set(CFG["people"])),
        # Before 2026-11-27: the thread's top people a number, the people mentioned.
        lambda: dr.render(data, who, 5, people=set(CFG["people"]), stale_days=CFG["stale_days"], **fill),
        lambda: dr.render(data, who, 5, people=set(CFG["people"]), **fill),
        lambda: dr.render(data, who, 5, people=set(CFG["people"])),
    )
    card, thread = out
    return messages(card) + [{**m, "thread": True} for m in messages(thread)]


def fold(pkg, language="ko"):
    """The notice that folds an hour's further posts into its thread (slack.Slack._fold),
    posted at 14:xx: its key names the hour."""
    text = pkg.slack.FOLD_TEXT[language].format(n=20, until="15:00")
    return [{**pkg.rich.message(text), "metadata": pkg.slack.marked("fold 1970-01-08 14")}]


def fold_en(pkg):
    return fold(pkg, "en")


# A moment late in the day, 1970-01-08 23:00 in Asia/Seoul: what comes later is the next
# day's (cluster_tools.dates.moment).
LATE = NOW + 9 * HOUR


def fold_late(pkg):
    """The fold's notice posted at 23:30: its hour ends the next day."""
    at = LATE + HOUR // 2
    if hasattr(pkg.slack, "fold_text"):
        text = pkg.slack.fold_text("ko", at)
    else:
        text = pkg.slack.FOLD_TEXT["ko"].format(n=pkg.slack.POST_BUDGET, until="00:00")
    return [
        {**pkg.rich.message(text), "metadata": pkg.slack.marked("fold 1970-01-08 23"), "ts": f"{at}.000000"}
    ]


def idle_late(pkg):
    """The lines of a job leaving its GPUs idle in the hour record of 23:00, its cancel the next day."""
    lines = pkg.usage_report.idle_measured({"state": {"since": LATE - 6 * HOUR}, "util_peak": 1.0}, CFG, LATE)
    if not any("자동 취소 예정" in x for x in lines):
        raise LookupError("the notice before the idle cancel ended 2026-12-14")
    return [{**m, "ts": f"{LATE}.000000"} for m in line(pkg, "\n".join(lines))]


def todays_idle_late(pkg):
    """idle_late's last look (the notice before the idle cancel, until 2026-12-14: its
    copies in the DM log keep it), from the pieces it was made of."""
    since = LATE - 6 * HOUR
    at = pkg.dates.moment(since + CFG["cancel_after_hours"] * HOUR, LATE)
    lines = ["  - GPU 유휴: 6시간째", f"  - 최근 {CFG['idle_hours']:g}시간 최대 사용률: 1%",
             f"  - 자동 취소 예정: {at} (유휴 지속 시)"]  # fmt: skip
    return [{**m, "ts": f"{LATE}.000000"} for m in line(pkg, "\n".join(lines))]


# The bot's (cluster_bot) records and requests in the administrators' channel.
BANS = [{"ip": "192.0.2.7", "host": "login1", "jail": "sshd", "since": "1970-01-08 12:00"},
        {"ip": "198.51.100.9", "host": "login1", "jail": "sshd", "since": "1970-01-08 13:00"}]  # fmt: skip


def bot(pkg, module):
    """The bot's MODULE beside the cluster's package PKG (clusterbot before 2026-11-22)."""
    name = "cluster_bot" if pkg.name == "cluster_tools" else "clusterbot"
    return importlib.import_module(f"{name}.{module}")


def line(pkg, text):
    return [{"text": pkg.rich.plain(text), "blocks": pkg.rich.blocks(text)}]


WHAT = "a project folder `p1` for bob"


def held(pkg):
    """A request held for the administrators (blocks.held_admin)."""
    return messages(bot(pkg, "blocks").held_admin("bob", WHAT, "k1"))


def decided(pkg):
    """The held request once approved: until 2026-11-29 18:31 one line in its place
    (decided_admin with what was asked), since then the request kept, the line below."""
    b = bot(pkg, "blocks")
    outcome = type("Outcome", (), {"request": {"key": "k1"}, "data": {}})()
    if not hasattr(b, "decided"):
        return [pkg.rich.message(b.decided_admin(outcome, True, "alice", WHAT))]
    text, blocks = b.held_admin("bob", WHAT, "k1")
    return messages(b.decided({"text": text, "blocks": blocks}, b.decided_admin(outcome, True, "alice")))


def bans(pkg):
    """The kept ban list and its thread (bans_blocks.ban_list)."""
    card, thread = bot(pkg, "bans_blocks").ban_list(BANS, {}, "/cluster")
    return messages(card) + [{**m, "thread": True} for m in messages(thread)]


def bans_logged(pkg):
    """The day log's entries of new and lifted bans."""
    b = bot(pkg, "bans_blocks")
    return messages(b.new_bans(BANS[:1])) + messages(b.lifted_bans(BANS[1:]))


def day_log(pkg, key, count, earlier):
    """The day message of the day log KEY with COUNT entries: today's cards.day_log, or
    EARLIER(), the title the code wrote before it."""
    if hasattr(pkg.cards, "day_log"):
        return messages(pkg.cards.day_log(key, "1970-01-08", count))
    return line(pkg, earlier())


def dm_log(pkg):
    """The DM log's day message (slack.DmLog)."""
    return day_log(pkg, "dm-log", 2, lambda: pkg.slack.dm_log_title("1970-01-08", 2))


def dm_log_entry(pkg):
    """An entry of the DM log: its line, then the DM as sent."""
    return messages(pkg.slack.dm_log_entry("idle", "bob", pkg.rich.message("y")))


M = 2**20
# The I/O rule's DM ahead of its cancel (until 2026-12-14), of the byte measure until
# 2026-12-01: bob's job 101 the first of a node writing to /home past the share; of the
# disk-time measure from then: bob's share.
IO_BYTES = {"host": "n1", "mount": "/home", "direction": "write", "rate": 400 * M, "capacity": 800 * M,
            "minutes": 15, "jobs": [("101", "bob", 300 * M)]}  # fmt: skip
IO_TIME = {
    "user": "bob",
    "mount": "/home",
    "seconds": 0.5,
    "share": 0.5,
    "jobs": [("n1", "101", 0.5)],
    "logins": [],
}


def io_dm(pkg):
    """An I/O DM's copy in the DM log (slack.dm logs the message as sent): the rule's card
    (cards.notice) with the DM's text. The DMs themselves are in the people's own
    conversations, which the restyle does not read."""
    io = pkg.io_report
    text = attempt(
        lambda: io.dm_text(IO_TIME, 0.4, window=0),
        lambda: io.dm_text(IO_TIME, 0.4, 15),
        lambda: io.dm_text(IO_BYTES, 0),
    )
    return messages(pkg.cards.notice("io-heavy", text))


def todays_io_dm(pkg):
    """The I/O DM's last look (io_report.dm_text, until the DM went on 2026-12-14): its
    copies in the DM log keep it, drawn from the pieces the cancel's DM still uses."""
    io = pkg.io_report
    text = "\n".join([f"`{IO_TIME['mount']}` {pkg.vocab.IO_OVER}", *io.measures(IO_TIME, 0.4, ()), "출처:",
                      *(io.source_line(s) for s in io.parts(IO_TIME))])  # fmt: skip
    return messages(pkg.cards.notice("io-heavy", text))


def delete_log(pkg):
    """The delete log's day message (cluster_bot.remove)."""
    return day_log(pkg, "delete-log", 1, lambda: bot(pkg, "remove").log_title("1970-01-08", 1))


def delete_log_entry(pkg):
    """An entry of the delete log: who deleted what, then the message as it showed."""
    deleted = [({"text": "x", "blocks": pkg.rich.blocks("x")}, [])]
    return messages(bot(pkg, "remove").log_entry("alice", "C0STATUS", deleted))


def data_log(pkg):
    """The shared data's removal log: its day message, a removal, a removal that failed."""
    data = bot(pkg, "data_blocks")
    return [*day_log(pkg, "data-log", 1, lambda: data.log_title("1970-01-08", 1)),
            *line(pkg, data.removed_admin("/data/x", 90, 14)),
            *line(pkg, data.failed_removal_admin("/data/x", "busy"))]  # fmt: skip


def data_preview(pkg):
    """The shared data's removal preview (a cleanup on report): its day message, an entry."""
    data = bot(pkg, "data_blocks")
    return [*day_log(pkg, "data-would-log", 2, lambda: data.would_log_title("1970-01-08", 2)),
            *line(pkg, data.would_remove_admin("/data/x", 90, 14))]  # fmt: skip


def scopes(pkg):
    """The administrators' notice of the scopes the bot's token lacks (cluster_bot.scopes)."""
    return line(pkg, bot(pkg, "scopes").message(["pins:write", "bookmarks:read"], [], "/etc/m.json"))


CASES = {
    "status": status_card,
    "hour": hour_record,
    "hour-quiet": hour_record_quiet,
    "hour-empty": hour_record_empty,
    "hour-line": hour_line,
    "details": details,
    "day": day_summary,
    "day-empty": day_summary_empty,
    "weekly": weekly,
    "weekly-empty": weekly_empty,
    "repeaters": repeaters,
    "disk": disk,
    "fold": fold,
    "fold-en": fold_en,
    "fold-late": fold_late,
    "idle-late": idle_late,
    "held": held,
    "decided": decided,
    "bans": bans,
    "bans-logged": bans_logged,
    "dm-log": dm_log,
    "dm-log-entry": dm_log_entry,
    "io-dm": io_dm,
    "delete-log": delete_log,
    "delete-log-entry": delete_log_entry,
    "data-log": data_log,
    "data-preview": data_preview,
    "scopes": scopes,
}
# The commit from which each case's earlier looks can be brought to today's, and why not
# before it: a fixture is kept from there on (restyle_fixtures.py).
FROM = {
    "weekly": ("c520866b", "until 2026-11-28 the weekly summary mentioned people and listed everyone by idle "
                           "hours (English until 2026-11-25), its period unsaid: other facts, not another look"),
    "repeaters": ("c520866b", "until 2026-11-28 the notice was one line a person with other figures"),
    "weekly-empty": ("c520866b", "as weekly"),
    "disk": ("61921948", "until decision 12 (2026-11-28) the card mentioned people, tabled the disks and "
                         "asked the fullest disks' users: other parts; none stands (the tidy of 2026-11-30 took "
                         "them; slurm-usage-report --disk --at draws a day's again)"),
    "bans": ("c520866b", "until 2026-11-28 the ban list was Korean (the administrators' channel is English): "
                         "kept, it is drawn again by every bans round"),
    "dm-log-entry": ("58427060", "until 2026-11-30 16:51 the line and the copy were one reply: an edit in "
                                 "place cannot make two replies of one"),
    "delete-log-entry": ("58427060", "the same, 2026-11-30 (cluster_bot.remove from 97685a68)"),
    "io-dm": ("58427060", "a DM's copy is a reply of its own in the DM log from then (dm-log-entry)"),
    "scopes": ("c520866b", "until 2026-11-28 the notice was Korean (the administrators' channel is English "
                           "from then): another language, not another look"),
}  # fmt: skip
# Today's message for a case whose renderer the code no longer has: what took its place.
TODAY = {
    "hour-line": todays_hour_line,
    "details": todays_details,
    "io-dm": todays_io_dm,
    "idle-late": todays_idle_late,
}


def posted(case, pkg):
    """CASE's messages as today's code posts them: its renderer's (TODAY's, else CASES'),
    laid out as every post is (rich.message: the dividers only between parts)."""
    out = (TODAY.get(case) or CASES[case])(pkg)
    return [{**m, "blocks": pkg.rich.dividers(m["blocks"])} for m in out]


def case_of(path):
    """The case a fixture (PATH, <case>-<date>-<sha>.json) is of."""
    return path.name.rsplit("-", 4)[0]


class Package:
    """The modules of the cluster's package under one name, whatever it was called."""

    def __init__(self, name):
        self.name = name

    def __getattr__(self, module):
        return importlib.import_module(f"{self.name}.{module}")


def package(*roots):
    """The cluster's package, under ROOTS (put first on sys.path) or else on sys.path."""
    sys.path[:0] = roots
    for name in ("cluster_tools", "clustertools"):
        try:
            importlib.import_module(name)
        except ImportError:
            continue
        return Package(name)
    raise ImportError(f"no cluster package under {roots}")


def run(*roots):
    """{case: [message] or {"error": why}} under the code at ROOTS, its site facts empty:
    a case never reads the host's own."""
    pkg = package(*roots)
    try:
        pkg.site.info = lambda path=None: {}
    except ImportError:
        pass
    out = {}
    for name, case in CASES.items():
        try:
            out[name] = case(pkg)
        except Exception as e:  # an earlier commit without the renderer, or with other data
            out[name] = {"error": f"{type(e).__name__}: {e}"}
    return out


if __name__ == "__main__":
    print(json.dumps(run(*sys.argv[1:]), ensure_ascii=False))
