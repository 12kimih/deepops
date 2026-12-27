"""energy_ledger: each job's energy, measured, beside the usage bill.

    energy-ledger day CONFIG [--date YYYY-MM-DD]       a day's ledger (default: yesterday,
                                                       and every day before it the ledger
                                                       lacks within catch_up_days)
    energy-ledger day CONFIG --from DAY --to DAY       those days, computed again
    energy-ledger day CONFIG --from DAY --to DAY --labs-of-now
                                                       those days as they are, each person
                                                       under the roster's lab of now
    energy-ledger report CONFIG [--month YYYY-MM | --from DAY --to DAY] [--json] [--write]
                                                       each lab's energy over a period
    energy-ledger publish CONFIG                       the month so far, as metrics

docs/slurm-cluster/energy-ledger.md explains the method and when each figure fits. A
day is the local calendar day, cut into its 1440 minutes. For each compute node and
minute it reads, from Prometheus:

    wall   the node's whole wall power (host:wall_power_watts, rules/power.yml)
    gpu    each GPU's energy in the minute: the increase of its energy counter
           (DCGM_FI_DEV_GPU_ENERGY_JOULES_TOTAL), else its power times 60 s
    held   which job holds each GPU: Slurm's allocation (slurm_gpu_allocated, from
           roles/slurm_metrics) on the DCGM GPU it names (host_gpu:dcgm_slurm_device:info,
           rules/slurm.yml: only where Slurm's index is proven to be that GPU's)

and from Slurm's accounting (sacct, every run of every job: a job requeued or preempted
is a run of its own, for its own time), each run's nodes, allocated CPUs and GPUs, start
and end. Accounting keeps a run's totals, not where they were: a run on several nodes
holds an even part of its CPUs and GPUs on each (exact for whole nodes and one node).
Steps are within their allocation and are not counted apart. Three figures per run:

    measured   each GPU's measured energy to the run holding it; the rest of the node's
               (wall minus GPUs: CPUs, memory, fans, disks) split among its runs by
               allocated CPUs. Needs every GPU's metrics.
    rated      what the run held at its units' ratings: each GPU's enforced power limit
               and each CPU's share of its socket's package limit (PL1), times the time
               held (the power_rating fact, roles/facts). Nothing measured.
    allocated  the node's measured energy split among its runs by their rated share of
               the node (figure 2's weights), the share nobody held to the common pool:
               what a run reserves, not what it uses; the runs and the pool add up to
               the node's measured energy, fans and idle draw included.

Energy that is no run's is the common pool: each node's unheld share, the shared hosts
(every host with a wall power that is no compute node: controllers, logins, storage),
and the maintenance runs (cluster_tools.accounting.is_maintenance: a maintenance
reservation, or a partition only administrators may use), shown as a line of its own.
The report splits the pool among the labs (pool_split): equally among those with an active
member that day, each day's pool among that day's labs (equal), equally among those that
ran a job in the period (users), or by their direct energy (direct).

Gaps: a minute without a sample is interpolated between its neighbours when the gap is
max_gap_minutes or shorter, a gap at the day's edge from the minutes beyond it too; a longer
one is not guessed: its energy goes to no one and
the day is marked incomplete (with the minutes missing per node; those only the measured
figure lacks, measured_incomplete, are apart, for no bill uses it). The report charges a
run its rated figure for those minutes alone (charged()) and says how much that was. A node whose GPUs
report nothing has no measured figure that day (rated and allocated stand).

The ledger is one JSON file per day under dir/days, replaced whole by a re-run (a day
can be redone while Prometheus keeps it, 90 days by default; one it holds less of than
when the day was computed stays as it is); the labs active that day
and each person's lab are kept from its first run (the roster has no start dates), until a
mistake of the roster is corrected by hand (--labs-of-now). On the 1st, the month
that ended is reported to dir/reports.
Python 3.9 or newer, standard library only.
"""

import argparse
import datetime
import glob
import json
import os
import sys
import time
from pathlib import Path

from . import dates, order, slurm, vocab
from .cli import run_main
from .config import ConfigError, require
from .files import matching, read_state, write_atomic, write_textfile
from .prom import key, render
from .prometheus import Prometheus

VERSION = 1
MINUTE = 60
MINUTES = 1440
J_PER_KWH = 3.6e6
UNASSIGNED = "(unassigned)"
FIGURES = ("measured", "rated", "allocated")
SPLITS = ("equal", "users", "direct")
# Which GPU a run holds is in Prometheus this many seconds after its start at the latest:
# written once a minute (slurm_metrics_interval), then scraped.
HOLDER_KNOWN = 2 * MINUTE
# Slurm's word for a time it does not know (a run that never started): NO_VAL.
UNSET_TIMES = (0, 0xFFFFFFFE, 0xFFFFFFFF)
WALL = "avg_over_time(host:wall_power_watts[1m])"
GPU_ENERGY = "max by (host, gpu) (DCGM_FI_DEV_GPU_ENERGY_JOULES_TOTAL)"
GPU_POWER = "max by (host, gpu) (avg_over_time(DCGM_FI_DEV_BOARD_POWER_WATTS[1m]))"
GPU_HELD = (
    "count by (host, gpu, job_id) (max by (host, device, job_id) (host_device:slurm_gpu_allocated:max)"
    " * on (host, device) group_left (gpu) host_gpu:dcgm_slurm_device:info)"
)

CONFIG_KEYS = {"prometheus": str, "dir": str, "compute_nodes": list, "ratings": dict, "members": dict,
        "pool_split": str, "bill_figure": str, "max_gap_minutes": int,
        "catch_up_days": int, "maintenance": dict, "textfile_dir": str, "textfile": str,
        "metrics_file": str}  # fmt: skip


class Incomplete(Exception):
    """A period's report lacks days the ledger does not have."""


def load_config(path):
    cfg = require(path, CONFIG_KEYS)
    if cfg["pool_split"] not in SPLITS:
        raise ConfigError(f"{path}: pool_split is one of {', '.join(SPLITS)}")
    if cfg["bill_figure"] not in ("", *FIGURES):
        raise ConfigError(f"{path}: bill_figure is empty or one of {', '.join(FIGURES)}")
    if cfg["max_gap_minutes"] < 0 or cfg["catch_up_days"] < 0:
        raise ConfigError(f"{path}: max_gap_minutes and catch_up_days are 0 or more")
    for node, r in cfg["ratings"].items():
        if not isinstance(r, dict) or not all(
            isinstance(r.get(k), (int, float)) and not isinstance(r.get(k), bool) and r[k] >= 0
            for k in ("gpu_watts", "cpu_watts", "gpus", "cpus")
        ):
            raise ConfigError(
                f"{path}: ratings.{node} needs gpu_watts, cpu_watts, gpus and cpus, numbers 0 or more"
            )
    for login, m in cfg["members"].items():
        if (
            not isinstance(m, dict)
            or not isinstance(m.get("group"), str)
            or not isinstance(m.get("ends", ""), str)
        ):
            raise ConfigError(f"{path}: members.{login} needs group and ends (a day or empty)")
    m = cfg["maintenance"]
    if not (isinstance(m.get("admin_groups"), list) and isinstance(m.get("reservations"), list)):
        raise ConfigError(f"{path}: maintenance needs admin_groups and reservations, lists")
    return cfg


# --- Days ------------------------------------------------------------------------------


def day_start(day):
    """The Unix time of DAY's first local minute."""
    return int(time.mktime(day.timetuple()))


def day_bounds(day):
    """(start, end) of local DAY: 1440 minutes, or 1380 or 1500 on a clock change."""
    return day_start(day), day_start(day + datetime.timedelta(days=1))


# --- Reading ---------------------------------------------------------------------------


def read_runs(start, end, run=slurm.run):
    """Every run of every job within [START, END), as run_record()s."""
    text = run(*slurm.QUERIES["usage"][0], *slurm.window(start, end))
    return [r for r in (run_record(j, end) for j in slurm.parse("usage", text)["jobs"]) if r]


def _tres(record, kind, name=""):
    for item in (record.get("tres") or {}).get("allocated") or []:
        if item.get("type") == kind and (item.get("name") or "") == name:
            return max(0, int(item.get("count") or 0))
    return 0


def run_record(job, now):
    """One run of a job (sacct --json record JOB) as the ledger reads it; None for one
    that never started. A run still going ends NOW."""
    t = job.get("time") or {}
    start, end = t.get("start") or 0, t.get("end") or 0
    if start in UNSET_TIMES:
        return None
    end = now if end in UNSET_TIMES or end > now else end
    return {
        "job_id": slurm.accounting_label(job),
        "start": int(start),
        "end": int(end),
        "user": job.get("user") or "",
        "account": job.get("account") or "",
        "partition": job.get("partition") or "",
        "reservation": ((job.get("reservation") or {}).get("name") or ""),
        "open": (t.get("end") or 0) in UNSET_TIMES,
        "nodes": slurm.hostnames(job.get("nodes") or ""),
        "cpus": _tres(job, "cpu"),
        "gpus": _tres(job, "gres", "gpu"),
        "job": job,
    }


def unknown_runs(runs, known, start, end, compute):
    """[{job_id, start, seconds}] of the RUNS accounting holds as running on COMPUTE's nodes
    whose jobs the controller does not know (KNOWN, the ids it has), with their time within
    [START, END). Each is charged to its person day after day and takes its share of the
    energy of who really ran there; but slurmdbd may only be behind with its end, so
    nothing is left out: the report and a metric say it."""
    return [
        {"job_id": r["job_id"], "start": r["start"], "seconds": min(r["end"], end) - max(r["start"], start)}
        for r in runs
        if r["open"] and r["job"]["job_id"] not in known and set(r["nodes"]) & set(compute)
    ]


def minutes_of(result, start, count, by, value=float):
    """{label values BY: [value or None] * COUNT} of a range query's RESULT whose samples
    stand at the end of each minute (START + 60 * (i + 1)) for minute i."""
    out = {}
    for series in result:
        k = tuple(series["metric"].get(label, "") for label in by)
        row = out.setdefault(k, [None] * count)
        for t, v in series.get("values") or []:
            i = int(round((float(t) - start) / MINUTE)) - 1
            if 0 <= i < count and v not in ("NaN", "+Inf", "-Inf"):
                row[i] = value(v) if row[i] is None else max(row[i], value(v))
    return out


def counter_minutes(result, start, count, by):
    """{label values BY: [increase or None] * COUNT}: a counter read at each minute's
    edges (START + 60 * i, i in 0..COUNT), the increase within each minute; None where
    an edge is missing or the counter went back (a driver reload)."""
    edges = minutes_of(result, start - MINUTE, count + 1, by)
    out = {}
    for k, row in edges.items():
        out[k] = [
            (b - a) if a is not None and b is not None and b >= a else None for a, b in zip(row[:-1], row[1:])
        ]
    return out


def fill_gaps(row, max_gap):
    """ROW with each run of None of MAX_GAP or fewer between two values interpolated, and
    the minutes still missing."""
    row, missing, i, n = list(row), 0, 0, len(row)
    while i < n:
        if row[i] is not None:
            i += 1
            continue
        j = i
        while j < n and row[j] is None:
            j += 1
        if 0 < i and j < n and j - i <= max_gap:
            a, b = row[i - 1], row[j]
            for m in range(i, j):
                row[m] = a + (b - a) * (m - i + 1) / (j - i + 1)
        else:
            missing += j - i
        i = j
    return row, missing


def _within(row, beyond, max_gap):
    """The minutes of ROW without the BEYOND at each end, its short gaps filled (fill_gaps):
    one at an end has its neighbour among those. None where the day itself has no sample."""
    if all(v is None for v in row[beyond : len(row) - beyond]):
        return None
    return fill_gaps(row, max_gap)[0][beyond : len(row) - beyond]


def read_power(api, start, end, max_gap=0):
    """(wall, gpu energy, gpu holders) of [START, END) from Prometheus: {host: [W]},
    {host: {gpu: [J]}}, {host: {gpu: [set of job ids]}}, by minute. Read MAX_GAP minutes and
    one beyond each end, for the gaps of MAX_GAP or fewer there."""
    beyond = max_gap + 1 if max_gap else 0
    first, last = start - beyond * MINUTE, end + beyond * MINUTE
    count = (last - first) // MINUTE

    def rng(expr, since, until):
        reply = api.get("/api/v1/query_range", query=expr, start=since, end=until, step=MINUTE)
        if not isinstance(reply, dict) or reply.get("status") != "success":
            raise RuntimeError(f"Prometheus range query failed: {expr}")
        return reply["data"]["result"]

    wall = {}
    for (h,), row in minutes_of(rng(WALL, first + MINUTE, last), first, count, ("host",)).items():
        row = _within(row, beyond, max_gap)
        if row is not None:
            wall[h] = row
    energy = counter_minutes(rng(GPU_ENERGY, first, last), first, count, ("host", "gpu"))
    power = minutes_of(rng(GPU_POWER, first + MINUTE, last), first, count, ("host", "gpu"))
    gpu = {}
    for k in set(energy) | set(power):
        e, p = energy.get(k, [None] * count), power.get(k, [None] * count)
        row = [a if a is not None else (b * MINUTE if b is not None else None) for a, b in zip(e, p)]
        row = _within(row, beyond, max_gap)
        if row is not None:
            gpu.setdefault(k[0], {})[k[1]] = row
    held, count = {}, (end - start) // MINUTE
    for (h, g, job), row in minutes_of(
        rng(GPU_HELD, start + MINUTE, end), start, count, ("host", "gpu", "job_id")
    ).items():
        slots = held.setdefault(h, {}).setdefault(g, [set() for _ in range(count)])
        for i, v in enumerate(row):
            if v:
                slots[i].add(job)
    return wall, gpu, held


# --- The day ---------------------------------------------------------------------------


def _kwh(joules):
    return round(joules / J_PER_KWH, 6)


def compute_day(start, end, runs, wall, gpu, held, cfg, partitions, is_maintenance):
    """The ledger of the day [START, END) (pure: every input given). RUNS: run_record()s;
    WALL, GPU, HELD: read_power()'s; PARTITIONS: {node: partition label};
    IS_MAINTENANCE(run) -> bool."""
    count = (end - start) // MINUTE
    max_gap = cfg["max_gap_minutes"]
    ratings, compute = cfg["ratings"], set(cfg["compute_nodes"])
    rows = {}  # (job_id, start) -> the run's row
    nodes_out, shared = {}, {}

    def row_of(r):
        k = (r["job_id"], r["start"])
        if k not in rows:
            rows[k] = {
                "job_id": r["job_id"], "start": r["start"], "end": r["end"], "user": r["user"],
                "account": r["account"], "partition": r["partition"], "reservation": r["reservation"],
                "maintenance": bool(is_maintenance(r)), "nodes": r["nodes"], "cpus": r["cpus"], "gpus": r["gpus"],
                "seconds": 0, "measured_j": 0.0, "measured_gpu_j": 0.0, "rated_j": 0.0, "allocated_j": 0.0,
                "unmeasured_rated_j": 0.0,
                "measured_complete": True, "allocated_complete": True,
            }  # fmt: skip
        return rows[k]

    for host in sorted(set(wall) - compute, key=order.host):
        row, missing = fill_gaps(wall[host], max_gap)
        shared[host] = {"wall_j": sum(w * MINUTE for w in row if w is not None), "missing_minutes": missing}

    for node in sorted(compute, key=order.host):
        rating = ratings.get(node) or {}
        gw, cw = float(rating.get("gpu_watts", 0)), float(rating.get("cpu_watts", 0))
        n_gpus, n_cpus = int(rating.get("gpus", 0)), int(rating.get("cpus", 0))
        capacity = n_gpus * gw + n_cpus * cw
        watts, wall_missing = fill_gaps(wall.get(node, [None] * count), max_gap)
        gpus = {g: fill_gaps(row, max_gap) for g, row in (gpu.get(node) or {}).items()}
        gpu_rows = {g: v[0] for g, v in gpus.items()}
        gpus_reported = len(gpu_rows)
        here = [r for r in runs if node in r["nodes"] and r["end"] > start and r["start"] < end]
        out = {
            "partition": partitions.get(node, ""), "wall_j": 0.0, "gpu_j": 0.0, "idle_measured_j": 0.0,
            "idle_allocated_j": 0.0, "rated_capacity_j": capacity * (end - start), "wall_missing_minutes": wall_missing,
            "gpu_missing_minutes": 0, "unmapped_minutes": 0, "unmapped_start_minutes": 0, "gpus_reported": gpus_reported, "gpus_rated": n_gpus,
            "unheld_gpu_j": 0.0,
        }  # fmt: skip
        for i in range(count):
            t0, t1 = start + i * MINUTE, start + (i + 1) * MINUTE
            active = []
            for r in here:
                overlap = max(0, min(r["end"], t1) - max(r["start"], t0))
                if overlap > 0:
                    share = len(r["nodes"]) or 1
                    active.append((r, overlap, r["cpus"] / share, r["gpus"] / share))
            for r, overlap, cpus, gpus_n in active:
                rec = row_of(r)
                rec["seconds"] += overlap
                rec["rated_j"] += (gpus_n * gw + cpus * cw) * overlap
            w = watts[i]
            if w is None:
                for r, overlap, cpus, gpus_n in active:
                    row_of(r)["allocated_complete"] = row_of(r)["measured_complete"] = False
                    row_of(r)["unmeasured_rated_j"] += (gpus_n * gw + cpus * cw) * overlap
                continue
            e = w * MINUTE
            out["wall_j"] += e
            # Figure 3: the node's energy by rated share; overbooked shares are scaled to 1.
            shares = [((gpus_n * gw + cpus * cw) * overlap / MINUTE / capacity) if capacity else 0.0
                      for r, overlap, cpus, gpus_n in active]  # fmt: skip
            total = sum(shares)
            scale = 1 / total if total > 1 else 1
            for (r, *_), s in zip(active, shares):
                row_of(r)["allocated_j"] += e * s * scale
            out["idle_allocated_j"] += e * (1 - total * scale)
            # Figure 1: each GPU's energy to its holder, the rest by allocated CPUs.
            values = [gpu_rows[g][i] for g in gpu_rows]
            if gpus_reported < n_gpus or any(v is None for v in values):
                out["gpu_missing_minutes"] += 1
                for r, *_ in active:
                    row_of(r)["measured_complete"] = False
                continue
            gpu_e = 0.0
            mapped = set()
            for g in sorted(gpu_rows):
                eg = gpu_rows[g][i]
                gpu_e += eg
                holders = [
                    (r, o)
                    for r, o, *_ in active
                    if r["job_id"] in held.get(node, {}).get(g, [set()] * count)[i]
                ]
                if not holders:
                    out["unheld_gpu_j"] += eg
                    continue
                span = sum(o for _, o in holders)
                mapped.update(r["job_id"] for r, _ in holders)
                for r, o in holders:
                    rec = row_of(r)
                    rec["measured_j"] += eg * o / span
                    rec["measured_gpu_j"] += eg * o / span
            out["gpu_j"] += gpu_e
            # A run holding GPUs that no GPU names as its own: the mapping is missing
            # (Slurm's index not proven, the allocation data stale), so its GPUs' energy
            # went to the pool and its measured figure is short.
            unmapped = [r for r, _, _, gpus_n in active if gpus_n > 0 and r["job_id"] not in mapped]
            for r in unmapped:
                row_of(r)["measured_complete"] = False
            out["unmapped_minutes"] += bool(unmapped)
            out["unmapped_start_minutes"] += bool(unmapped) and all(
                t0 - r["start"] < HOLDER_KNOWN for r in unmapped
            )
            rest = max(0.0, e - gpu_e)
            cpu_shares = [
                cpus * overlap / MINUTE / n_cpus if n_cpus else 0.0 for r, overlap, cpus, _ in active
            ]
            total = sum(cpu_shares)
            scale = 1 / total if total > 1 else 1
            for (r, *_), s in zip(active, cpu_shares):
                row_of(r)["measured_j"] += rest * s * scale
            out["idle_measured_j"] += rest * (1 - total * scale)
        out["idle_measured_j"] += out["unheld_gpu_j"]
        nodes_out[node] = out

    jobs = []
    for rec in sorted(rows.values(), key=lambda r: (r["start"], r["job_id"])):
        jobs.append({
            **{k: v for k, v in rec.items() if not k.endswith("_j")},
            **{k[:-2] + "_kwh": _kwh(v) for k, v in rec.items() if k.endswith("_j")},
        })  # fmt: skip
    for out in nodes_out.values():
        for k in [k for k in out if k.endswith("_j")]:
            out[k[:-2] + "_kwh"] = _kwh(out.pop(k))
    for out in shared.values():
        out["wall_kwh"] = _kwh(out.pop("wall_j"))
    incomplete = sorted(
        [
            f"{n}: wall {o['wall_missing_minutes']} min"
            for n, o in nodes_out.items()
            if o["wall_missing_minutes"]
        ]
        + [f"{h}: wall {o['missing_minutes']} min" for h, o in shared.items() if o["missing_minutes"]],
        key=_of_host,
    )
    measured = [
        f"{n}: gpus {o['gpu_missing_minutes']} min" for n, o in nodes_out.items() if o["gpu_missing_minutes"]
    ]
    measured += [
        f"{n}: gpu holders {o['unmapped_minutes']} min ({o['unmapped_start_minutes']} at a run's start)"
        for n, o in nodes_out.items()
        if o["unmapped_minutes"]
    ]
    return {"version": VERSION, "start": start, "end": end, "complete": not incomplete, "incomplete": incomplete,
            "measured_incomplete": sorted(measured, key=_of_host), "nodes": nodes_out, "shared": shared, "jobs": jobs}  # fmt: skip


def _of_host(line):
    """The order of the "HOST: what it lacks" lines: the hosts' own (site.host_key)."""
    return order.host(line.partition(":")[0])


def labs_active(members, day):
    """The labs with an active member on DAY (a member's ends is their last day)."""
    iso = day.isoformat()
    return sorted(
        {m["group"] for m in members.values() if m.get("group") and (not m.get("ends") or m["ends"] >= iso)}
    )


def pools_now(label):
    """LABEL (partition_labels') as a report of today says it: without the partitions the
    site no longer has, vocab.PAST where it has none of them."""
    have = order.site_pools()
    return "+".join(p for p in label.split("+") if not have or p in have) or vocab.PAST


def partition_labels(partitions, leave_out=()):
    """{node: its partitions' names joined with +} of scontrol's PARTITIONS, those named in
    LEAVE_OUT (the administrators' own) left out where a node has another."""
    out = {}
    for p in partitions:
        if p.get("name") in leave_out:
            continue
        for node in slurm.hostnames(((p.get("nodes") or {}).get("configured")) or ""):
            out.setdefault(node, []).append(p.get("name") or "")
    return {n: "+".join(sorted(set(names), key=order.pool)) for n, names in out.items()}


# --- The period's report ----------------------------------------------------------------


def lab_of(job, groups):
    """A run's lab: its user's in GROUPS (the day's {login: lab}), else (no groups: the
    site groups by account) its Slurm account."""
    if groups:
        return groups.get(job["user"]) or UNASSIGNED
    return job["account"] or UNASSIGNED


def by_rating(job):
    """What a run is charged by its ratings: the minutes its nodes were not measured. A day
    computed before they were kept apart gives the whole of it."""
    if job.get("allocated_complete", True):
        return 0.0
    return job.get("unmeasured_rated_kwh", job["rated_kwh"])


def charged(job):
    """A run's own energy in the report: its allocated figure, and its rated one for the
    minutes its nodes were not measured, which needs no measurement. Nothing for them would
    let whoever ran while the monitoring was away go free."""
    if "unmeasured_rated_kwh" in job or job.get("allocated_complete", True):
        return job["allocated_kwh"] + by_rating(job)
    return by_rating(job)


def report(days, cfg, exclude=()):
    """Each lab's energy over DAYS ({date: ledger}) as the report shows it. The runs of the
    logins in EXCLUDE (who operate the cluster and pay for none) are the pool's, beside
    the maintenance."""
    labs, pool = {}, {"idle": {}, "shared": {}, "maintenance": 0.0}
    rated_for, rated_days = 0.0, []  # what charged() took from the ratings, and the days it did
    measured_pool, total_measured = 0.0, 0.0
    pool_days = []  # (that day's pool in kWh, the labs active that day)
    unknown = {"runs": {}, "kwh": 0.0}  # unknown_runs(): their seconds by run, what they are charged

    def lab(name):
        return labs.setdefault(name, {"direct": 0.0, "common": 0.0, "measured": 0.0, "rated": 0.0, "days": 0})

    for day, led in sorted(days.items()):
        today = 0.0
        for node, o in led["nodes"].items():
            named = pools_now(o["partition"]) if o["partition"] else node
            pool["idle"][named] = pool["idle"].get(named, 0.0) + o["idle_allocated_kwh"]
            today += o["idle_allocated_kwh"]
            measured_pool += o["idle_measured_kwh"]
            total_measured += o["wall_kwh"]
        for host, o in led["shared"].items():
            pool["shared"][host] = pool["shared"].get(host, 0.0) + o["wall_kwh"]
            today += o["wall_kwh"]
            measured_pool += o["wall_kwh"]
            total_measured += o["wall_kwh"]
        theirs = {(u["job_id"], u["start"]): u["seconds"] for u in led.get("unknown_runs", [])}
        for run_, seconds in theirs.items():
            unknown["runs"][run_] = unknown["runs"].get(run_, 0) + seconds
        for job in led["jobs"]:
            if theirs and (job["job_id"], job["start"]) in theirs:
                unknown["kwh"] += charged(job)
            if job["maintenance"] or job["user"] in exclude:
                pool["maintenance"] += job["allocated_kwh"]
                today += job["allocated_kwh"]
                measured_pool += job["measured_kwh"]
                continue
            rec = lab(lab_of(job, led.get("groups")))
            rec["direct"] += charged(job)
            if by_rating(job):
                rated_for += by_rating(job)
                rated_days += [day] if rated_days[-1:] != [day] else []
            rec["measured"] += job["measured_kwh"]
            rec["rated"] += job["rated_kwh"]
        active = led.get("labs_active") or []
        for name in active:
            lab(name)["days"] += 1
        pool_days.append((today, active))
    pool_total = sum(p for p, _ in pool_days)
    if cfg["pool_split"] == "equal":
        unshared = 0.0
        for amount, active in pool_days:
            if not active:
                unshared += amount
            for name in active:
                lab(name)["common"] += amount / len(active)
    elif cfg["pool_split"] == "users":
        ran = [r for name, r in labs.items() if r["direct"] > 0 and name != UNASSIGNED]
        unshared = 0.0 if ran else pool_total
        for r in ran:
            r["common"] = pool_total / len(ran)
    else:
        direct = sum(r["direct"] for r in labs.values())
        unshared = pool_total if direct <= 0 else 0.0
        for r in labs.values():
            r["common"] = pool_total * r["direct"] / direct if direct > 0 else 0.0
    totals = {f: sum(r[f] for r in labs.values()) for f in ("direct", "measured", "rated")}
    grand = sum(r["direct"] + r["common"] for r in labs.values())
    rows = []
    for name, r in sorted(labs.items(), key=lambda x: (-(x[1]["direct"] + x[1]["common"]), x[0])):
        total = r["direct"] + r["common"]
        rows.append({
            "lab": name, "direct_kwh": r["direct"], "common_kwh": r["common"], "total_kwh": total,
            "percent": 100 * total / grand if grand > 0 else 0.0, "days_active": r["days"],
            "measured_kwh": r["measured"], "measured_percent": _pct(r["measured"], totals["measured"]),
            "rated_kwh": r["rated"], "rated_percent": _pct(r["rated"], totals["rated"]),
        })  # fmt: skip
    # A node's label may name several partitions (partition_labels): it stands at its first.
    idle = dict(sorted(pool["idle"].items(), key=lambda r: order.first_pool(r[0].split("+"))))
    shared_hosts = dict(sorted(pool["shared"].items(), key=lambda r: order.host(r[0])))
    first, last = min(days), max(days)
    return {
        "from": first.isoformat(), "to": last.isoformat(), "pool_split": cfg["pool_split"],
        "bill_figure": cfg["bill_figure"], "labs": rows, "measured_total_kwh": total_measured,
        "pool": {"total_kwh": pool_total, "unshared_kwh": unshared, "idle_by_partition_kwh": idle,
                 "shared_hosts_kwh": shared_hosts, "maintenance_kwh": pool["maintenance"]},
        "measured_pool_kwh": measured_pool, "charged_by_rating_kwh": rated_for,
        "charged_by_rating_days": [d.isoformat() for d in rated_days],
        "unknown_runs": {"count": len(unknown["runs"]), "hours": sum(unknown["runs"].values()) / 3600,
                         "kwh": unknown["kwh"], "job_ids": sorted({j for j, _ in unknown["runs"]})},
        "incomplete_days": gaps(days, wall=True), "measured_incomplete_days": gaps(days, wall=False),
    }  # fmt: skip


def gaps(days, wall):
    """{day: what it lacks}: the hosts' WALL power, which the allocated figure and the pool
    stand on, or what the measured figure alone needs. A day computed before the two were
    kept apart has both in one list."""
    out = {}
    for d, led in sorted(days.items()):
        said = [*led["incomplete"], *led.get("measured_incomplete", [])]
        mine = [x for x in said if (": wall " in x) == wall]
        if mine:
            out[d.isoformat()] = mine
    return out


def _listed(days):
    """DAYS, as the report's model has them, in a text."""
    return dates.listed(datetime.date.fromisoformat(d) for d in days)


def _pct(value, total):
    return 100 * value / total if total > 0 else 0.0


def render_text(model):
    """The report as plain text: the section the usage bill can carry."""
    out = [
        f"Energy use {model['from']} ~ {model['to']}: {model['measured_total_kwh']:.1f} kWh measured",
        f"Common pool {model['pool']['total_kwh']:.1f} kWh, split {model['pool_split']}"
        + {
            "equal": " among the labs with an active member, by days active",
            "users": " equally among the labs that ran a job",
            "direct": " by direct energy",
        }[model["pool_split"]],
        "",
        f"{'lab':24} {'direct kWh':>11} {'common kWh':>11} {'total kWh':>10} {'%':>6}"
        f" {'measured kWh':>13} {'%':>6} {'rated kWh':>10} {'%':>6}",
    ]
    for r in model["labs"]:
        out.append(
            f"{r['lab'][:24]:24} {r['direct_kwh']:11.1f} {r['common_kwh']:11.1f} {r['total_kwh']:10.1f}"
            f" {r['percent']:6.2f} {r['measured_kwh']:13.1f} {r['measured_percent']:6.2f}"
            f" {r['rated_kwh']:10.1f} {r['rated_percent']:6.2f}"
        )
    pool = model["pool"]
    out += ["", "Common pool:"]
    out += [f"  idle {p}: {v:.1f} kWh" for p, v in pool["idle_by_partition_kwh"].items()]
    out += [f"  shared host {h}: {v:.1f} kWh" for h, v in pool["shared_hosts_kwh"].items()]
    out.append(f"  maintenance: {pool['maintenance_kwh']:.1f} kWh")
    if pool["unshared_kwh"]:
        out.append(f"  not shared (no lab to share it): {pool['unshared_kwh']:.1f} kWh")
    if model["charged_by_rating_kwh"]:
        out += [
            "",
            f"Charged by the ratings, for the minutes nodes were not measured: {model['charged_by_rating_kwh']:.1f} kWh "
            f"({_listed(model['charged_by_rating_days'])})",
        ]
    unknown = model["unknown_runs"]
    if unknown["count"]:
        out += [
            "",
            f"Runs accounting holds as running that the controller does not know: {unknown['count']}, "
            f"{unknown['hours']:.1f} h, {unknown['kwh']:.1f} kWh charged ({', '.join(unknown['job_ids'])})",
        ]
    if model["bill_figure"]:
        out += ["", f"The bill would use the {model['bill_figure']} figure."]
    if model["incomplete_days"]:
        out += ["", "Incomplete days (minutes not measured, not guessed):"]
        out += [f"  {d}: {'; '.join(why)}" for d, why in model["incomplete_days"].items()]
    if model["measured_incomplete_days"]:
        out += ["", "Minutes the measured figure alone lacks (a GPU's metrics, or the run holding it):"]
        out += [f"  {d}: {'; '.join(why)}" for d, why in model["measured_incomplete_days"].items()]
    return "\n".join(out) + "\n"


# --- Files and commands -----------------------------------------------------------------


def day_path(cfg, day):
    return Path(cfg["dir"]) / "days" / f"{day.isoformat()}.json"


def read_day(cfg, day):
    """DAY's ledger, or None where it has none. One that is there and cannot be read or is
    damaged raises (files.read_state): computed over, it would lose whose labs were charged."""
    return read_state(str(day_path(cfg, day)), "energy-ledger", refuse=True)


def lacks(cfg, day):
    """Whether DAY is still to compute: it has no ledger, or one that cannot be read, which
    make_day says and leaves as it is."""
    try:
        return read_day(cfg, day) is None
    except OSError:
        return True


def make_day(cfg, day, api=None, run=slurm.run, maintenance=None, now=None):
    """Compute DAY's ledger and write it. The labs active that day and each person's lab
    are kept from an earlier run: a re-run after someone left still charges their lab."""
    from . import accounting

    start, end = day_bounds(day)
    now = int(now or time.time())
    if end > now:
        raise ValueError(f"{day} has not ended")
    before = read_day(cfg, day)
    api = api or Prometheus(cfg["prometheus"])
    runs = read_runs(start, end, run)
    # After accounting: a run that ended in between is still in the controller's list.
    known = {j["job_id"] for j in slurm.parse("jobs", run(*slurm.QUERIES["jobs"][0]))["jobs"]}
    found = maintenance or accounting.maintenance(
        slurm.sacct_time(start), slurm.sacct_time(end),
        admin_groups=set(cfg["maintenance"]["admin_groups"]), reservations=set(cfg["maintenance"]["reservations"]),
        run=run,
    )  # fmt: skip
    wall, gpu, held = read_power(api, start, end, cfg["max_gap_minutes"])
    partitions = partition_labels(
        slurm.parse("partitions", run(*slurm.QUERIES["partitions"][0]))["partitions"], found.partitions
    )
    led = compute_day(start, end, runs, wall, gpu, held, cfg, partitions,
                      lambda r: accounting.is_maintenance(r["job"], found))  # fmt: skip
    if before and _lost(before, led) > 0:
        raise RuntimeError(
            f"Prometheus holds {_lost(before, led)} minutes of wall power less than when it was computed; "
            "the ledger keeps what it has"
        )
    led["day"] = day.isoformat()
    led["labs_active"] = (before or {}).get("labs_active") or labs_active(cfg["members"], day)
    led["groups"] = {**{n: m["group"] for n, m in cfg["members"].items()}, **(before or {}).get("groups", {})}
    led["unknown_runs"] = unknown_runs(runs, known, start, end, cfg["compute_nodes"])
    led["computed"] = now
    path = day_path(cfg, day)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(str(path), json.dumps(led, indent=1, sort_keys=True) + "\n")
    return led


def _lost(before, led):
    """The minutes of wall power LED lacks on the nodes of BEFORE, the same day computed
    earlier, more than BEFORE did: Prometheus has let go of them since."""
    lacked = [
        (led["nodes"].get(node, o)["wall_missing_minutes"], o["wall_missing_minutes"])
        for node, o in before["nodes"].items()
    ]
    return sum(now for now, _ in lacked) - sum(then for _, then in lacked)


def relabel(cfg, day):
    """DAY's ledger with each person of the roster under their lab of now, and the labs active
    by it; nothing is computed again. Who left the roster since keeps the lab they had. How
    many people changed."""
    led = read_day(cfg, day)
    if led is None:
        raise RuntimeError("the ledger does not have it")
    had = led.get("groups") or {}
    now = {**had, **{n: m["group"] for n, m in cfg["members"].items()}}
    led["groups"], led["labs_active"] = now, labs_active(cfg["members"], day)
    write_atomic(str(day_path(cfg, day)), json.dumps(led, indent=1, sort_keys=True) + "\n")
    return sum(had.get(n) != lab for n, lab in now.items())


def make_days(cfg, days, labs_of_now=False):
    """Each of DAYS in turn, a line on each; those that failed. One that cannot be computed
    keeps none of the others back. LABS_OF_NOW: relabel() alone."""
    failed = []
    for day in days:
        try:
            if labs_of_now:
                print(f"{day}: {relabel(cfg, day)} people under another lab than before")
                continue
            led = make_day(cfg, day)
        except (slurm.Error, OSError, RuntimeError, ValueError) as e:
            failed.append(day)
            done = "relabelled" if labs_of_now else "computed"
            print(f"energy-ledger: {day} is not {done}: {e}", file=sys.stderr)
            continue
        print(
            f"{day}: {len(led['jobs'])} runs, "
            + ("complete" if led["complete"] else "incomplete: " + "; ".join(led["incomplete"]))
        )
    return failed


def period_days(cfg, first, last):
    days, missing = {}, []
    d = first
    while d <= last:
        led = read_day(cfg, d)
        if led is None:
            missing.append(d.isoformat())
        else:
            days[d] = led
        d += datetime.timedelta(days=1)
    if missing:
        raise Incomplete(f"the ledger has no {', '.join(missing)}: run energy-ledger day --date for each")
    return days


def publish(cfg, today=None):
    """The month so far per lab and figure, and when the newest day was computed, as
    textfile metrics."""
    today = today or datetime.date.today()
    first = today.replace(day=1)
    days = {}
    d = first
    while d < today:
        led = read_day(cfg, d)
        if led is not None:
            days[d] = led
        d += datetime.timedelta(days=1)
    values = {}
    kept = kept_days(cfg)
    last = (read_day(cfg, kept[-1]) or {}) if kept else {}
    computed = last.get("computed")
    if computed:
        # When the newest day was computed: a deploy's publish does not make it fresh.
        values[key("energy_ledger_last_success_timestamp_seconds")] = computed
    if "unknown_runs" in last:
        held = [last["end"] - u["start"] for u in last["unknown_runs"]]  # since each began
        values[key("energy_ledger_unknown_runs")] = len(held)
        values[key("energy_ledger_unknown_run_hours")] = round(sum(held) / 3600, 1)
    if days:
        model = report(days, cfg)
        values[key("energy_ledger_month_incomplete_days")] = len(model["incomplete_days"])
        for r in model["labs"]:
            for figure, field in (("allocated", "direct_kwh"), ("common", "common_kwh"), ("total", "total_kwh"),
                                  ("measured", "measured_kwh"), ("rated", "rated_kwh")):  # fmt: skip
                values[key("energy_ledger_month_kwh", lab=r["lab"], figure=figure)] = round(r[field], 3)
    write_textfile(os.path.join(cfg["textfile_dir"], cfg["textfile"]), render(values), cfg["metrics_file"])


def kept_days(cfg):
    """The days the ledger holds, the oldest first."""
    found = matching(os.path.join(glob.escape(cfg["dir"]), "days", "????-??-??.json"))
    return [datetime.date.fromisoformat(Path(p).stem) for p in found]


def _began(cfg):
    """The oldest day the ledger holds (today where none)."""
    return (kept_days(cfg) or [datetime.date.today()])[0]


def _month(text):
    """The first day of a month, YYYY-MM (an argparse type)."""
    return datetime.date.fromisoformat(text + "-01")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="energy-ledger", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="command", required=True)
    d = sub.add_parser("day", help="compute a day's ledger")
    d.add_argument("config")
    d.add_argument("--date", type=datetime.date.fromisoformat)
    d.add_argument("--from", dest="first", type=datetime.date.fromisoformat, help="with --to: those days")
    d.add_argument("--to", dest="last", type=datetime.date.fromisoformat)
    d.add_argument("--labs-of-now", action="store_true",
                   help="compute nothing: put each person of those days under their lab of now")  # fmt: skip
    r = sub.add_parser("report", help="each lab's energy over a period")
    r.add_argument("config")
    r.add_argument("--month", type=_month, help="YYYY-MM (default: the last month that ended)")
    r.add_argument("--from", dest="first", type=datetime.date.fromisoformat)
    r.add_argument("--to", dest="last", type=datetime.date.fromisoformat)
    r.add_argument("--json", action="store_true")
    r.add_argument("--write", action="store_true", help="keep it in dir/reports")
    p = sub.add_parser("publish", help="the month so far as metrics")
    p.add_argument("config")
    args = ap.parse_args(argv)
    if args.command == "day" and ((args.first is None) != (args.last is None) or (args.date and args.first)):
        ap.error("--from and --to go together, without --date")
    if args.command == "day" and args.labs_of_now and not (args.date or args.first):
        ap.error("--labs-of-now needs the days: --date, or --from and --to")
    return run_main("energy-ledger", lambda: _main(ap, args))


def _main(ap, args):
    cfg = load_config(args.config)
    today = datetime.date.today()
    if args.command == "day":
        if args.date or args.first:
            first, last = args.first or args.date, args.last or args.date
            if first > last:
                ap.error(f"--from {first} is after --to {last}")
            todo = [first + datetime.timedelta(days=n) for n in range((last - first).days + 1)]
        else:
            todo = [today - datetime.timedelta(days=n) for n in range(cfg["catch_up_days"] + 1, 0, -1)]
            todo = [d for d in todo if d == today - datetime.timedelta(days=1) or lacks(cfg, d)]
        failed = make_days(cfg, todo, args.labs_of_now)
        publish(cfg, today)
        if today.day == 1 and not (args.date or args.first):
            first = (today - datetime.timedelta(days=1)).replace(day=1)
            try:
                write_report(cfg, report(period_days(cfg, first, today - datetime.timedelta(days=1)), cfg))
            except Incomplete as e:
                print(f"energy-ledger: no report of {first:%Y-%m}: {e}", file=sys.stderr)
                # Tried this once alone: a failed run says it. The month the ledger began in has none.
                failed += [first] if _began(cfg) <= first else []
        return 1 if failed else 0
    if args.command == "publish":
        publish(cfg, today)
        return 0
    if args.month or args.first:
        first = args.month or args.first
    else:
        first = (today.replace(day=1) - datetime.timedelta(days=1)).replace(day=1)
    last = args.last or (
        (first.replace(day=28) + datetime.timedelta(days=4)).replace(day=1) - datetime.timedelta(days=1)
    )
    if first > last:
        ap.error(f"the report would begin on {first} and end on {last}")
    try:
        model = report(period_days(cfg, first, last), cfg)
    except Incomplete as e:
        print(f"energy-ledger: {e}", file=sys.stderr)
        return 1
    text = json.dumps(model, indent=1, sort_keys=True) + "\n" if args.json else render_text(model)
    if args.write:
        write_report(cfg, model)
    sys.stdout.write(text)
    return 0


def write_report(cfg, model):
    """Keep MODEL as dir/reports/FROM_TO.json and .txt (the month's, written on the 1st)."""
    base = Path(cfg["dir"]) / "reports" / f"{model['from']}_{model['to']}"
    base.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(f"{base}.json", json.dumps(model, indent=1, sort_keys=True) + "\n")
    write_atomic(f"{base}.txt", render_text(model))


if __name__ == "__main__":
    sys.exit(main())
