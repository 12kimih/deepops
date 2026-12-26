"""Post a Slurm GPU usage report to Slack and tell the owners of jobs leaving their
GPUs idle.

The status channel is a public record that names people as text and never mentions
anyone; a person is told only by DM (owner, decision 12, 2026-11-28). Reads jobs and
node state from Slurm's JSON output, per-GPU utilisation from Prometheus
(dcgm-exporter). Each hourly run edits the day's one message in the status channel (the
state now, kept by cluster_tools.slack.keep) and adds the hour's line to its thread: the
GPUs allocated and used, the waiting jobs, and by name the owners of jobs leaving their
GPUs idle, the jobs cancelled for it and the users of the nodes whose I/O was heavy. The
first run after midnight edits the last day's message into the day's summary. A job
with any GPU idle for idle_hours is cancelled in the run that finds it, with
idle_cancel on enforce (cluster_tools.ladder, cluster_tools.enforcement), and its
owner told by DM after, once for all of the run's (idle_text: A
message that judges a job says by which figures). No DM comes before the cancel; on report the journal says once what it would have cancelled.

With --weekly it posts the week instead: the GPU-hours jobs held and how many sat idle,
the top people by each as text. Seeing it is the point: no job is touched. Someone who
idled heavily (repeat_idle_gpu_hours and repeat_idle_share) for repeat_weeks weeks in a
row is an administrators' action in their channel with the weeks' numbers, their jobs
now and what to do.

With --monthly it posts the last calendar month's GPU usage instead, as the week's: the
GPU-hours held and idle, the top people, the hours by GPU type and QoS.

With --disk it posts the day's disk usage instead (cluster_tools.disk_report, from
the disk quota metrics): every counted filesystem and everyone past a warn level, as
text; and the folders worth cleaning (unused past stale_days, cluster_tools.cleanup).

With --io it records each person who held a measured export (their share of the disk
time behind it, their jobs on every node and their logins summed, at the rule's share
(Prometheus', io_report.judged_share) or more while that export's clients were slow:
cluster_tools.io_report) io_minutes or more for the hour's line, and, with the I/O
cancel on, cancels their largest jobs there in the run that finds they held it
io_cancel_after_hours, then tells them by DM. No DM comes before the cancel.

With --fs it ends what holds a network or parallel filesystem (cluster_tools.fs_rule:
the largest source on it, at a share of its load, while its clients are slow, by
Prometheus' judgement on roles/fs_usage's measure) fs_minutes in a row: a job is
cancelled, a login's process on this host ended, by fs_cancel_jobs and
fs_end_processes (off, report or enforce), each said in the journal. Nobody is told by
DM yet: the rule is for a site to watch on report first.

With --ssh it tells each person whose new logins on a login node are refused
(cluster_tools.ssh_rate's own counts, roles/ssh_rate) in a DM when it starts, and again
only after it cleared (cluster_tools.notices STATE). The warning level is shown
(`usage`), never sent.

With --bill it mails the usage bill of the last period that ended instead
(cluster_tools.usage_bill: bill, each person's and group's CPU and GPU hours from Slurm's
accounting, weighed by the site's rates), once per period.

With --alerts it cancels each job holding a number of GPUs on a node outside the site's
counts and each job Slurm judged never to run (gpu_per_node, unrunnable, cancel_jobs) and tells each person an alert names (a
container outside Slurm, a tunnel program: cluster_tools.person_alerts, the alerts
Prometheus holds firing) what was done about it, a run's together in one DM; one
that still runs (on report, or an end that failed) goes to the administrators' record of
notices alone, once (a DM only of what was done).

A person is told once of each thing, by its kind (cluster_tools.notices.KINDS): an
action once, in one DM per person per run; a state at its start, and again only after it
cleared.

Whom it tells is the cluster's one switch (notify_medium: cluster_notify_medium, cluster_tools.
notices CHANNELS). On none, nobody is told: no person gets a DM. Each cancel comes in the
run that finds its condition held its time, whoever is told (cluster_tools.ladder:
idle_hours of idle GPUs, io_cancel_after_hours of the disk held), and is said
in the run's journal and marked in the job's AdminComment, as on every cluster.

The administrators' record of those notices (dm_log_channel, cluster_tools.slack.DmLog) is
kept on every cluster: on none each notice, at its own tier, and each cancel is written
there alone, for a person no one told. With neither a person told nor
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
import functools
import json
import os
import pwd
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from .i18n import tr
from .metrics import policy_since
from . import (
    actions,
    cards,
    config,
    dates,
    disk_report,
    enforcement,
    fs_rule,
    io_report,
    ladder,
    login_procs,
    notices,
    order,
    proc,
    person_alerts,
    qos as quota,
    rich,
    rules,
    scratch_space,
    site_usage,
    slurm,
    ssh_rate,
    usage_bill,
    vocab,
)
from .config import ConfigError
from .files import count_in_textfile, read_state, write_atomic, write_textfile
from .prom import key as prom_key
from .prom import render as prom_render
from .prometheus import Prometheus
from .render import span
from .site import info as site_info
from .slack import (
    MEMBER,
    DmCounts,
    DmLog,
    NotDelivered,
    Slack,
    append,
    bar,
    channel_id,
    escape,
    find,
    keep,
    lacking,
    mentioning,
    pages,
    pin_newest,
)
from .slack import member as slack_member
from .slurm import (
    Error,
    accounting_runs,
    job_gpus,
    job_label,
    job_waiting,
    load,
    node_gpus,
    num,
    run,
)
from .vocab import (
    IO_SHARE,
    job_holds,
    node_unavailable,
)

# The one name, in every text this tool sends, for a job whose allocated GPUs all sat
# idle the whole window (the rule is in the text beside it): a noun, in titles and
# sentences alike; tests/slack-text/test_terms.py holds it to the
# glossary. Named once in cluster_tools.rules, whose rule of it usage shows.
IDLE_JOB = rules.IDLE_JOB
# A drained or down node: in sentences what it means, in a title its noun.
DOWN_TITLE = cards.TITLES["down_nodes"]
# The jobs IDLE_JOB names, as the status channel titles them.
IDLE_TITLE = cards.TITLES["idle_jobs"]
UNKNOWN = "unknown"  # a figure its source did not give
# The hourly report's one message a day in the status channel (decision 12, 2026-11-28):
# its title while the day runs, and once the first run after midnight makes it the day's
# summary (cards.status_title, the one place a status message's title is built); the key
# it is kept by (cluster_tools.slack.keep), with its date.
DAY_TITLE = cards.status_title("usage")
DAY_KEY = "gpu-day"
# The daily disk report's key (its date follows), what keep() and pin_newest() know it by:
# a message a day, each kept; only the pin moves to today's.
DISK_KEY = "disk-day"
WEEK_KEY = "gpu-week"
MONTH_KEY = "gpu-month"
# How long after it was posted a site's message that lacks a server is drawn again once
# the server answers (complete).
COMPLETE_WITHIN = 8 * 86400
# The key each pinned report is kept by, and the run that posts it (the config's reports).
REPORT_KEYS = {"usage": (DAY_KEY, "hourly"), "disk": (DISK_KEY, "disk"),
               "weekly": (WEEK_KEY, "weekly"), "monthly": (MONTH_KEY, "monthly")}  # fmt: skip
# How far back the newest of each is looked for: a monthly one stands for 31 days, and one
# that was missed for as long again.
PIN_LOOKBACK = 70 * 86400
# The most a run spends on Slack, in seconds (cluster_tools.slack budget): half its unit's
# TimeoutStartSec (roles/slurm_usage_report, 20 minutes), so a Slack that hangs leaves the
# run time to write its state, which a unit stopped at its timeout never writes.
SLACK_BUDGET = 600
WEEK_DAYS = 7
WEEK_TITLE = cards.status_title("weekly")  # the weekly summary's (cards.status_title)
MONTH_TITLE = cards.status_title("monthly")  # the monthly summary's
# Every GPU status message's top people, in one measure and look: the
# GPU-hours their jobs held in the message's window (the day message: today so far; the
# day's summary: that day; the week's: its 7 days), each with the share left idle
# (collect_hours, hours_part).
# The hour record's table of each person's running GPU jobs.
PEOPLE_TITLE = cards.TITLES["running_jobs"]
WEEKS_KEPT = 8  # weeks of each person's numbers the weekly summary remembers
# How long the I/O rule keeps a heavy disk for the hourly line (io.json "recent").
RECENT_HOURS = 2


# --- Slurm ----------------------------------------------------------------------
# Reading Slurm is cluster_tools.slurm's job (the cluster_tools_lib role): one reader for
# every tool. What is left here is what this report makes of it.


def parse_jobs(data, now):
    """Jobs holding an allocation, with the GPUs each holds, and pending jobs per user,
    from `scontrol -d --json show job`. Holding is vocab.job_holds, as sq and the metrics
    count it; only a running job can be idle (a suspended one is not computing by
    design), judged by the time since it started or was last resumed (awake)."""
    running = []
    pending = defaultdict(lambda: {"jobs": 0, "gpus": 0, "reasons": Counter(), "wait": 0})
    for job in data["jobs"]:
        state = job.get("job_state") or []
        if job_holds(state):
            gpus, types = job_gpus(job)
            start = num(job.get("start_time")) or now
            # slurm.h, job_info: "time job last suspended or resumed", 0 for neither.
            resumed = num(job.get("suspend_time")) or 0
            running.append(
                {
                    "id": str(job["job_id"]),
                    "label": job_label(job),
                    "user": job["user_name"],
                    "running": "RUNNING" in state,
                    "partition": job.get("partition", ""),
                    "qos": job.get("qos", ""),
                    "runtime": max(0, now - start),
                    "awake": max(0, now - max(start, resumed)),
                    "run": [start, resumed],  # which run of the id this is (as_judged)
                    "gpus": gpus,
                    "order": order.record(job),
                    "gpu_type": ",".join(sorted({t for t in types.values() if t}, key=order.gpu_type)),
                }
            )
        elif job_waiting(job):
            entry = pending[job["user_name"]]
            tasks, gpus = job_waiting(job)
            entry["jobs"] += tasks
            entry["gpus"] += gpus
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
    return gpus, sorted(unavailable, key=lambda r: order.host(r[0]))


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
    """The GPUs' figures. util_max, what a job is judged by, holds only the GPUs it may
    judge: seen through the window, and known to have had no fault in it
    (host_gpu:fault:bool, rules/gpu.yml: the alerts on a GPU's own hardware). Nobody is
    held to using a GPU that overheats or failed; one whose health is unknown is not
    judged either, nor one with no figure of the last ten minutes: SEEN leaves out as much
    as a tenth of the window, and an exporter silent at its end hides a job that has begun
    to use its GPU. A GPU repaired is judged again by itself, a window later."""
    # max_over_time takes whatever samples there are: after an exporter's outage the last
    # minutes stood for the whole window. A GPU seen too little has no data, never idle.
    minutes = per_gpu(
        prom, f"count_over_time((max by (host, gpu) (DCGM_FI_DEV_GPU_UTIL_RATIO))[{window}s:1m])"
    )
    # Percent, the unit idle_util_threshold is set in; DCGM reports a 0 to 1 ratio.
    peaks = per_gpu(prom, f"100 * max_over_time(DCGM_FI_DEV_GPU_UTIL_RATIO[{window}s])")
    # Known healthy for as much of the window as it must be measured: after an alert rule
    # changed or Prometheus was away, an alert on a fault starts its wait anew, and the
    # GPU would read as healthy meanwhile.
    healthy = per_gpu(prom, f"count_over_time((host_gpu:fault:bool == 0)[{window}s:1m])")
    fault = per_gpu(prom, f"max_over_time(host_gpu:fault:bool[{window}s])")
    recent = per_gpu(prom, "100 * avg_over_time(DCGM_FI_DEV_GPU_UTIL_RATIO[10m])")
    return {
        "util_max": {
            g: v
            for g, v in peaks.items()
            if min(minutes.get(g, 0), healthy.get(g, 0)) >= SEEN * max(window // 60, 1)
            and fault.get(g) == 0
            and g in recent
        },
        "util": recent,
        "mem_gib": per_gpu(prom, "DCGM_FI_DEV_FB_USED_BYTES / 2^30"),
    }


def awake(j):
    """For how many seconds J has been able to compute without a break: since its start, or
    since it was last resumed. Its GPUs do nothing while it is suspended, which its owner
    did not choose: judged by its runtime, one suspended for a window would be cancelled in
    the first run after it went on."""
    return j.get("awake", j["runtime"])


def idle_for(jobs, prom, window, threshold, reach):
    """{job id: seconds its longest idle GPU has been idle} of JOBS, each judged idle over
    WINDOW (analyze): since that GPU's last minute over THRESHOLD, or since the job's start
    or its last resume (awake). The window alone started the clock up to a run late, so a
    cancel after 6 hours came after 6 to 7 (2026-12-13). Looks back REACH seconds at most, and no further than the
    window where a GPU's data before it is missing: nobody knows what it did then."""
    if not jobs or reach <= window:
        return {j["id"]: window for j in jobs}
    util = "max by (host, gpu) (DCGM_FI_DEV_GPU_UTIL_RATIO)"
    minutes = per_gpu(prom, f"count_over_time(({util})[{reach}s:1m])")
    busy = per_gpu(prom, f"time() - max_over_time(timestamp({util} > {threshold / 100:g})[{reach}s:1m])")
    known = {g for g, n in minutes.items() if n >= SEEN * (reach // 60)}
    return {
        j["id"]: max(
            int(max(window, min(busy.get(g, reach), awake(j)))) if g in known else window
            for g in j["idle_on"]
        )
        for j in jobs
    }


def idle_reach(cfg):
    """How far back idle_for looks: the hour between two runs past the window."""
    return int(cfg["idle_hours"] * 3600) + 3600


def util_at_most(threshold):
    """The idle threshold (idle_util_threshold, percent) as a phrase: "0%" (nothing is
    below it), else "5% 이하". The hourly rule, the weekly hours and usage say it alike."""
    return "0%" if threshold == 0 else tr("{percent} 이하").format(percent=f"{threshold:g}%")


# The QoS the rules give a GPU used outside Slurm where that is how the host is used
# (rules/slurm.yml user_device:outside_gpu_util_ratio:max), the name a message shows.
OUTSIDE_SLURM = vocab.OUTSIDE_SLURM
OUTSIDE_TITLE = OUTSIDE_SLURM.capitalize()
OUTSIDE_HOURS = f"{OUTSIDE_TITLE} GPU hours"
OUTSIDE_GPUS = f"{OUTSIDE_TITLE} GPUs"
# What the rules labelled it until 2026-12-21 and until 2026-12-24, still in the series of
# the windows before (Prometheus' retention): each read as OUTSIDE_SLURM.
RETIRED_OUTSIDE_SLURM = ("(no job)", "outside_slurm")
# The GPU types the cluster renamed, as its Prometheus publishes them from its config
# (slurm_gpu_types_renamed, roles/prometheus): {old: new}.
GPU_TYPES_RENAMED = "max by (gpu_type, to) (deepops_gpu_type_renamed)"


def renames(prom):
    """{label: {old: new}}: the label values the series of PROM hold under a name since
    retired, each read as today's: the QoS of a GPU used outside Slurm (this code's), and
    the GPU types the cluster renamed (its own config, so another site reading its share
    reads them as it does)."""
    types = {
        r["metric"]["gpu_type"]: r["metric"]["to"]
        for r in prom.query(GPU_TYPES_RENAMED)
        if r["metric"].get("gpu_type") and r["metric"].get("to")
    }
    return {"qos": dict.fromkeys(RETIRED_OUTSIDE_SLURM, OUTSIDE_SLURM), "gpu_type": types}


# The QoS of the jobs whose allocation series carry none, written into Prometheus from
# Slurm's accounting (scripts/slurm/job_qos_history.py): {job_id, user, account, qos}, its
# value when that run of the job started, so the latest run is the one running. Read only
# while the allocation series is there: a scraped series ends with its job (a staleness
# marker), a backfilled one is still answered for the lookback after its last sample, and
# those minutes would count as held.
JOB_QOS_HISTORY = "slurm_job_qos_start_timestamp_seconds"


# Each GPU a job holds with its utilisation, labelled with the job's QoS from Slurm's own
# allocation series: the recording rule carries it only since 2026-12-17, and an earlier
# window (a restyled message) is read the same way; then each GPU a person uses outside
# Slurm (OUTSIDE_SLURM). MATCH (label matchers) takes a share of the jobs' alone: a team's
# accounts on another cluster (cluster_tools.site_usage). A window from before the exporter
# labelled the QoS has it where the cluster wrote it afterwards (JOB_QOS_HISTORY), so a
# reader without that cluster's accounting has it too.
def held_util(match=""):
    sel = f"{{{match}}}" if match else ""
    with_qos = ", ".join(filter(None, (match, 'qos!=""')))
    qos = (
        f"(max by (job_id, qos) (slurm_gpu_allocated{{{with_qos}}})"
        f" or on (job_id) (max by (job_id, qos) (topk by (job_id) (1, {JOB_QOS_HISTORY}{sel}) > bool 0)"
        f" and on (job_id) slurm_gpu_allocated{sel})"
        f" or on (job_id) max by (job_id, qos) (slurm_gpu_allocated{sel}))"
    )
    jobs = f"(job_device:dcgm_gpu_util_ratio:max{sel} * on (job_id) group_left (qos) {qos})"
    return jobs if match else f"({jobs} or user_device:outside_gpu_util_ratio:max)"


def in_jobs(rows):
    """ROWS (collect_hours') of the GPUs jobs held, OUTSIDE_SLURM's left out."""
    return [r for r in rows if r.get("qos") != OUTSIDE_SLURM]


def outside_fact(rows):
    """The fact of ROWS' GPU-hours outside Slurm with their idle share, [] where none."""
    out = [r for r in rows if r.get("qos") == OUTSIDE_SLURM]
    held, idle = sum(r["held"] for r in out), sum(r["idle"] for r in out)
    if round(held, 1) <= 0:
        return []
    share = idle_share({"held": held, "idle": idle})
    return [(OUTSIDE_HOURS, f"{hours_text(held)} outside Slurm ({share} idle)", "")]


# What the hours are kept by: the person, the GPU's type and the job's QoS.
HOURS_BY = ("user", "gpu_type", "qos")
# What tells one job's hours apart until they are summed by HOURS_BY: its id and account,
# by which Slurm's accounting gives the QoS of a series recorded without one.
JOB_BY = ("job_id", "account")
# Which card the hours were on, by which a series recorded without the card's type (a
# host whose gres.conf AutoDetect gave host_evidence none) has the one it has now: a
# card's type is its hardware's.
CARD_BY = ("host", "device")
CARD_TYPES = 'max by (host, device, gpu_type) (host_evidence_gpu_type{gpu_type!=""})'


def collect_hours(prom, threshold, start, end, match="", qos_of=accounting_runs):
    """[{user, gpu_type, qos, held, idle}] in GPU-hours from START to END (Unix times):
    each minute a job held a GPU, and each such minute its utilisation was at or under
    THRESHOLD percent, the most held first. Every GPU status message's hours are this one
    measure: the day message's (today so far), the day's summary's, the week's and the
    month's; per_person() and kinds() sum them each way. MATCH: held_util's. QOS_OF: the
    runs (slurm.accounting_runs) of the jobs whose series carry no QoS, those recorded
    before the exporter labelled it: this cluster's accounting by default, so every reader
    of the hours (the reports, restyle drawing an earlier message again) has them; a job
    whose runs had different QoS (requeued after its QoS changed) is measured run by run;
    None for another cluster's share, which another accounting database holds."""
    retired = renames(prom)
    cards_now = {}

    def card_type(labels):
        # A series recorded without the card's type has the one it has now (CARD_TYPES).
        if not cards_now:
            cards_now.update({tuple(c["metric"].get(k, "") for k in CARD_BY): c["metric"]["gpu_type"]
                              for c in prom.query(CARD_TYPES) if c["metric"].get("gpu_type")} or {None: ""})  # fmt: skip
        found = cards_now.get(tuple(labels.get(k, "") for k in CARD_BY), "")
        return retired["gpu_type"].get(found, found)

    def measure(sel, s, e):
        """{(*HOURS_BY, *JOB_BY): {held, idle}} of the series SEL matches from S to E, in
        whole minutes: a sum of integers is the same in any order Prometheus answers in, where
        one of hours (minutes / 60) differs in its last bit and a figure on a half rounds
        either way, so a message drawn again would change."""
        minutes = max(round((e - s) / 60), 1)
        out = defaultdict(lambda: {"held": 0, "idle": 0})
        by = ", ".join(HOURS_BY + JOB_BY + CARD_BY)
        for field, expr in (("held", f"{held_util(sel)}[{minutes}m:1m]"),
                            ("idle", f"({held_util(sel)} <= {threshold / 100:g})[{minutes}m:1m]")):  # fmt: skip
            for r in prom.query(f"sum by ({by}) (count_over_time({expr}))", at=e):
                labels = {k: retired.get(k, {}).get(v, v) for k, v in r["metric"].items()}
                labels["gpu_type"] = labels.get("gpu_type") or card_type(labels)
                out[tuple(labels.get(k, "") for k in HOURS_BY + JOB_BY)][field] += round(float(r["value"][1]))
        return out

    jobs = measure(match, start, end)
    unknown = {(job, user, account) for user, _, qos, job, account in jobs if not qos and job}
    runs = qos_of(unknown, start, end) if qos_of is not None and unknown else {}
    found = {key: r[0][2] for key, r in runs.items() if len({q for _, _, q in r}) == 1}
    for (job, user, account), job_runs in runs.items():
        if (job, user, account) in found:
            continue
        for key in [k for k in jobs if k[2] == "" and (k[3], k[0], k[4]) == (job, user, account)]:
            del jobs[key]
        sel = ",".join(f'{k}="{v}"' for k, v in (("job_id", job), ("user", user), ("account", account)))
        for run_start, run_end, qos in job_runs:
            s, e = max(run_start, start), min(run_end or end, end)
            if e <= s:
                continue
            # Only its minutes recorded without a QoS: the others stand under their own.
            for (u, gpu_type, labelled, _, _), minutes in measure(sel, s, e).items():
                if labelled:
                    continue
                row = jobs[(u, gpu_type, qos, job, account)]
                row["held"] += minutes["held"]
                row["idle"] += minutes["idle"]
    rows = defaultdict(lambda: {"held": 0, "idle": 0})
    for (user, gpu_type, qos, job, account), minutes in jobs.items():
        row = rows[(user, gpu_type, qos or found.get((job, user, account), ""))]
        row["held"] += minutes["held"]
        row["idle"] += minutes["idle"]
    return sorted(
        (
            {**dict(zip(HOURS_BY, k)), "held": v["held"] / 60, "idle": v["idle"] / 60}
            for k, v in rows.items()
            if k[0]
        ),
        key=lambda r: (-r["held"], r["user"], r["gpu_type"], r["qos"]),
    )


def of_site(rows):
    """ROWS (collect_hours') with only QoS the site has: a past job's hours stay, under
    vocab.PAST, when its QoS is gone (Slurm's own `normal` of a cluster that has since named
    its QoS), so no message shows a name nobody can use. A site that names none is left as
    it is."""
    known = {*order.site_qos(), OUTSIDE_SLURM, ""}
    if len(known) == 2:
        return rows
    return [r if r.get("qos", "") in known else {**r, "qos": vocab.PAST} for r in rows]


def summed(rows, by):
    """ROWS (collect_hours') summed by the fields BY: [{*BY, held, idle}], the most held
    first."""
    out = defaultdict(lambda: {"held": 0.0, "idle": 0.0})
    for r in rows:
        v = out[tuple(r.get(k, "") for k in by)]
        v["held"] += r["held"]
        v["idle"] += r["idle"]
    return sorted(
        ({**dict(zip(by, k)), **v} for k, v in out.items()), key=lambda r: (-r["held"], *(r[k] for k in by))
    )


def per_person(rows):
    """ROWS' hours by person: [{user, held, idle}], the most held first."""
    return summed(rows, ("user",))


def kinds(rows):
    """ROWS' hours by the GPU's type and the job's QoS: [{gpu_type, qos, held, idle}], in
    the one order types and QoS are shown in (cluster_tools.order)."""
    return sorted(
        summed(rows, ("gpu_type", "qos")),
        key=lambda r: (order.gpu_type(r["gpu_type"]), order.qos(r["qos"])),
    )


def last_week(now=None):
    """(start, end) of the WEEK_DAYS whole days before NOW's day (local time), midnight to
    midnight, as last_month: run on a Monday morning, the calendar week that ended."""
    end = datetime.fromtimestamp(time.time() if now is None else now).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return (end - timedelta(days=WEEK_DAYS)).timestamp(), end.timestamp()


def collect_week(prom, threshold, now=None):
    """collect_hours over last_week(NOW)."""
    return collect_hours(prom, threshold, *last_week(now))


def last_month(now=None):
    """(start, end) of the calendar month before NOW's (local time): its first midnight to
    the next month's."""
    first = datetime.fromtimestamp(time.time() if now is None else now).replace(
        day=1, hour=0, minute=0, second=0, microsecond=0
    )
    start = (first - timedelta(days=1)).replace(day=1)
    return start.timestamp(), first.timestamp()


def day_window(date, now=None):
    """(start, end) of DATE (YYYY-MM-DD, local time): its midnight to the next, or to NOW
    while it runs."""
    start = datetime.strptime(date, "%Y-%m-%d").timestamp()
    end = datetime.fromtimestamp(start + 36 * 3600).replace(hour=0).timestamp()  # the next midnight, DST-safe
    return start, end if now is None else min(end, now)


def hours_text(hours):
    """GPU-hours as every message shows them, the measure named by the label above:
    "1,234h", "9.5h" (one decimal under ten), "0h"."""
    if not hours:
        return "0h"
    return f"{hours:,.0f}h" if hours >= 10 else f"{hours:.1f}h"


def idle_share(row):
    """The share of ROW's GPU-hours left idle: "12%"."""
    return f"{row['idle'] / row['held']:.0%}" if row["held"] else "0%"


def hours_cell(hours):
    """GPU-hours in a table's cell: hours_text's, "-" for none."""
    return hours_text(hours) if round(hours, 1) > 0 else "-"


def hours_part(rows, top=None):
    """The top list every GPU status message carries (cards.TOP_TITLE): the TOP
    (cards.top()) people by GPU-hours held (collect_hours ROWS), named as text. A row for
    each GPU type a person held and a column for each QoS anyone listed held one under, by
    its own name (never two under one heading: what a QoS stands for is the site's), both
    in their one order (cluster_tools.order), and the share left idle; their total
    on their first row. "No GPU jobs" when nobody held a GPU."""
    people = [r for r in per_person(rows) if round(r["held"], 1) > 0][: top or cards.top()]
    if not people:
        return cards.part(cards.TOP_TITLE, "No GPU jobs")
    listed = {r["user"] for r in people}
    mine = [r for r in summed(rows, HOURS_BY) if r["user"] in listed and round(r["held"], 1) > 0]
    names = sorted({r["qos"] for r in mine}, key=order.qos)
    held = {(r["user"], r["gpu_type"], r["qos"]): r["held"] for r in mine}
    types = defaultdict(list)
    for r in summed(mine, ("user", "gpu_type")):
        types[r["user"]].append(r)
    body = []
    for person in people:
        first = (person["user"], hours_cell(person["held"]))
        for r in sorted(types[person["user"]], key=lambda r: order.gpu_type(r["gpu_type"])):
            cells = [hours_cell(held.get((r["user"], r["gpu_type"], q), 0)) for q in names]
            body.append((*first, r["gpu_type"] or "-", *cells, idle_share(r)))
            first = ("", "")
    if names == [""]:  # no QoS here: its one column would say the total again
        names, body = [], [(*row[:3], row[-1]) for row in body]
    columns = ("user", "total", "gpu", *(cards.Name(q or "-") for q in names), "idle")
    return cards.part(cards.TOP_TITLE, cards.grid(columns, body))


# The table of GPU-hours by the GPU's type and the job's QoS, and how many of its people
# each row names.
KINDS_TITLE = cards.TITLES["by_kind"]
TYPES_TITLE = cards.TITLES["by_type"]  # on a cluster without a QoS
KIND_PEOPLE = 3


def kinds_part(rows):
    """The GPU-hours every GPU status message shows by the GPU's type and the job's QoS
    (kinds of collect_hours ROWS), each with the share left idle and its first KIND_PEOPLE
    people, a type named on its first row alone; none when nobody held a GPU (hours_part
    says so)."""
    people = defaultdict(list)
    for r in summed(rows, HOURS_BY):
        if round(r["held"], 1) > 0:
            people[r["gpu_type"], r["qos"]].append(f"{r['user']} {hours_cell(r['held'])}")
    body, last = [], None
    for r in kinds(rows):
        if round(r["held"], 1) <= 0:
            continue
        kind = r["gpu_type"], r["qos"]
        body.append(
            (
                "" if r["gpu_type"] == last else r["gpu_type"] or "-",
                r["qos"] or "-",
                hours_cell(r["held"]),
                idle_share(r),
                ", ".join(people[kind][:KIND_PEOPLE]),
            )
        )
        last = r["gpu_type"]
    if body and all(row[1] == "-" for row in body):  # no QoS here
        plain = [(kind, *row) for kind, _, *row in body]
        return cards.part(TYPES_TITLE, cards.grid(("gpu", "hours", "idle", "top"), plain))
    return cards.part(KINDS_TITLE, cards.grid(("gpu", "qos", "hours", "idle", "top"), body)) if body else []


def usage_parts(rows, top=None):
    """What every GPU status message shows of its window's GPU-hours, after its figures:
    the top people (hours_part), then the hours by GPU type and QoS (kinds_part)."""
    rows = of_site(rows)
    return [*hours_part(rows, top), *kinds_part(rows)]


def render_week(rows, threshold, top=None, now=None):
    """(text, blocks): the totals, then the TOP people by GPU-hours and the hours by GPU
    type and QoS (usage_parts, as every GPU status message), each with their idle share,
    as plain names: the weekly summary mentions no one and ranks no one by idle hours.
    THRESHOLD is collect_week's, in percent; the header says the days of last_week(NOW)."""
    return render_period("weekly", rows, threshold, dates.days(*last_week(now)), top)


def render_month(rows, threshold, start, top=None):
    """(text, blocks) of the month from START (last_month), as render_week the week's."""
    return render_period("monthly", rows, threshold, dates.month(start), top)


@cards.in_status
def render_period(report, rows, threshold, period, top=None):
    """(text, blocks) of REPORT's status message (weekly, monthly) for PERIOD as shown:
    its totals (the jobs', and the GPU-hours outside Slurm where there are any), then
    usage_parts of ROWS."""
    jobs = in_jobs(rows)
    held = sum(r["held"] for r in jobs)
    idle = sum(r["idle"] for r in jobs)
    share = idle / held if held else 0
    outside = outside_fact(rows)
    head = (
        f"{cards.status_title(report)} {period}: "
        f"GPU hours {hours_text(held)}, idle {hours_text(idle)} ({share:.0%})"
        + "".join(f", {name} {value}" for name, value, _ in outside)
    )
    return head, [
        cards.status(report, period),
        cards.facts(
            [
                ("GPU hours", hours_text(held), ""),
                ("Idle GPU hours", f"{hours_text(idle)} ({share:.0%})", ""),
                ("GPU job users", f"{sum(1 for r in per_person(jobs) if round(r['held'], 1) > 0)}", ""),
                *outside,
            ]
        ),
        *usage_parts(rows, top),
    ]


# --- Analysis -------------------------------------------------------------------


def analyze(jobs, gpu, window, threshold):
    """Annotate jobs with utilisation and idleness; return the idle ones.

    A job is idle when it has run for the whole window without a break (awake) and any GPU it
    holds stayed at or under the threshold throughout (idle_on, the ones that did): a GPU
    nobody uses is kept from everyone else, whatever the job's others do. GPUs the rule may
    not judge (collect_gpus: without data, or faulty) never count as idle.
    """
    idle = []
    for j in jobs:
        peaks = {g: gpu["util_max"][g] for g in j["gpus"] if g in gpu["util_max"]}
        recent = [gpu["util"][g] for g in j["gpus"] if g in gpu["util"]]
        j["util"] = sum(recent) / len(recent) if recent else None
        # Unknown is not zero: None when no GPU reports memory, and the count of GPUs that do.
        mem = [gpu["mem_gib"][g] for g in j["gpus"] if g in gpu["mem_gib"]]
        j["mem_gib"] = sum(mem) if mem else None
        j["mem_known"] = len(mem)
        j["idle_on"] = sorted(
            (g for g, v in peaks.items() if v <= threshold), key=lambda g: (order.host(g[0]), g[1])
        )
        # The highest any of those reached in the window: what the rule judged the job by.
        j["util_peak"] = max((peaks[g] for g in j["idle_on"]), default=None)
        j["idle"] = j["running"] and awake(j) >= window and bool(j["idle_on"])
        if j["idle"]:
            idle.append(j)
    return idle


def idle_now(prom, window, threshold):
    """The IDs of the jobs PROM's cluster has that leave their GPUs idle, by the hourly
    run's own rule (analyze over collect_gpus), from the series alone: what a site's
    message says of a cluster whose Slurm this host does not ask."""
    held = defaultdict(list)
    for r in prom.query("max by (job_id, node, gpu) (slurm_gpu_allocated)"):
        held[r["metric"]["job_id"]].append((r["metric"]["node"], int(r["metric"]["gpu"])))
    whole = {
        r["metric"]["job_id"] for r in prom.query(f"max by (job_id) (slurm_gpu_allocated offset {window}s)")
    }
    jobs = [
        {"id": i, "gpus": gpus, "running": True, "runtime": window} for i, gpus in held.items() if i in whole
    ]
    return (
        sorted(j["id"] for j in analyze(jobs, collect_gpus(prom, window), window, threshold)) if jobs else []
    )


def track_idle(idle, state, now, window, held=None):
    """Remember when each job turned idle, on the cancel's clock (ladder.track): each
    job leaving its GPUs idle gets its record as j["state"]: since (HELD's seconds back,
    idle_for; without it a window, which it was judged over), seen (the last run that
    found it idle) and, on report, reported (when the journal said its cancel). A job not idle in a run keeps
    its record a window after it was last seen, so one missed scrape does not reset its
    clock; it cannot be idle again sooner than a window after a busy moment anyway
    (analyze). A record no run has seen for a whole window is started afresh: runs that
    failed in between (Slurm or Prometheus down) cannot tell whether the job was busy
    meanwhile, and its old since would cancel a job idle again only now."""
    records = ladder.track({j["id"] for j in idle}, state, now, forget=window, stale=window,
                           back=window if held is None else held)  # fmt: skip
    for j in idle:
        j["state"] = records[j["id"]]


def by_owner(jobs):
    """{user: [their jobs]}, the jobs as every list has them (order.job), those a rule ended,
    which hold no node any more, by their numbers after them."""
    out = defaultdict(list)
    for j in sorted(
        jobs, key=lambda j: (j["user"], "order" not in j, j.get("order", order.natural(j["label"])))
    ):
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


# What the DM after an idle cancel leads with: the count of the jobs follows. It does
# not say the rule again: its title is the DM's header (cards.notice).
IDLE_LEAD = "자동 취소된 잡"


def gpus_text(gpus):
    """GPUS, (host, index) pairs, by host: "node1 GPU 0, 1; node2 GPU 3"."""
    hosts = {}
    for host, index in gpus:
        hosts.setdefault(host, []).append(str(index))
    return "; ".join(f"{escape(h)} GPU {', '.join(i)}" for h, i in hosts.items())


def as_judged(j):
    """What a cancel of J asks of the job's record right before it (ladder.cancel SAME): that
    this is still the run the rule judged (its start, and its last resume), computing, and
    holding the GPUs it left idle. A job requeued, suspended or resized since then keeps its
    id, and nobody measured what it is now: it is left for the next run to judge."""

    def same(record):
        for found in parse_jobs({"jobs": [record]}, 0)[0]:
            if found["running"] and found["run"] == j["run"] and set(j["idle_on"]) <= set(found["gpus"]):
                return True
        journal(f"left {j['label']} of {j['user']} alone (gpu-idle): it is not the run or the GPUs judged")
        return False

    return same


def idle_measured(j, cfg, now):
    """What was measured of J, a job cancelled for leaving its GPUs idle, a level under
    its line: how many of its GPUs were idle and how long by the rule's own clock (its
    record's since, ladder), which ones, and the highest any of those reached in the
    rule's window."""
    out = [
        f"  - GPU 유휴: {len(j['gpus'])}장 중 {len(j['idle_on'])}장, {span(max(now - j['state']['since'], 0))}",
        f"  - 대상: {gpus_text(j['idle_on'])}",
    ]
    if j.get("util_peak") is not None:
        out.append(f"  - 최근 {cfg['idle_hours']:g}시간 최대 사용률: {j['util_peak']:g}%")
    return out


def idle_criteria(cfg):
    """The criteria the DM ends with: what makes a job one (idle_rule) and the idle time
    that cancels it."""
    lines = [f"- GPU 유휴: {idle_rule(cfg)}", f"- 자동 취소: GPU 유휴 {cfg['idle_hours']:g}시간"]
    return cards.sub("기준", "\n".join(lines))


def idle_text(jobs, cfg, now):
    """The DM after an idle cancel about a person's JOBS: how many, each with what was
    measured of it (idle_measured), then the rule's criteria (idle_criteria). The criterion in figures and the measured value, written here as every
    other rule's DM is by its module: a site changes the rule's settings, never its
    words. The rule's only DM (none before the cancel)."""
    lines = [f"{IDLE_LEAD}: {len(jobs)}개"]
    for j in jobs:
        lines += [job_line(j, True), *idle_measured(j, cfg, now)]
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
        f"GPUs allocated {alloc}/{total} ({100 * alloc / total:.0f}%)",
        "Average GPU utilization " + (f"{avg:.0f}%" if avg is not None else UNKNOWN),
        f"{cards.counted(waiting, 'pending job', 'pending jobs')}",
    ]
    if report["idle"]:
        parts.append(
            f"{cards.counted(len(report['idle']), 'idle GPU job', 'idle GPU jobs')} ({owners_text(report['idle'])})"
        )
    if cancelled:
        parts.append(f"{len(cancelled)} auto-cancelled ({owners_text(cancelled)})")
    for h, said in hot:
        # Each heavy disk with what was said of it (io_recent): the people past the share
        # with their I/O shares ("I/O share alice 71%"), or the disk's use when nobody was.
        parts.append(f"`{escape(h)}` " + ", ".join(map(escape, said)))
    return ", ".join(parts)


@cards.in_status
def io_said(user, share):
    """What the hourly line says of a disk whose I/O was heavy: USER's share of it, or how
    busy the disk was when nobody was past the share."""
    return (
        f"{tr(IO_SHARE)} {user} {io_report.percent(share)}"
        if user
        else f"disk busy {io_report.percent(share)}"
    )


def day_sample(report, cancelled=()):
    """What the day's summary keeps of one run: the GPUs allocated, the use, the waiting
    jobs, the jobs leaving their GPUs idle and the jobs cancelled. A state from before
    2026-12-03 also keeps "idle" and "held" per person, read by nothing now."""
    alloc, total = allocated(report)
    return {"t": report["now"], "alloc": alloc, "total": total, "util": avg_util(report["jobs"]),
            "pending": sum(p["jobs"] for p in report["pending"].values()),
            "idle_jobs": sorted({j["id"] for j in report["idle"]}),
            "cancelled": [[j["user"], j["label"]] for j in cancelled]}  # fmt: skip


# What a message says it lacks when Prometheus gave no GPU-hours (cards.missing), and the
# hours of a day, a record each.
NO_HOURS = "GPU hours: no answer from Prometheus"
DAY_HOURS = 24
# How many of a card's facts its first line says.
FIRST_FACTS = 3


def first_line(when, facts):
    """What a GPU usage message says where only its first line shows (a notification, the
    channel's list): WHEN and the first FIRST_FACTS of FACTS as its card has them, one
    form for every report."""
    return f"{DAY_TITLE} {when}: " + ", ".join(f"{name} {value}" for name, value, *_ in facts[:FIRST_FACTS])


def now_facts(alloc, total, util, idle, pending, down, outside=0):
    """What a GPU usage message says of the moment, a cluster's and a site's alike: the
    GPUs allocated of all, their use (percent, None unknown), how many jobs leave their
    GPUs idle, the waiting (jobs, GPUs), the nodes out, and the GPUs used outside Slurm
    where there are any."""
    facts = [
        ("GPUs allocated", f"{alloc}/{total} ({100 * alloc / total:.0f}%)" if total else UNKNOWN, ""),
        ("Average GPU utilization", f"{util:.0f}%" if util is not None else UNKNOWN, ""),
        (IDLE_TITLE, f"{idle}", "warn" if idle else "ok"),
        (cards.TITLES["pending_jobs"], f"{pending[0]} ({cards.counted(pending[1], 'GPU', 'GPUs')})", ""),
        (DOWN_TITLE, f"{down}", "warn" if down else "ok"),
    ]
    return facts + ([(OUTSIDE_GPUS, f"{outside} outside Slurm", "")] if outside else [])


@cards.in_status
def status_card(report, cfg):
    """The day message while its day runs, edited every hour: (text, blocks): the state
    now, the day's GPU-hours so far by person (hours_part, REPORT's "hours") and the owners
    of jobs leaving their GPUs idle, as text, a bullet each, then the dashboard. Its size is bounded (one bullet a person), so it is always one message;
    each hour's full record (hour_record()) is in its thread."""
    alloc, total = allocated(report)
    waiting = [sum(p[k] for p in report["pending"].values()) for k in ("jobs", "gpus")]
    now = dates.minute(report["now"])
    facts = now_facts(
        alloc, total, avg_util(report["jobs"]), len(report["idle"]), waiting, len(report["reasons"])
    )
    text = first_line(now, facts)
    # The time the card stands for in its header, where it is read first (small print went unseen).
    blocks = [cards.status("usage", now), cards.facts(facts)]
    if report.get("hours") is not None:  # today so far (record_day)
        blocks += usage_parts(report["hours"])
    owners = by_owner(report["idle"])
    if owners:
        lines = [
            f"- {escape(u)}: {cards.counted(len(js), 'job', 'jobs')}, "
            f"{cards.counted(sum(len(j['gpus']) for j in js), 'GPU', 'GPUs')}"
            for u, js in owners.items()
        ]
        blocks += cards.part(IDLE_TITLE, "\n".join(lines))
    lacks = [] if report.get("hours") is not None else [NO_HOURS]
    return text, blocks + cards.missing(lacks) + cards.dashboard(report.get("dashboard_url"))


@cards.in_status
def hour_record(report, cfg, cancelled=(), hot=()):
    """The hour's record in the day message's thread, in full and never edited after (the thread is the record): the hour's line (hour_line), then the jobs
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


@cards.in_status
def day_summary(date, samples, dashboard_url="", hours=None):
    """The day message once its day is over (the first run after midnight edits it into
    this): (text, blocks): the peak and mean GPUs allocated, the mean use, the waiting
    jobs at most, the jobs leaving their GPUs idle and the jobs cancelled (SAMPLES:
    day_sample's, one per hourly run; a site's, site_sample's, know no cancels), then the day's GPU-hours by person (hours_part of
    HOURS, collect_hours over the day; None: Prometheus did not answer, left out)."""
    if not samples:
        text = f"{DAY_TITLE} {date}: no records"
        return text, [
            cards.status("usage", date),
            *cards.missing(["The whole day: no hourly record"]),
        ]
    total = max(s["total"] for s in samples)
    peak = max(s["alloc"] for s in samples)
    mean = sum(s["alloc"] for s in samples) / len(samples)
    utils = [s["util"] for s in samples if s["util"] is not None]
    util = f"{sum(utils) / len(utils):.0f}%" if utils else UNKNOWN
    jobs = {j for s in samples for j in s["idle_jobs"]}
    told = all(s.get("cancelled") is not None for s in samples)
    cancelled = [c for s in samples for c in s["cancelled"]] if told else []
    facts = [
        ("Peak GPUs allocated", f"{peak}/{total} ({100 * peak / total:.0f}%)", ""),
        ("Average GPUs allocated", f"{mean:.0f}/{total} ({100 * mean / total:.0f}%)", ""),
        ("Average GPU utilization", util, ""),
        (cards.TITLES["peak_pending_jobs"], f"{max(s['pending'] for s in samples)}", ""),
        (IDLE_TITLE, f"{len(jobs)}", "warn" if jobs else "ok"),
        *([(cards.TITLES["cancelled"], f"{len(cancelled)}", "act" if cancelled else "ok")] if told else []),
    ]
    text = first_line(date, facts)
    blocks = [cards.status("usage", date), cards.facts(facts)]
    if hours is not None:
        blocks += usage_parts(hours)
    if cancelled:
        lines = [f"- {escape(u)}: `{escape(j)}`" for u, j in cancelled]
        blocks += cards.part(cards.TITLES["cancelled"], "\n".join(lines))
    lacks = [] if hours is not None else [NO_HOURS]
    seen = len({datetime.fromtimestamp(s["t"]).hour for s in samples})
    if seen < DAY_HOURS:
        lacks.append(f"{cards.counted(DAY_HOURS - seen, 'hour', 'hours')} of the day without a record")
    return text, blocks + cards.missing(lacks) + cards.dashboard(dashboard_url)


def idle_rule(cfg):
    """What makes a job a GPU 유휴 잡, as the hourly record and usage say it: any GPU at or
    under the threshold for the rule's hours, the faulty ones aside."""
    return tr("할당된 GPU 중 하나라도 사용률이 {hours:g}시간 넘게 {util} (이상 감지 GPU 제외)").format(
        util=util_at_most(cfg["idle_util_threshold"]), hours=cfg["idle_hours"]
    )


def idle_section(idle, cfg):
    """The jobs leaving their GPUs idle, per owner, named as text."""
    if not idle:
        return []
    lines = [f"_Rule: {idle_rule(cfg)}_"]
    owners = by_owner(idle)
    for user in sorted(owners, key=lambda u: (-sum(len(j["gpus"]) for j in owners[u]), u)):
        lines.append(f"- {escape(user)}: {cards.counted(len(owners[user]), 'job', 'jobs')}")
        for j in owners[user]:
            hosts = ",".join(sorted({h for h, _ in j["gpus"]}, key=order.host))
            lines.append(
                f"  - `{escape(j['label'])}`: {j['gpu_type'] + ', ' if j['gpu_type'] else ''}{len(j['idle_on'])} of {len(j['gpus'])} GPUs idle, {hosts}, "
                f"running for {span(j['runtime'])}"
            )
    return cards.part(IDLE_TITLE, "\n".join(lines))


def nodes_section(reasons):
    """The nodes that cannot run jobs (drain or down: the table's State), with why."""
    if not reasons:
        return []
    rows = [(n, st, dates.minute(datetime.fromisoformat(since)) if since else "", u, why)
            for n, st, since, u, why in reasons]  # fmt: skip
    down = cards.grid(("node", "state", "since", "by", "reason"), rows)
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
            ", ".join(f"{r.split(',')[0][:32]} ({c})" for r, c in p["reasons"].most_common()),
        )
        for u, p in sorted(pending.items(), key=lambda kv: -kv[1]["gpus"])
    ]
    return cards.part(
        cards.TITLES["pending_jobs"], cards.grid(("user", "jobs", "gpus", "wait", "reason"), rows)
    )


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
        idle = sum(len(j["idle_on"]) for j in ujobs)
        rows.append(
            (
                user,
                f"{n} ({100 * n / total:.1f}%)",
                len(ujobs),
                idle or "-",
                bar(avg_util(ujobs)),
            )
        )
    return cards.part(PEOPLE_TITLE, cards.grid(("user", "gpus", "jobs", "idle", "util"), rows))


# --- Slack ----------------------------------------------------------------------


def slack_id(user, cfg, slack, cache):
    """Slack member ID for a Slurm user (cluster_tools.slack: the map, else by email)."""
    return slack_member(slack, user, cfg["user_map"], cfg["email_domain"], cache)


def client(cfg, args):
    """The Slack client of a run: its DMs logged for the administrators in a daily thread
    of dm_log_channel (cluster_tools.slack.DmLog), the one every sender shares, read
    from Slack (no channel, not logged), and counted in the textfile dm_metrics
    (cluster_tools.slack.DmCounts; none, not counted), its posts by channel role; the
    actions they are of kept for each person (actions_file, cluster_tools.actions; none
    for a preview, --to)."""
    dm_log = DmLog(cfg["dm_log_channel"]) if cfg["dm_log_channel"] else None
    counts = DmCounts(cfg["dm_metrics"], SENDER) if cfg.get("dm_metrics") else None
    ledger = None if args.to else actions.ledger_of(cfg)  # a preview keeps nothing
    places = {c: role for c, role in ((cfg.get("channel"), "status"), (cfg.get("admin_channel"), "admin"),
                                      (cfg.get("dm_log_channel"), "admin")) if c}  # fmt: skip
    return Slack(cfg["slack_token"], args.dry_run, dm_log=dm_log, counts=counts, places=places,
                 budget=SLACK_BUDGET, tells=notices.tells(notify_of(cfg)), ledger=ledger,
                 admins=cfg["admin_mention"])  # fmt: skip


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
    "idle_util_threshold": (int, float), "user_map": dict, "email_domain": str,
    "state_file": str, "admin_channel": str, "admin_mention": str, "repeat_idle_gpu_hours": (int, float),
    "repeat_idle_share": (int, float), "repeat_weeks": int,
    "people": list,
    "holds_on": bool,
    "stale_days": int,
}  # fmt: skip
# Keys added after configs were written: optional, with these defaults, so the package
# (which every host gets first) never refuses a config its role has not rewritten yet.
# No io_mounts, no I/O rule.
# No dm_log_channel: the notices are not logged for the administrators (cluster_tools.slack).
# No dm_metrics: they are not counted.
# No actions_file or actions_textfile: no person's actions are kept (cluster_tools.actions).
# No io_cancel_after_hours: no job is cancelled for its I/O.
# No io_login_host: this node's logins are not named by process, and none is ended.
# No notify_medium: people are told by Slack DM, as before the channel was a setting
# (cluster_tools.notices CHANNELS: slack, none).
# No gpu_per_node: a job outside the GPU counts per node is told and not cancelled.
# No unrunnable: a job Slurm judged never to run waits (the administrators' record).
# No idle_cancel: no job is cancelled for idle GPUs (report).
# No success_textfile: no run says it came through (succeeded).
# No scratch_removed: the DM after a scratch cleanup run names no unit (purged_due).
# No rejudged_textfile: the jobs Slurm took back into its queue are not counted (judged_again).
# No bill: no usage bill is mailed (--bill refuses).
CONFIG_DEFAULTS = {"notify_medium": notices.SLACK, "success_textfile": "", "io_mounts": [], "io_minutes": 15, "io_busy": 0.9,
                   "io_cancel_after_hours": 0, "io_cancel_window_hours": 3,
                   "dm_log_channel": "", "dm_metrics": "", "ssh_rate": False, "purge_told_textfile": "",
                   "io_login_host": "",
                   "io_cancel_jobs": "enforce", "io_end_processes": "enforce", "gpu_per_node": "report", "unrunnable": "report",
                   "idle_cancel": "report", "scratch_removed": {}, "bill": {},
                   "fs_minutes": 15, "fs_cancel_jobs": "off", "fs_end_processes": "off",
                   "sources": [], "disk_mounts": "/", "posts_with": "",
                   "actions_file": "", "actions_textfile": "", "actions_days": 7, "rejudged_textfile": ""}  # fmt: skip
CONFIG_OPTIONAL = {"notify_medium": str, "success_textfile": str, "io_mounts": (list, dict), "io_minutes": int, "io_busy": (int, float),
                   "io_cancel_after_hours": (int, float), "io_cancel_window_hours": (int, float),
                   "dm_log_channel": str, "dm_metrics": str, "ssh_rate": bool, "purge_told_textfile": str,
                   "io_login_host": str,
                   "io_cancel_jobs": str, "io_end_processes": str, "gpu_per_node": str, "unrunnable": str, "idle_cancel": str,
                   "scratch_removed": dict, "bill": dict, "fs_minutes": int, "fs_cancel_jobs": str, "fs_end_processes": str,
                   "sources": list, "disk_mounts": str, "posts_with": str, "reports": list,
                   "actions_file": str, "actions_textfile": str, "actions_days": int, "rejudged_textfile": str}  # fmt: skip
# No sources: the status messages are this cluster's alone (its Prometheus, prometheus_url).
# With them (a site of several clusters: cluster_tools.site_usage) the GPU messages and the
# storage message are the site's, each source in their thread; disk_mounts, a regex of
# mount points, the filesystems the storage message shows of them. posts_with, the systemd
# target of the cluster's one-host services: only the host it is active on posts them
# (stands_by()); empty, this one always does.
# What the I/O rule does with a kind of source once its cancel is due: it cancels
# (enforce), or works everything out, tells the person and cancels nothing (report: the
# administrators get the day's list of what it would have); cluster_tools.enforcement.
# disk_top: the disk report lists every person. holds_from: each limit has its own day
# (disk_quota_limit_from_timestamp_seconds). notify, disk_notify: a person is told by DM,
# never mentioned (decision 12). disk_fill_mentions, disk_fill, disk_fill_top: a fuller
# filesystem's largest people are told nothing (a second notice of the
# people their own levels already tell). io_advice: the
# I/O DM states facts only. io_top_jobs: a person is judged by their own
# share of the disk time, not as one of a hot node's top jobs.
# notify_repeat_hours, disk_repeat_days, io_repeat_hours, ssh_repeat_hours: every DM
# repeated by its kind's tier (notice_repeat_hours below). dm_text,
# cancel_warn_text: the DMs about jobs leaving their GPUs idle are written by idle_text, as every other rule's
# are by its module (each states its criterion and what was measured,
# which a template of three fields could not). io_share: the share is the one Prometheus
# judges by (io_report.judged_share), never a second copy here (2026-12-09).
# cancel_warn_hours, io_cancel_warn_hours: no warning comes before a cancel; a rule
# cancels in the run its condition holds and tells the person after (cluster_tools.ladder).
# cancel_after_hours: the idle cancel comes at idle_hours, on idle_cancel's mode (no notice before it, so no time between the two). notice_repeat_hours:
# nothing is told again while it lasts (cluster_tools.notices).
CONFIG_RETIRED = {"disk_top": "2026-11-26", "holds_from": "2026-11-28", "notify": "2026-11-28",
                  "disk_notify": "2026-11-28", "disk_fill_mentions": "2026-11-28", "io_advice": "2026-11-29",
                  "disk_fill": "2026-12-01", "disk_fill_top": "2026-12-01",
                  "io_top_jobs": "2026-12-01", "notify_repeat_hours": "2026-12-03",
                  "disk_repeat_days": "2026-12-03", "io_repeat_hours": "2026-12-03",
                  "ssh_repeat_hours": "2026-12-03", "dm_text": "2026-12-05",
                  "cancel_warn_text": "2026-12-05", "io_share": "2026-12-09",
                  "cancel_warn_hours": "2026-12-14", "io_cancel_warn_hours": "2026-12-14",
                  "cancel_after_hours": "2026-12-14", "notice_repeat_hours": "2026-12-14"}  # fmt: skip


# Where the role writes the config (roles/cluster_tools): the reports', and restyle's to
# draw an earlier message again as they would.
CONFIG = "/etc/cluster-tools/slurm-usage-report.json"


def load_config(path):
    """The config, checked whole before anything runs: a mistake in it is one line naming
    it, at deploy time (the role validates the file, cluster_tools.config) and never a
    traceback part-way through notifying owners."""
    cfg = {**CONFIG_DEFAULTS, **config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL, CONFIG_RETIRED)}
    if cfg["idle_hours"] <= 0:
        raise ConfigError(f"{path}: idle_hours must be above 0")
    if cfg["io_minutes"] < 5 or not 0 < cfg["io_busy"] <= 1:
        raise ConfigError(f"{path}: io_minutes must be 5 or more (the rates are 5-minute rates) "
                          "and io_busy a fraction above 0, at most 1")  # fmt: skip
    cfg["notify_medium"] = notices.channel(cfg["notify_medium"], "notify_medium", path)
    if not 0 <= cfg["io_cancel_after_hours"] <= cfg["io_cancel_window_hours"]:
        raise ConfigError(f"{path}: io_cancel_after_hours is 0 (never) or more, "
                          "and at most io_cancel_window_hours")  # fmt: skip
    if not cfg["io_minutes"] * 60 <= cfg["io_cancel_window_hours"] * 3600 <= 86400:
        raise ConfigError(f"{path}: io_cancel_window_hours holds io_minutes and is a day at most")
    # The measured mounts; a config written before 2026-12-01 maps each to its throughput.
    for name in ("io_cancel_jobs", "io_end_processes", *JOB_CANCELS.values()):
        cfg[name] = enforcement.mode(cfg[name], name, path)
    cfg["idle_cancel"] = enforcement.mode(cfg["idle_cancel"], "idle_cancel", path, enforcement.SETTINGS)
    for name in ("fs_cancel_jobs", "fs_end_processes"):
        cfg[name] = enforcement.mode(cfg[name], name, path, enforcement.SETTINGS)
    if cfg["fs_minutes"] < 1:
        raise ConfigError(f"{path}: fs_minutes must be 1 or more")
    cfg["io_mounts"] = sorted(cfg["io_mounts"])
    if not all(isinstance(m, str) and m.startswith("/") for m in cfg["io_mounts"]):
        raise ConfigError(f"{path}: io_mounts are the measured mounts' paths")
    cfg["bill"] = usage_bill.check(cfg["bill"], path)
    cfg["sources"] = site_usage.load(cfg["sources"], path)
    try:
        re.compile(cfg["disk_mounts"])
    except re.error as e:
        raise ConfigError(f"{path}: disk_mounts is a regex of mount points: {e}") from None
    removed = cfg["scratch_removed"]
    if removed and not (
        all(isinstance(removed.get(k), str) for k in ("record", "key", "user", "known_hosts"))
        and isinstance(removed.get("hosts"), dict)
        and all(isinstance(a, str) for a in removed["hosts"].values())
    ):
        raise ConfigError(
            f"{path}: scratch_removed holds record, key, user, known_hosts and hosts {{name: address}}"
        )
    return cfg


def stands_by(cfg, args):
    """Whether another host posts the status messages now: the config names the target of
    the one-host services (posts_with, roles/failover_lease) and it is not active here.
    Each failover host runs the same timers and the one holding the lease posts, so the
    next takes the posts over with the lease, and its first run finds the day's message in
    the channel by its key (cluster_tools.slack.keep). A preview posts wherever it runs."""
    if not cfg["posts_with"] or args.dry_run or args.to:
        return False
    rc, out, err = proc.outcome(["systemctl", "is-active", cfg["posts_with"]], timeout=10)
    if out not in ("active", "inactive", "failed", "activating", "deactivating", "unknown"):
        raise RuntimeError(f"systemctl is-active {cfg['posts_with']}: {err or out or rc}")
    return out != "active"


def load_state(path):
    """What earlier runs recorded, {"idle": {job: {since, seen}}, "users": {...}, "day":
    the day message's (record_day: date, samples, kept), "idle_cancels": the cancels begun
    and not told yet (begun), "site_day": the site's
    (record_site_day: date, kept), "site_past": {date: samples} of the days whose summary
    lacked a server (complete)}. A missing file, or a damaged entry, is a fresh start for what it
    held. A file that is there and cannot be read or is no state ends the run and stays as it
    is (files.read_state): without it people are told again and what is due them is lost. A file
    written before 2026-12-14 also holds "told" (whom the idle notice reached) and each
    record's notified, read by nothing now."""
    state = read_state(path, SENDER, refuse=True) or {}
    idle, users = state.get("idle"), state.get("users")
    number = (int, float)
    recorded = state.get("io_recorded")
    recorded = recorded if isinstance(recorded, dict) else {}
    day = state.get("day")
    whole = (isinstance(day, dict) and isinstance(day.get("date"), str)
             and isinstance(day.get("samples"), list) and isinstance(day.get("kept"), (dict, type(None))))  # fmt: skip
    site_day = state.get("site_day")
    site_whole = (isinstance(site_day, dict) and isinstance(site_day.get("date"), str)
                  and isinstance(site_day.get("kept"), (dict, type(None))))  # fmt: skip
    return {
        "day": {k: day.get(k) for k in ("date", "samples", "kept")} if whole else {},
        "site_day": {
            "date": site_day["date"],
            "samples": site_day["samples"] if isinstance(site_day.get("samples"), list) else [],
            "kept": site_day.get("kept"),
        }
        if site_whole
        else {},
        "site_past": {
            k: v
            for k, v in (state["site_past"].items() if isinstance(state.get("site_past"), dict) else ())
            if isinstance(v, list)
        },
        "idle_cancels": {
            k: v
            for k, v in (state["idle_cancels"].items() if isinstance(state.get("idle_cancels"), dict) else ())
            if isinstance(v, dict) and set(v) == set(BEGUN)
        },
        "io_recorded": {k: v for k, v in recorded.items() if notices.told_at(recorded, k) is not None},
        "idle": {
            k: v
            for k, v in (idle.items() if isinstance(idle, dict) else ())
            if isinstance(v, dict) and isinstance(v.get("since"), number) and not isinstance(v["since"], bool)
        },
        "users": {
            k: v
            for k, v in (users.items() if isinstance(users, dict) else ())
            if isinstance(v, dict) and isinstance(v.get("checked"), number) and isinstance(v.get("id"), str)
        },
    }


def report_once():
    ap = argparse.ArgumentParser(prog=SENDER, description=__doc__.splitlines()[0])
    ap.add_argument("--config", default=CONFIG)
    ap.add_argument("--dry-run", action="store_true", help="print instead of posting")
    ap.add_argument(
        "--to",
        metavar="CHANNEL_OR_MEMBER",
        help="post a preview there instead; notifies, cancels and records nothing",
    )
    other = ap.add_mutually_exclusive_group()
    other.add_argument("--weekly", action="store_true", help="post the weekly per-person summary instead")
    other.add_argument("--monthly", action="store_true", help="post the last month's GPU usage instead")
    other.add_argument("--disk", action="store_true", help="post the daily disk usage report instead")
    other.add_argument("--io", action="store_true", help="tell who drives an NFS export's load instead")
    other.add_argument(
        "--fs", action="store_true", help="end what holds a shared filesystem instead (or say what it would)"
    )
    other.add_argument("--ssh", action="store_true", help="tell who opens too many new SSH sessions instead")
    other.add_argument(
        "--bill", action="store_true", help="mail the usage bill of the last period that ended instead"
    )
    other.add_argument(
        "--alerts",
        action="store_true",
        help="tell the people the firing alerts name as the ones to act instead",
    )
    ap.add_argument("--force", action="store_true", help="with --bill: mail it even if that period was sent")
    ap.add_argument(
        "--settle",
        metavar="PERIOD",
        help="with --bill: note the bill of PERIOD (YYYYMMDD_YYYYMMDD), whose sending no run saw to its "
        "end, as sent, a recipient having it; nothing is mailed",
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
    if args.force and not args.bill:
        ap.error("--force goes with --bill")
    if args.settle is not None and (not args.bill or args.force or args.dry_run):
        ap.error("--settle goes with --bill alone")
    if args.bill and (args.to or args.at is not None):
        ap.error("--bill takes --dry-run, --force and --settle alone")
    if args.bill and not cfg["bill"]:
        ap.error("this cluster mails no usage bill (bill in the config, slurm_usage_report_bill_recipients)")
    if args.to and MEMBER.fullmatch(args.to) and not notices.tells(notify_of(cfg)):
        ap.error(
            "this cluster tells no one (notify_medium none): --to previews in a channel, not to a person"
        )
    posts = bool(cfg["channel"])
    if stands_by(cfg, args):
        # Another host posts the site's messages now; this one still acts on its own jobs.
        if args.weekly or args.monthly:
            succeeded(cfg, args, "weekly" if args.weekly else "monthly")
            return
        cfg["channel"], posts = "", False
    if not made(cfg) and (args.ssh or ((args.io or args.alerts) and args.to)):
        ap.error("this cluster tells no one (notify_medium none) and keeps no record of it "
                 "(dm_log_channel): --ssh, --alerts and a preview of --io only make a person's notice")  # fmt: skip
    if args.monthly and not posts and not args.to:
        ap.error("this cluster has no status channel (channel): --monthly only reports")
    if not made(cfg) and not posts and (args.weekly or args.disk or args.to):
        ap.error("this cluster makes no person's notice (notify_medium none, no dm_log_channel) and has no "
                 "status channel (channel): --weekly, --disk and --to only report")  # fmt: skip
    # The window of each person's actions moves on every run, an action or none.
    ledger = actions.ledger_of(cfg)
    if ledger is not None and not (args.dry_run or args.to):
        try:
            ledger.publish(time.time())
        except OSError as e:
            print(f"slurm-usage-report: the actions kept for each person: {e}", file=sys.stderr)
    for name, run_ in (
        ("weekly", weekly),
        ("monthly", monthly),
        ("disk", disk),
        ("io", io),
        ("fs", fs),
        ("ssh", ssh),
        ("alerts", alerts),
        ("bill", bill),
    ):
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
    site = bool(cfg["sources"])  # the status messages are the site's (record_site_day)
    report["hours"] = day_hours(cfg, dates.day(now), now) if (posts or args.to) and not site else None
    # While every job idle now has its clock in the state, nothing more is asked.
    new = any(now - state["idle"].get(j["id"], {}).get("seen", 0) > window for j in report["idle"])
    reach = idle_reach(cfg) if new else window
    held = idle_for(report["idle"], prom, window, cfg["idle_util_threshold"], reach)
    track_idle(report["idle"], state["idle"], now, window, held)
    failures = []
    # The states of other runs: one refused (files.Damaged) or unread fails this run at its end,
    # and holds no cancel back.
    try:
        hot = io_recent(cfg, now - 3600)
    except OSError as e:
        hot = []
        failures.append(f"the hour's heavy disks: {e}")
    if preview:  # a preview notifies, cancels and records nothing
        channel = preview_channel(slack, args.to) or cfg["channel"]
        if channel and site:
            missing = []
            rows = site_hours(cfg, *day_window(dates.day(now), now), missing)
            figures = site_figures(cfg, missing)
            post_thread(
                slack,
                channel,
                site_card(rows, figures, missing, now),
                site_thread(cfg, rows, figures, missing),
            )
        elif channel:
            ts = slack.post(channel, *status_card(report, cfg), cls="report")
            for text, blocks in hour_record(report, cfg, hot=hot):
                slack.post(channel, text, blocks, thread_ts=ts)
        else:  # no status message to show: what the run would do
            for j in report["idle"]:
                if idle_cancel_due(j, cfg, now):
                    print(f"would cancel {j['label']} of {j['user']} (gpu-idle)")
        if failures:
            raise RuntimeError("; ".join(failures))
        return
    # From here the state is saved whatever fails: when each job turned idle, so a
    # failure does not restart its clock.

    def save():
        write_atomic(cfg["state_file"], json.dumps(state), mode=0o600)

    try:
        cancelled = act(report, cfg, slack, state["users"], now, failures, state["idle_cancels"], save)
        try:
            cancelled += rule_cancelled(cfg, state["io_recorded"])
        except OSError as e:
            failures.append(f"what the other rules cancelled: {e}")
        if posts and site:
            try:
                record_site_day(slack, cfg, state, now)
                complete(slack, cfg, args, state, now, failures)
            except (RuntimeError, OSError) as e:
                failures.append(f"the site's day message: {e}")
        elif posts:
            record_day(slack, cfg, state, report, cancelled, hot, failures)
    finally:
        save()
    if failures:
        raise RuntimeError("; ".join(failures))
    if slack.counts is not None:  # the hourly run came through: SlackDmSenderStale reads it
        slack.counts.ran(now)
    succeeded(cfg, args, "hourly")


def bill(cfg, args):
    """The usage bill (cluster_tools.usage_bill), mailed once per period."""
    if args.settle is not None:
        usage_bill.settle(cfg["bill"], args.settle)
        return
    usage_bill.run(cfg["bill"], dry_run=args.dry_run, force=args.force, host=os.uname().nodename)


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
    for user in sorted(set(weeks) | set(seen)):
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
# title, a name (a title carries no count), and the weeks as its first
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
        running = [f"`{escape(j['label'])}` ({cards.counted(len(j['gpus']), 'GPU', 'GPUs')})"
                   for j in jobs if j["user"] == u]  # fmt: skip
        lines.append(
            f"  - running now: {len(running)} job{'' if len(running) == 1 else 's'}"
            if running
            else "  - running now: no jobs"
        )
        lines += [f"    - {r}" for r in running]
    steps = [
        "- Send them these numbers and ask what the jobs wait for.",
        "- See with `sq` and the dashboard whether the GPUs are held while the work runs on the CPU or waits "
        "for input. Suggest a job of its own for each stage (`--dependency`), or fewer GPUs.",
        "- If it goes on, agree on a limit with them or cancel the jobs that leave GPUs idle.",
    ]
    since = (
        f"{weeks_running}, each with over {cfg['repeat_idle_gpu_hours']:g} idle GPU-hours and "
        f"{cfg['repeat_idle_share']:.0%} of the hours held"
    )
    blocks = [cards.title(REPEATERS_TITLE), *rich.blocks(since), *cards.part("People", "\n".join(lines)),
              *cards.part("To do", "\n".join(steps))]  # fmt: skip
    return head, blocks


def week_message(slack, cfg, args, now):
    """The status message of the week that ended at NOW, one a day it was run
    (post_period); its rows."""
    missing = []
    if cfg["sources"]:
        rows = site_hours(cfg, *last_week(now), missing, PERIOD_TIMEOUT)
    else:
        prom = Prometheus(cfg["prometheus_url"], timeout=PERIOD_TIMEOUT)
        rows = collect_week(prom, cfg["idle_util_threshold"], now=now)
    if cfg["channel"] or args.to:
        card = render_week(rows, cfg["idle_util_threshold"], now=now)
        post_period(slack, cfg, args, f"{WEEK_KEY} {dates.day(now)}", card, rows, missing)
    return rows


def month_message(slack, cfg, args, start, end):
    """The status message of the calendar month from START to END (post_period)."""
    missing = []
    if cfg["sources"]:
        rows = site_hours(cfg, start, end, missing, PERIOD_TIMEOUT)
    else:
        prom = Prometheus(cfg["prometheus_url"], timeout=PERIOD_TIMEOUT)
        rows = collect_hours(prom, cfg["idle_util_threshold"], start, end)
    card = render_month(rows, cfg["idle_util_threshold"], start)
    post_period(slack, cfg, args, f"{MONTH_KEY} {dates.day(start)}", card, rows, missing)


def weekly(cfg, args):
    """The weekly summary, and the administrators' notice of heavy idlers. Touches no
    job; a preview posts both to --to and records nothing. Its own state file (the weeks),
    so it never races the hourly report's."""
    slack = client(cfg, args)
    now = time.time()
    rows = week_message(slack, cfg, args, now)
    preview = args.dry_run or bool(args.to)
    path, state = side_state(cfg, "weekly.json")
    weeks = state.get("weeks", {})
    remember_week(weeks, per_person(rows), now)
    heavy = repeaters(weeks, cfg)
    if heavy and (cfg["admin_channel"] or args.to):
        text, blocks = mentioning(
            cfg["admin_mention"],
            *render_repeaters(heavy, weeks, parse_jobs(load("jobs_detail"), now)[0], cfg),
        )
        week = dates.week(now)
        to_channel(slack, args.to, cfg["admin_channel"], text, blocks, cls="action",
                   key=f"repeaters {week} {','.join(heavy)}")  # fmt: skip
    if not preview:
        write_atomic(path, json.dumps({"weeks": weeks}), mode=0o600)


def monthly(cfg, args):
    """The last calendar month's GPU status message (render_month), posted on the first of
    the next. Touches no job and keeps no state: a run again draws the same message."""
    month_message(client(cfg, args), cfg, args, *last_month())


# How long a week's or a month's query may take: Prometheus ends every query at its own
# bound (prometheus_query_timeout, 1m) and says so, a little before this.
PERIOD_TIMEOUT = 70


def pin_reports(slack, cfg, kept):
    """The newest of each report (cards.PINNED_REPORTS) pinned in the status channel, where
    the one just KEPT (keep()'s record) stands, nothing
    older, none of a report this cluster does not run (cluster_tools.slack.pin_newest): after
    every report, so whatever went wrong with a pin the next run puts right."""
    runs = cfg.get("reports")
    kinds = {key: runs is None or run_ in runs
             for key, run_ in (REPORT_KEYS[r] for r in cards.PINNED_REPORTS)}  # fmt: skip
    titles = {REPORT_KEYS[r][0]: cards.status_titles(r) for r in cards.PINNED_REPORTS}
    pin_newest(slack, kept["channel"], kinds, time.time() - PIN_LOOKBACK, titles)


def post_period(slack, cfg, args, key, card, rows, missing):
    """Keep a week's or a month's CARD (text, blocks) in the status channel as KEY, or post
    it to --to; in a site with each source's page in its thread, and the sources that did
    not answer named (and drawn again: complete)."""
    text, blocks = card
    card = (text, blocks + missing_part(missing))
    thread = site_thread(cfg, rows, missing=missing) if cfg["sources"] else []
    if args.dry_run or args.to:
        post_thread(slack, preview_channel(slack, args.to) or cfg["channel"], card, thread)
    else:
        kept = keep(slack, cfg["channel"], key, card, thread, about={"lacks": site_usage.silent(missing)})
        pin_reports(slack, cfg, kept)


def side_state(cfg, name):
    """(path, {key: dict}) of a run's own state file beside the hourly one's (weekly.json,
    disk.json), so runs on different timers never race over one file; a missing file, or a
    damaged entry, is a fresh start for what it held, and a file that cannot be read or is no
    state is refused, as the hourly one's (load_state)."""
    path = os.path.join(os.path.dirname(cfg["state_file"]), name)
    state = read_state(path, SENDER, refuse=True) or {}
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


def site_disks(cfg, at):
    """(card, thread, about) of the site's storage message as of AT (cluster_tools.site_usage
    disk_message), ABOUT what keep() records of it: the servers it lacks, and AT, which
    cluster_bot.restyle draws it again as of."""
    missing = []
    disks = site_usage.collect_disks(cfg["sources"], cfg["disk_mounts"], missing, at)
    people = site_usage.collect_people(cfg["sources"], disks, set(cfg["people"]), missing, at)
    card, thread = site_usage.disk_message(at, cfg["sources"], disks, people, missing)
    return card, thread, {"lacks": site_usage.silent(missing), "at": int(at)}


def site_disk(slack, cfg, at):
    """The site's storage message of AT's day drawn as of AT, in place (keep_disk)."""
    keep_disk(slack, cfg, at, *site_disks(cfg, at))


def keep_disk(slack, cfg, now, card, thread, about):
    """NOW's day's one storage card, kept as DISK_KEY and its date (cluster_tools.slack.keep):
    a second run that day draws it again in place, the one posted before the key (its
    fallback, its title of then or now and the day) taken over; today's pinned, the earlier
    days' not."""
    stamp = dates.day(now)
    kept = keep(slack, cfg["channel"], f"{DISK_KEY} {stamp}", card, thread, about=about,
                legacy=lambda m: (m.get("text") or "").startswith(
                    tuple(f"{t} {stamp}" for t in cards.status_titles("disk"))))  # fmt: skip
    pin_reports(slack, cfg, kept)


def disk(cfg, args):
    """The daily disk usage report: the card names everyone past a level, as text
    (decision 12), and nobody is sent a DM of it: a hard limit is told within minutes
    by the 5-minute run (disk_notices), how full a filesystem is never. The scratch cleanup's notices go from here (purge_notices).
    A preview posts to --to and sends and records nothing;
    one failed DM does not stop the others, and the run fails at the end naming them.
    With --at (ARGS.at), the report of that time's day as Prometheus held it then: posted
    as that day's own message (its key and date), told to no one, recorded nowhere, and
    pinned only when that day is today: each day's report is a message of its own, kept,
    so one deleted is drawn again from the same numbers."""
    again = getattr(args, "at", None) is not None
    now = args.at if again else time.time()
    data = disk_report.collect(Prometheus(cfg["prometheus_url"]), now, quiet=True)
    slack = client(cfg, args)
    preview = args.dry_run or bool(args.to)
    quiet = preview or again or not made(cfg)  # nothing told or recorded
    path, state = side_state(cfg, "disk.json")
    cache = state.get("users", {})
    failures = []
    # The scratch cleanup's notices first, whatever the disk card has: the cleanup waits
    # on their record, which no quota counted (or a card that fails) may hold back.
    if made(cfg) and not again:  # the scratch cleanup's notices are of now, not of that day
        failures += purge_notices(cfg, slack, cache, state, now, preview,
                                  lambda: write_disk_state(path, cache, state))  # fmt: skip
    about = {}
    if cfg["sources"]:  # a site's: every own source's disks, each server's in the thread
        card, thread, about = site_disks(cfg, now)
    elif data is None:
        print("slurm-usage-report: no disk usage is counted anywhere (roles/disk_quota); nothing to post")
        if not quiet:
            write_disk_state(path, cache, state)
        if failures:
            raise RuntimeError("; ".join(failures))
        return
    else:
        card, thread = disk_report.render(data, people=set(cfg["people"]), stale_days=cfg["stale_days"])
    if preview:
        post_thread(slack, preview_channel(slack, args.to) or cfg["channel"], card, thread)
    elif cfg["channel"]:
        try:
            keep_disk(slack, cfg, now, card, thread, about)
        except (RuntimeError, OSError) as e:
            failures.append(f"posting the disk report: {e}")
    if not quiet:
        write_disk_state(path, cache, state)
    if failures:
        raise RuntimeError("; ".join(failures))


def write_disk_state(path, cache, state):
    """The daily disk run's state: the member IDs looked up and the scratch cleanup's
    notice record (purge_notices)."""
    record = {"users": cache, "purge_told": state.get("purge_told", {}),
              "purge_missed": state.get("purge_missed", {})}  # fmt: skip
    write_atomic(path, json.dumps(record), mode=0o600)


def disk_due(cfg, now):
    """The disk hard limits due a DM this run, for the 5-minute run (alerts): (the
    record's path, the record, {login: [(rule, key, text)]}), or None when no disk usage is
    counted. Each person at an enforced limit, and each owner of a project at one
    (disk_report.told_of), is told when it starts and again only after it cleared
    (cluster_tools.notices STATE): the quota metrics come every 15 minutes, so a limit
    is told within minutes of its first refused write, not at the next morning's card. A
    warn level and a limit only announced get none. The record is a
    file of its own (disk-notices.json); with none yet, the daily run's record of before
    (disk.json told) is taken over, so nobody is told again for the move."""
    data = disk_report.collect(Prometheus(cfg["prometheus_url"]), now)
    if data is None:
        return None
    path, state = side_state(cfg, "disk-notices.json")
    told = state.get("told")
    if told is None:
        told = side_state(cfg, "disk.json")[1].get("told", {})
    rows = [r for r in disk_report.over_warn(data) if disk_report.told_of(r, disk_report.row_key(r))]
    owned = [
        r for r in disk_report.projects_owned(data) if disk_report.told_of(r, disk_report.project_key(r))
    ]
    keys = set(notices.due([disk_report.row_key(r) for r in rows] + [disk_report.project_key(r) for r in owned],
                           told, now))  # fmt: skip
    by_user = {}
    for row in rows:
        if disk_report.row_key(row) in keys:
            by_user.setdefault(row[2], []).append(
                ("disk", disk_report.row_key(row), disk_report.dm_text(row, cfg["holds_on"]))
            )
    for row in owned:
        if disk_report.project_key(row) in keys:
            by_user.setdefault(row[5], []).append(
                ("disk", disk_report.project_key(row), disk_report.project_dm_text(row, data))
            )
    return path, told, by_user


def purged_due(cfg, now):
    """The scratch cleanup's removals due a DM this run, for the 5-minute run (alerts):
    (the record's path, the record, {login: [(rule, key, text)]}). Each run of the cleanup
    that removed someone's files is told to them once, how many, how much and the
    largest (a DM of what was done), read from what the run exports
    (disk_report.collect_removed), with the units it removed from the cleanup host's
    own record of that run (removed_parts). The record is purged.json; a key is forgotten
    disk_report.PURGE_FORGET after it was told."""
    done = disk_report.collect_removed(Prometheus(cfg["prometheus_url"]))
    path, state = side_state(cfg, "purged.json")
    told = state.get("told", {})
    entries = {disk_report.removed_key(k, e): (k, e) for k, e in done.items()}
    keys = notices.due(sorted(entries), told, now, clear=disk_report.PURGE_FORGET, seen=False)
    by_user, records = {}, {}
    for key_ in keys:
        k, entry = entries[key_]
        parts = removed_parts(cfg, records, k, entry)
        by_user.setdefault(k[1], []).append(
            ("scratch-purge", key_, disk_report.removed_dm_text({**entry, "parts": parts}))
        )
    return path, told, by_user


def removed_parts(cfg, records, k, entry):
    """The units the cleanup run of ENTRY (collect_removed, K its (host, user)) removed of
    its person, from the host's record (scratch_space.removed_record, read once a run
    into RECORDS), or None: no record configured, or one that cannot be read or is of
    another run, said in the journal for the administrators. The DM goes either way,
    without the units then."""
    where = cfg.get("scratch_removed") or {}
    if not where:
        return None
    host, user = k
    if host not in records:
        try:
            records[host] = scratch_space.removed_record(where, host)
        except (OSError, ValueError) as e:
            records[host] = None
            journal(f"the scratch cleanup's record on {host} could not be read ({e}): its DMs name no unit")
    if records[host] is None:
        return None
    parts = scratch_space.removed_units(records[host], user, entry["at"])
    if parts is None:
        journal(f"the scratch cleanup's record on {host} is not of its run at {int(entry['at'])}"
                f" (it holds {records[host].get('at')}): the DM to {user} names no unit")  # fmt: skip
    return parts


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


def source_label(source):
    """What SOURCE (io_report.targets) is called in a record: a job's id, a process's name."""
    return source["job"] if "job" in source else f"process {source['comm']}"


def io(cfg, args):
    """The I/O rule: its cancel and the DM after it (by person and
    added-up time 2026-12-04; no DM before the cancel). Each person who
    holds a measured export now (cluster_tools.io_report: their jobs on every node and
    their logins together at the share Prometheus judges by or more of the disk while its
    clients are slow) is tracked; the run that finds they held it io_cancel_after_hours
    within the last io_cancel_window_hours, added up, cancels the jobs that take them under
    the share (io_report.targets; cluster_tools.ladder) and tells them by DM after. Their
    login processes on this node are sources like their jobs (name_logins: named by
    process where io_login_host says which node this is) and are ended the same way
    (io_cancel; a rule that only told people who load the disk from a
    login taught them to). What of a login no process is named for is never cancelled.
    The people who held it io_minutes or more, with their shares, and each disk busy past
    io_busy with nobody holding it, are recorded (io.json "recent", RECENT_HOURS) for the
    hour's line in the status channel's day message (record_day), the cancelled jobs for
    the hour's record (rule_cancelled): public records by name, nothing in the
    administrators' channel (decision 12). A preview posts to --to what the cancels due
    now would tell, cancels and records nothing; one failed DM does not stop the others,
    and the run fails at the end naming them."""
    now = time.time()
    if not cfg["io_mounts"]:
        return
    window = cfg["io_cancel_window_hours"] * 3600
    after = cfg["io_cancel_after_hours"] * 3600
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
    people = io_report.heavy(report, cfg["io_minutes"] * 60)
    slack = client(cfg, args)
    preview, failures = args.dry_run or bool(args.to), []
    path, state = side_state(cfg, "io.json")
    cache = state.get("users", {})
    holders, cancelled = state.get("holders", {}), state.get("cancelled", {})
    procs = state.get("procs") if isinstance(state.get("procs"), dict) else {}
    for jid in [k for k, v in cancelled.items() if now - v.get("t", 0) >= RECENT_HOURS * 3600]:
        del cancelled[jid]
    begun = begun_of(state)
    kept = {"users": cache, "recent": state.get("recent", {}), "holders": holders, "cancelled": cancelled,
            "begun": begun, "procs": procs, "would": state.get("would", {}),
            "would_day": state.get("would_day", {})}  # fmt: skip

    def save():
        write_atomic(path, json.dumps(kept), mode=0o600)

    # What a run that was killed cancelled is told now, and in the hour's record.
    late = {} if preview else left_over(begun, now, failures)
    for key, r in late.items():
        cancelled[key] = {"t": int(r["t"]), "user": r["user"], "label": r["label"]}
    now_held = {io_report.user_key(p): p for p in report["people"] if p["now"]}
    # Everyone who held a mount within the window, not only now: the state comes and
    # goes, and a holder first sampled in the run of their cancel would have no figure in it.
    name_logins({io_report.user_key(p): p for p in report["people"] if p["now"] or p["held"] > 0},
                cfg["io_login_host"], procs)  # fmt: skip
    records = ladder.track(now_held, holders, now, forget=window, stale=window,
                           held={k: p["held"] for k, p in now_held.items()})  # fmt: skip
    # Each holder's jobs the cancel would take (none while it is off). A job that ended
    # by itself is no target: the mean still holds its I/O for a while, and a cancel of
    # it would say the rule ended what had gone already. While Slurm does not say which
    # jobs run, nothing is cancelled.
    ended, cancels = set(), after > 0
    if cancels and now_held:
        try:
            running = set(
                run("squeue", "--all", "--noheader", "--states=RUNNING,SUSPENDED", "--format=%A").split()
            )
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
    # The jobs the estimate alone would take are neither named nor cancelled; the
    # administrators are told by Prometheus (IoCancelUnproven) and the journal names them.
    for key, passed in unproven.items():
        if passed:
            print(f"usage-report: {now_held[key]['user']}'s jobs {', '.join(j['job'] for j in passed)} are not cancelled: "
                  "their part of nodes shared with others is an estimate their own fetches do not bear out",
                  file=sys.stderr)  # fmt: skip
    # A login process the cancel would take but whose part rests on a figure not read is
    # neither named nor ended, and the run says so (the unit's failure is alerted).
    if enforcement.acts(cfg["io_end_processes"]):
        for key, passed in unmeasured.items():
            for p in passed:
                failures.append(f"{now_held[key]['user']}'s process {p['pid']} ({p['comm']}) on {p['hosts'][0]} "
                                "is not ended: its I/O was not measured (a /proc/<pid>/io or the user slice's io.stat unread)")  # fmt: skip

    def slow(item):
        return report["mounts"][item["mount"]]["slow"]

    def mode_of(source):
        """The site's mode for the cancel of SOURCE's kind (a job's, a login process's)."""
        return cfg["io_cancel_jobs" if "job" in source else "io_end_processes"]

    def enforced(source):
        return enforcement.acts(mode_of(source))

    due = {k for k, r in records.items() if jobs[k] and ladder.cancel_due(r, now, after)}
    if args.to:
        # What each cancel due now would tell its person; nothing is cancelled.
        for key in sorted(due):
            item, real = now_held[key], [j for j in jobs[key] if enforced(j)]
            if real:
                said = io_report.cancelled_text(item, real, share, slow(item), window, after)
                to_channel(slack, args.to, "", said, cls="report")
        return
    going = set() if preview else due
    would = kept["would"]
    cancels = {}  # {user: [(the cancelled_text of each export, the keys of what went)]}
    for key, r in late.items():
        cancels.setdefault(r["user"], []).append((r["said"], [key]))
    for key in sorted(going):
        item = now_held[key]
        # On report only: worked out, recorded once for the administrators' day list,
        # and nothing done; nobody is sent a DM of it.
        for j in jobs[key]:
            if not enforced(j) and io_report.source_id(j) not in would:
                would[io_report.source_id(j)] = {
                    "t": int(now), "user": item["user"], "mount": item["mount"], "share": round(j["share"], 4),
                    "what": f"job {j['job']}" if "job" in j else f"process {j['comm']} (PID {j['pid']}) on {j['hosts'][0]}",
                }  # fmt: skip
                journal(f"would have cancelled {would[io_report.source_id(j)]['what']} of {item['user']} "
                        f"(io-heavy, on report only): {io_report.percent(j['share'])} of {item['mount']}")  # fmt: skip
        gone = []
        for j in filter(enforced, jobs[key]):
            one = io_report.source_id(j)
            begun[one] = {
                "t": int(now), "user": item["user"], "rule": "io-heavy", "label": source_label(j),
                "said": io_report.cancelled_text(item, [j], share, slow(item), window, after),
                **({} if "job" in j else {"process": True}),
            }  # fmt: skip
            save()
            done = io_cancel(j, item, failures, mode_of(j))
            if done:
                begun[one]["went"] = True
                gone.append(j)
            elif done is False:
                del begun[one]
            save()
        if not gone:
            continue
        del holders[key]
        for j in gone:
            cancelled[io_report.source_id(j)] = {
                "t": int(now),
                "user": item["user"],
                "label": source_label(j),
            }
            what = f"job {j['job']}" if "job" in j else f"process {j['comm']} (PID {j['pid']})"
            journal(f"cancelled {what} of {item['user']} (io-heavy): {io_report.percent(j['share'])} of "
                    f"{item['mount']}, held {span(item['held'])}")  # fmt: skip
        said = io_report.cancelled_text(item, gone, share, slow(item), window, after)
        cancels.setdefault(item["user"], []).append((said, [io_report.source_id(j) for j in gone]))
    if cancels and (not made(cfg) or not slack.token):  # the journal and the job's mark are the record
        for key in [k for k, r in begun.items() if r.get("went")]:
            del begun[key]
        save()
        cancels = {}
    for user, got in cancels.items():  # one DM per person per run: every export's cancels
        try:
            member = slack_id(user, cfg, slack, cache)
            telling(begun, [k for _, keys in got for k in keys], save)
            slack.dm(member, *cards.notice("io-heavy", "\n".join(said for said, _ in got)), kind="io-cancelled",
                     login=user, events=[("io-heavy", k) for _, keys in got for k in keys])  # fmt: skip
        except NotDelivered:
            pass  # not linked: counted for SlackDmUnlinked
        except (RuntimeError, OSError) as e:
            failures.append(f"telling {user} of the cancel: {e}")
        telling(begun, [k for _, keys in got for k in keys], save)
    recent = {k: v for k, v in (state.get("recent") or {}).items()
              if isinstance(v, dict) and now - v.get("t", 0) < RECENT_HOURS * 3600}  # fmt: skip
    for item in people:
        recent[io_report.user_key(item)] = {"t": int(now), "mount": item["mount"],
                                            "said": io_said(item["user"], item["share"])}  # fmt: skip
    for disk in io_report.saturated(report, cfg["io_busy"], people):
        recent[f"busy {disk['mount']}"] = {"t": int(now), "mount": disk["mount"],
                                           "said": io_said("", disk["busy"])}  # fmt: skip
    # The day's list of what a cancel on report only would have done, to the
    # administrators once a day: the day before's, at the first run of a new day. Theirs
    # whoever people are told by: on a cluster that tells no one too, where a bot token
    # and the channel are set (each was said in the journal as it was recorded).
    today = dates.day(now)
    said_day = (state.get("would_day") or {}).get("day") or today  # a dict: side_state keeps only those
    if not preview and said_day != today:
        said = io_would_text(would, said_day)
        if said and cfg["admin_channel"] and (notices.tells(notify) or slack.token):
            try:
                slack.post(cfg["admin_channel"], *said, cls="report")
            except (RuntimeError, OSError) as e:
                failures.append(f"posting the day's list of cancels on report only: {e}")
                today = said_day  # the next run tries again
        if today != said_day:
            would = {k: v for k, v in would.items() if isinstance(v, dict) and io_day(v) >= today}
    if not preview:
        kept.update(recent=recent, would=would, would_day={"day": today})
        save()
    if failures:
        raise RuntimeError("; ".join(failures))


def fs(cfg, args):
    """The filesystem rule (cluster_tools.fs_rule): end each source Prometheus judged to
    hold a filesystem fs_minutes in a row, by its kind's mode, and say each in the
    journal. A preview (--dry-run, --to) prints what it would end and records nothing.
    Its own state (fs.json) keeps each source acted on, so one is not acted on twice."""
    if cfg["fs_cancel_jobs"] == cfg["fs_end_processes"] == enforcement.OFF:
        return
    preview = args.dry_run or bool(args.to)
    path, state = side_state(cfg, "fs.json")
    lines, failures = fs_rule.act(cfg, Prometheus(cfg["prometheus_url"]), state, time.time(), run,
                                  here=cfg["io_login_host"], preview=preview)  # fmt: skip
    for line in lines:
        if preview:
            print(line)
        else:
            journal(line)
    if not preview:
        write_atomic(path, json.dumps(state), mode=0o600)
    if failures:
        raise RuntimeError("; ".join(failures))


def io_day(entry):
    return dates.day(entry.get("t", 0))


def io_would_text(would, day):
    """The administrators' list of DAY: what the I/O rule would have cancelled or ended
    with its cancel of that kind on (WOULD: io.json's record), as (text, blocks); None for
    nothing."""
    rows = sorted((v["t"], v["user"], v["what"], v["mount"], v["share"]) for v in would.values()
                  if isinstance(v, dict) and io_day(v) == day)  # fmt: skip
    if not rows:
        return None
    listed = [f"- {dates.moment(t, t)} {escape(user)}: {escape(what)}, {io_report.percent(share)} of `{mount}`"
              for t, user, what, mount, share in rows]  # fmt: skip
    return cards.call(
        "info",
        f"Heavy I/O on {day}, nothing cancelled",
        effect="The shared storage was slow for everybody while it lasted. The I/O rule only reports here.",
        now="\n" + "\n".join(listed),
        todo="Ask these people to spread their I/O, or let the rule act.",
    )


def rule_cancelled(cfg, recorded):
    """The jobs the rules of the other runs cancelled (the I/O rule's io.json, the GPU
    counts' alerts.json: "cancelled") that no hourly record has named yet (RECORDED:
    {job: when}, the hourly state's, updated), as the hour's cancelled jobs:
    [{user, label, gpus}]. A QUIET rule's (person_alerts: a job that never ran) is in the
    administrators' record of notices alone."""
    cancelled = {}
    for name in ("io.json", "alerts.json"):
        cancelled.update(side_state(cfg, name)[1].get("cancelled", {}))
    for jid in [k for k in recorded if k not in cancelled]:
        del recorded[jid]
    out = []
    for jid, item in sorted(cancelled.items()):
        if isinstance(item, dict) and item.get("rule") in person_alerts.QUIET:
            continue
        if jid not in recorded and isinstance(item, dict) and item.get("user"):
            recorded[jid] = item.get("t", 0)
            out.append({"user": item["user"], "label": item.get("label", jid), "gpus": []})
    return out


def ssh_text(host, n, refuse, window, until):
    """The DM of a person whose new logins are refused until UNTIL: the login node
    first, then the facts (ssh_rate.refused_text)."""
    return f"`{host}` {ssh_rate.refused_text(window, max(n, refuse), refuse, until)}"


def ssh(cfg, args):
    """The SSH rate notices (cluster_tools.ssh_rate's metrics, from every login node): a
    refusal, a DM when it starts, one per person for every login node at once, and again
    only once no block of theirs was seen for notices.CLEARED (someone cycling through
    blocks all day was told each one). The warning level gets none (no notice ahead). Nothing goes to the
    administrators' channel: each notice is in their log. A preview prints to --to and
    records nothing; one failed DM does not stop the others, and the run fails naming
    them."""
    if not cfg["ssh_rate"]:
        return
    from .disk_report import series

    prom = Prometheus(cfg["prometheus_url"])
    now = time.time()
    counts = series(prom, "ssh_rate_new_sessions", ("user",))
    refuse = {k[0]: v for k, v in series(prom, "ssh_rate_refuse_sessions", ()).items()}
    window = {k[0]: v for k, v in series(prom, "ssh_rate_window_seconds", ()).items()}
    starts = series(prom, "ssh_rate_block_start_seconds", ("user",))
    untils = series(prom, "ssh_rate_blocked_until_seconds", ("user",))
    blocked = [
        (host, user, int(start))
        for (host, user), start in sorted(starts.items(), key=lambda r: (order.host(r[0][0]), r[0][1]))
    ]
    slack = client(cfg, args)
    path, state = side_state(cfg, "ssh.json")
    cache, told = state.get("users", {}), state.get("told", {})
    # A record of a warning (before 2026-12-14) has no notice any more: forgotten.
    told = {k: v for k, v in told.items() if not k.startswith("ssh warn ")}
    block_keys = [f"ssh block {h} {u}" for h, u, _ in blocked]
    due = set(notices.due(block_keys, told, now))
    texts = []
    for (host, user, start), k in zip(blocked, block_keys):
        until = dates.moment(untils.get((host, user), start), now)
        n = int(counts.get((host, user), 0))
        texts.append(
            (k, user, ssh_text(host, n, int(refuse.get(host, 0)), int(window.get(host, 0) // 60), until))
        )
    if args.to:
        for _, _, text in texts:
            to_channel(slack, args.to, "", text, cls="report")
        return
    failures = []
    preview = args.dry_run

    def save():
        write_atomic(path, json.dumps({"users": cache, "told": told}), mode=0o600)

    by_user = {}
    for k, user, text in texts:
        if k in due and not preview:
            by_user.setdefault(user, []).append((k, text))
    for user, got in by_user.items():  # one DM per person per run
        try:
            member = slack_id(user, cfg, slack, cache)
            slack.dm(member, *cards.notice("ssh-rate", "\n".join(t for _, t in got)), kind="ssh", login=user,
                     events=[("ssh-rate", k) for k, _ in got])  # fmt: skip
            for k, _ in got:
                told[k] = int(now)
            save()  # as each is told, so a run that ends here tells nobody again
        except NotDelivered:
            pass  # not linked: counted for SlackDmUnlinked, not told
        except (RuntimeError, OSError) as e:
            failures.append(f"notifying {user}: {e}")
    if not preview:
        save()
    if failures:
        raise RuntimeError("; ".join(failures))


# The rules whose alert names a job that is cancelled (cluster_tools.ladder) where the
# rule is on enforce, each by its config key: a job outside the GPU counts per node, a
# job Slurm judged never to run.
JOB_CANCELS = {"gpu-per-node": "gpu_per_node", "unrunnable-job": "unrunnable"}


# A job Slurm judged never to run is judged anew before it is cancelled (slurm.judge_again):
# a slurm.conf wrong for a moment leaves a good job so for good, since Slurm looks at none of
# them again. The run ASKED_FOR seconds or more after it asked cancels the job if Slurm
# found the same again; past ASKED_UNTIL (the runs between were held back) it asks once more.
ASKED_FOR, ASKED_UNTIL = 600, 7200
# How long after slurmctld started no job is cancelled by what an alert says of it.
STARTED = 3600
REJUDGED = "slurm_usage_report_jobs_rejudged_total"


def held_back(now):
    """Why no job is cancelled now by what an alert says of it, or "": slurmctld started less
    than STARTED seconds ago, or a reservation of every node, or one of maintenance over more
    than one (the diagnosis of idle nodes holds them one by one), is on. What cannot be read
    holds back too."""
    try:
        start = re.search(r"^BOOT_TIME\s*=\s*(\S+)", run("scontrol", "show", "config"), re.M)
        booted = datetime.fromisoformat(start[1]).timestamp() if start else None
        reserved = load("reservations")["reservations"]
        nodes = {n["name"] for n in load("nodes")["nodes"]} if reserved else set()
    except (slurm.Error, ValueError) as e:
        return f"Slurm was not read: {e}"
    if booted is None or now - booted < STARTED:
        return "slurmctld started less than an hour ago" if booted else "nobody knows when slurmctld started"
    for r in reserved:
        held = set(slurm.hostnames(r["node_list"]))
        maintenance = "MAINT" in (r.get("flags") or []) and len(held) > 1
        if (num(r["start_time"]) or 0) <= now < (num(r["end_time"]) or now + 1) and (
            maintenance or held >= nodes
        ):
            return f"the reservation {r['name']} is on"
    return ""


def cancel_item(item, cfg, state, now, failures, save, **judged):
    """Cancel the job ITEM (person_alerts.collect) names, JUDGED what ladder.cancel asks of it.
    ITEM as it is told, cancelled and with its rule's level, when it went, and STATE's
    "cancelled" has it; else None. What it says is in STATE's "begun" (left_over) before the
    cancel, written by SAVE, so a run that ends from here on leaves it to the next. A level
    Prometheus does not give is left out: it holds no cancel back and ends no run after one."""
    job, rule, level = item["labels"]["job_id"], item["rule"], None
    try:
        level = person_alerts.limit(rule, Prometheus(cfg["prometheus_url"]))
    except (RuntimeError, OSError, ValueError) as e:
        failures.append(f"the level of {rule}: {e}")
    labels = {**item["labels"], person_alerts.OUTCOME: person_alerts.CANCELLED}
    done = dict(item, labels=labels, limit=level)
    begun = state["begun"]
    begun[job] = {"t": int(now), "user": item["user"], "rule": rule, "label": job,
                  "said": person_alerts.dm_text(done), "key": person_alerts.key(done),
                  "told": person_alerts.told(done)}  # fmt: skip
    save()
    gone = ladder.cancel(job, rule, failures, run, user=item["user"], **judged)
    if gone:
        begun[job]["went"] = True
        state["cancelled"][job] = {"t": int(now), "user": item["user"], "label": job, "rule": rule}
        journal(f"cancelled job {job} of {item['user']} ({rule}) on {item['host']}")
    elif gone is False:
        del begun[job]
    save()
    return done if gone else None


def offered(job, a, record, failures):
    """Whether JOB, the record RECORD, was offered to the next of the partitions left in A's TO,
    which that is taken out of. A partition Slurm refuses it for is passed over."""
    while a.get("to"):
        to = a["to"].pop(0)
        try:
            slurm.offer(record, to, run)
        except slurm.Error as e:
            journal(f"job {job} of {a['user']} was refused in {to}: {e}")
            continue
        journal(f"offered job {job} of {a['user']} to {to}: a change of the cluster left it behind")
        return True
    return False


def left_behind(record, partitions, now):
    """{left, to} of RECORD, a job that can never run: whether it was submitted before
    what places jobs last changed (or nobody knows when that was, where no slurm.conf is
    read), and the PARTITIONS to offer it to (slurm.elsewhere)."""
    if not slurm.of_before(record, policy_since() or now):
        return {}
    policy = site_info().get("submit_policy") or {}
    return {"left": True, "to": slurm.elsewhere(record, partitions, policy)}


def judged_again(cfg, state, partitions, now, failures, save):
    """What became of the jobs of STATE's "asked" ({job: {t, user, host, left, to}}) Slurm was to
    judge anew: the items (person_alerts.collect) of those it found never to run again,
    cancelled now. One LEFT behind by a change of the cluster is first offered to each of the
    partitions TO in turn (slurm.elsewhere), and judged there. One it put back in its queue
    is told nobody and counted (REJUDGED): many at once mean a slurm.conf that was wrong for
    a while."""
    out, back, asked = [], 0, state["asked"]
    for job, a in sorted(asked.items()):
        if now - a["t"] < ASKED_FOR:
            continue
        try:
            record = slurm.named(job, slurm.job_records(job, run))
        except slurm.Error as e:
            failures.append(f"asking what Slurm judged of {job}: {e}")
            if now - a["t"] > ASKED_UNTIL:
                del asked[job]
            continue
        del asked[job]
        if record is None or now - a["t"] > ASKED_UNTIL:
            continue
        if not slurm.job_unrunnable(record, partitions):
            back += "CANCELLED" not in record["job_state"]
            continue
        if offered(job, a, record, failures):
            asked[job] = {**a, "t": int(now)}
            continue
        labels = {"job_id": job, **({person_alerts.LEFT: "yes"} if a.get("left") else {})}
        item = {"rule": "unrunnable-job", "user": a["user"], "host": a["host"], "labels": labels}
        # Right before the scancel it is read again: Slurm's reason still the same.
        judged = {"same": functools.partial(slurm.job_unrunnable, partitions=partitions), "waiting": True}
        out += filter(None, [cancel_item(item, cfg, state, now, failures, save, **judged)])
    if cfg.get("rejudged_textfile") and (back or not os.path.exists(cfg["rejudged_textfile"])):
        try:
            count_in_textfile(cfg["rejudged_textfile"], {prom_key(REJUDGED): back})
        except OSError as e:
            failures.append(f"counting the jobs back in the queue: {e}")
    return out


def cancel_jobs(items, cfg, state, now, failures, save=lambda: None):
    """The rules of JOB_CANCELS on ITEMS (person_alerts.collect), each on its own mode in
    CFG: each job its alert names is cancelled (cluster_tools.ladder) and recorded in
    STATE's "cancelled" ({job: {t, user, label, rule}}); one Slurm judged never to run once
    Slurm, asked to judge it anew (STATE's "asked"), found the same (judged_again). ITEMS as
    they are told: a cancelled job's with that outcome and its rule's level, and without the
    ones of jobs that had ended (their alert stands for a while), were cancelled by an
    earlier run or are being judged anew.

    Nothing is cancelled while held_back() says why. The run that first finds a rule on
    enforce (STATE's "enforced": {config key: since}) says in the journal what it would
    cancel, and the next one cancels. SAVE writes the state (cancel_item)."""
    cancelled, asked, enforced, begun = (
        state.setdefault(k, {}) for k in ("cancelled", "asked", "enforced", "begun")
    )
    on = {key for key in JOB_CANCELS.values() if enforcement.acts(cfg[key])}
    for key in set(enforced) - on:
        del enforced[key]
    begins = on - set(enforced)
    enforced.update(dict.fromkeys(sorted(begins), int(now)))
    if JOB_CANCELS["unrunnable-job"] not in on:
        asked.clear()

    def ours(item):
        return JOB_CANCELS.get(item["rule"]) in on and item["labels"].get("job_id")

    why = held_back(now) if asked or any(map(ours, items)) else ""
    if why:
        journal(f"no job is cancelled for an alert now: {why}")
    partitions = ()
    if not why and (asked or any(ours(i) and i["rule"] == "unrunnable-job" for i in items)):
        try:
            partitions = load("partitions")["partitions"]
        except slurm.Error as e:
            failures.append(f"reading the partitions: {e}")
    out = [] if why else judged_again(cfg, state, partitions, now, failures, save)
    for item in items:
        job, rule = item["labels"].get("job_id"), item["rule"]
        if not ours(item):
            out.append(item)
        elif job in cancelled or job in asked or job in begun:
            pass
        elif why or JOB_CANCELS[rule] in begins:
            if not why:
                journal(f"would cancel job {job} of {item['user']} ({rule}) on {item['host']}: "
                        "the rule is on enforce since this run, the next one cancels")  # fmt: skip
            out.append(item)
        elif rule == "unrunnable-job":
            try:
                record = slurm.named(job, slurm.job_records(job, run))
                if (
                    record
                    and record.get("user_name") == item["user"]
                    and slurm.job_unrunnable(record, partitions)
                ):
                    a = {"t": int(now), "user": item["user"], "host": item["host"],
                         **left_behind(record, partitions, now)}  # fmt: skip
                    if slurm.job_unrunnable(record):  # Slurm's own judgement: it may take it back
                        slurm.judge_again(record, run)
                        journal(f"asked Slurm to judge job {job} of {item['user']} anew ({rule})")
                    else:
                        offered(job, a, record, failures)
                    asked[job] = a
            except slurm.Error as e:
                failures.append(f"asking Slurm to judge {job} anew: {e}")
                out.append(item)
        else:
            before = len(failures)
            done = cancel_item(item, cfg, state, now, failures, save)
            if done:
                out.append(done)
            elif len(failures) > before:
                out.append(item)  # it could not be cancelled: it still runs, the administrators' record
    return out


def onto_new_qos(failures):
    """Move the waiting jobs left on a QoS the site renamed (the rules file's qos_renamed) to
    its new name, each time some come back: one preempted or requeued waits on the QoS it ran
    on, and the submit policy sees no job but at its submission (slurm.onto_new_qos). Its
    owner's request is as it was, so nobody is told."""
    renamed = quota.site_config().get("qos_renamed")
    if not renamed:
        return
    try:
        jobs, config = load("jobs_detail")["jobs"], load("config")
        threads = quota.partition_threads(load("nodes"))
    except slurm.Error as e:
        failures.append(f"reading the jobs on a renamed QoS: {e}")
        return
    policy = site_info().get("submit_policy") or {}
    for job in jobs:
        most = max((threads.get(p, 1) for p in (job.get("partition") or "").split(",")), default=1)
        lacks = slurm.onto_new_qos(job, renamed, policy, most, config)
        if not lacks:
            continue
        what = f"job {slurm.job_label(job)} of {job['user_name']}"
        try:
            slurm.update_waiting(job, lacks, run)
        except slurm.Error as e:  # it may have started meanwhile: the next run looks again
            journal(f"{what} was not moved to its QoS's new name: {e}")
            continue
        journal(f"{what}, on {job['qos']}, now has " + ", ".join(f"{k} {v}" for k, v in lacks.items()))


def alerts(cfg, args):
    """The alerts that name a person (cluster_tools.person_alerts: the alerts Prometheus
    holds firing with a user_rule label): the jobs of JOB_CANCELS are
    cancelled first (cancel_jobs; what else a rule forbids was ended on its host),
    then each of what was done (person_alerts.told) is told once under its rule's title,
    with the disk hard limits reached (disk_due), in one DM per person per run. One that still runs (on report, or an end that failed)
    is written to the administrators' record of notices alone (Slack.record), once while
    it fires. Nothing goes to a channel from here: whether the administrators see the alert
    is its class (roles/alertmanager), and each notice is in their log. A preview prints
    to --to and records nothing; one failed DM does not stop the others, and the run fails
    naming them."""
    now = time.time()
    items = person_alerts.collect(Prometheus(cfg["prometheus_url"]))
    slack = client(cfg, args)
    if args.to:
        for item in items:
            to_channel(slack, args.to, "", person_alerts.dm_text(item), cls="report")
        return
    path, state = side_state(cfg, "alerts.json")
    # A kind no rule has any more: its notices are dropped here.
    cache = state.get("users", {})
    told = {k: at for k, at in state.get("told", {}).items() if person_alerts.rule_of(k) in notices.KINDS}
    state["cancelled"] = {k: v for k, v in state.get("cancelled", {}).items()
                          if isinstance(v, dict) and now - v.get("t", 0) < RECENT_HOURS * 3600}  # fmt: skip
    failures, late, begun = [], {}, begun_of(state)

    def save():
        kept = {k: state.get(k, {}) for k in ("cancelled", "asked", "enforced", "begun")}
        write_atomic(path, json.dumps({"users": cache, "told": told, **kept}), mode=0o600)

    if not args.dry_run:
        onto_new_qos(failures)
        late = left_over(begun, now, failures)
        for job, r in late.items():
            state["cancelled"][job] = {"t": int(r["t"]), "user": r["user"], "label": job, "rule": r["rule"]}
        items = cancel_jobs(items, cfg, state, now, failures, save)
    # What else the run tells, each with a record of its own: [(path, record, {login:
    # [(rule, key, text)]})].
    others = []
    if not args.dry_run and made(cfg) and slack.token:
        for name, due_of in (("the disk limits", disk_due), ("the scratch removals", purged_due)):
            try:
                found = due_of(cfg, now)
            except (RuntimeError, OSError, ValueError) as e:
                failures.append(f"{name}: {e}")
                continue
            if found:
                others.append(found)
    keys = [person_alerts.key(i) for i in items]
    # An alert fires on for keep_firing_for after its condition: once it is gone, its
    # thing cleared, and a new one is told (clear 0).
    due = set(notices.due(keys, told, now, clear=0))
    by_user = {}
    # Only a cancel that went is told of here: one whose outcome nobody can tell yet stays in
    # BEGUN for the next run, though its alert is recorded.
    went_now = {job for job, r in begun.items() if r.get("went")}
    new = [(i["rule"], i["user"], person_alerts.dm_text(i), k, person_alerts.told(i),
            job if (job := i["labels"].get("job_id")) in went_now else None)
           for i, k in zip(items, keys) if k in due]  # fmt: skip
    # Those of a run that was killed, as it would have told them.
    new += [(r["rule"], r["user"], r["said"], r.get("key") or job,
             r.get("told", r["rule"] not in person_alerts.QUIET), job)
            for job, r in late.items()]  # fmt: skip
    if args.dry_run or not made(cfg) or not slack.token:
        new = []
    if not args.dry_run:
        # A cancel nobody is to be told of (any more) is done with.
        for job in [k for k, r in begun.items() if r.get("went") and k not in {n[5] for n in new}]:
            del begun[job]
        save()
    for rule, user, text, k, is_told, job in new:
        if not is_told:
            try:
                telling(begun, [job], save)
                slack.record(rule, user, *cards.notice(rule, text))
                told[k] = int(now)
                save()
            except NotDelivered:
                pass  # no record kept: nothing to write
            except (RuntimeError, OSError) as e:
                failures.append(f"recording {user}: {e}")
            continue
        by_user.setdefault(user, []).append((rule, text, told, k, job))

    def save_others():
        for record_path, record, _ in others:
            write_atomic(record_path, json.dumps({"told": record}), mode=0o600)

    for _, record, people in others:
        for login, got in people.items():
            by_user.setdefault(login, []).extend((rule, text, record, k, None) for rule, k, text in got)
    # One DM per person per run: what was done, a disk limit reached and the scratch
    # files removed, together.
    for user, got in by_user.items():
        kinds = {rule for rule, *_ in got}
        try:
            member = slack_id(user, cfg, slack, cache)
            telling(begun, [job for *_, job in got], save)
            slack.dm(member, *cards.notices([(rule, text) for rule, text, *_ in got]),
                     kind=kinds.pop() if len(kinds) == 1 else "alerts", login=user,
                     events=[(rule, k) for rule, _, _, k, _ in got])  # fmt: skip
            for _, _, record, k, _ in got:
                record[k] = int(now)
            save()  # as each is told, so a run that ends here tells nobody again
            save_others()
        except NotDelivered:
            pass  # not linked: counted for SlackDmUnlinked, not told
        except (RuntimeError, OSError) as e:
            failures.append(f"notifying {user}: {e}")
        telling(begun, [job for *_, job in got], save)
    if not args.dry_run:
        save_others()
        save()
    if failures:
        raise RuntimeError("; ".join(failures))


def purge_notices(cfg, slack, cache, state, now, preview, save=lambda: None):
    """Tell each person once per removal date of the scratch cleanup (cluster_tools.
    scratch_space) in a DM (it is their files going, not a disk card), and again, a
    week apart at least, when their list grew since: the cleanup removes a file only
    once a notice reached its owner while the file was listed. The
    record (purge_told: when each first reached its person, purge_missed: why nobody got
    it yet, notices.attempt delivered) is exported for the cleanup to read
    (purge_told_textfile); one nobody got is tried again each run. SAVE writes the record as
    each is told, so a run that ends in between tells nobody again. The failures, as text."""
    purge = disk_report.collect_purge(Prometheus(cfg["prometheus_url"]))
    told, missed = state.setdefault("purge_told", {}), state.setdefault("purge_missed", {})
    # A cleanup on report removes nothing, so nobody is told of it (a
    # DM only of what is done); its run counts what it would have removed.
    entries = {
        disk_report.purge_key(k, e): (k, e) for k, e in purge["due"].items() if e.get("enforced", True)
    }
    keys = set(notices.due(
        list(entries), told, now, clear=disk_report.PURGE_FORGET, seen=False
    ))  # fmt: skip
    last = disk_report.purge_told_at(told)
    again = {key for key, (k, e) in entries.items() if disk_report.purge_again(e, last.get(k), now)}
    for key in set(missed) - set(entries):
        del missed[key]
    failures = []
    keys |= again | (set(missed) & set(entries))
    for key in sorted(keys):
        if preview:
            continue
        # A notice of its own, of the entries listed since; until it reached them the
        # delivery before stands for the entries it told of.
        earlier = told.pop(key, None) if key in again else None

        def send(key=key):
            k, entry = entries[key]
            text = disk_report.purge_dm_text(k, entry)
            slack.dm(slack_id(k[1], cfg, slack, cache), *cards.notice("scratch-purge", text),
                     kind="scratch-purge", login=k[1], events=[("scratch-purge", key)])  # fmt: skip

        error = notices.attempt([(told, key, missed)], int(now), send, slack.token, delivered=True)
        if error is not None and earlier is not None:
            told[key] = earlier
        save()
        if error is not None and not isinstance(error, NotDelivered):  # that is SlackDmUnlinked's
            failures.append(f"scratch cleanup notice {key}: {error}")
    if not preview and cfg.get("purge_told_textfile"):
        try:
            write_textfile(cfg["purge_told_textfile"], disk_report.purge_told_metrics(told, missed))
        except OSError as e:
            failures.append(f"writing the record of the scratch cleanup notices: {e}")
    return failures


def site_hours(cfg, start, end, missing, timeout=None):
    """collect_hours from START to END of every source (cluster_tools.site_usage.hours),
    each row with its source; a source that does not answer named in MISSING."""
    return site_usage.hours(
        cfg["sources"],
        cfg["idle_util_threshold"],
        start,
        end,
        collect_hours,
        missing,
        timeout,
    )


def site_figures(cfg, missing):
    """site_usage.gpus_now of CFG's sources, their idle GPU jobs by this report's rule."""
    window = int(cfg["idle_hours"] * 3600)
    return site_usage.gpus_now(
        cfg["sources"], missing, lambda prom: idle_now(prom, window, cfg["idle_util_threshold"])
    )


@cards.in_status
def source_page(name, rows, now_figures):
    """One source's page in a GPU message's thread: its name, its GPUs held now and used
    outside Slurm (where NOW_FIGURES, site_usage.gpus_now's, has it), its jobs' hours held
    and idle and the hours outside Slurm, then usage_parts of its ROWS."""
    jobs = in_jobs(rows)
    held = sum(r["held"] for r in jobs)
    idle = sum(r["idle"] for r in jobs)
    facts = []
    if now_figures:
        conf = now_figures["configured"]
        facts.append(
            ("GPUs allocated", f"{now_figures['held']}/{conf}" if conf else f"{now_figures['held']}", "")
        )
        if now_figures.get("outside"):
            facts.append((OUTSIDE_GPUS, f"{now_figures['outside']} outside Slurm", ""))
    facts += [("GPU hours", hours_text(held), ""),
              ("Idle GPU hours", f"{hours_text(idle)} ({idle_share({'held': held, 'idle': idle})})", ""),
              *outside_fact(rows)]  # fmt: skip
    blocks = [*rich.blocks(f"**{name}**"), cards.facts(facts), *usage_parts(rows)]
    return f"{name}: {hours_text(sum(r['held'] for r in rows))}", blocks


def site_thread(cfg, rows, now_figures=None, missing=()):
    """The pages of a site message's thread: each source's (source_page); one in MISSING
    has a page that says it did not answer, never one of zeros."""
    quiet = site_usage.silent(missing)
    return [
        (f"{s.name}: no answer", [*rich.blocks(f"**{s.name}**"), cards.note(site_usage.NO_ANSWER)])
        if s.name in quiet
        else source_page(s.name, site_usage.of(rows, s.name), (now_figures or {}).get(s.name))
        for s in cfg["sources"]
    ]


def missing_part(missing):
    """The part naming the sources that did not answer (cards.missing), [] for none."""
    return cards.missing([f"{escape(name)}: no answer" for name in site_usage.silent(missing)])


def site_sample(now_figures, now):
    """NOW_FIGURES (site_usage.gpus_now) of the site's own clusters as one, the way
    day_sample keeps a cluster's: the use is the mean over every GPU in use."""
    own = {name: v for name, v in now_figures.items() if v["configured"]}
    used = [(v["util"], v["held"] + v["outside"]) for v in own.values() if v["util"] is not None]
    gpus = sum(n for _, n in used)
    total = {k: sum(v[k] for v in own.values()) for k in ("held", "configured", "outside")}
    total["down"] = sum(v["down"] for v in now_figures.values())  # a silent server too (SILENT)
    waiting = [sum(v["waiting"][i] for v in own.values()) for i in (0, 1)]
    return {"t": now, "alloc": total["held"], "total": total["configured"],
            "util": 100 * sum(u * n for u, n in used) / gpus if gpus else None,
            "pending": waiting[0], "pending_gpus": waiting[1], "down": total["down"],
            "outside": total["outside"], "cancelled": None,
            "idle_jobs": sorted(f"{name}:{i}" for name, v in own.items() for i in v["idle"])}  # fmt: skip


@cards.in_status
def site_card(rows, now_figures, missing, now):
    """The site's day message while its day runs (text, blocks): the facts of the moment
    over its own clusters (site_sample), as a cluster's own message has them (now_facts),
    the day's GPU-hours so far of every source (usage_parts), and where each source's are
    (the thread)."""
    s = site_sample(now_figures, now)
    stamp = dates.minute(now)
    facts = now_facts(
        s["alloc"], s["total"], s["util"], len(s["idle_jobs"]), (s["pending"], s["pending_gpus"]), s["down"],
        s["outside"],
    )  # fmt: skip
    text = first_line(stamp, facts)
    blocks = [
        cards.status("usage", stamp),
        cards.facts(facts),
        *usage_parts(rows),
        *missing_part(missing),
    ]
    return text, blocks


def site_day_summary(cfg, date, rows, missing, samples=()):
    """The site's day message once its day is over: a cluster's own summary (day_summary)
    of SAMPLES (site_sample, one a run), each source in the thread. Without a sample (another
    host kept the day) the day's GPU-hours alone (render_period's look)."""
    if samples:
        text, blocks = day_summary(date, samples, hours=rows)
    else:
        text, blocks = render_period("usage", rows, cfg["idle_util_threshold"], date)
    return (text, blocks + missing_part(missing)), site_thread(cfg, rows, missing=missing)


def unfinished_days(slack, cfg, day, now):
    """[(date, its record)] of the site's day messages to draw as summaries at the first
    run of a new day: the one this host kept (DAY, its state), and yesterday's where
    another host kept it and gave way to this one meanwhile (posts_with): found in the
    channel by its key, never posted anew."""
    out = [(day["date"], day.get("kept"))] if day.get("date") else []
    yesterday = dates.day(datetime.fromtimestamp(now) - timedelta(days=1))
    if cfg.get("posts_with") and day.get("date") != yesterday:
        cid = channel_id(slack, cfg["channel"])
        if find(slack, cid, f"{DAY_KEY} {yesterday}", oldest=now - 3 * 86400):
            out.append((yesterday, None))
    return out


def record_site_day(slack, cfg, state, now):
    """The site's day message (one a day, as record_day's, kept as DAY_KEY and its date):
    its card the site now and the day so far, its thread each source's page, both drawn
    again every run (keep); the first run of a new day draws the last day's once more as
    its summary. A source that does not answer is named in the message, not a failure."""
    today = dates.day(now)
    day = state["site_day"]
    if day.get("date") != today:
        for past, kept in unfinished_days(slack, cfg, day, now):
            missing = []
            rows = site_hours(cfg, *day_window(past), missing)
            samples = (day.get("samples") if past == day.get("date") else None) or []
            card, thread = site_day_summary(cfg, past, rows, missing, samples)
            keep(slack, cfg["channel"], f"{DAY_KEY} {past}", card, thread, kept,
                 about={"lacks": site_usage.silent(missing)})  # fmt: skip
            if missing:  # drawn again with these once they answer (complete)
                state.setdefault("site_past", {})[past] = samples
        day.clear()
    missing = []
    rows = site_hours(cfg, *day_window(today, now), missing)
    figures = site_figures(cfg, missing)
    card = site_card(rows, figures, missing, now)
    day.update(date=today)
    day.setdefault("samples", []).append(site_sample(figures, now))
    day["kept"] = keep(
        slack,
        cfg["channel"],
        f"{DAY_KEY} {today}",
        card,
        site_thread(cfg, rows, figures, missing),
        day.get("kept"),
    )
    pin_reports(slack, cfg, day["kept"])


def complete(slack, cfg, args, state, now, failures):
    """Draw again, in place, each of the site's messages of the last COMPLETE_WITHIN that
    lacks a server (keep's about lacks) of which one answers now: a server that was off or
    cut off when a message was posted is in it once it is back (2026-12-24: two servers
    were missing from a day's storage message for good). Today's day message is drawn every
    run anyway. A message that fails is in FAILURES and tried again the next run."""
    cid = channel_id(slack, cfg["channel"])
    past = {k: v for k, v in state.get("site_past", {}).items() if k >= dates.day(now - COMPLETE_WITHIN)}
    state["site_past"] = past
    back = {}
    for key, names, posted in lacking(slack, cid, now - COMPLETE_WITHIN):
        for s in cfg["sources"]:
            if s.name in names and s.name not in back:
                back[s.name] = site_usage.answers(s)
        family, _, stamp = key.partition(" ")
        if key == f"{DAY_KEY} {dates.day(now)}" or not any(back.get(n) for n in names):
            continue
        try:
            if family == DAY_KEY:
                missing = []
                rows = site_hours(cfg, *day_window(stamp), missing)
                card, thread = site_day_summary(cfg, stamp, rows, missing, past.get(stamp, ()))
                keep(slack, cfg["channel"], key, card, thread, about={"lacks": site_usage.silent(missing)})
            elif family == DISK_KEY:  # today's as of now, an earlier day's as of when it was posted
                site_disk(slack, cfg, now if stamp == dates.day(now) else posted)
            elif family == WEEK_KEY:
                week_message(slack, cfg, args, posted)
            elif family == MONTH_KEY:
                month_message(slack, cfg, args, *last_month(posted))
        except (RuntimeError, OSError, ValueError) as e:
            failures.append(f"drawing {key} again: {e}")


def day_hours(cfg, date, now=None, failures=None):
    """collect_hours over DATE (day_window: to NOW while it runs); None, noted in
    FAILURES, when Prometheus does not answer: the message leaves its hours out."""
    try:
        return collect_hours(
            Prometheus(cfg["prometheus_url"]),
            cfg["idle_util_threshold"],
            *day_window(date, now),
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
    pin_reports(slack, cfg, day["kept"])
    append(slack, day["kept"]["channel"], day["kept"]["ts"], hour_record(report, cfg, cancelled, hot),
           f"{key} {dates.moment(report['now'], report['now'])}")  # fmt: skip


def io_recent(cfg, since):
    """The disks whose load was heavy since SINCE, as the I/O rule recorded them (io(),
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


def idle_cancel_due(j, cfg, now):
    """J, a job leaving its GPUs idle, is due its cancel this run (cluster_tools.ladder):
    it has been idle idle_hours, and the rule is not off. Whether it is cancelled is
    idle_cancel's (enforce; report only says it)."""
    return cfg["idle_cancel"] != enforcement.OFF and ladder.cancel_due(
        j["state"], now, cfg["idle_hours"] * 3600
    )


def notify_of(cfg):
    """How CFG's cluster tells a person (notify_medium, cluster_tools.notices CHANNELS): a config
    loaded has it; one built by hand without it is slack, as load_config's default."""
    return cfg.get("notify_medium", notices.SLACK)


def journal(line):
    """LINE in the run's journal (stderr, which systemd keeps): what a rule did, for the
    administrators to audit on every cluster, whoever was told."""
    print(f"usage-report: {line}", file=sys.stderr)


def idle_of(j):
    """How many of J's GPUs were idle, and which, for the journal."""
    return f"{len(j['idle_on'])} of its {len(j['gpus'])} GPUs ({gpus_text(j['idle_on'])})"


# What a cancel begun is remembered by, enough to name it in its DM and in the hour's
# record: when, and the job's fields those take.
BEGUN = ("t", "id", "label", "user", "run", "runtime", "gpus", "idle_on", "util_peak", "since")
# How long a cancel nobody could tell the outcome of is asked about.
BEGUN_DAYS = 2


def begun(j, now):
    """The record of the cancel of J begun NOW: written before the scancel, so that a run
    that ends between the cancel and its DM (killed at its unit's time, its host gone)
    leaves it to the next one (unfinished)."""
    known = {"t": int(now), "since": j["state"]["since"], "util_peak": j.get("util_peak")}
    return {k: known[k] if k in known else j[k] for k in BEGUN}


def went(name, rule, start=None):
    """Whether RULE cancelled the job NAME (its id, or what every series calls it,
    slurm.job_label), whose mark it carries then (ladder.cancel): by Slurm's own record of it,
    or its accounting's once Slurm forgot it. With START, that run of it alone. Tasks not
    started are named by their list, which a cancel empties: any the mark stands on is them."""
    mark, tasks = vocab.rule_cancel_comment(rule), "[" in name

    def by_the_rule(label, job_id, state, began, comment):
        return (
            (tasks or name in (label, str(job_id)))
            and "CANCELLED" in (state or [])
            and comment == mark
            and (start is None or num(began) == start)
        )

    jobs = slurm.job_records(name, run)
    if jobs if tasks else slurm.named(name, jobs):
        return any(
            by_the_rule(job_label(j), j["job_id"], j["job_state"], j["start_time"], j["admin_comment"])
            for j in jobs
        )
    kept = name.split("_")[0] if tasks else name  # sacct reads no list of tasks either
    jobs = slurm.parse("accounting", run(*slurm.QUERIES["accounting"][0], kept))["jobs"]
    return any(
        by_the_rule(
            slurm.accounting_label(r),
            r["job_id"],
            (r["state"] or {}).get("current"),
            (r["time"] or {}).get("start"),
            (r.get("comment") or {}).get("administrator"),
        )
        for r in jobs
    )


def telling(begun, keys, save):
    """One person is told of KEYS now: they go out of BEGUN, written so by SAVE, right before the
    DM is tried, so a run killed in it tells nobody twice; everybody else stays in BEGUN for the
    next run. Again after it, for a person who could not be looked up: that is not tried again."""
    if [begun.pop(k) for k in keys if k in begun]:
        save()


def left_over(begun, now, failures):
    """{key: record} of what the I/O rule and the alerts' (io, alerts) began to cancel and did not
    come to tell, their run killed, that did go. BEGUN ({key: {t, user, rule, label, said}}) is
    written before each cancel, "went" on it once it went, and out of BEGUN as its person is told
    (telling). A job is asked of Slurm, one it does not answer for kept
    BEGUN_DAYS at most; of a login process ("process") only its own run knew."""
    out = {}
    for key, r in sorted(begun.items()):
        what = f"{r['label']} of {r['user']} ({r['rule']}) at {dates.minute(r['t'])}"
        try:
            gone = r.get("went") or (not r.get("process") and went(key, r["rule"]))
        except slurm.Error as e:
            failures.append(f"asking whether {r['label']} was cancelled: {e}")
            if now - r["t"] < BEGUN_DAYS * 86400:
                continue
            gone = False
        if gone:
            r["went"] = True  # stays in BEGUN until its person is told
            out[key] = r
            journal(f"cancelled {what}: told now")
            continue
        del begun[key]
        if r.get("process"):
            journal(f"nobody can tell whether the rule ended {what}: its run was killed")
    return out


def begun_of(state):
    """STATE's "begun" (left_over), without a damaged record; the state's own from now on."""
    texts = ("user", "rule", "label", "said")
    state["begun"] = {
        k: v
        for k, v in state.get("begun", {}).items()
        if isinstance(v, dict)
        and isinstance(v.get("t"), (int, float))
        and all(isinstance(v.get(n), str) for n in texts)
    }
    return state["begun"]


def unfinished(cancels, now, failures):
    """The jobs of CANCELS ({job: begun}), those an earlier run began and did not come to
    tell, that did go: as act()'s jobs, to be told now as they were then. One that was not
    cancelled leaves CANCELS; one Slurm does not answer for stays, BEGUN_DAYS at most."""
    out = []
    for key, r in sorted(cancels.items()):
        try:
            if went(r["id"], "gpu-idle", r["run"][0]):
                # The clock as it stood at the cancel, for a DM of a later hour.
                state = {"since": r["since"] + now - r["t"]}
                out.append({**{k: r[k] for k in BEGUN if k not in ("t", "since")}, "state": state})
                journal(
                    f"cancelled {r['label']} of {r['user']} (gpu-idle) at {dates.minute(r['t'])}: told now"
                )
                continue
        except slurm.Error as e:
            failures.append(f"asking whether {r['label']} was cancelled: {e}")
            if now - r["t"] < BEGUN_DAYS * 86400:
                continue
        del cancels[key]
    return out


def act(report, cfg, slack, cache, now, failures, cancels=None, save=lambda: None):
    """Cancel the jobs idle idle_hours (idle_cancel on enforce), then tell each owner by
    one DM what went. No DM comes before. The cancels come first: a
    Slack that hangs (bounded by the client's budget, SLACK_BUDGET) cannot keep a run
    that ends at its unit's time from them. On report the journal says once per job what
    it would have cancelled, and nobody is told. One failed DM or cancellation does not
    stop the rest (FAILURES collects them). The jobs cancelled.

    CANCELS ({job: begun}), written by SAVE before each scancel and again before the DMs,
    is what an earlier run cancelled and did not tell: told with this run's (unfinished).
    A job is out of it as its owner is told (telling)."""
    cancels = {} if cancels is None else cancels
    ends = [j for j in report["idle"] if idle_cancel_due(j, cfg, now)]
    cancelled = unfinished(cancels, now, failures)
    if not enforcement.acts(cfg["idle_cancel"]):
        for j in ends:
            if not j["state"].get("reported"):
                j["state"]["reported"] = int(now)
                journal(f"would have cancelled {j['label']} of {j['user']} (gpu-idle, report): {idle_of(j)} idle "
                        f"{span(max(now - j['state']['since'], 0))}")  # fmt: skip
        ends = []
    for j in ends:
        cancels[j["id"]] = begun(j, now)
        save()
        same = as_judged(j)
        gone = ladder.cancel(j["id"], "gpu-idle", failures, run, label=j["label"], user=j["user"], same=same)
        if gone is False:
            del cancels[j["id"]]
        if gone:
            cancelled.append(j)
            journal(f"cancelled {j['label']} of {j['user']} (gpu-idle): {idle_of(j)} idle "
                    f"{span(max(now - j['state']['since'], 0))}")  # fmt: skip

    if not made(cfg) or not slack.token:  # the journal and the job's mark are the record
        for j in cancelled:
            del cancels[j["id"]]
        save()
    else:
        for user, jobs in by_owner(cancelled).items():
            try:
                member = slack_id(user, cfg, slack, cache)
                text = idle_text(jobs, cfg, now)
                telling(cancels, [j["id"] for j in jobs], save)
                slack.dm(member, *cards.notice("gpu-idle", text), kind="idle-cancelled", login=user,
                         events=[("gpu-idle", j["id"]) for j in jobs])  # fmt: skip
            except NotDelivered:
                pass  # not linked: counted for SlackDmUnlinked
            except Exception as e:  # noqa: BLE001 - a notice that failed is said, never a stopped run
                failures.append(f"telling {user} of the cancel: {e}")
            telling(cancels, [j["id"] for j in jobs], save)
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
