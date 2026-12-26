"""gpu_diag_idle: NVIDIA's DCGM diagnostics on every GPU node, between its jobs.

    gpu-diag-idle run CONFIG [--node NODE] [--dry-run]   one look at the GPU nodes
    gpu-diag-idle publish CONFIG                         the metrics from the kept state

A node is diagnosed only while no job is on it, and no job is ever stopped for it. A look
(a timer's, every few minutes) reads Slurm and does at most one diagnosis:

  1. a node is due period_days after its last diagnosis; an idle one is taken as it is;
  2. a cluster kept busy has no idle node for months, so one that jobs are using is
     reserved from the moment Slurm has its last job end by (their time limits). Jobs that
     end before then still start on it; the ones that would not wait or go elsewhere. The
     start is moved up at every look as jobs end early, and the node diagnosed as soon as
     it is empty. No more than reserved_nodes are reserved at once (0: none, idle nodes
     alone), first the one whose jobs end soonest, a day it has gone without a diagnosis
     counting as a day sooner. By the end of its jobs alone the same few nodes came round
     again and others were never reached: so, one that has waited longer than another by the
     longest time limit goes before it whatever runs on it;
  3. a node is due at once when it has booted since its last diagnosis (an image's
     first boot, a power cycle, a repair), or was drained by a failure and is back.

A node that is drained, down, rebooting, powered down or in someone else's reservation is
left alone, and one reserved that becomes so is freed. A job without an end cannot be
waited for: its node is never reserved. One whose diagnosis could not run is left for
RETRY. --node asks for one node now, whenever it was last diagnosed.

The reservation is MAINT (accounted as maintenance) without IGNORE_JOBS, so Slurm itself
refuses to make it, or to move it, over a job that would still run: a job that landed
since the look costs a try, never the job. MAINT also lets it overlap other reservations,
which Slurm then does not refuse, so those are read and kept clear of here. It is kept by
slurmctld through a restart, and needs no memory here: the next look finds it by its name.
Should this program die, PURGE_COMP frees the node after PURGE_MINUTES without a job of
the reservation. A node held is diagnosed so:

  1. `dcgmi diag -r LEVEL -j` runs as a Slurm job inside the reservation, holding every
     GPU of the node, so accounting and sq show them used and the job's cgroup gives the
     devices;
  2. a test result of Fail is the GPUs' verdict; anything else that is not a clean pass
     (the host engine unreachable, a timeout, output it cannot read, a non-zero exit
     without a failed test) is the tool's, never the node's;
  3. a failure is run once more in the same reservation: failed twice, the node is
     drained (drain_on_failure) with the reason "gpu-diag: <tests>", which neither NHC
     nor the maintenance resume lifts, unless it has another reason by then (read
     again: a reason not gpu-diag's is never written over); failed then passed, it stays
     in service and is reported as flaky;
  4. the reservation is deleted.

The monthly update of the nodes (cluster_tools.rolling_updates) empties each one anyway:
it holds the node before its reboot (hold_for_reboot) and has it diagnosed once it is back
(diagnose_held), in the same way.

The result of each node goes to node_exporter textfile metrics (gpu_diag_idle_*), which the
alerts read, and to a state file, written as soon as the node is done; the last raw output
of each node is kept beside it. Python 3.9 or newer, standard library only.
"""

import argparse
import json
import math
import os
import sys
import time

from . import config, dates, order, slurm, vocab
from .cli import run_main
from .exits import CannotRun
from .files import alone, damaged, held, write_atomic
from .prom import series

CONFIG_KEYS = {
    "level": int,
    "timeouts": dict,
    "period_days": (int, float),
    "drain_on_failure": bool,
    "reservation_prefix": str,
    "textfile_dir": str,
    "textfile": str,
    "metrics_file": str,
    "state_file": str,
    "raw_dir": str,
}
# The host engine dcgmi asks (its --host: unix://<socket> where roles/nvidia_dcgm puts it);
# "" (configs written before it) is dcgmi's default.
# reserved_nodes and overdue_days: a config written before them reserves
# no node, as then (with_ages).
CONFIG_OPTIONAL = {
    "hostengine": str,
    "program": str,
    "reserved_nodes": int,
    "overdue_days": (int, float),
}
CONFIG_RETIRED = {"budget_seconds": "2026-12-26"}  # a look diagnoses one node at most
# What is recorded of a node's last try. pass, fail and flaky are a diagnosis (they count
# for the period); error is not.
RESULTS = ("pass", "fail", "flaky", "error")
DIAGNOSED = ("pass", "fail", "flaky")
# The drain reason of a confirmed failure, the failed tests after it: neither NHC nor the
# maintenance resume lifts it, and it is the only reason this tool writes over.
REASON = "gpu-diag: "
DAY = 86400
# How long a node whose diagnosis could not run is left before another try: each one holds
# the node, and what broke the tool is a person's to mend (GpuDiagError).
RETRY = DAY
# How long a reservation that has begun may stand without a job of its own before Slurm
# ends it (PURGE_COMP): three looks, should this program be gone.
PURGE_MINUTES = 15
# How long a record waits for another's to be written, which takes no time.
STATE_WAIT = 60
# The flags of a node with no job on it: nothing taken out, nothing completing. PLANNED is
# one the scheduler keeps free for a job still waiting for others; the other two are what
# a reservation of ours that has begun adds.
FREE = frozenset(("IDLE", "PLANNED"))
RESERVED = frozenset(("RESERVED", "MAINTENANCE"))
# A node Slurm is rebooting, or powers down and up by itself: not one to hold.
AWAY = frozenset(("REBOOT_REQUESTED", "REBOOT_ISSUED", "POWER_DOWN", "POWERED_DOWN", "POWERING_DOWN",
                  "POWERING_UP"))  # fmt: skip


def check_config(cfg):
    """CFG, refused (config.ConfigError) where a look could not run as configured."""
    if str(cfg["level"]) not in {str(k) for k in cfg["timeouts"]}:
        raise config.ConfigError(f"level {cfg['level']} has no timeout in timeouts")
    if cfg["level"] < 1:
        raise config.ConfigError("level must be 1 or more (dcgmi diag -r)")
    if not 0 < cfg["period_days"] < cfg["overdue_days"]:
        raise config.ConfigError("0 < period_days < overdue_days must hold")
    if cfg["reserved_nodes"] < 0:
        raise config.ConfigError("reserved_nodes must be 0 or more")
    return cfg


def with_ages(cfg):
    """CFG with what a config written before its keys left out."""
    return {"reserved_nodes": 0, "overdue_days": 4 * cfg["period_days"], **cfg}


def load_config(path):
    return check_config(with_ages(config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL, CONFIG_RETIRED)))


def timeout_of(cfg):
    return int({str(k): v for k, v in cfg["timeouts"].items()}[str(cfg["level"])])


# --- Choosing nodes ----------------------------------------------------------------


def node_gres(node):
    """The --gres request for every GPU of NODE ("gpu:<type>:8", types joined by commas),
    or "" for a node without GPUs."""
    gpus = slurm.node_gpus(node.get("gres"))
    return ",".join(
        f"gpu:{t}:{n}" if t else f"gpu:{n}"
        for t, n in sorted(gpus.items(), key=lambda g: order.gpu_type(g[0]))
    )


def empty(node, reservation=""):
    """Whether NODE has no job and may be taken: free, in no reservation but RESERVATION."""
    flags = vocab.node_flags(node["state"])
    ours = bool(reservation) and node.get("reservation") == reservation
    return "IDLE" in flags and flags <= (FREE | RESERVED if ours else FREE) and (
        ours or not node.get("reservation")
    )  # fmt: skip


def away(node, reservation=""):
    """Why NODE is not one to diagnose ("" when it is, busy or not): out of service, on its
    way out, or in a reservation that is not RESERVATION."""
    state, inside = node["state"], node.get("reservation") or ""
    ours = bool(reservation) and inside == reservation
    if not ours and (inside or vocab.node_flags(state) & RESERVED):
        return f"in the reservation {inside or '(not named)'}"
    if vocab.node_class(state) in ("down", "drain") or vocab.node_flags(state) & AWAY:
        return node.get("reason") or vocab.node_state(state)
    return ""


def due(node, record, cfg, now):
    """Whether NODE, whose last try RECORD is ({} for none), is to be diagnosed at NOW (the
    module's docstring, 1 and 3)."""
    diagnosed, boot = record.get("diagnosed", 0), slurm.num(node.get("boot_time")) or 0
    tried = record.get("attempted", 0)
    if record.get("result") == "error" and now - tried < RETRY and boot <= tried:
        return False
    return diagnosed <= now - cfg["period_days"] * DAY or boot > diagnosed or bool(record.get("drained"))


def reservations(records):
    """{name: {"nodes", "start", "end"}} of Slurm's reservation RECORDS."""
    return {
        r["name"]: {
            "nodes": frozenset(slurm.hostnames(r["node_list"])),
            "start": slurm.num(r["start_time"]) or 0,
            "end": slurm.num(r["end_time"]) or math.inf,
        }
        for r in records
    }


def clash(name, start, cfg, booked):
    """The reservation of BOOKED, other than its own, that has the node NAME within its hold
    from START, or ""."""
    end, own = start + hold_minutes(cfg) * 60, reservation_of(cfg, name)
    return next((other for other, r in sorted(booked.items())
                 if other != own and name in r["nodes"] and r["start"] < end and start < r["end"]), "")  # fmt: skip


# --- One diagnostic run --------------------------------------------------------------


def tests_in(data):
    """[(test name, [result statuses])] found anywhere in DATA, a parsed `dcgmi diag -j`.
    DCGM's documentation shows {"category", "tests": [...]}; its source wraps the
    categories in {"DCGM Diagnostic": {"test_categories": [...]}}: both are read."""
    found = []
    if isinstance(data, dict):
        tests = data.get("tests")
        if isinstance(tests, list):
            for test in tests:
                if isinstance(test, dict) and "name" in test:
                    statuses = [r.get("status", "") for r in test.get("results") or [] if isinstance(r, dict)]
                    summary = (test.get("test_summary") or {}).get("status")
                    found.append((str(test["name"]), statuses + ([summary] if summary else [])))
        for key, value in data.items():
            if key != "tests":
                found += tests_in(value)
    elif isinstance(data, list):
        for item in data:
            found += tests_in(item)
    return found


def runtime_error(data):
    """The runtime_error DCGM reports instead of results, or None."""
    if isinstance(data, dict):
        if data.get("runtime_error"):
            return str(data["runtime_error"])
        for value in data.values():
            found = runtime_error(value)
            if found:
                return found
    return None


# The statuses `dcgmi diag -j` writes for a result (DCGM dcgmi/Diag.cpp
# HelperDisplayDiagResult, as HelperJsonAddResult calls it: Pass, Skip, Fail, a warning
# written as Fail, a test not run left out), in that exact spelling. A run passes only
# when every status is one that does not fail; any other spelling is unread, never a pass.
FAIL = "Fail"
NOT_FAILING = frozenset(("Pass", "Skip"))


def verdict(returncode, output):
    """(result, failed tests, why) of one run: ("pass", [], "") when every result is
    one of NOT_FAILING and the exit is 0, ("fail", [tests], "") when any result says
    FAIL, or ("error", [], why) for everything else: no JSON, a runtime error, no test
    results, a status of another spelling, or a non-zero exit without a failed test."""
    start = output.find("{")
    try:
        data = json.loads(output[start:]) if start >= 0 else None
    except ValueError:
        data = None
    if data is None:
        return "error", [], f"unreadable output (exit {returncode})"
    error = runtime_error(data)
    if error:
        return "error", [], error
    tests = tests_in(data)
    failed = sorted({name for name, statuses in tests if FAIL in statuses})
    if failed:
        return "fail", failed, ""
    if not tests:
        return "error", [], f"no test results (exit {returncode})"
    unread = sorted({repr(s) for _, statuses in tests for s in statuses if s not in NOT_FAILING})
    if unread:
        return (
            "error",
            [],
            f"result status {', '.join(unread)} is neither a pass nor {FAIL!r} (exit {returncode})",
        )
    if returncode != 0:
        return "error", [], f"exit {returncode} without a failed test"
    return "pass", [], ""


def diag_args(node, reservation, gres, level, timeout, hostengine="", program="dcgmi"):
    """srun's arguments for one run on NODE inside RESERVATION, holding GRES (as root, an
    administrator's job: job_submit.lua lets it past the users' rules, tests R6), asking
    the host engine at HOSTENGINE (dcgmi's default when empty), through PROGRAM: dcgmi
    itself, or dcgm-diag (cluster_tools.dcgm_diag, one run per GPU model, which dcgmi diag
    needs on a node of two models)."""
    minutes = math.ceil(timeout / 60)
    return [
        f"--reservation={reservation}", f"--nodelist={node}", "--nodes=1", "--ntasks=1",
        "--exclusive", f"--gres={gres}", f"--time={minutes}", "--job-name=gpu-diag", "--quiet",
        *([program] if program != "dcgmi" else ["dcgmi", "diag"]),
        *(["--host", hostengine] if hostengine else []), "-r", str(level), "-j",
    ]  # fmt: skip


def run_diag(node, reservation, gres, cfg):
    """(result, failed, why, raw output) of one run on NODE inside RESERVATION."""
    timeout = timeout_of(cfg)
    rc, out, err = slurm.step(
        "srun",
        *diag_args(
            node,
            reservation,
            gres,
            cfg["level"],
            timeout,
            cfg.get("hostengine", ""),
            cfg.get("program", "dcgmi"),
        ),
        timeout=timeout + 120,
    )
    result, failed, why = verdict(rc, out)
    if result == "error" and err:
        why = f"{why}: {err.splitlines()[-1]}"
    return result, failed, why, out


# --- One node ------------------------------------------------------------------------


def reservation_args(name, node, minutes, flags, start="now"):
    """scontrol's arguments for the reservation that holds NODE."""
    return [
        "create", "reservation", f"ReservationName={name}", f"Nodes={node}",
        f"StartTime={start}", f"Duration={minutes}", "Users=root", f"Flags={flags}",
    ]  # fmt: skip


def clock(when, now):
    """WHEN as scontrol takes a time, in this host's zone; "now" once it is NOW or past."""
    return "now" if when <= now else dates.second(when).replace(" ", "T")


def hold_minutes(cfg):
    """How long a node is held from the start of its reservation: until a look finds it empty
    (Slurm ends it at PURGE_MINUTES), then two runs and a margin."""
    return PURGE_MINUTES + math.ceil((2 * timeout_of(cfg) + 300) / 60)


def reservation_of(cfg, name):
    """The reservation that holds the node NAME between its jobs."""
    return f"{cfg['reservation_prefix']}-{name}"


def update_reservation_of(cfg, name):
    """The reservation that holds the node NAME through its monthly update: of another name,
    or a look would take it for its own and diagnose the node before its reboot."""
    return f"{cfg['reservation_prefix']}-update-{name}"


def reserve(name, cfg, start, now):
    """Hold the node NAME from START. Raises slurm.Error where a job on it may run past START."""
    slurm.run("scontrol", *reservation_args(
        reservation_of(cfg, name), name, hold_minutes(cfg), f"MAINT,PURGE_COMP={PURGE_MINUTES}", clock(start, now)))  # fmt: skip


def move_up(name, cfg, start, now):
    """The hold of the node NAME, not begun yet, begun at START instead. Raises slurm.Error, the
    hold as it was, where a job on it may run past START."""
    slurm.run(
        "scontrol", "update", f"ReservationName={reservation_of(cfg, name)}", f"StartTime={clock(start, now)}"
    )


def hold_for_reboot(name, cfg, seconds):
    """Hold the node NAME, whose jobs still run (IGNORE_JOBS), for its diagnosis after the
    reboot it is asked for (cluster_tools.rolling_updates): no job lands on it between
    Slurm's resume and the diagnosis. It ends by itself after SECONDS and two runs. One
    left from an earlier try goes first (Slurm keeps one a job is running in). Raises
    slurm.Error where Slurm refuses it."""
    reservation = update_reservation_of(cfg, name)
    try:
        slurm.run("scontrol", "delete", f"ReservationName={reservation}")
    except slurm.Error:
        pass  # none, as it should be
    minutes = math.ceil((seconds + 2 * timeout_of(cfg) + 300) / 60)
    slurm.run("scontrol", *reservation_args(reservation, name, minutes, "MAINT,IGNORE_JOBS"))


def release(reservation, log=print):
    """Delete RESERVATION, so its node takes jobs again."""
    try:
        slurm.run("scontrol", "delete", f"ReservationName={reservation}")
    except slurm.Error as e:  # it ends by itself at its Duration
        log(f"gpu-diag-idle: {reservation} stays until it ends: {e}", file=sys.stderr)


def diagnose_held(name, cfg, log=print):
    """The record of the node NAME, held since before its reboot (hold_for_reboot),
    diagnosed and freed; kept with the others."""
    reservation = update_reservation_of(cfg, name)
    node = read_node(name)
    if node is None:
        release(reservation, log)
        return {"result": "error", "failed": [], "why": "Slurm no longer knows the node", "drained": False,
                "raw": ""}  # fmt: skip
    rec = diagnose(node, reservation, cfg, log)
    note(cfg, name, rec)
    return rec


def read_node(name):
    """The node NAME's Slurm record now (scontrol show node), or None when Slurm no longer
    knows it."""
    found = [n for n in slurm.load("nodes", name)["nodes"] if n["name"] == name]
    return found[0] if found else None


def own_reason(reason):
    """Whether REASON is one this tool set (or none at all): the only reason it writes over."""
    return not reason or reason.startswith(REASON)


def diagnose(node, reservation, cfg, log=print):
    """The record of NODE, empty and held by RESERVATION: run (a failure confirmed), freed,
    and drained on a confirmed failure. Every Slurm call that fails is the tool's error,
    never the node's. The node is read again before it is drained: a reason someone else
    set since is never written over."""
    gres = node_gres(node)
    record = {"result": "error", "failed": [], "why": "", "drained": False, "raw": ""}
    try:
        result, failed, why, raw = run_diag(node["name"], reservation, gres, cfg)
        if result == "fail":
            again, failed_again, why, raw = run_diag(node["name"], reservation, gres, cfg)
            result = {"fail": "fail", "pass": "flaky"}.get(again, "error")
            failed = failed_again if again == "fail" else failed
            if again == "error":
                why = f"failed ({', '.join(failed)}), then the rerun could not run: {why}"
        record.update(result=result, failed=failed, why=why, raw=raw)
    finally:
        release(reservation, log)
    if record["result"] == "fail" and cfg["drain_on_failure"]:
        reason = REASON + ",".join(record["failed"])
        try:
            fresh = read_node(node["name"])
            theirs = (fresh or {}).get("reason") or ""
            if fresh is None:
                record["why"] = "not drained: Slurm no longer knows the node"
            elif not own_reason(theirs):
                # A drain over it would write its reason over theirs: the node is out
                # of service already, and its owner of that reason decides.
                record["why"] = f"not drained: it has another reason now ({theirs})"
            else:
                slurm.run("scontrol", "update", f"nodename={node['name']}", "state=drain", f"reason={reason}")
                record["drained"] = True
        except slurm.Error as e:
            record["why"] = f"not drained: {e}"
    return record


# --- Metrics -------------------------------------------------------------------------


def textfile(kept, cfg):
    """The metrics of KEPT (read_state): when the last look ended, and of each GPU node its
    last diagnosis, the result of its last try, since when it waits for one (its last, or
    when it was first seen), and when a reservation of it begins; with the age past which a
    node is overdue (overdue_days), which the alert compares."""
    lines = [
        "# HELP gpu_diag_idle_last_success_timestamp_seconds When the last look at the GPU nodes ended (0: none yet).",
        "# TYPE gpu_diag_idle_last_success_timestamp_seconds gauge",
        series("gpu_diag_idle_last_success_timestamp_seconds", {}, int(kept["looked"])),
        "# HELP gpu_diag_idle_overdue_after_seconds How long a GPU node may go without a diagnosis.",
        "# TYPE gpu_diag_idle_overdue_after_seconds gauge",
        series("gpu_diag_idle_overdue_after_seconds", {}, int(cfg["overdue_days"] * DAY)),
        "# HELP gpu_diag_idle_node_last_success_timestamp_seconds When a node's GPUs were last diagnosed (pass, fail or flaky).",
        "# TYPE gpu_diag_idle_node_last_success_timestamp_seconds gauge",
    ]
    nodes = sorted(kept["nodes"].items())
    for node, rec in nodes:
        if rec.get("diagnosed"):
            lines.append(
                series(
                    "gpu_diag_idle_node_last_success_timestamp_seconds", {"node": node}, int(rec["diagnosed"])
                )
            )
    lines += [
        "# HELP gpu_diag_idle_node_waiting_since_seconds When a node's GPUs were last diagnosed, or the node first seen.",
        "# TYPE gpu_diag_idle_node_waiting_since_seconds gauge",
    ]
    for node, seen in sorted(kept["seen"].items()):
        lines.append(
            series(
                "gpu_diag_idle_node_waiting_since_seconds",
                {"node": node},
                int(waiting_since(kept, node, seen)),
            )
        )
    lines += [
        "# HELP gpu_diag_idle_node_reserved_from_seconds When a node's reservation for its diagnosis begins: its jobs end by then.",
        "# TYPE gpu_diag_idle_node_reserved_from_seconds gauge",
    ]
    for node, start in sorted(kept["reserved"].items()):
        lines.append(series("gpu_diag_idle_node_reserved_from_seconds", {"node": node}, int(start)))
    lines += [
        "# HELP gpu_diag_idle_result 1 for the result of a node's last try; tests names the failed ones.",
        "# TYPE gpu_diag_idle_result gauge",
    ]
    for node, rec in nodes:
        labels = {"node": node, "result": rec["result"], "tests": ",".join(rec.get("failed") or []),
                  "drained": "yes" if rec.get("drained") else "no"}  # fmt: skip
        lines.append(series("gpu_diag_idle_result", labels, 1))
    return "\n".join(lines) + "\n"


def publish(cfg, kept):
    """Write the metrics of KEPT (read_state) to the kept file and the textfile directory."""
    text = textfile(kept, cfg)
    for path in (cfg["metrics_file"], os.path.join(cfg["textfile_dir"], cfg["textfile"])):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        write_atomic(path, text)


def is_time(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def is_record(value):
    """Whether VALUE is a node's record as note writes it."""
    return (
        isinstance(value, dict)
        and isinstance(value.get("result"), str)
        and all(is_time(value.get(k, 0)) for k in ("attempted", "diagnosed"))
        and isinstance(value.get("failed", []), list)
        and all(isinstance(t, str) for t in value.get("failed", []))
    )


# What the state file holds of each node, and what a value of it is.
KEPT = {"seen": is_time, "reserved": is_time, "nodes": is_record}


def read_state(cfg, holding=False):
    """{"looked": when the last look ended, "seen": {node: when first}, "reserved": {node: its
    reservation's start}, "nodes": {node: the record of its last try (note)}}. A damaged file
    is said and what is whole in it goes on, the rest afresh: a node without its record is
    due, one diagnosis a look, where a look that ends over it would diagnose none ever again.
    HOLDING its lock, about to write it anew, the damaged file is set aside first."""
    path, wrong = cfg["state_file"], ""
    try:
        with open(path) as f:
            data = json.load(f)
    except FileNotFoundError:
        data = {}
    except ValueError as e:
        data, wrong = {}, f"not JSON ({e})"
    if not isinstance(data, dict):
        data, wrong = {}, "not a JSON object"
    kept = {"looked": data.get("looked", 0)}
    if not is_time(kept["looked"]):
        kept["looked"], wrong = 0, "looked is no time"
    for part, whole in KEPT.items():
        found = data.get(part, {})
        if not isinstance(found, dict):
            found, wrong = {}, f"{part} is not an object"
        kept[part] = {node: value for node, value in found.items() if whole(value)}
        if lost := sorted(set(found) - set(kept[part])):
            wrong = f"{part}: damaged for {', '.join(lost)}"
    if wrong:
        damaged(path, "gpu-diag-idle", wrong, "going on with what is whole in it", holding)
    return kept


# --- The look ------------------------------------------------------------------------


def waiting_since(kept, name, now):
    """When the node NAME was last diagnosed by KEPT (read_state), or first seen: NOW for one
    not seen before."""
    return kept["nodes"].get(name, {}).get("diagnosed") or kept["seen"].get(name, now)


def keep_holds(nodes, booked, ends, cfg, now, act, log):
    """The holds made at earlier looks, brought up to now: BOOKED (changed too) loses those of
    nodes no longer to be diagnosed, and the others begin when the node's jobs now END. ACT
    makes a change in Slurm and says whether it took. Returns the nodes that are empty
    within their hold."""
    ready = []
    for name, node in sorted(nodes.items(), key=lambda n: order.host(n[0])):
        own = reservation_of(cfg, name)
        if own not in booked:
            continue
        hold = booked[own]
        other = clash(name, hold["start"], cfg, booked)
        why = away(node, own) or (f"the reservation {other} has it" if other else "")
        if why:
            log(f"gpu-diag-idle: {name}: no longer waited for: {why}")
            if act(name, release, own, log):
                del booked[own]
            continue
        # Without a job of its own on record a node still busy (one just started or just
        # ending) keeps its hold as it is.
        start = now if empty(node, own) else max(ends().get(name, hold["start"]), now)
        if hold["start"] > now and start < hold["start"] and act(name, move_up, name, cfg, start, now):
            hold["start"] = start
        if empty(node, own) and hold["start"] <= now:
            ready.append(name)
    return ready


def reserve_next(nodes, kept, booked, ends, cfg, now, asked, act, log):
    """Reserve busy nodes that are due, up to reserved_nodes in all, by when their jobs end and
    how long they have waited (the module's docstring, 2). ASKED: the one node --node named, due whenever it was diagnosed."""
    room = max(cfg["reserved_nodes"], 1 if asked else 0) - sum(
        reservation_of(cfg, n) in booked for n in nodes
    )
    waiting = [n for n, node in nodes.items() if reservation_of(cfg, n) not in booked and not empty(node)
               and not away(node) and (asked or due(node, kept["nodes"].get(n, {}), cfg, now))]  # fmt: skip
    if room <= 0 or not waiting:
        return
    until = {n: max(ends().get(n, now), now) for n in waiting}
    for name in sorted(waiting, key=lambda n: (until[n] + waiting_since(kept, n, now), order.host(n))):
        start = until[name]
        if room <= 0:
            return
        if start == math.inf:
            if asked:
                log(f"gpu-diag-idle: {name}: a job on it has no time limit, so no end to reserve it from")
            continue
        other = clash(name, start, cfg, booked)
        if other:
            if asked:
                log(f"gpu-diag-idle: {name}: the reservation {other} has it when its jobs end")
            continue
        if act(name, reserve, name, cfg, start, now):
            room -= 1
            booked[reservation_of(cfg, name)] = {
                "nodes": frozenset((name,)), "start": start, "end": start + hold_minutes(cfg) * 60}  # fmt: skip
            log(f"gpu-diag-idle: {name}: reserved for its diagnosis from {dates.moment(start, now)}, when its jobs end at "
                "the latest; jobs that end before then still start on it")  # fmt: skip


def take_idle(nodes, kept, booked, cfg, now, asked, act):
    """The idle node that is due, oldest diagnosis first, now held; None for none."""

    def last(name):
        return kept["nodes"].get(name, {}).get("diagnosed", 0)

    for name in sorted(nodes, key=lambda n: (last(n), order.host(n))):
        node = nodes[name]
        if not empty(node) or reservation_of(cfg, name) in booked or clash(name, now, cfg, booked):
            continue
        if (asked or due(node, kept["nodes"].get(name, {}), cfg, now)) and act(
            name, reserve, name, cfg, now, now
        ):
            return name
    return None


def run_look(cfg, only="", dry_run=False, now=None, log=print):
    """One look at the GPU nodes (ONLY: at that one, due whenever it was diagnosed): the holds
    brought up to now, busy nodes reserved, then at most one node diagnosed, so jobs waiting
    for a node get one between two looks."""
    now = time.time() if now is None else now
    found = {n["name"]: n for n in slurm.load("nodes")["nodes"] if node_gres(n)}
    if only and only not in found:
        raise CannotRun(f"{only} is not a GPU node Slurm knows")
    nodes = {only: found[only]} if only else found
    if only and away(found[only], reservation_of(cfg, only)):
        log(f"gpu-diag-idle: {only}: left alone: {away(found[only], reservation_of(cfg, only))}")
    kept = read_state(cfg)
    booked = reservations(slurm.load("reservations")["reservations"])
    read = []

    def ends():
        """When each node's last job ends, read once, and only where a node waits for it."""
        if not read:
            read.append(slurm.job_ends(slurm.load("jobs")["jobs"]))
        return read[0]

    def act(name, change, *args):
        """CHANGE made in Slurm (said alone on a dry run); whether it took. What Slurm refuses,
        a job having landed since the look above all, is another look's to try."""
        if dry_run:
            log(f"gpu-diag-idle: {name}: dry run: would {change.__name__.replace('_', ' ')}")
            return True
        try:
            change(*args)
        except slurm.Error as e:
            log(f"gpu-diag-idle: {name}: Slurm refused to {change.__name__.replace('_', ' ')} it: {e}")
            return False
        return True

    ready = keep_holds(nodes, booked, ends, cfg, now, act, log)
    reserve_next(nodes, kept, booked, ends, cfg, now, only, act, log)
    if only and only not in ready and reservation_of(cfg, only) in booked:
        begins = dates.moment(booked[reservation_of(cfg, only)]["start"], now)
        log(f"gpu-diag-idle: {only}: waits for its jobs, reserved from {begins}")
    name = ready[0] if ready else take_idle(nodes, kept, booked, cfg, now, only, act)
    if dry_run:
        log(
            f"gpu-diag-idle: {name}: dry run: would diagnose it"
            if name
            else "gpu-diag-idle: no node to diagnose now"
        )
        return 0
    reserved = {n: r["start"] for n in found for r in [booked.get(reservation_of(cfg, n))] if r and n != name}
    if name:
        rec = diagnose(nodes[name], reservation_of(cfg, name), cfg, log)
        # Kept at once: a look that ends early loses no record, a drain done in Slurm least.
        note(cfg, name, rec)
        log(f"gpu-diag-idle: {name}: {rec['result']} {','.join(rec['failed'])} {rec['why']}".rstrip())
    with alone(cfg["state_file"], "gpu-diag-idle", STATE_WAIT):
        kept = read_state(cfg, holding=True)
        kept["looked"], kept["reserved"] = int(time.time()), reserved
        # A node gone from Slurm (renamed, removed) is forgotten, or it would be overdue for ever.
        kept["nodes"] = {n: r for n, r in kept["nodes"].items() if n in found}
        kept["seen"] = {n: kept["seen"].get(n, int(now)) for n in found}
        keep(cfg, kept)
    return 0


def note(cfg, name, rec):
    """The record REC (diagnose) of the node NAME kept beside the others': the looks and the
    monthly update's diagnosis (cluster_tools.rolling_updates) both write here."""
    if rec["raw"]:
        os.makedirs(cfg["raw_dir"], exist_ok=True)
        write_atomic(os.path.join(cfg["raw_dir"], f"{name}.json"), rec["raw"])
    with alone(cfg["state_file"], "gpu-diag-idle", STATE_WAIT):
        kept = read_state(cfg, holding=True)
        previous = kept["nodes"].get(name, {})
        kept["nodes"][name] = {
            "result": rec["result"], "failed": rec["failed"], "why": rec["why"], "drained": rec["drained"],
            "attempted": int(time.time()),
            "diagnosed": int(time.time()) if rec["result"] in DIAGNOSED else previous.get("diagnosed", 0),
        }  # fmt: skip
        keep(cfg, kept)


def keep(cfg, kept):
    """KEPT written as the state and its metrics published."""
    os.makedirs(os.path.dirname(cfg["state_file"]), exist_ok=True)
    write_atomic(cfg["state_file"], json.dumps(kept, indent=1, sort_keys=True))
    publish(cfg, kept)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="gpu-diag-idle", description="DCGM diagnostics on the GPU nodes, between their jobs."
    )
    parser.add_argument("action", choices=("run", "publish"))
    parser.add_argument("config")
    parser.add_argument("--node", default="", help="look at this node alone, and take it as due now")
    parser.add_argument("--dry-run", action="store_true", help="say what the look would do; change nothing")
    args = parser.parse_args(argv)

    def body():
        cfg = load_config(args.config)
        if args.action == "publish":
            publish(cfg, read_state(cfg))
            return 0
        # One look at a time (the timer's, a person's): two would diagnose one node at once.
        with held(cfg["state_file"] + ".look", "gpu-diag-idle", wait=0) as holder:
            if holder and args.node:
                raise CannotRun(f"another look is under way: {holder}")
            if holder:
                print(f"gpu-diag-idle: another look is under way: {holder}")
                return 0
            return run_look(cfg, args.node, args.dry_run)

    return run_main("gpu-diag-idle", body)


if __name__ == "__main__":
    sys.exit(main())
