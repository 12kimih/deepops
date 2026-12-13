"""Post a Slurm GPU usage report to Slack and tell the owners of jobs leaving their
GPUs idle.

The status channel is a public record that names people as text and never mentions
anyone; a person is told only by DM (owner, decision 12, 2026-11-28). Reads jobs and
node state from Slurm's JSON output, per-GPU utilisation from Prometheus
(dcgm-exporter). Each hourly run edits the day's one message in the status channel (the
state now, kept by cluster_tools.slack.keep) and adds the hour's line to its thread: the
GPUs allocated and used, the waiting jobs, and by name the owners of jobs leaving their
GPUs idle, the jobs cancelled for it and the users of the nodes whose I/O was heavy. The
first run after midnight edits the last day's message into the day's summary. Each
person whose jobs' GPUs all stayed idle for the whole window gets a DM, once for all
such jobs, again at its tier's repeat while any stays idle (cluster_tools.notices).
Each DM of the rule states its criterion, what was measured and what follows when
(idle_text: owner 2026-12-05, a message that judges a job says by which figures).
Can optionally cancel such jobs once idle for longer, each only after the notice and the
warning to its owner were tried in earlier runs, and tells the owner by DM once it is done.

With --weekly it posts the week instead: the GPU-hours jobs held and how many sat idle,
the top people by each as text. Seeing it is the point: no job is touched. Someone who
idled heavily (repeat_idle_gpu_hours and repeat_idle_share) for repeat_weeks weeks in a
row is an administrators' action in their channel with the weeks' numbers, their jobs
now and what to do.

With --disk it posts the day's disk usage instead (cluster_tools.disk_report, from
the disk quota metrics): every counted filesystem and everyone past a warn level, as
text; the people past a level get a DM when due; and the folders worth cleaning (unused
past stale_days, cluster_tools.cleanup).

With --io it tells each person who held a measured export (their share of the disk
time behind it, their jobs on every node and their logins summed, at the rule's share
(Prometheus', io_report.judged_share) or more while that export's clients were slow: cluster_tools.io_report) long enough, in one DM,
again at its tier's repeat while it lasts, records them for the hour's line, and, with
the I/O cancel on, cancels their largest jobs there once that DM warned them.

With --ssh it tells each person who opens new SSH sessions on a login node at the
warning level (cluster_tools.ssh_rate's own counts, roles/ssh_rate) in a DM, again at its
tier's repeat while it lasts, and each whose new logins are refused the same way.

With --alerts it cancels each job holding a number of GPUs on a node outside the site's
counts (gpu_per_node, cancel_over_counts) and tells each person an alert names (a
container outside Slurm, a tunnel program: cluster_tools.person_alerts, the alerts
Prometheus holds firing) in a DM what was done about it, or, while it still runs, that it
does, again at its tier's repeat.

Every DM repeats by its kind's tier (cluster_tools.notices.KINDS), the hours of each in
notice_repeat_hours (owner 2026-12-03).

Whom it tells is the cluster's one switch (notify_medium: cluster_notify_medium, cluster_tools.
notices CHANNELS). On none, nobody is told: no person gets a DM, and each cancel comes once
its condition has held its time, with no warning before it (cluster_tools.ladder:
cancel_after_hours of idle GPUs, io_cancel_after_hours of the disk held). Each cancel is
said in the run's journal and marked in the job's AdminComment, as on every cluster.

The administrators' record of those notices (dm_log_channel, cluster_tools.slack.DmLog) is
kept on every cluster: on none each notice, at its own tier, and each cancel is written
there alone, for a person no one told (owner 2026-12-13). With neither a person told nor
a record kept no notice is made (made()), and the run that only makes them (--ssh)
refuses to run.

Where the cluster is seen is another matter, each channel its own switch: the status
channel (channel) gets the hourly, weekly and daily reports wherever one is set, whether
people are told or not, and the administrators' (admin_channel) theirs. With no status
channel the hourly run and --io only act, and --weekly, --disk and --to, which only
report, refuse to run.
Standard library only.
"""

import argparse
import json
import os
import pwd
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime

from . import (
    cards,
    config,
    dates,
    disk_report,
    enforcement,
    io_report,
    ladder,
    login_procs,
    notices,
    person_alerts,
    rich,
    rules,
    ssh_rate,
)
from .config import ConfigError
from .files import write_atomic, write_textfile
from .prom import key as prom_key
from .prom import render as prom_render
from .prometheus import Prometheus
from .render import span
from .site import host_key
from .site import info as site_info
from .slack import (
    MEMBER,
    DmCounts,
    DmLog,
    NotDelivered,
    Slack,
    append,
    bar,
    escape,
    keep,
    mentioning,
    pages,
    pin_only,
    table,
)
from .slack import member as slack_member
from .slurm import (
    Error,
    job_gpus,
    job_label,
    job_tasks,
    load,
    node_gpus,
    num,
    run,
    tres_str,
)
from .vocab import (
    IO_SHARE,
    job_holds,
    node_state_ko,
    node_unavailable,
    pending_reason_ko,
)

# The one name, in every text this tool sends, for a job whose allocated GPUs all sat
# idle the whole window (the rule is in the text beside it): a noun, in titles and
# sentences alike (owner, 2026-11-27); tests/slack-text/test_terms.py holds it to the
# glossary. Named once in cluster_tools.rules, whose rule of it usage shows.
IDLE_JOB = rules.IDLE_JOB
# A drained or down node: in sentences what it means, in a title its noun.
DOWN_TITLE = cards.TITLES["down_nodes"]
# The hourly report's one message a day in the status channel (decision 12, 2026-11-28):
# its title while the day runs, and once the first run after midnight makes it the day's
# summary (cards.status_title, the one place a status message's title is built); the key
# it is kept by (cluster_tools.slack.keep), with its date.
DAY_TITLE = cards.status_title("usage")
DAY_KEY = "gpu-day"
# The daily disk report's key (its date follows), what keep() and pin_only() know it by:
# a message a day, each kept; only the pin moves to today's.
DISK_KEY = "disk-day"
# How far back the reports look for an earlier pin of theirs to take off (pin_only).
PIN_LOOKBACK = 31 * 86400
# An hourly run starts a few seconds later some hours: a notice due every N hours may
# go this much early, so it never slips to the next run.
RUN_LEEWAY = 300
# The most a run spends on Slack, in seconds (cluster_tools.slack budget): half its unit's
# TimeoutStartSec (roles/slurm_usage_report, 20 minutes), so a Slack that hangs leaves the
# run time to write its state, which a unit stopped at its timeout never writes.
SLACK_BUDGET = 600
WEEK_DAYS = 7
WEEK_TITLE = cards.status_title("weekly")  # the weekly summary's (cards.status_title)
# Every GPU status message's top people, in one measure and look (owner 2026-12-03): the
# GPU-hours their jobs held in the message's window (the day message: today so far; the
# day's summary: that day; the week's: its 7 x 24 hours), each with the share left idle
# (collect_hours, hours_part).
# The hour record's table of each person's running GPU jobs.
PEOPLE_TITLE = cards.TITLES["running_jobs"]
WEEKS_KEPT = 8  # weeks of each person's numbers the weekly summary remembers
# How long the I/O notices keep a heavy disk for the hourly line (io.json "recent").
RECENT_HOURS = 2


# --- Slurm ----------------------------------------------------------------------
# Reading Slurm is cluster_tools.slurm's job (the cluster_tools_lib role): one reader for
# every tool. What is left here is what this report makes of it.


def parse_jobs(data, now):
    """Jobs holding an allocation, with the GPUs each holds, and pending jobs per user,
    from `scontrol -d --json show job`. Holding is vocab.job_holds, as sq and the metrics
    count it; only a running job can be idle (a suspended one is not computing by
    design)."""
    running = []
    pending = defaultdict(lambda: {"jobs": 0, "gpus": 0, "reasons": Counter(), "wait": 0})
    for job in data["jobs"]:
        state = job.get("job_state") or []
        if job_holds(state):
            gpus, types = job_gpus(job)
            running.append(
                {
                    "id": str(job["job_id"]),
                    "label": job_label(job),
                    "user": job["user_name"],
                    "running": "RUNNING" in state,
                    "partition": job.get("partition", ""),
                    "qos": job.get("qos", ""),
                    "runtime": max(0, now - (num(job.get("start_time")) or now)),
                    "gpus": gpus,
                    "gpu_type": ",".join(sorted({t for t in types.values() if t})),
                }
            )
        elif "PENDING" in state:
            entry = pending[job["user_name"]]
            # A pending array record is all its unstarted tasks, each asking for the
            # record's request, as sq and the scheduler count them.
            tasks = job_tasks(job)
            entry["jobs"] += tasks
            entry["gpus"] += tasks * int(tres_str(job.get("tres_req_str")).get("gres/gpu") or 0)
            entry["reasons"][job.get("state_reason") or "None"] += tasks
            submit = num(job.get("submit_time"))
            if submit:
                entry["wait"] = max(entry["wait"], now - submit)
    return running, dict(pending)


def parse_nodes(data):
    """({node: gpu count}, [(node, state, since, user, reason)]) from `scontrol --json show nodes`."""
    gpus, unavailable = {}, []
    for node in data["nodes"]:
        gpus[node["name"]] = sum(node_gpus(node.get("gres")).values())
        state = node_unavailable(node.get("state") or [])
        if state:
            changed = num(node.get("reason_changed_at"))
            since = datetime.fromtimestamp(changed).isoformat(timespec="seconds") if changed else ""
            unavailable.append(
                (node["name"], state, since, node.get("reason_set_by_user") or "", node.get("reason") or "")
            )
    return gpus, sorted(unavailable, key=lambda r: host_key(r[0]))


def collect_slurm(now):
    jobs, pending = parse_jobs(load("jobs_detail"), now)
    nodes, reasons = parse_nodes(load("nodes"))
    return {"jobs": jobs, "nodes": nodes, "reasons": reasons, "pending": pending}


# --- Prometheus -----------------------------------------------------------------


def per_gpu(prom, expr):
    """{(host, Slurm GPU index): value} for a per-GPU DCGM expression.

    Slurm's GPU index is a GPU's place in slurmd's list, which need not be the NVML
    index dcgm-exporter labels it with nor its device minor number: keyed on the wrong
    one, a busy job could read another GPU's idleness and be cancelled. So the
    expression is relabelled through host_gpu:dcgm_slurm_device:info (rules/slurm.yml),
    which maps only a host where the three agree: one mapping for the alerts, the
    dashboard and this report. A GPU the mapping lacks has no data, never idle."""
    expr = f"max by (host, gpu) ({expr}) * on (host, gpu) group_left (device) host_gpu:dcgm_slurm_device:info"
    out = {}
    for r in prom.query(expr):
        m = r["metric"]
        dev = re.fullmatch(r"nvidia(\d+)", m.get("device", ""))
        if not dev:
            continue  # not a GPU series: no index Slurm would know
        host = m.get("host") or m.get("instance", "").rsplit(":", 1)[0]
        out[(host, int(dev.group(1)))] = float(r["value"][1])
    return out


# The part of the idle window's minutes a GPU must have been measured in to be judged.
SEEN = 0.9


def collect_gpus(prom, window):
    # max_over_time takes whatever samples there are: after an exporter's outage the last
    # minutes stood for the whole window. A GPU seen too little has no data, never idle.
    minutes = per_gpu(
        prom, f"count_over_time((max by (host, gpu) (DCGM_FI_DEV_GPU_UTIL_RATIO))[{window}s:1m])"
    )
    # Percent, the unit idle_util_threshold is set in; DCGM reports a 0 to 1 ratio.
    peaks = per_gpu(prom, f"100 * max_over_time(DCGM_FI_DEV_GPU_UTIL_RATIO[{window}s])")
    return {
        "util_max": {g: v for g, v in peaks.items() if minutes.get(g, 0) >= SEEN * (window // 60)},
        "util": per_gpu(prom, "100 * avg_over_time(DCGM_FI_DEV_GPU_UTIL_RATIO[10m])"),
        "mem_gib": per_gpu(prom, "DCGM_FI_DEV_FB_USED_BYTES / 2^30"),
    }


def idle_for(jobs, prom, window, threshold, reach):
    """{job id: seconds its GPUs have all been idle} of JOBS, each judged idle over WINDOW
    (analyze): since the last minute one of them was over THRESHOLD, or since its start.
    The window alone started the clock up to a run late, so a cancel after 6 hours came
    after 6 to 7 (2026-12-13). Looks back REACH seconds at most, and no further than the
    window where a GPU's data before it is missing: nobody knows what it did then."""
    if not jobs or reach <= window:
        return {j["id"]: window for j in jobs}
    util = "max by (host, gpu) (DCGM_FI_DEV_GPU_UTIL_RATIO)"
    minutes = per_gpu(prom, f"count_over_time(({util})[{reach}s:1m])")
    busy = per_gpu(prom, f"time() - max_over_time(timestamp({util} > {threshold / 100:g})[{reach}s:1m])")
    out = {}
    for j in jobs:
        known = all(minutes.get(g, 0) >= SEEN * (reach // 60) for g in j["gpus"])
        ago = min((busy[g] for g in j["gpus"] if g in busy), default=reach)
        out[j["id"]] = int(max(window, min(ago, j["runtime"]))) if known else window
    return out


def idle_reach(cfg):
    """How far back idle_for looks: the hour between two runs past the window, and never so
    far that a job first seen now has less than its warning's time left."""
    window = int(cfg["idle_hours"] * 3600)
    reach = window + 3600
    if cfg["cancel_after_hours"] > 0 and notices.tells(notify_of(cfg)):
        reach = min(reach, int((cfg["cancel_after_hours"] - cfg["cancel_warn_hours"]) * 3600))
    return max(window, reach)


def util_at_most(threshold):
    """The idle threshold (idle_util_threshold, percent) as a phrase: "0%" (nothing is
    below it), else "5% 이하". The hourly rule, the weekly hours and usage say it alike."""
    return "0%" if threshold == 0 else f"{threshold:g}% 이하"


def collect_hours(prom, threshold, start, end):
    """[{user, held, idle}] in GPU-hours from START to END (Unix times): each minute a
    job held a GPU, and each such minute its utilisation was at or under THRESHOLD
    percent, the most held first. Every GPU status message's hours are this one measure:
    the day message's (today so far), the day's summary's, the week's (collect_week)."""
    minutes = max(round((end - start) / 60), 1)
    held_expr = f"job_device:dcgm_gpu_util_ratio:max[{minutes}m:1m]"
    idle_expr = f"(job_device:dcgm_gpu_util_ratio:max <= {threshold / 100:g})[{minutes}m:1m]"
    rows = defaultdict(lambda: {"held": 0.0, "idle": 0.0})
    for field, expr in (("held", held_expr), ("idle", idle_expr)):
        for r in prom.query(f"sum by (user) (count_over_time({expr})) / 60", at=end):
            rows[r["metric"].get("user", "")][field] = float(r["value"][1])
    return sorted(({"user": u, **v} for u, v in rows.items() if u), key=lambda r: (-r["held"], r["user"]))


def collect_week(prom, threshold, days=WEEK_DAYS, now=None):
    """collect_hours over the DAYS before NOW (default: now)."""
    end = time.time() if now is None else now
    return collect_hours(prom, threshold, end - days * 86400, end)


def day_window(date, now=None):
    """(start, end) of DATE (YYYY-MM-DD, local time): its midnight to the next, or to NOW
    while it runs."""
    start = datetime.strptime(date, "%Y-%m-%d").timestamp()
    end = datetime.fromtimestamp(start + 36 * 3600).replace(hour=0).timestamp()  # the next midnight, DST-safe
    return start, end if now is None else min(end, now)


def hours_text(hours):
    """GPU-hours as every message shows them, the measure named by the label above:
    "1,234시간", "9.5시간" (one decimal under ten), "0시간"."""
    if not hours:
        return "0시간"
    return f"{hours:,.0f}시간" if hours >= 10 else f"{hours:.1f}시간"


def idle_share(row):
    """The share of ROW's GPU-hours left idle: "12%"."""
    return f"{row['idle'] / row['held']:.0%}" if row["held"] else "0%"


def hours_part(rows, top=cards.TOP):
    """The top list every GPU status message carries (cards.TOP_TITLE, owner 2026-12-03):
    the TOP people by GPU-hours held (collect_hours ROWS), each with the share left idle,
    named as text; "GPU 잡 없음" when nobody held a GPU."""
    held = [r for r in sorted(rows, key=lambda r: (-r["held"], r["user"])) if round(r["held"], 1) > 0]
    lines = cards.ranked(
        ((r["user"], f"GPU {hours_text(r['held'])} (유휴 {idle_share(r)})") for r in held), top
    )
    return cards.part(cards.TOP_TITLE, lines or "GPU 잡 없음")


def render_week(rows, threshold, days=WEEK_DAYS, top=cards.TOP, now=None):
    """(text, blocks): the totals, then the TOP people by GPU-hours (hours_part, as every
    GPU status message), each with their idle share, as plain names: the weekly summary
    mentions no one (owner, 2026-11-28) and ranks no one by idle hours (owner
    2026-12-01). THRESHOLD is collect_week's, in percent; NOW ends the period in the
    header (default: now)."""
    held = sum(r["held"] for r in rows)
    idle = sum(r["idle"] for r in rows)
    share = idle / held if held else 0
    end = time.time() if now is None else now
    # From and to the run's own minute: a week of 7 x 24 hours, not 8 calendar days.
    period = dates.period(end - days * 86400, end)
    head = f"{WEEK_TITLE} {period}: GPU 할당 {hours_text(held)}, GPU 유휴 {hours_text(idle)} ({share:.0%})"
    note = f"GPU 유휴 시간: 할당받은 GPU의 사용률이 {util_at_most(threshold)}였던 시간, 1분 단위 집계."
    return head, [
        cards.status("weekly", period),
        cards.facts(
            [
                ("GPU 할당 시간", hours_text(held), ""),
                ("GPU 유휴 시간", f"{hours_text(idle)} ({share:.0%})", ""),
                ("GPU 잡 사용자", f"{sum(1 for r in rows if round(r['held'], 1) > 0)}명", ""),
            ]
        ),
        *hours_part(rows, top),
        cards.note(note),
    ]


# --- Analysis -------------------------------------------------------------------


def analyze(jobs, gpu, window, threshold):
    """Annotate jobs with utilisation and idleness; return the idle ones.

    A job is idle when it has run for the whole window and every GPU it holds stayed at
    or under the threshold throughout. GPUs without data never count as idle.
    """
    idle = []
    for j in jobs:
        peaks = [gpu["util_max"][g] for g in j["gpus"] if g in gpu["util_max"]]
        recent = [gpu["util"][g] for g in j["gpus"] if g in gpu["util"]]
        j["util"] = sum(recent) / len(recent) if recent else None
        # Unknown is not zero: None when no GPU reports memory, and the count of GPUs that do.
        mem = [gpu["mem_gib"][g] for g in j["gpus"] if g in gpu["mem_gib"]]
        j["mem_gib"] = sum(mem) if mem else None
        j["mem_known"] = len(mem)
        j["idle_gpus"] = sum(1 for v in peaks if v <= threshold)
        # The highest any of its GPUs reached in the window: what the rule judged it by.
        j["util_peak"] = max(peaks) if peaks else None
        j["idle"] = (
            j["running"]
            and bool(j["gpus"])
            and j["runtime"] >= window
            and len(peaks) == len(j["gpus"])
            and j["idle_gpus"] == len(j["gpus"])
        )
        if j["idle"]:
            idle.append(j)
    return idle


def track_idle(idle, state, now, window, held=None):
    """Remember when each job turned idle, on the cancel ladder's clock (ladder.track):
    each job leaving its GPUs idle gets its record as j["state"]: since (HELD's seconds
    back, idle_for; without it a window, which it was judged over), notified (its owner told of it), warned, and seen (the last run
    that found it idle). A job not idle in a run keeps its record a window after it was last seen, so
    one missed scrape does not reset its clock; it cannot be idle again sooner than a
    window after a busy moment anyway (analyze). A record no run has seen for a whole
    window is started afresh: runs that failed in between (Slurm or Prometheus down)
    cannot tell whether the job was busy meanwhile, and its old since and warning would
    cancel a job idle again only now, without a fresh warning."""
    records = ladder.track({j["id"] for j in idle}, state, now, forget=window, stale=window,
                           back=window if held is None else held)  # fmt: skip
    for j in idle:
        j["state"] = records[j["id"]]
        j["state"].setdefault("notified", None)


def by_owner(jobs):
    """{user: [their jobs]}, users and jobs in a stable order (most GPUs first)."""
    out = defaultdict(list)
    for j in sorted(jobs, key=lambda j: (j["user"], -len(j["gpus"]), j["label"])):
        out[j["user"]].append(j)
    return dict(out)


def job_line(j, cancelled=False):
    """A job's line in a person's notice: its GPUs and how long it has run ("5시간째 실행
    중"), or ran before it was CANCELLED ("8시간 10분 실행 후 취소")."""
    ran = f"{span(j['runtime'])} 실행 후 취소" if cancelled else f"{span(j['runtime'])}째 실행 중"
    return f"- `{escape(j['label'])}`: GPU {len(j['gpus'])}장, {ran}"


def job_lines(jobs, cancelled=False):
    """job_line() of each of JOBS, one a line."""
    return "\n".join(job_line(j, cancelled) for j in jobs)


# What each DM about jobs leaving their GPUs idle leads with, by its step (KIND of
# idle_text): the count of the jobs it is about follows. The notice's does not say the
# rule again: its title is the DM's header (cards.notice).
IDLE_LEADS = {"notice": "해당 잡", "warning": "자동 취소 예정 잡", "cancelled": "자동 취소된 잡"}


def idle_measured(j, cfg, now, cancelled=False):
    """What was measured of J, a job leaving its GPUs idle, a level under its line: how long its GPUs have
    been idle by the rule's own clock (its record's since, ladder), the highest any of
    them reached in the rule's window, and, while the cancel is on and it still runs,
    when it goes if that lasts."""
    idle = span(max(now - j["state"]["since"], 0))
    out = [f"  - GPU 유휴: {idle}" + ("" if cancelled else "째")]
    if j.get("util_peak") is not None:
        out.append(f"  - 최근 {cfg['idle_hours']:g}시간 최대 사용률: {j['util_peak']:g}%")
    if cfg["cancel_after_hours"] > 0 and not cancelled:
        at = ladder.at(j["state"], cfg["cancel_after_hours"] * 3600)
        out.append(f"  - 자동 취소 예정: {dates.moment(at, now)} (유휴 지속 시)")
    return out


def idle_criteria(cfg):
    """The criteria every DM about jobs leaving their GPUs idle ends with: what makes
    a job one (idle_rule) and, while the cancel is on, the idle time that cancels it."""
    lines = [f"- GPU 유휴: {idle_rule(cfg)}"]
    if cfg["cancel_after_hours"] > 0:
        lines.append(f"- 자동 취소: GPU 유휴 {cfg['cancel_after_hours']:g}시간")
    return cards.sub("기준", "\n".join(lines))


def idle_text(kind, jobs, cfg, now):
    """The DM about jobs leaving their GPUs idle at step KIND (IDLE_LEADS: the notice, the warning before a
    cancel, the cancel done) about a person's JOBS: how many, each with what was
    measured of it (idle_measured), then the rule's criteria (idle_criteria). One frame
    for the three (owner 2026-12-05: the criterion in figures, the measured value, what
    follows when), written here as every other rule's DM is by its module: a site
    changes the rule's settings, never its words."""
    cancelled = kind == "cancelled"
    lines = [f"{IDLE_LEADS[kind]}: {len(jobs)}개"]
    for j in jobs:
        lines += [job_line(j, cancelled), *idle_measured(j, cfg, now, cancelled)]
    return "\n".join(lines) + "\n\n" + idle_criteria(cfg)


# --- Rendering ------------------------------------------------------------------


def avg_util(jobs):
    """The mean GPU utilisation of JOBS' GPUs, None without data (unknown is not zero)."""
    utils = [j["util"] for j in jobs if j["util"] is not None for _ in j["gpus"]]
    return sum(utils) / len(utils) if utils else None


def allocated(report):
    """(GPUs allocated, GPUs in all) of REPORT."""
    return sum(len(j["gpus"]) for j in report["jobs"]), max(report["total_gpus"], 1)


def owners_text(jobs):
    """The owners of JOBS as text, the most GPUs first: "alice, bob" (a record names
    people, never mentions them: decision 12)."""
    return ", ".join(escape(u) for u in by_owner(jobs))


def hour_line(report, cancelled=(), hot=()):
    """The hour's one line in the day message's thread: GPUs allocated and used, the
    waiting jobs, and by name the owners of jobs leaving their GPUs idle, of the jobs
    cancelled for it, and the users of the nodes whose I/O was heavy (HOT: io_recent)."""
    alloc, total = allocated(report)
    avg = avg_util(report["jobs"])
    waiting = sum(p["jobs"] for p in report["pending"].values())
    parts = [
        f"**{dates.moment(report['now'], report['now'])}**",
        f"GPU {alloc}/{total}장 할당 ({100 * alloc / total:.0f}%), 평균 GPU 사용률 "
        + (f"{avg:.0f}%" if avg is not None else "알 수 없음"),
        f"대기 중인 잡 {waiting}개",
    ]
    if report["idle"]:
        parts.append(f"{IDLE_JOB} {len(report['idle'])}개 ({owners_text(report['idle'])})")
    if cancelled:
        parts.append(f"{cards.TITLES['cancelled']} {len(cancelled)}개 ({owners_text(cancelled)})")
    for h, said in hot:
        # Each heavy disk with what was said of it (io_recent): the people past the share
        # with their I/O shares ("I/O 점유율 alice 71%"), or the disk's use when nobody was.
        parts.append(f"`{escape(h)}` " + ", ".join(map(escape, said)))
    return ", ".join(parts)


def day_sample(report, cancelled=()):
    """What the day's summary keeps of one run: the GPUs allocated, the use, the waiting
    jobs, the jobs leaving their GPUs idle and the jobs cancelled. A state from before
    2026-12-03 also keeps "idle" and "held" per person, read by nothing now."""
    alloc, total = allocated(report)
    return {"t": report["now"], "alloc": alloc, "total": total, "util": avg_util(report["jobs"]),
            "pending": sum(p["jobs"] for p in report["pending"].values()),
            "idle_jobs": sorted({j["id"] for j in report["idle"]}),
            "cancelled": [[j["user"], j["label"]] for j in cancelled]}  # fmt: skip


def status_card(report, cfg):
    """The day message while its day runs, edited every hour: (text, blocks): the state
    now, the day's GPU-hours so far by person (hours_part, REPORT's "hours") and the owners
    of jobs leaving their GPUs idle, as text, a bullet each, then the Grafana link. Its size is bounded (one bullet a person), so it is always one message;
    each hour's full record (hour_record()) is in its thread."""
    alloc, total = allocated(report)
    avg = avg_util(report["jobs"])
    avg_text = f"{avg:.0f}%" if avg is not None else "알 수 없음"
    pend_jobs = sum(p["jobs"] for p in report["pending"].values())
    pend_gpus = sum(p["gpus"] for p in report["pending"].values())
    now = dates.minute(report["now"])
    text = f"{DAY_TITLE} {now}: GPU {alloc}/{total}장 할당 ({100 * alloc / total:.0f}%), 평균 GPU 사용률 {avg_text}, {IDLE_JOB} {len(report['idle'])}개"
    facts = [
        ("GPU 할당", f"{alloc}/{total}장 ({100 * alloc / total:.0f}%)", ""),
        ("평균 GPU 사용률", avg_text, ""),
        (IDLE_JOB, f"{len(report['idle'])}개", "warn" if report["idle"] else "ok"),
        (cards.TITLES["pending_jobs"], f"{pend_jobs}개, GPU {pend_gpus}장", ""),
        (DOWN_TITLE, f"{len(report['reasons'])}대", "warn" if report["reasons"] else "ok"),
    ]
    # The time the card stands for in its header, where it is read first (owner 2026-11-30:
    # small print went unseen).
    blocks = [cards.status("usage", f"{now} 기준"), cards.facts(facts)]
    if report.get("hours") is not None:  # today so far (record_day); None: Prometheus did not answer
        blocks += hours_part(report["hours"])
    owners = by_owner(report["idle"])
    if owners:
        lines = [
            f"- {escape(u)}: 잡 {len(js)}개, GPU {sum(len(j['gpus']) for j in js)}장"
            for u, js in owners.items()
        ]
        blocks += cards.part(IDLE_JOB, "\n".join(lines))
    more = "매시간 갱신. 시간별 기록: 스레드."
    if report.get("dashboard_url"):
        more += f" <{report['dashboard_url']}|Grafana>"
    blocks.append(cards.note(more))
    return text, blocks


def hour_record(report, cfg, cancelled=(), hot=()):
    """The hour's record in the day message's thread, in full and never edited after (owner
    2026-11-29: the thread is the record): the hour's line (hour_line), then the jobs
    leaving their GPUs idle, the nodes that cannot run jobs, the waiting jobs and each
    person's GPUs, in as many replies as Slack's limits need."""
    line = hour_line(report, cancelled, hot)
    blocks = [
        rich.section(line),
        *idle_section(report["idle"], cfg),
        *nodes_section(report["reasons"]),
        *pending_section(report["pending"]),
        *people_section(report["jobs"], allocated(report)[1]),
    ]
    return pages(rich.plain(line), blocks)


def day_summary(date, samples, dashboard_url="", hours=None):
    """The day message once its day is over (the first run after midnight edits it into
    this): (text, blocks): the peak and mean GPUs allocated, the mean use, the waiting
    jobs at most, the jobs leaving their GPUs idle and the jobs cancelled (SAMPLES:
    day_sample's, one per hourly run), then the day's GPU-hours by person (hours_part of
    HOURS, collect_hours over the day; None: Prometheus did not answer, left out)."""
    if not samples:
        text = f"{DAY_TITLE} {date}: 기록 없음"
        return text, [
            cards.status("usage", date),
            cards.note("기록 없음"),
        ]
    total = max(s["total"] for s in samples)
    peak = max(s["alloc"] for s in samples)
    mean = sum(s["alloc"] for s in samples) / len(samples)
    utils = [s["util"] for s in samples if s["util"] is not None]
    util = f"{sum(utils) / len(utils):.0f}%" if utils else "알 수 없음"
    jobs = {j for s in samples for j in s["idle_jobs"]}
    cancelled = [c for s in samples for c in s["cancelled"]]
    text = f"{DAY_TITLE} {date}: GPU 최대 {peak}/{total}장, 평균 {mean:.0f}장 할당, 평균 GPU 사용률 {util}"
    blocks = [
        cards.status("usage", date),
        cards.facts([
            ("최대 GPU 할당", f"{peak}/{total}장 ({100 * peak / total:.0f}%)", ""),
            ("평균 GPU 할당", f"{mean:.0f}/{total}장 ({100 * mean / total:.0f}%)", ""),
            ("평균 GPU 사용률", util, ""),
            (cards.TITLES["peak_pending_jobs"], f"{max(s['pending'] for s in samples)}개", ""),
            (IDLE_JOB, f"{len(jobs)}개", "warn" if jobs else "ok"),
            (cards.TITLES["cancelled"], f"{len(cancelled)}개", "act" if cancelled else "ok"),
        ]),
    ]  # fmt: skip
    if hours is not None:
        blocks += hours_part(hours)
    if cancelled:
        lines = [f"- {escape(u)}: `{escape(j)}`" for u, j in cancelled]
        blocks += cards.part(cards.TITLES["cancelled"], "\n".join(lines))
    more = f"집계: 시간별 기록 {len(samples)}건, 1시간 단위."
    if dashboard_url:
        more += f" <{dashboard_url}|Grafana>"
    blocks.append(cards.note(more))
    return text, blocks


def idle_rule(cfg):
    """What makes a job a GPU 유휴 잡, as the hourly record and usage say it: every GPU
    at or under the threshold for the rule's hours."""
    return f"할당 GPU 모두 사용률 {util_at_most(cfg['idle_util_threshold'])}로 {cfg['idle_hours']:g}시간 넘게"


def idle_section(idle, cfg):
    """The jobs leaving their GPUs idle, per owner, named as text."""
    if not idle:
        return []
    lines = [f"_기준: {idle_rule(cfg)}_"]
    owners = by_owner(idle)
    for user in sorted(owners, key=lambda u: (-sum(len(j["gpus"]) for j in owners[u]), u)):
        lines.append(f"- {escape(user)}  잡 {len(owners[user])}개")
        for j in owners[user]:
            hosts = ",".join(sorted({h for h, _ in j["gpus"]}, key=host_key))
            lines.append(
                f"  - `{escape(j['label'])}`: {j['gpu_type'] or 'GPU'} {len(j['gpus'])}장, {hosts}, "
                f"{span(j['runtime'])}째 실행 중"
            )
    return cards.part(IDLE_JOB, "\n".join(lines))


def nodes_section(reasons):
    """The nodes that cannot run jobs (drain or down: the table's 상태), with why."""
    if not reasons:
        return []
    rows = [(n, node_state_ko(st), dates.minute(datetime.fromisoformat(since)) if since else "", u, why)
            for n, st, since, u, why in reasons]  # fmt: skip
    down = table(("노드", "상태", "시작 시각", "설정한 사람", "사유"), rows)
    return cards.part(DOWN_TITLE, down)


def pending_section(pending):
    """The waiting jobs per person: how many, how many GPUs, the longest wait, why."""
    if not pending:
        return []
    rows = [
        (
            u,
            p["jobs"],
            p["gpus"],
            span(p["wait"]),
            ", ".join(
                f"{pending_reason_ko(r.split(',')[0])[:32]} ({c})" for r, c in p["reasons"].most_common()
            ),
        )
        for u, p in sorted(pending.items(), key=lambda kv: -kv[1]["gpus"])
    ]
    return cards.part(cards.TITLES["pending_jobs"], table(("사용자", "잡", "GPU", "최장 대기", "사유"), rows))


def people_section(jobs, total):
    """Each person's running GPU jobs in one table, the most GPUs first: GPUs, jobs, how
    many of their GPUs sit idle, their mean use."""
    by_user = defaultdict(list)
    for j in jobs:
        if j["gpus"]:
            by_user[j["user"]].append(j)
    if not by_user:
        return []
    rows = []
    for user, ujobs in sorted(by_user.items(), key=lambda kv: (-sum(len(j["gpus"]) for j in kv[1]), kv[0])):
        n = sum(len(j["gpus"]) for j in ujobs)
        idle = sum(j["idle_gpus"] for j in ujobs)
        rows.append(
            (
                user,
                f"{n}장 ({100 * n / total:.1f}%)",
                len(ujobs),
                f"{idle}장" if idle else "-",
                bar(avg_util(ujobs)),
            )
        )
    return cards.part(PEOPLE_TITLE, table(("사용자", "GPU", "잡", "유휴", "사용률"), rows))


# --- Slack ----------------------------------------------------------------------


def slack_id(user, cfg, slack, cache):
    """Slack member ID for a Slurm user (cluster_tools.slack: the map, else by email)."""
    return slack_member(slack, user, cfg["user_map"], cfg["email_domain"], cache)


def client(cfg, args):
    """The Slack client of a run: its DMs logged for the administrators in a daily thread
    of dm_log_channel (cluster_tools.slack.DmLog), the one every sender shares, read
    from Slack (no channel, not logged), and counted in the textfile dm_metrics
    (cluster_tools.slack.DmCounts; none, not counted), its posts by channel role."""
    dm_log = DmLog(cfg["dm_log_channel"]) if cfg["dm_log_channel"] else None
    counts = DmCounts(cfg["dm_metrics"], SENDER) if cfg.get("dm_metrics") else None
    places = {c: role for c, role in ((cfg.get("channel"), "status"), (cfg.get("admin_channel"), "admin"),
                                      (cfg.get("dm_log_channel"), "admin")) if c}  # fmt: skip
    return Slack(cfg["slack_token"], args.dry_run, dm_log=dm_log, counts=counts, places=places,
                 budget=SLACK_BUDGET, tells=notices.tells(notify_of(cfg)))  # fmt: skip


def made(cfg):
    """Whether this cluster makes people's notices: someone is told, or the administrators
    keep the record of them (dm_log_channel, with a token to write it)."""
    return notices.made(notify_of(cfg), cfg.get("dm_log_channel") and cfg["slack_token"])


def preview_channel(slack, to):
    """Where a --to preview goes: an operator's DM (a member ID, not logged), or a channel
    as named; "" for no preview."""
    if not to:
        return ""
    return slack.dm_channel(to) if MEMBER.fullmatch(to) else to


def to_channel(slack, to, channel, text, blocks=None, *, cls, **action):
    """Post TEXT to the --to preview target, else to CHANNEL."""
    slack.post(preview_channel(slack, to) or channel, text, blocks, cls=cls, **action)


# --- Main -----------------------------------------------------------------------

# The sender label of this tool's DM counts (cluster_tools.slack.DmCounts).
SENDER = "slurm-usage-report"

CONFIG_KEYS = {
    "slack_token": str, "channel": str, "prometheus_url": str, "idle_hours": (int, float),
    "idle_util_threshold": (int, float),
    "cancel_after_hours": (int, float), "user_map": dict, "email_domain": str,
    "state_file": str, "admin_channel": str, "admin_mention": str, "repeat_idle_gpu_hours": (int, float),
    "repeat_idle_share": (int, float), "repeat_weeks": int,
    "cancel_warn_hours": (int, float),
    "people": list,
    "holds_on": bool,
    "stale_days": int,
}  # fmt: skip
# Keys added after configs were written: optional, with these defaults, so the package
# (which every host gets first) never refuses a config its role has not rewritten yet.
# No io_mounts, no I/O notices.
# No dm_log_channel: the notices are not logged for the administrators (cluster_tools.slack).
# No dm_metrics: they are not counted.
# No notice_repeat_hours: each tier's default (cluster_tools.notices.DEFAULT_HOURS).
# No io_cancel_after_hours: no job is cancelled for its I/O.
# No io_login_host: this node's logins are not named by process, and none is ended.
# No notify_medium: people are told by Slack DM, as before the channel was a setting
# (cluster_tools.notices CHANNELS: slack, none).
# No gpu_per_node: a job outside the GPU counts per node is told and not cancelled.
# No success_textfile: no run says it came through (succeeded).
CONFIG_DEFAULTS = {"notify_medium": notices.SLACK, "success_textfile": "", "io_mounts": [], "io_minutes": 15, "io_busy": 0.9,
                   "io_cancel_after_hours": 0, "io_cancel_warn_hours": 1, "io_cancel_window_hours": 3,
                   "dm_log_channel": "", "dm_metrics": "", "ssh_rate": False, "purge_told_textfile": "",
                   "notice_repeat_hours": {}, "io_login_host": "",
                   "io_cancel_jobs": "enforce", "io_end_processes": "enforce", "gpu_per_node": "report"}  # fmt: skip
CONFIG_OPTIONAL = {"notify_medium": str, "success_textfile": str, "io_mounts": (list, dict), "io_minutes": int, "io_busy": (int, float),
                   "io_cancel_after_hours": (int, float), "io_cancel_warn_hours": (int, float),
                   "io_cancel_window_hours": (int, float),
                   "dm_log_channel": str, "dm_metrics": str, "ssh_rate": bool, "purge_told_textfile": str,
                   "notice_repeat_hours": dict, "io_login_host": str,
                   "io_cancel_jobs": str, "io_end_processes": str, "gpu_per_node": str}  # fmt: skip
# What the I/O rule does with a kind of source once its cancel is due: it cancels
# (enforce), or works everything out, tells the person and cancels nothing (report: the
# administrators get the day's list of what it would have); cluster_tools.enforcement.
# disk_top: the disk report lists every person. holds_from: each limit has its own day
# (disk_quota_limit_from_timestamp_seconds). notify, disk_notify: a person is told by DM,
# never mentioned (decision 12). disk_fill_mentions, disk_fill, disk_fill_top: a fuller
# filesystem's largest people are told nothing (owner 2026-12-01: a second notice of the
# people their own levels already tell). io_advice: the
# I/O DM states facts only (owner 2026-11-29). io_top_jobs: a person is told by their own
# share of the disk time, not as one of a hot node's top jobs (owner 2026-12-01).
# notify_repeat_hours, disk_repeat_days, io_repeat_hours, ssh_repeat_hours: every DM
# repeats by its kind's tier, notice_repeat_hours (owner 2026-12-03). dm_text,
# cancel_warn_text: the DMs about jobs leaving their GPUs idle are written by idle_text, as every other rule's
# are by its module (owner 2026-12-05: each states its criterion and what was measured,
# which a template of three fields could not). io_share: the share is the one Prometheus
# judges by (io_report.judged_share), never a second copy here (2026-12-09).
CONFIG_RETIRED = {"disk_top": "2026-11-26", "holds_from": "2026-11-28", "notify": "2026-11-28",
                  "disk_notify": "2026-11-28", "disk_fill_mentions": "2026-11-28", "io_advice": "2026-11-29",
                  "disk_fill": "2026-12-01", "disk_fill_top": "2026-12-01",
                  "io_top_jobs": "2026-12-01", "notify_repeat_hours": "2026-12-03",
                  "disk_repeat_days": "2026-12-03", "io_repeat_hours": "2026-12-03",
                  "ssh_repeat_hours": "2026-12-03", "dm_text": "2026-12-05",
                  "cancel_warn_text": "2026-12-05", "io_share": "2026-12-09"}  # fmt: skip


def load_config(path):
    """The config, checked whole before anything runs: a mistake in it is one line naming
    it, at deploy time (the role validates the file, cluster_tools.config) and never a
    traceback part-way through notifying owners."""
    cfg = {**CONFIG_DEFAULTS, **config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL, CONFIG_RETIRED)}
    problem = notices.check_table(cfg["notice_repeat_hours"])
    if problem:
        raise ConfigError(f"{path}: notice_repeat_hours: {problem}")
    if cfg["idle_hours"] <= 0:
        raise ConfigError(f"{path}: idle_hours must be above 0")
    if cfg["io_minutes"] < 5 or not 0 < cfg["io_busy"] <= 1:
        raise ConfigError(f"{path}: io_minutes must be 5 or more (the rates are 5-minute rates) "
                          "and io_busy a fraction above 0, at most 1")  # fmt: skip
    cfg["notify_medium"] = notices.channel(cfg["notify_medium"], "notify_medium", path)
    if not notices.tells(cfg["notify_medium"]):
        # Nobody is told: no warning comes before a cancel, so its hours are not read.
        if cfg["io_cancel_after_hours"] < 0 or (cfg["io_cancel_after_hours"] > cfg["io_cancel_window_hours"]):
            raise ConfigError(f"{path}: io_cancel_after_hours is 0 (never) or more, "
                              "and at most io_cancel_window_hours")  # fmt: skip
    elif cfg["io_cancel_after_hours"] < 0 or (
        cfg["io_cancel_after_hours"] > 0
        and not 0
        < cfg["io_cancel_warn_hours"]
        < cfg["io_cancel_after_hours"]
        <= cfg["io_cancel_window_hours"]
    ):
        raise ConfigError(f"{path}: io_cancel_after_hours is 0 (never) or more than io_cancel_warn_hours, "
                          "which is above 0, and at most io_cancel_window_hours")  # fmt: skip
    if not cfg["io_minutes"] * 60 <= cfg["io_cancel_window_hours"] * 3600 <= 86400:
        raise ConfigError(f"{path}: io_cancel_window_hours holds io_minutes and is a day at most")
    # The measured mounts; a config written before 2026-12-01 maps each to its throughput.
    for name in ("io_cancel_jobs", "io_end_processes", "gpu_per_node"):
        cfg[name] = enforcement.mode(cfg[name], name, path)
    cfg["io_mounts"] = sorted(cfg["io_mounts"])
    if not all(isinstance(m, str) and m.startswith("/") for m in cfg["io_mounts"]):
        raise ConfigError(f"{path}: io_mounts are the measured mounts' paths")
    if cfg["cancel_after_hours"] > 0 and not notices.tells(cfg["notify_medium"]):
        # Nobody is told: the cancel comes once the job is judged idle (idle_hours) or
        # later, with no warning before it (cancel_warn_hours is not read).
        if cfg["cancel_after_hours"] < cfg["idle_hours"]:
            raise ConfigError(f"{path}: cancel_after_hours must be idle_hours or more")
    elif cfg["cancel_after_hours"] > 0 and cfg["cancel_warn_hours"] == 0:
        # No warning ahead: the cancel comes once the job is judged idle or later, its
        # owner told by the cancel's own DM.
        if cfg["cancel_after_hours"] < cfg["idle_hours"]:
            raise ConfigError(f"{path}: cancel_after_hours must be idle_hours or more")
    elif cfg["cancel_after_hours"] > 0:
        # With a warning, a job is cancelled only after it was tried in an earlier run, so
        # the policy needs room between turning idle and being cancelled.
        if cfg["cancel_after_hours"] <= cfg["idle_hours"]:
            raise ConfigError(f"{path}: with a warning, cancel_after_hours must exceed idle_hours")
        if not 0 < cfg["cancel_warn_hours"] < cfg["cancel_after_hours"] - cfg["idle_hours"]:
            raise ConfigError(f"{path}: cancel_warn_hours must be under cancel_after_hours minus idle_hours")
    return cfg


def load_state(path):
    """What earlier runs recorded, {"idle": {job: {since, notified}}, "told": {user: when
    they were last told}, "users": {...}, "day": the day message's (record_day: date,
    samples, kept)}. A missing or damaged file, or a damaged entry, is a fresh
    start for what it held."""
    try:
        with open(path) as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}
    state = state if isinstance(state, dict) else {}
    idle, users, told = state.get("idle"), state.get("users"), state.get("told")
    number = (int, float)
    told = told if isinstance(told, dict) else {}
    recorded = state.get("io_recorded")
    recorded = recorded if isinstance(recorded, dict) else {}
    day = state.get("day")
    whole = (isinstance(day, dict) and isinstance(day.get("date"), str)
             and isinstance(day.get("samples"), list) and isinstance(day.get("kept"), (dict, type(None))))  # fmt: skip
    return {
        "day": {k: day[k] for k in ("date", "samples", "kept")} if whole else {},
        "told": {k: v for k, v in told.items() if notices.told_at(told, k) is not None},
        "io_recorded": {k: v for k, v in recorded.items() if notices.told_at(recorded, k) is not None},
        "idle": {
            k: v
            for k, v in (idle.items() if isinstance(idle, dict) else ())
            if isinstance(v, dict)
            and {"since", "notified"} <= set(v)
            and isinstance(v["since"], number)
            and not isinstance(v["since"], bool)
            and (
                v["notified"] is None
                or (isinstance(v["notified"], number) and not isinstance(v["notified"], bool))
            )
        },
        "users": {
            k: v
            for k, v in (users.items() if isinstance(users, dict) else ())
            if isinstance(v, dict) and isinstance(v.get("checked"), number) and isinstance(v.get("id"), str)
        },
    }


def report_once():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", default="/etc/cluster-tools/slurm-usage-report.json")
    ap.add_argument("--dry-run", action="store_true", help="print instead of posting")
    ap.add_argument(
        "--to",
        metavar="CHANNEL_OR_MEMBER",
        help="post a preview there instead; notifies, cancels and records nothing",
    )
    other = ap.add_mutually_exclusive_group()
    other.add_argument("--weekly", action="store_true", help="post the weekly per-person summary instead")
    other.add_argument("--disk", action="store_true", help="post the daily disk usage report instead")
    other.add_argument("--io", action="store_true", help="tell who drives an NFS export's load instead")
    other.add_argument("--ssh", action="store_true", help="tell who opens too many new SSH sessions instead")
    other.add_argument(
        "--alerts",
        action="store_true",
        help="tell the people the firing alerts name as the ones to act instead",
    )
    ap.add_argument(
        "--at",
        type=local_time,
        metavar="'YYYY-MM-DD HH:MM'",
        help="with --disk: that day's report as of that local time, from what Prometheus held then "
        "(a report deleted, posted again as its day's own message); no DM, no pin, nothing recorded",
    )
    args = ap.parse_args()
    if args.at is not None and not args.disk:
        ap.error("--at goes with --disk")
    cfg = load_config(args.config)
    posts = bool(cfg["channel"])
    if not made(cfg) and (args.ssh or ((args.io or args.alerts) and args.to)):
        ap.error("this cluster tells no one (notify_medium none) and keeps no record of it "
                 "(dm_log_channel): --ssh, --alerts and a preview of --io only make a person's notice")  # fmt: skip
    if not made(cfg) and not posts and (args.weekly or args.disk or args.to):
        ap.error("this cluster makes no person's notice (notify_medium none, no dm_log_channel) and has no "
                 "status channel (channel): --weekly, --disk and --to only report")  # fmt: skip
    for name, run_ in (("weekly", weekly), ("disk", disk), ("io", io), ("ssh", ssh), ("alerts", alerts)):
        if getattr(args, name):
            run_(cfg, args)
            succeeded(cfg, args, name)
            return
    preview = args.dry_run or bool(args.to)
    state = load_state(cfg["state_file"])

    now = time.time()
    window = int(cfg["idle_hours"] * 3600)
    slack = client(cfg, args)
    report = collect_slurm(now)
    prom = Prometheus(cfg["prometheus_url"])
    gpu = collect_gpus(prom, window)
    report.update(
        now=now,
        dashboard_url=site_info().get("dashboard_url", ""),
        total_gpus=sum(report["nodes"].values()),
        idle=analyze(report["jobs"], gpu, window, cfg["idle_util_threshold"]),
    )
    # Today's GPU-hours so far, for the day message (a preview's too); none without one.
    report["hours"] = day_hours(cfg, dates.day(now), now) if posts or args.to else None
    # While every job idle now has its clock in the state, nothing more is asked.
    new = any(now - state["idle"].get(j["id"], {}).get("seen", 0) > window for j in report["idle"])
    reach = idle_reach(cfg) if new else window
    held = idle_for(report["idle"], prom, window, cfg["idle_util_threshold"], reach)
    track_idle(report["idle"], state["idle"], now, window, held)
    # Whom this run makes a notice about: a preview tells no one, and records nothing; nor
    # does a cluster that neither tells anyone nor keeps the record of it.
    report["due"] = (
        []
        if preview or not made(cfg)
        else notices.due(
            sorted(by_owner(report["idle"])), state["told"], now,
            notices.repeat_seconds("gpu-idle", cfg["notice_repeat_hours"]), leeway=RUN_LEEWAY,
        )
    )  # fmt: skip
    report["told"] = state["told"]
    hot = io_recent(cfg, now - 3600)
    if preview:  # a preview notifies, cancels and records nothing
        channel = preview_channel(slack, args.to) or cfg["channel"]
        if channel:
            ts = slack.post(channel, *status_card(report, cfg), cls="report")
            for text, blocks in hour_record(report, cfg, hot=hot):
                slack.post(channel, text, blocks, thread_ts=ts)
        else:  # no status message to show: what the run would do
            for j in report["idle"]:
                if idle_cancel_due(j, cfg, now):
                    print(f"would cancel {j['label']} of {j['user']} (gpu-idle)")
        return
    # From here the state is saved whatever fails: when each job turned idle and whom
    # this run notified, so a failure is not followed by notifying everyone again.
    failures = []
    try:
        cancelled = act(report, cfg, slack, state["users"], now, failures)
        cancelled += rule_cancelled(cfg, state["io_recorded"])
        if posts:
            record_day(slack, cfg, state, report, cancelled, hot, failures)
    finally:
        write_atomic(cfg["state_file"], json.dumps(state), mode=0o600)
    if failures:
        raise RuntimeError("; ".join(failures))
    if slack.counts is not None:  # the hourly run came through: SlackDmSenderStale reads it
        slack.counts.ran(now)
    succeeded(cfg, args, "hourly")


def succeeded(cfg, args, run_name):
    """Say that the run RUN_NAME (hourly, weekly, disk, io, ssh, alerts) came through:
    slurm_usage_report_last_success_timestamp_seconds{run} in its own textfile
    (success_textfile, its {run} filled), written only here, at a run's end with nothing
    failed (a failure raises before it). A run every few minutes fails and passes too
    quickly for its unit's failed state to last until an alert reads it; its stale
    timestamp lasts (roles/prometheus rules/cluster-tools.yml). A preview, or a day
    drawn again (--at), says nothing."""
    if not cfg.get("success_textfile") or args.dry_run or args.to or getattr(args, "at", None) is not None:
        return
    values = {prom_key("slurm_usage_report_last_success_timestamp_seconds", run=run_name): int(time.time())}
    write_textfile(cfg["success_textfile"].format(run=run_name), prom_render(values))


def remember_week(weeks, rows, now):
    """Add this week's numbers to each person's history (WEEKS_KEPT weeks); people with no
    GPU jobs this week get a zero week, so a streak needs consecutive weeks. A run within
    six days of the last (run again by hand) replaces that week instead of adding one."""
    seen = {r["user"]: r for r in rows}
    for user in set(weeks) | set(seen):
        r = seen.get(user, {"held": 0.0, "idle": 0.0})
        entry = {"end": int(now), "held": r["held"], "idle": r["idle"]}
        past = weeks.get(user, [])
        if past and now - past[-1]["end"] < 6 * 86400:
            entry["end"] = past[-1]["end"]  # the week keeps the time it was first recorded
            past = past[:-1]
        weeks[user] = (past + [entry])[-WEEKS_KEPT:]
        if not any(w["held"] for w in weeks[user]):
            del weeks[user]


def repeaters(weeks, cfg):
    """The people over both idle thresholds in each of the last repeat_weeks weeks."""
    n = cfg["repeat_weeks"]

    def heavy(w):
        share = w["idle"] / w["held"] if w["held"] else 0
        return w["idle"] >= cfg["repeat_idle_gpu_hours"] and share >= cfg["repeat_idle_share"]

    return sorted(u for u, ws in weeks.items() if n > 0 and len(ws) >= n and all(heavy(w) for w in ws[-n:]))


# The administrators' notice of the people idle over the thresholds week after week: its
# title, a name (owner 2026-12-07: a title carries no count), and the weeks as its first
# line (repeat_weeks).
REPEATERS_TITLE = "Repeated idle GPU use"


def repeat_weeks(n):
    return f"{cards.counted(n, 'week', 'weeks')} running"


def render_repeaters(users, weeks, jobs, cfg):
    """(text, blocks) for the administrators, in English: how many weeks, who, each
    week's numbers and their jobs now as bullets, then the steps to take."""
    weeks_running = repeat_weeks(cfg["repeat_weeks"])
    head = f"{REPEATERS_TITLE}: {', '.join(users)}, {weeks_running}"
    lines = []
    for u in users:
        lines.append(f"- **{escape(u)}**")
        lines += [f"  - week {n}: {w['idle']:,.0f} idle of {w['held']:,.0f} GPU-hours"
                  for n, w in enumerate(weeks[u][-cfg["repeat_weeks"] :], 1)]  # fmt: skip
        running = [f"`{escape(j['label'])}` ({len(j['gpus'])} GPU)" for j in jobs if j["user"] == u]
        lines.append(
            f"  - running now: {len(running)} job{'' if len(running) == 1 else 's'}"
            if running
            else "  - running now: no jobs"
        )
        lines += [f"    - {r}" for r in running]
    steps = [
        "- Message them with these numbers and ask what the jobs wait on.",
        "- Check their jobs (`sq`, the Grafana job panels) for GPUs held while the work runs on CPU or "
        "waits for input; suggest splitting CPU and GPU stages (--dependency) or fewer GPUs.",
        "- If it goes on, agree a limit with them (their QoS) or cancel the jobs that hold GPUs idle.",
    ]
    note = (
        f"Thresholds: {cfg['repeat_idle_gpu_hours']:g} idle GPU-hours and {cfg['repeat_idle_share']:.0%} "
        "of the hours held, each week."
    )
    blocks = [cards.title(REPEATERS_TITLE), *rich.blocks(weeks_running), *cards.part("People", "\n".join(lines)),
              *cards.part("What to do", "\n".join(steps)), cards.note(note)]  # fmt: skip
    return head, blocks


def weekly(cfg, args):
    """The weekly summary, and the administrators' notice of heavy idlers. Touches no
    job; a preview posts both to --to and records nothing. Its own state file (the weeks),
    so it never races the hourly report's."""
    slack = client(cfg, args)
    now = time.time()
    rows = collect_week(Prometheus(cfg["prometheus_url"]), cfg["idle_util_threshold"])
    path, state = side_state(cfg, "weekly.json")
    weeks = state.get("weeks", {})
    preview = args.dry_run or bool(args.to)
    text, blocks = render_week(rows, cfg["idle_util_threshold"])
    if cfg["channel"] or args.to:
        to_channel(slack, args.to, cfg["channel"], text, blocks, cls="report")
    remember_week(weeks, rows, now)
    heavy = repeaters(weeks, cfg)
    if heavy and (cfg["admin_channel"] or args.to):
        text, blocks = mentioning(
            cfg["admin_mention"], *render_repeaters(heavy, weeks, collect_slurm(now)["jobs"], cfg)
        )
        week = dates.week(now)
        to_channel(slack, args.to, cfg["admin_channel"], text, blocks, cls="action",
                   key=f"repeaters {week} {','.join(heavy)}", repeat=6 * 86400)  # fmt: skip
    if not preview:
        write_atomic(path, json.dumps({"weeks": weeks}), mode=0o600)


def side_state(cfg, name):
    """(path, {key: dict}) of a run's own state file beside the hourly one's (weekly.json,
    disk.json), so runs on different timers never race over one file; a missing or
    damaged file, or a damaged entry, is a fresh start for what it held."""
    path = os.path.join(os.path.dirname(cfg["state_file"]), name)
    try:
        with open(path) as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}
    state = state if isinstance(state, dict) else {}
    return path, {k: v for k, v in state.items() if isinstance(v, dict)}


def post_thread(slack, channel, card, thread):
    """Post the card (text, blocks) and its thread [(text, blocks)]; the card's ts."""
    ts = slack.post(channel, *card, cls="report")
    for t, blocks in thread:
        slack.post(channel, t, blocks, thread_ts=ts)
    return ts


def local_time(text):
    """TEXT ("YYYY-MM-DD HH:MM", the host's local time) as a Unix time, for --at."""
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M").timestamp()
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not 'YYYY-MM-DD HH:MM'") from None


def disk(cfg, args):
    """The daily disk usage report: the card names everyone past a level, as text
    (decision 12). The people past a level, and the owners of a project past one, who are due a notice (cluster_tools.notices: a
    first crossing, a level going up, then each level's tier: a hard limit's daily, a warn
    level's weekly)
    are sent a DM, each recorded once it reached them; nobody is told how full a
    filesystem is (owner 2026-12-01), and a cluster that tells no one records them alone.
    A preview posts to --to and sends and records nothing;
    one failed DM does not stop the others, and the run fails at the end naming them.
    With --at (ARGS.at), the report of that time's day as Prometheus held it then: posted
    as that day's own message (its key and date), told to no one, recorded nowhere, and
    pinned only when that day is today: each day's report is a message of its own, kept
    (owner 2026-12-01), so one deleted is drawn again from the same numbers."""
    again = getattr(args, "at", None) is not None
    now = args.at if again else time.time()
    data = disk_report.collect(Prometheus(cfg["prometheus_url"]), now)
    slack = client(cfg, args)
    path, state = side_state(cfg, "disk.json")
    cache, told = state.get("users", {}), state.get("told", {})
    preview = args.dry_run or bool(args.to)
    quiet = preview or again or not made(cfg)  # nothing told or recorded
    failures = []
    # The scratch cleanup's notices first, whatever the disk card has: the cleanup waits
    # on their record, which no quota counted (or a card that fails) may hold back.
    if made(cfg) and not again:  # the scratch cleanup's notices are of now, not of that day
        failures += purge_notices(cfg, slack, cache, state, now, preview)
    if data is None:
        print("slurm-usage-report: no disk usage is counted anywhere (roles/disk_quota); nothing to post")
        if not quiet:
            write_disk_state(path, cache, told, state)
        if failures:
            raise RuntimeError("; ".join(failures))
        return
    rows = disk_report.over_warn(data)
    # A project past a level, once per owner (disk_quota_project_owner): told as a
    # person past their own is, by the same tiers.
    owned = disk_report.projects_owned(data)
    # One call over every key of this record: notices.due forgets the keys it is not
    # given once their repeat has passed, so a second call on the same record would
    # erase the first's (and a key no notice has any more, a retired fill notice's,
    # leaves it).
    keys = set(
        notices.due(
            [disk_report.row_key(r) for r in rows] + [disk_report.project_key(r) for r in owned], told, now,
            lambda key: notices.repeat_seconds(disk_report.row_kind(key), cfg["notice_repeat_hours"]),
            leeway=disk_report.LEEWAY,
        )
    )  # fmt: skip
    card, thread = disk_report.render(data, people=set(cfg["people"]), stale_days=cfg["stale_days"])
    stamp = dates.day(now)
    if preview:
        post_thread(slack, preview_channel(slack, args.to) or cfg["channel"], card, thread)
    elif cfg["channel"]:
        # The day's one card, kept as DISK_KEY and its date (cluster_tools.slack.keep): a
        # second run that day draws it again in place, the one posted before the key
        # (its fallback, its title of then or now and the day) taken over; pinned, the
        # earlier days' not (owner 2026-11-30).
        try:
            kept = keep(slack, cfg["channel"], f"{DISK_KEY} {stamp}", card, thread,
                        legacy=lambda m: (m.get("text") or "").startswith(
                            tuple(f"{t} {stamp}" for t in cards.status_titles("disk"))))  # fmt: skip
            if stamp == dates.day(time.time()):  # today's alone
                pin_only(slack, kept["channel"], kept["ts"], DISK_KEY, now - PIN_LOOKBACK)
        except (RuntimeError, OSError) as e:
            failures.append(f"posting the disk report: {e}")
    if not quiet:
        for row in rows:
            if disk_report.row_key(row) not in keys:
                continue
            try:
                member = slack_id(row[2], cfg, slack, cache)
                text = disk_report.dm_text(row, cfg["holds_on"])
                slack.dm(member, *cards.notice("disk", text), kind="disk", login=row[2])
                told[disk_report.row_key(row)] = int(now)
            except NotDelivered:
                pass  # not linked: counted for SlackDmUnlinked, not told, due again
            except (RuntimeError, OSError) as e:
                failures.append(f"notifying {row[2]}: {e}")
        for row in owned:
            if disk_report.project_key(row) not in keys:
                continue
            try:
                member = slack_id(row[5], cfg, slack, cache)
                slack.dm(member, *cards.notice("disk", disk_report.project_dm_text(row, data)),
                         kind="disk-project", login=row[5])  # fmt: skip
                told[disk_report.project_key(row)] = int(now)
            except NotDelivered:
                pass  # not linked: counted for SlackDmUnlinked, not told, due again
            except (RuntimeError, OSError) as e:
                failures.append(f"notifying {row[5]} of {row[2]}: {e}")
    if not quiet:
        write_disk_state(path, cache, told, state)
    if failures:
        raise RuntimeError("; ".join(failures))


def write_disk_state(path, cache, told, state):
    """The disk run's state: the member IDs looked up, the disk notices told and the
    scratch cleanup's notice record (purge_notices)."""
    record = {"users": cache, "told": told, "purge_told": state.get("purge_told", {}),
              "purge_missed": state.get("purge_missed", {})}  # fmt: skip
    write_atomic(path, json.dumps(record), mode=0o600)


def name_logins(people, host, kept):
    """Name the login processes behind the logins on HOST of each of PEOPLE (the I/O
    rule's holders within its window, by key): their "procs" ([(host, key, pid, comm,
    part, measured)], io_report.parts) and "uid". HOST is this node's name among Prometheus' series (io_login_host; ""
    names none): a login's I/O is counted by process only here, where /proc is, from one
    run to the next (cluster_tools.login_procs: KEPT, {"user mount": the last run's sample},
    updated; a person first seen has no figure until the next run). An account this node
    does not know is left as it is."""
    seen = {}
    for item in people.values():
        user, mount = item["user"], item["mount"]
        key = f"{user} {mount}"
        if not host or key in seen or all(h != host for h, _ in item["logins"]):
            continue
        # By the mount's own disk: only a process with a file there, against what the
        # slice moved there (cluster_tools.login_procs). A mount on no disk of this node
        # names none.
        on = login_procs.devices(mount)
        try:
            uid = pwd.getpwnam(user).pw_uid
        except KeyError:
            continue
        if on is None:
            continue
        device, disk = on
        now, slice_now = login_procs.sample(uid, device=device), login_procs.slice_bytes(uid, disk=disk)
        rows = login_procs.named(now, slice_now, kept[key]) if isinstance(kept.get(key), dict) else []
        seen[key] = (uid, [(host, r["key"], r["pid"], r["comm"], r["part"], r["measured"]) for r in rows])
        kept[key] = login_procs.remember(now, slice_now)
    for key in set(kept) - set(seen):
        del kept[key]
    for item in people.values():
        key = f"{item['user']} {item['mount']}"
        if key in seen:
            item["uid"], item["procs"] = seen[key]


def io_cancel(source, item, failures, mode):
    """Cancel SOURCE (io_report.targets) of the person of ITEM under the I/O rule: a job
    through Slurm, marked first (ladder.cancel); a login process of this node by ending
    it (login_procs.end). Whether it went; why not is said in FAILURES. Refused unless
    MODE, the site's for SOURCE's kind, is enforce (cluster_tools.enforcement)."""
    enforcement.require(mode, f"cancel {io_report.source_id(source)}")
    if "job" in source:
        return ladder.cancel(source["job"], "io-heavy", failures, run, user=item["user"])
    what = f"{item['user']}'s process {source['pid']} ({source['comm']})"
    try:
        if login_procs.end(source["proc"], item["uid"]):
            return True
        failures.append(f"ending {what}: still there after SIGKILL")
    except OSError as e:
        failures.append(f"ending {what}: {e}")
    return False


def io(cfg, args):
    """The I/O rule: its DM and its cancel (owner 2026-12-03, by person and added-up time
    and one DM 2026-12-04). Each person who holds a measured export now
    (cluster_tools.io_report: their jobs on every node and their logins together at
    the share Prometheus judges by or more of the disk while its clients are slow) and held it long enough
    within the last io_cancel_window_hours (io_report.notice_seconds: io_minutes, or
    with the cancel on its warning's step, io_cancel_warn_hours ahead of
    io_cancel_after_hours) is sent one DM when due (cluster_tools.notices: at once, then
    at its tier's repeat while it lasts): their share and where it came from, and, when
    they have jobs the cancel would take (io_report.targets), those and the cancel's
    time. That DM is the cancel's warning, on the ladder every cancelling rule shares
    (cluster_tools.ladder): once they held the mount io_cancel_after_hours, and the
    warning was first tried io_cancel_warn_hours ago at least, in an earlier run, those
    jobs are cancelled and they are told that instead of the notice again. Their login
    processes on this node are sources like their jobs (name_logins: named by process
    where io_login_host says which node this is) and are ended the same way (io_cancel;
    owner 2026-12-05: a rule that only told people who load the disk from a login taught
    them to). What of a login no process is named for is told and never cancelled. The people, with their
    shares, and each disk busy past io_busy with nobody holding it, are recorded
    (io.json "recent", RECENT_HOURS) for the hour's line in the status channel's day
    message (record_day), the cancelled jobs for the hour's record (rule_cancelled):
    public records by name, nothing in the administrators' channel (decision 12). A
    preview posts the DMs to --to and records nothing; one failed DM does not stop the
    others, and the run fails at the end naming them."""
    now = time.time()
    if not cfg["io_mounts"]:
        return
    window = cfg["io_cancel_window_hours"] * 3600
    after, warn = cfg["io_cancel_after_hours"] * 3600, cfg["io_cancel_warn_hours"] * 3600
    prom = Prometheus(cfg["prometheus_url"])
    # Who holds a mount is Prometheus' judgement, by the share it publishes; the cancel
    # (which sources, until under which share) reads that same share, so the two are one
    # rule by construction, whichever playbook ran last (2026-12-09: a copy here, deployed
    # minutes after Prometheus', failed every run between them). Prometheus' rules older
    # than this tool judge nobody: then nobody is told or cancelled, and the run says so.
    share = io_report.judged_share(prom)
    if share is None:
        raise RuntimeError("the I/O rule's share is unknown to Prometheus (its rules are older than this tool): "
                           "deploy the monitoring")  # fmt: skip
    report = io_report.collect(prom, cfg["io_mounts"], cfg["io_minutes"], window)
    notify = notify_of(cfg)
    people = io_report.heavy(
        report,
        io_report.notice_seconds(
            cfg["io_minutes"], cfg["io_cancel_after_hours"], cfg["io_cancel_warn_hours"], notify
        ),
    )
    slack = client(cfg, args)
    path, state = side_state(cfg, "io.json")
    cache, told = state.get("users", {}), state.get("told", {})
    holders, cancelled = state.get("holders", {}), state.get("cancelled", {})
    procs = state.get("procs") if isinstance(state.get("procs"), dict) else {}
    preview = args.dry_run or bool(args.to)
    for jid in [k for k, v in cancelled.items() if now - v.get("t", 0) >= RECENT_HOURS * 3600]:
        del cancelled[jid]
    now_held = {io_report.user_key(p): p for p in report["people"] if p["now"]}
    # Everyone who held a mount within the window, not only now: the state comes and
    # goes, and a holder first sampled in the run of their DM would have no figure in it.
    name_logins({io_report.user_key(p): p for p in report["people"] if p["now"] or p["held"] > 0},
                cfg["io_login_host"], procs)  # fmt: skip
    records = ladder.track(now_held, holders, now, forget=window, stale=window,
                           held={k: p["held"] for k, p in now_held.items()})  # fmt: skip
    # Each holder's jobs the cancel would take (none while it is off). A job that ended
    # by itself is no target: the mean still holds its I/O for a while, and a cancel of
    # it would say the rule ended what had gone already. While Slurm does not say which
    # jobs run, nothing is cancelled.
    failures, ended, cancels = [], set(), after > 0
    if cancels and now_held:
        try:
            running = set(run("squeue", "--noheader", "--states=RUNNING,SUSPENDED", "--format=%A").split())
            ended = {job for p in now_held.values() for _, job, _ in p["jobs"]} - running
        except Error as e:
            failures.append(f"asking Slurm which jobs run, so nothing was cancelled: {e}")
            cancels = False
    # A job is cancelled on its proven part only (io_report.targets); rules that record no
    # proven part at all are older than this tool, and nothing is cancelled by them.
    if cancels and not report["proven_known"] and any(p["jobs"] for p in now_held.values()):
        failures.append("Prometheus records no proven part of any job (job_mount:disk_seconds_proven:rate5m), "
                        "its rules are older than this tool, so no job was cancelled: deploy the monitoring")  # fmt: skip
    unmeasured, unproven = {k: [] for k in now_held}, {k: [] for k in now_held}
    jobs = {k: io_report.targets(p, share, set(cancelled) | ended, unmeasured=unmeasured[k],
                                 unproven=unproven[k]) if cancels else []
            for k, p in now_held.items()}  # fmt: skip
    # The jobs the estimate alone would take are neither warned of nor cancelled; the
    # administrators are told by Prometheus (IoCancelUnproven) and the journal names them.
    for key, passed in unproven.items():
        if passed:
            print(f"usage-report: {now_held[key]['user']}'s jobs {', '.join(j['job'] for j in passed)} are not cancelled: "
                  "their part of nodes shared with others is an estimate their own fetches do not bear out",
                  file=sys.stderr)  # fmt: skip
    # A login process the cancel would take but whose part rests on a figure not read is
    # neither warned of nor ended, and the run says so (the unit's failure is alerted).
    if enforcement.acts(cfg["io_end_processes"]):
        for key, passed in unmeasured.items():
            for p in passed:
                failures.append(f"{now_held[key]['user']}'s process {p['pid']} ({p['comm']}) on {p['hosts'][0]} "
                                "is not ended: its I/O was not measured (a /proc/<pid>/io or the user slice's io.stat unread)")  # fmt: skip
    for key, record in records.items():
        if now_held[key]["held"] < after - warn:
            # under the warning's step again: the next one is new
            record["warned"], record["missed"] = None, {}
    # A warning not yet given goes now, whatever the repeat says of the notice before it.
    warnings = {k for k, r in records.items() if jobs[k] and ladder.warn_due(r, now, after, warn, notify)}
    keys = set(notices.due([io_report.user_key(p) for p in people], told, now,
                           notices.repeat_seconds("io-heavy", cfg["notice_repeat_hours"]), leeway=RUN_LEEWAY))  # fmt: skip
    keys |= warnings & {io_report.user_key(p) for p in people}
    if not made(cfg):
        keys = set()  # no notice is made: nothing to say, nothing to repeat
    tells = notices.tells(notify)  # else no warning comes before a cancel, and none is said

    def slow(item):
        return report["mounts"][item["mount"]]["slow"]

    def mode_of(source):
        """The site's mode for the cancel of SOURCE's kind (a job's, a login process's)."""
        return cfg["io_cancel_jobs" if "job" in source else "io_end_processes"]

    def enforced(source):
        return enforcement.acts(mode_of(source))

    def text(item):
        key = io_report.user_key(item)
        cancel = []
        real = [j for j in jobs[key] if enforced(j)]
        only_said = [j for j in jobs[key] if not enforced(j)]
        if real:
            cancel += io_report.cancel_lines(
                real,
                max(
                    ladder.at(records[key], after),
                    (records[key].get("warned") or now) + warn if tells else now,
                ),
                after,
                now,
            )
        if only_said:
            cancel += io_report.report_lines(only_said, after)
        return io_report.dm_text(item, share, slow(item), window, cancel)

    if args.to:
        for item in people:
            to_channel(slack, args.to, "", text(item), cls="report")
        return
    # The cancels first: a person whose jobs go this run gets that DM, not the notice again.
    going = set() if preview else {k for k, r in records.items()
                                   if jobs[k] and ladder.cancel_due(r, now, after, warn, lead=warn, channel=notify)}  # fmt: skip
    would = state.get("would") if isinstance(state.get("would"), dict) else {}
    for key in sorted(going):
        item = now_held[key]
        # On report only: worked out, recorded once for the administrators' day list,
        # and nothing done; the person's DM said so with the sources.
        for j in jobs[key]:
            if not enforced(j) and io_report.source_id(j) not in would:
                would[io_report.source_id(j)] = {
                    "t": int(now), "user": item["user"], "mount": item["mount"], "share": round(j["share"], 4),
                    "what": f"job {j['job']}" if "job" in j else f"process {j['comm']} (PID {j['pid']}) on {j['hosts'][0]}",
                }  # fmt: skip
                journal(f"would have cancelled {would[io_report.source_id(j)]['what']} of {item['user']} "
                        f"(io-heavy, on report only): {io_report.percent(j['share'])} of {item['mount']}")  # fmt: skip
        gone = [j for j in jobs[key] if enforced(j) and io_cancel(j, item, failures, mode_of(j))]
        if not gone:
            continue
        missed = "warned" in (records[key].get("missed") or {})
        del holders[key]
        for j in gone:
            label = j["job"] if "job" in j else f"프로세스 {j['comm']}"
            cancelled[io_report.source_id(j)] = {"t": int(now), "user": item["user"], "label": label}
            what = f"job {j['job']}" if "job" in j else f"process {j['comm']} (PID {j['pid']})"
            journal(f"cancelled {what} of {item['user']} (io-heavy): {io_report.percent(j['share'])} of "
                    f"{item['mount']}, held {span(item['held'])}")  # fmt: skip
        if not made(cfg) or not slack.token:
            continue  # no notice is made: the journal and the job's mark are the record
        try:
            member = slack_id(item["user"], cfg, slack, cache)
            said = io_report.cancelled_text(item, gone, share, slow(item), window, after)
            slack.dm(member, *cards.notice("io-heavy", said), kind="io-cancelled", login=item["user"],
                     untold=missed)  # fmt: skip
        except NotDelivered:
            pass  # not linked: counted for SlackDmUnlinked
        except (RuntimeError, OSError) as e:
            failures.append(f"telling {item['user']} of the cancel: {e}")
    for item in people:
        key = io_report.user_key(item)
        if key not in keys or key in going or preview:
            continue

        def send(item=item, key=key):
            kind = "io-cancel-warning" if jobs[key] and tells else "io"
            slack.dm(slack_id(item["user"], cfg, slack, cache), *cards.notice("io-heavy", text(item)),
                     kind=kind, login=item["user"])  # fmt: skip

        # With jobs to cancel it is the cancel's warning: a later run may follow it.
        marks = [ladder.mark(records[key], "warned")] if jobs[key] and tells else []
        error = notices.attempt(marks, now, send, slack.token)
        if error is None:
            told[key] = int(now)
        elif not isinstance(error, NotDelivered):  # that is SlackDmUnlinked's
            failures.append(f"notifying {item['user']}: {error}")
    recent = {k: v for k, v in (state.get("recent") or {}).items()
              if isinstance(v, dict) and now - v.get("t", 0) < RECENT_HOURS * 3600}  # fmt: skip
    for item in people:
        recent[io_report.user_key(item)] = {"t": int(now), "mount": item["mount"],
                                            "said": f"{IO_SHARE} {item['user']} {io_report.percent(item['share'])}"}  # fmt: skip
    for disk in io_report.saturated(report, cfg["io_busy"], people):
        recent[f"busy {disk['mount']}"] = {"t": int(now), "mount": disk["mount"],
                                           "said": f"디스크 사용률 {io_report.percent(disk['busy'])}"}  # fmt: skip
    # The day's list of what a cancel on report only would have done, to the
    # administrators once a day: the day before's, at the first run of a new day. Theirs
    # whoever people are told by: on a cluster that tells no one too, where a bot token
    # and the channel are set (each was said in the journal as it was recorded).
    today = dates.day(now)
    said_day = (state.get("would_day") or {}).get("day") or today  # a dict: side_state keeps only those
    if not preview and said_day != today:
        text = io_would_text(would, said_day)
        if text and cfg["admin_channel"] and (notices.tells(notify) or slack.token):
            try:
                slack.post(cfg["admin_channel"], text, cls="report")
            except (RuntimeError, OSError) as e:
                failures.append(f"posting the day's list of cancels on report only: {e}")
                today = said_day  # the next run tries again
        if today != said_day:
            would = {k: v for k, v in would.items() if io_day(v) >= today}
    if not preview:
        write_atomic(path, json.dumps({"users": cache, "told": told, "recent": recent, "holders": holders,
                                       "cancelled": cancelled, "procs": procs, "would": would,
                                       "would_day": {"day": today}}), mode=0o600)  # fmt: skip
    if failures:
        raise RuntimeError("; ".join(failures))


def io_day(entry):
    return dates.day(entry.get("t", 0))


def io_would_text(would, day):
    """The administrators' list of DAY: what the I/O rule would have cancelled or ended
    with its cancel of that kind on (WOULD: io.json's record), or "" for nothing."""
    rows = sorted((v["t"], v["user"], v["what"], v["mount"], v["share"]) for v in would.values()
                  if isinstance(v, dict) and io_day(v) == day)  # fmt: skip
    if not rows:
        return ""
    return "\n".join(
        [f"I/O rule, on report only, {day}: would have cancelled (nothing was)"]
        + [
            f"- {dates.moment(t, t)} {escape(user)}: {escape(what)}, {io_report.percent(share)} of `{mount}`"
            for t, user, what, mount, share in rows
        ]  # fmt: skip
    )


def rule_cancelled(cfg, recorded):
    """The jobs the rules of the other runs cancelled (the I/O rule's io.json, the GPU
    counts' alerts.json: "cancelled") that no hourly record has named yet (RECORDED:
    {job: when}, the hourly state's, updated), as the hour's cancelled jobs:
    [{user, label, gpus}]."""
    cancelled = {}
    for name in ("io.json", "alerts.json"):
        cancelled.update(side_state(cfg, name)[1].get("cancelled", {}))
    for jid in [k for k in recorded if k not in cancelled]:
        del recorded[jid]
    out = []
    for jid, item in sorted(cancelled.items()):
        if jid not in recorded and isinstance(item, dict) and item.get("user"):
            recorded[jid] = item.get("t", 0)
            out.append({"user": item["user"], "label": item.get("label", jid), "gpus": []})
    return out


def ssh_text(login, host, n, warn, refuse, window, until=None):
    """The DM of a person at the warning level, or (UNTIL) whose new logins are refused:
    the login node first, then the facts (ssh_rate.refused_text for a refusal)."""
    head = (
        f"`{host}` {ssh_rate.refused_text(window, max(n, refuse), refuse, until)}"
        if until
        else f"`{host}` 새 SSH 접속: 최근 {window}분 {n}번 (차단 기준 {refuse}번)"
    )
    return head


def ssh(cfg, args):
    """The SSH rate notices (cluster_tools.ssh_rate's metrics, from every login node): at
    the warning level a DM, again at its tier's repeat while it lasts; a refusal, a DM at
    once (a level up), again at most at its tier's repeat however often the blocks come
    back (someone cycling through blocks all day was told each one). Nothing goes to the administrators'
    channel: each notice is in their log. A preview prints to --to and records nothing; one
    failed DM does not stop the others, and the run fails naming them."""
    if not cfg["ssh_rate"]:
        return
    from .disk_report import series

    prom = Prometheus(cfg["prometheus_url"])
    now = time.time()
    counts = series(prom, "ssh_rate_new_sessions", ("user",))
    warn = {k[0]: v for k, v in series(prom, "ssh_rate_warn_sessions", ()).items()}
    refuse = {k[0]: v for k, v in series(prom, "ssh_rate_refuse_sessions", ()).items()}
    window = {k[0]: v for k, v in series(prom, "ssh_rate_window_seconds", ()).items()}
    starts = series(prom, "ssh_rate_block_start_seconds", ("user",))
    untils = series(prom, "ssh_rate_blocked_until_seconds", ("user",))
    over = [(host, user, n) for (host, user), n in sorted(counts.items())
            if host in warn and n >= warn[host] and (host, user) not in starts]  # fmt: skip
    blocked = [(host, user, int(start)) for (host, user), start in sorted(starts.items())]
    slack = client(cfg, args)
    path, state = side_state(cfg, "ssh.json")
    cache, told = state.get("users", {}), state.get("told", {})
    warn_keys = [f"ssh warn {h} {u}" for h, u, _ in over]
    block_keys = [f"ssh block {h} {u}" for h, u, _ in blocked]
    due = set(
        notices.due(
            warn_keys + block_keys,
            told,
            now,
            lambda key: notices.repeat_seconds(
                "ssh-block" if key.startswith("ssh block") else "ssh-warn", cfg["notice_repeat_hours"]
            ),
            leeway=RUN_LEEWAY,
        )  # fmt: skip
    )
    texts = []
    for (host, user, n), k in zip(over, warn_keys):
        texts.append((k, user, ssh_text(user, host, int(n), int(warn[host]), int(refuse.get(host, 0)),
                                        int(window.get(host, 0) // 60))))  # fmt: skip
    for (host, user, start), k in zip(blocked, block_keys):
        until = dates.moment(untils.get((host, user), start), now)
        n = int(counts.get((host, user), 0))
        texts.append((k, user, ssh_text(user, host, n, int(warn.get(host, 0)), int(refuse.get(host, 0)),
                                        int(window.get(host, 0) // 60), until=until)))  # fmt: skip
    if args.to:
        for _, _, text in texts:
            to_channel(slack, args.to, "", text, cls="report")
        return
    failures = []
    preview = args.dry_run
    for k, user, text in texts:
        if k not in due or preview:
            continue
        try:
            member = slack_id(user, cfg, slack, cache)
            slack.dm(member, *cards.notice("ssh-rate", text), kind="ssh", login=user)
            told[k] = int(now)
        except NotDelivered:
            pass  # not linked: counted for SlackDmUnlinked, not told
        except (RuntimeError, OSError) as e:
            failures.append(f"notifying {user}: {e}")
    if not preview:
        write_atomic(path, json.dumps({"users": cache, "told": told}), mode=0o600)
    if failures:
        raise RuntimeError("; ".join(failures))


def cancel_over_counts(items, cfg, cancelled, now, failures):
    """The GPUs-per-node rule on ITEMS (person_alerts.collect), on CFG's gpu_per_node:
    each job over the site's counts is cancelled (cluster_tools.ladder, marked first) and
    recorded in CANCELLED ({job: {t, user, label}}). ITEMS as they are told: a cancelled
    job's with that outcome and the counts allowed, and without the ones of jobs that had
    ended (their alert stands for a while) or were cancelled by an earlier run."""
    if not enforcement.acts(cfg["gpu_per_node"]):
        return items
    out, level = [], None
    for item in items:
        job = item["labels"].get("job_id")
        if item["rule"] != "gpu-per-node" or not job:
            out.append(item)
            continue
        before = len(failures)
        if job not in cancelled and ladder.cancel(job, item["rule"], failures, run, user=item["user"]):
            cancelled[job] = {"t": int(now), "user": item["user"], "label": job}
            journal(f"cancelled job {job} of {item['user']} (gpu-per-node) on {item['host']}")
            level = level or person_alerts.limit(item["rule"], Prometheus(cfg["prometheus_url"]))
            out.append(
                dict(
                    item,
                    labels={**item["labels"], person_alerts.OUTCOME: person_alerts.CANCELLED},
                    limit=level,
                )
            )
        elif len(failures) > before:
            out.append(item)  # it could not be cancelled, so it still runs
    return out


def alerts(cfg, args):
    """The alerts that name a person (cluster_tools.person_alerts: the alerts Prometheus
    holds firing with a user_rule label): a job outside the GPU counts per node is
    cancelled first (cancel_over_counts; what else a rule forbids was ended on its host),
    then each is a DM under its rule's title, again at its kind's tier while it fires. Nothing goes to a channel
    from here: whether the administrators see the alert is its class (roles/
    alertmanager), and each notice is in their log. A preview prints to --to and records
    nothing; one failed DM does not stop the others, and the run fails naming them."""
    now = time.time()
    items = person_alerts.collect(Prometheus(cfg["prometheus_url"]))
    slack = client(cfg, args)
    if args.to:
        for item in items:
            to_channel(slack, args.to, "", person_alerts.dm_text(item), cls="report")
        return
    path, state = side_state(cfg, "alerts.json")
    # A kind no rule has any more has no tier to forget its notices by: dropped here.
    cache = state.get("users", {})
    told = {k: at for k, at in state.get("told", {}).items() if person_alerts.rule_of(k) in notices.KINDS}
    cancelled = {k: v for k, v in state.get("cancelled", {}).items()
                 if isinstance(v, dict) and now - v.get("t", 0) < RECENT_HOURS * 3600}  # fmt: skip
    failures = []
    if not args.dry_run:
        items = cancel_over_counts(items, cfg, cancelled, now, failures)
    keys = [person_alerts.key(i) for i in items]
    due = set(
        notices.due(
            keys, told, now,
            lambda key: notices.repeat_seconds(person_alerts.rule_of(key), cfg["notice_repeat_hours"]),
            leeway=RUN_LEEWAY,
        )
    )  # fmt: skip
    for item, k in zip(items, keys):
        if k not in due or args.dry_run or not made(cfg) or not slack.token:
            continue
        try:
            member = slack_id(item["user"], cfg, slack, cache)
            slack.dm(member, *cards.notice(item["rule"], person_alerts.dm_text(item)),
                     kind=item["rule"], login=item["user"])  # fmt: skip
            told[k] = int(now)
        except NotDelivered:
            pass  # not linked: counted for SlackDmUnlinked, not told
        except (RuntimeError, OSError) as e:
            failures.append(f"notifying {item['user']}: {e}")
    if not args.dry_run:
        write_atomic(path, json.dumps({"users": cache, "told": told, "cancelled": cancelled}), mode=0o600)
    if failures:
        raise RuntimeError("; ".join(failures))


def purge_notices(cfg, slack, cache, state, now, preview):
    """Tell each person once per removal date of the scratch cleanup (cluster_tools.
    scratch_space) in a DM (it is their files going, not a disk card), and again, a
    week apart at least, when their list grew since: the cleanup removes a file only
    once a notice was tried while the file was listed. The record (purge_told: when each
    was first tried, purge_missed: why nobody got it, notices.attempt) is exported for
    the cleanup to read (purge_told_textfile); one nobody got is tried again each run.
    The failures, as text."""
    purge = disk_report.collect_purge(Prometheus(cfg["prometheus_url"]))
    told, missed = state.setdefault("purge_told", {}), state.setdefault("purge_missed", {})
    entries = {disk_report.purge_key(k, e): (k, e) for k, e in purge["due"].items()}
    keys = set(notices.due(
        list(entries), told, now, notices.repeat_seconds("scratch-purge"), forget=disk_report.PURGE_FORGET
    ))  # fmt: skip
    last = disk_report.purge_told_at(told)
    again = {key for key, (k, e) in entries.items() if disk_report.purge_again(e, last.get(k), now)}
    for key in set(missed) - set(told):
        del missed[key]
    failures = []
    keys |= again | (set(missed) & set(entries))
    for key in sorted(keys):
        if preview:
            continue
        if key in again:
            told.pop(key, None)  # a notice of its own, of the entries listed since

        def send(key=key):
            k, entry = entries[key]
            text = disk_report.purge_dm_text(k, entry)
            slack.dm(slack_id(k[1], cfg, slack, cache), *cards.notice("scratch-purge", text),
                     kind="scratch-purge", login=k[1])  # fmt: skip

        error = notices.attempt([(told, key, missed)], int(now), send, slack.token)
        if error is not None and not isinstance(error, NotDelivered):  # that is SlackDmUnlinked's
            failures.append(f"scratch cleanup notice {key}: {error}")
    if not preview and cfg.get("purge_told_textfile"):
        try:
            write_textfile(cfg["purge_told_textfile"], disk_report.purge_told_metrics(told, missed))
        except OSError as e:
            failures.append(f"writing the record of the scratch cleanup notices: {e}")
    return failures


def day_hours(cfg, date, now=None, failures=None):
    """collect_hours over DATE (day_window: to NOW while it runs); None, noted in
    FAILURES, when Prometheus does not answer: the message leaves its hours out."""
    try:
        return collect_hours(
            Prometheus(cfg["prometheus_url"]), cfg["idle_util_threshold"], *day_window(date, now)
        )
    except (RuntimeError, OSError, ValueError) as e:
        if failures is not None:
            failures.append(f"the GPU-hours of {date}: {e}")
        return None


def record_day(slack, cfg, state, report, cancelled, hot, failures):
    """The day's one message in the status channel (cluster_tools.slack.keep, kept as
    DAY_KEY and its date): its card the state now, edited every run, and this run's full
    record (hour_record) appended to its thread once (cluster_tools.slack.append): Slack
    holds the records, never edited or deleted, so a lost state loses none. The first run
    of a new day edits the last day's message once more into that day's summary
    (day_summary), its thread untouched, and starts the new day's."""
    today = dates.day(report["now"])
    day = state["day"]
    if day.get("date") and day["date"] != today:
        try:
            keep(slack, cfg["channel"], f"{DAY_KEY} {day['date']}",
                 day_summary(day["date"], day["samples"], report.get("dashboard_url", ""),
                             day_hours(cfg, day["date"], failures=failures)),
                 None, day.get("kept"))  # fmt: skip
        except (RuntimeError, OSError) as e:
            failures.append(f"the summary of {day['date']}: {e}")
        day.clear()
    if not day:
        day.update(date=today, samples=[], kept=None)
    day["samples"].append(day_sample(report, cancelled))
    key = f"{DAY_KEY} {today}"
    day["kept"] = keep(slack, cfg["channel"], key, status_card(report, cfg), None, day["kept"])
    # Today's message stands pinned, the earlier days' not (owner 2026-11-30); every run,
    # so a pin taken off by hand comes back.
    try:
        pin_only(slack, day["kept"]["channel"], day["kept"]["ts"], DAY_KEY, report["now"] - PIN_LOOKBACK)
    except (RuntimeError, OSError) as e:
        failures.append(f"pinning the day message: {e}")
    append(slack, day["kept"]["channel"], day["kept"]["ts"], hour_record(report, cfg, cancelled, hot),
           f"{key} {dates.moment(report['now'], report['now'])}")  # fmt: skip


def io_recent(cfg, since):
    """The disks whose load was heavy since SINCE, as the I/O notices recorded them (io(),
    io.json "recent"): [(mount, [what was said: "alice 52%", or the disk's use when nobody
    was past the share])], for the hour's line; each person once, at their latest share."""
    _, state = side_state(cfg, "io.json")
    latest = {}
    for key, item in (state.get("recent") or {}).items():
        if isinstance(item, dict) and item.get("t", 0) >= since and item.get("mount") and item.get("said"):
            if key not in latest or item["t"] > latest[key]["t"]:
                latest[key] = item
    mounts = {}
    for item in latest.values():
        mounts.setdefault(item["mount"], set()).add(item["said"])
    return [(m, sorted(said)) for m, said in sorted(mounts.items())]


def untold(record):
    """Whether no notice of the job of RECORD reached its owner: neither the reminder nor
    the warning tried for it."""
    tried = {k for k in ("notified", "warned") if record.get(k) is not None}
    return bool(tried) and tried <= set(record.get("missed") or {})


def idle_cancel_due(j, cfg, now):
    """J, a job leaving its GPUs idle, is cancelled this run (cluster_tools.ladder, on the
    cluster's channel): where people are told, once its warning was tried in an earlier
    run (notices.attempt), whatever became of the reminders, which repeat by their own
    tier (notice_repeat_hours) and never hold a cancel back; where nobody is, once it has
    been idle cancel_after_hours."""
    return ladder.cancel_due(j["state"], now, cfg["cancel_after_hours"] * 3600, cfg["cancel_warn_hours"] * 3600,
                             channel=notify_of(cfg))  # fmt: skip


def notify_of(cfg):
    """How CFG's cluster tells a person (notify_medium, cluster_tools.notices CHANNELS): a config
    loaded has it; one built by hand without it is slack, as load_config's default."""
    return cfg.get("notify_medium", notices.SLACK)


def journal(line):
    """LINE in the run's journal (stderr, which systemd keeps): what a rule did, for the
    administrators to audit on every cluster, whoever was told."""
    print(f"usage-report: {line}", file=sys.stderr)


def act(report, cfg, slack, cache, now, failures):
    """Cancel the jobs idle too long, then tell the people due a notice (report["due"])
    about all their jobs leaving their GPUs idle at once, by DM, warning each person once
    ahead for all their jobs about to go and telling them once they went, by DM. The
    cancels come first: no notice holds one back, and a Slack that hangs (bounded by the
    client's budget, SLACK_BUDGET) cannot keep a run that ends at its unit's time from
    them. One failed notice or cancellation does not stop the rest (FAILURES collects
    them). A job whose warning goes out this run is not in the same run's reminder: the
    warning says it is idle and when it goes, and one fact is told once (owner
    2026-12-01: no notice twice through two paths). The jobs cancelled."""
    owners = by_owner(report["idle"])
    limit, warn = cfg["cancel_after_hours"] * 3600, cfg["cancel_warn_hours"] * 3600
    ends = {id(j) for j in report["idle"] if idle_cancel_due(j, cfg, now)}
    cancelled = []
    for j in report["idle"]:
        if id(j) in ends and ladder.cancel(
            j["id"], "gpu-idle", failures, run, label=j["label"], user=j["user"]
        ):
            cancelled.append(j)
            journal(f"cancelled {j['label']} of {j['user']} (gpu-idle): its GPUs idle "
                    f"{span(max(now - j['state']['since'], 0))}")  # fmt: skip

    def to_warn(j):
        """J is due its last word before a cancel this run (the warning below)."""
        return id(j) not in ends and ladder.warn_due(j["state"], now, limit, warn, notify_of(cfg))

    def tell(user, kind, jobs, dm_kind, key):
        """One DM of KIND (idle_text) for JOBS, tried and recorded in each under KEY; why
        nobody got it, or None."""

        def send():
            text = idle_text(kind, jobs, cfg, now)
            slack.dm(
                slack_id(user, cfg, slack, cache), *cards.notice("gpu-idle", text), kind=dm_kind, login=user
            )

        error = notices.attempt([ladder.mark(j["state"], key) for j in jobs], now, send, slack.token)
        if error is not None and not isinstance(error, NotDelivered):  # that is SlackDmUnlinked's
            failures.append(f"{'warning' if key == 'warned' else 'notifying'} {user}: {error}")
        return error

    for user in report["due"]:
        jobs = [j for j in owners[user] if not to_warn(j) and id(j) not in ends]
        if not jobs:
            continue  # the warning, or the cancel's own DM, tells them, below
        if tell(user, "notice", jobs, "idle", "notified") is None:
            report["told"][user] = now  # else due again at the next run

    if cfg["cancel_after_hours"] <= 0:
        return cancelled
    # The last word before a cancel: one DM per person, cancel_warn_hours ahead, for all
    # their jobs about to go, once each.
    for user, jobs in owners.items():
        ahead = [j for j in jobs if to_warn(j)]
        if ahead:
            tell(user, "warning", ahead, "idle-cancel-warning", "warned")
    if not made(cfg) or not slack.token:
        return cancelled
    for user, jobs in by_owner(cancelled).items():
        try:
            member = slack_id(user, cfg, slack, cache)
            text = idle_text("cancelled", jobs, cfg, now)
            slack.dm(member, *cards.notice("gpu-idle", text), kind="idle-cancelled", login=user,
                     untold=any(untold(j["state"]) for j in jobs))  # fmt: skip
        except NotDelivered:
            pass  # not linked: counted for SlackDmUnlinked
        except Exception as e:  # noqa: BLE001 - a notice that failed is said, never a stopped run
            failures.append(f"telling {user} of the cancel: {e}")
    return cancelled


def main():
    try:
        report_once()
    except (Error, RuntimeError, OSError, ValueError) as e:
        print(f"slurm-usage-report: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
