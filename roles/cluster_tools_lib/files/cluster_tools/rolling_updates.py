"""rolling_updates: the compute nodes' monthly update, one node at a time, through Slurm.

    rolling-updates CONFIG.json start     begin this month's round (its timer, monthly)
    rolling-updates CONFIG.json step      move the round on (its timer, hourly)
    rolling-updates CONFIG.json status    say where the round stands; change nothing

The held-back stacks (os_updates_held_back: the kernel, the driver, Slurm ...) change
only with a reboot, and only on a node with no job. Each step asks Slurm to reboot the
next node when it is empty (`scontrol reboot ASAP nextstate=RESUME reason=...`): Slurm
drains it, waits for its jobs to end (their own time limits bound the wait), runs the
node's RebootProgram (roles/os_updates deepops-reboot, which upgrades every package
first, the reason being the round's) and puts the node back when slurmd registers again
and its health check (NHC) passes. Nothing here holds a node or waits: each step reads
Slurm and acts once.

One node is in the round at a time. When none is, every node still pending is read:

- one out of service (drained, down, failed, rebooting: an admin's, NHC's) is passed
  over for now, as is one with nothing to do: no package a full upgrade would install
  and no reboot asked for (os_updates' metrics, read from Prometheus). Draining such a
  node would idle its GPUs for nothing. What cannot be read is never "nothing to do":
  no Prometheus, no sample, a measurement older than FRESH or one apt could not make,
  package lists not refreshed within the node's declared age (apt plans from the lists
  it last fetched, so a node that cannot refresh them reads nothing pending for ever)
  take the node as having updates, and say so;
- of the rest, the node whose jobs end soonest is taken (an idle one first, a job
  without an end last, the configured order between equals), so the round waits least.

A node passed over is looked at again at the next pick: an update published or a drain
lifted while the round runs still reaches it. When no node is left to take the round
ends: those still out are skipped and named, the others are up to date.

A node that comes back drained or down for another reason (NHC found a GPU missing), or
whose reboot Slurm gave up on, stops the round: it stays as it is for an admin, and the
round goes on only after `start` for the next month.

The state (the round, the nodes done, up to date, skipped, the one in progress and why
it was taken, why each pending one was last passed over, a failure) is kept in a JSON
file, which `status` prints; the metrics in a node_exporter textfile:

  rolling_updates_round_start_timestamp_seconds   when this round began (0: none yet)
  rolling_updates_nodes{state}                    done, up_to_date, skipped, pending, current
  rolling_updates_node{node,state}                current, skipped (1 each)
  rolling_updates_failed{node,reason}             the node the round stopped on (1)
  rolling_updates_last_success_timestamp_seconds      the last step or start that ran
"""

import json
import math
import sys
import time
from datetime import datetime
from pathlib import Path

from . import config, slurm, vocab
from .cli import run_main
from .disk_report import host_of
from .exits import CANNOT_RUN
from .files import write_textfile
from .prom import series
from .prometheus import Error as PrometheusError
from .prometheus import Prometheus

# States while Slurm is still taking the node through its reboot.
REBOOTING = {"REBOOT_REQUESTED", "REBOOT_ISSUED"}
# States that, after the node came back, mean it did not return to service.
NOT_BACK = {"DRAIN", "DRAINED", "DRAINING", "DOWN", "FAIL", "FAILING"}
# What says whether a node has anything to update (roles/os_updates os-updates-metrics):
# the packages a full upgrade would install (the simulation the upgrade itself runs,
# held-back stacks included), whether a reboot is asked for (a package's, or a role's
# through roles/maintenance reboot_request), whether apt could simulate, when all that
# was measured, and when the package lists the simulation read were last refreshed, with
# the age past which the node declares them to say nothing (os_updates_lists_max_age_days,
# the age OsPackageListsStale fires at).
FACTS = {
    "os_updates_pending_packages": "pending",
    "os_updates_reboot_required": "reboot",
    "os_updates_apt_ok": "apt_ok",
    "os_updates_metrics_timestamp_seconds": "measured",
    "os_updates_lists_last_success_timestamp_seconds": "lists",
    "os_updates_lists_max_age_seconds": "lists_max_age",
}
FACTS_QUERY = f'{{__name__=~"{"|".join(FACTS)}", kind=~"all|"}}'
# A measurement older than this says nothing of today: os_updates measures daily, at
# every boot and after every dpkg run.
FRESH = 2 * 86400


def flags(node):
    return {f.upper() for f in node["state"]}


def out_of_service(node):
    """Why NODE is not one to ask a reboot of now ("" when it is): closed to new jobs or
    unusable by Slurm's own classes (vocab.node_schedulable), or already rebooting."""
    if vocab.node_schedulable(node["state"]) and not flags(node) & REBOOTING:
        return ""
    return node["reason"] or vocab.node_state(node["state"])


def judge(facts, why, now):
    """(has updates, why) of a node whose update facts are FACTS (FACTS' values, or fewer)
    at NOW; WHY says why none could be read at all. Only a fresh, whole measurement, from
    package lists within their declared age, of no package and no reboot is "nothing to
    do"."""
    if facts is None:
        return True, f"its updates unknown ({why}): taken as pending"
    missing = sorted(set(FACTS.values()) - set(facts))
    if missing:
        return True, f"its updates unknown (no {', '.join(missing)} in Prometheus): taken as pending"
    if facts["apt_ok"] != 1:
        return True, "its updates unknown (apt could not simulate the upgrade there): taken as pending"
    age = now - facts["measured"]
    if age > FRESH:
        return True, f"its updates unknown (measured {age / 86400:.0f} days ago): taken as pending"
    if not facts["lists"]:
        return True, "its updates unknown (no refresh of its package lists on record): taken as pending"
    age = now - facts["lists"]
    if age > facts["lists_max_age"]:
        return True, (
            f"its updates unknown (package lists last refreshed {age / 86400:.0f} days ago, "
            f"over the declared {facts['lists_max_age'] / 86400:.0f}): taken as pending"
        )
    todo = [f"{facts['pending']:.0f} packages pending"] if facts["pending"] > 0 else []
    todo += ["a reboot asked for"] if facts["reboot"] > 0 else []
    return (True, ", ".join(todo)) if todo else (False, "no package pending, no reboot asked for")


def read_facts(url):
    """({host: {FACTS' values}}, "") from the Prometheus at URL, or (None, why) when it
    gave no answer or none is set. A host two targets report is read at its worse
    value."""
    if not url:
        return None, "no Prometheus set"
    try:
        rows = Prometheus(url).query(FACTS_QUERY)
    except PrometheusError as e:
        return None, str(e)
    worse = {
        "pending": max,
        "reboot": max,
        "apt_ok": min,
        "measured": min,
        "lists": min,
        "lists_max_age": min,
    }
    out = {}
    for r in rows:
        fact = FACTS.get(r["metric"].get("__name__"))
        host = out.setdefault(host_of(r["metric"]), {})
        value = float(r["value"][1])
        if fact and not math.isnan(value):
            host[fact] = worse[fact](host[fact], value) if fact in host else value
    return out, ""


class Slurm:
    """What a step asks of Slurm, through its JSON (cluster_tools.slurm; a test gives its
    own)."""

    def nodes(self):
        """{name: {state: [flag], reason: str, boot: Unix time or 0}} of every node."""
        return {n["name"]: node_of(n) for n in slurm.load("nodes")["nodes"]}

    def ends(self):
        """{node: when the last of the jobs holding it ends, by their time limits}; inf
        for a job with no end. A node without a job is not in it."""
        return job_ends(slurm.load("jobs")["jobs"])

    def reboot(self, name, reason):
        slurm.run("scontrol", "reboot", "ASAP", "nextstate=RESUME", f"reason={reason}", name)


def node_of(record):
    """{state, reason, boot} of a node record of Slurm's JSON. A release without the boot
    time is refused by name: read as zero, no reboot would ever be seen to end."""
    if "boot_time" not in record:
        raise slurm.SchemaError(
            f"Slurm's node {record.get('name')} has no boot_time; cluster_tools.rolling_updates needs "
            "updating for this release"
        )
    return {"state": list(record["state"] or []), "reason": record["reason"] or "",
            "boot": slurm.num(record["boot_time"]) or 0}  # fmt: skip


def job_ends(jobs):
    """{node: the latest end time of the JOBS that hold it (vocab.job_holds)}."""
    out = {}
    for job in jobs:
        if not vocab.job_holds(job["job_state"]):
            continue
        end = slurm.num(job.get("end_time")) or math.inf
        for node in slurm.hostnames(job["nodes"]):
            out[node] = max(out.get(node, 0), end)
    return out


def round_of(now):
    """The round a start at NOW begins: its month, YYYY-MM."""
    return datetime.fromtimestamp(now).strftime("%Y-%m")


def load(path):
    try:
        return json.loads(Path(path).read_text())
    except FileNotFoundError:
        return {}


def save(path, state):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(f"{path}.tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n")
    tmp.replace(path)


def start(state, nodes, now):
    """STATE with this month's round begun over NODES, unless a round is still under way
    (one stopped on a failure is replaced: its node is the admin's by now)."""
    under_way = (
        state.get("round") and (state.get("pending") or state.get("current")) and not state.get("failed")
    )
    if under_way:
        return state
    return {"round": round_of(now), "started": now, "pending": list(nodes), "passed_over": {}, "done": [],
            "up_to_date": [], "skipped": [], "current": None, "failed": None}  # fmt: skip


def step(state, cluster, reason, now, facts=lambda: (None, "not asked")):
    """STATE moved on once: the node in progress read (back, still going, or failed), then
    the next node asked for, if none is in progress. CLUSTER is a Slurm; FACTS() gives the
    nodes' update facts (read_facts), asked only when a node is to be picked. Returns
    (state, [what it did])."""
    said = []
    if not state.get("round") or state.get("failed"):
        return state, said
    state = json.loads(json.dumps(state))
    nodes = cluster.nodes()
    current = state.get("current")
    if current:
        node = nodes.get(current["node"]) or {
            "state": ["DOWN"],
            "reason": "not a node Slurm knows",
            "boot": 0,
        }
        booted = node["boot"] > current["issued"]
        if booted and not flags(node) & (NOT_BACK | REBOOTING):
            state["done"].append(current["node"])
            state["current"] = None
            said.append(f"{current['node']}: updated and back")
        elif flags(node) & REBOOTING or (not booted and not flags(node) & {"DOWN", "FAIL"}):
            return state, said  # Slurm still waits for its jobs, or reboots it
        elif node["reason"].startswith(reason):
            return state, said  # back, its health check not run yet: Slurm resumes it
        else:
            state["failed"] = {
                "node": current["node"],
                "reason": node["reason"] or vocab.node_state(node["state"]),
            }
            state["current"] = None
            said.append(
                f"{current['node']}: did not come back ({state['failed']['reason']}): the round stops"
            )
            return state, said
    if not state["pending"]:
        return state, said
    known, unread = facts()
    out, level, take = {}, {}, {}
    for name in state["pending"]:
        why = out_of_service(nodes[name]) if name in nodes else "not a node Slurm knows"
        if why:
            out[name] = why
            continue
        todo, why = judge(None if known is None else known.get(name, {}), unread, now)
        (take if todo else level)[name] = why
    if not take:  # the round ends: nothing left that can and need be updated
        state["skipped"] += [{"node": name, "reason": why} for name, why in out.items()]
        state["up_to_date"] = state.get("up_to_date", []) + list(level)
        state["pending"], state["passed_over"] = [], {}
        said += [f"{name}: skipped, out of service ({why})" for name, why in out.items()]
        said += [f"{name}: up to date ({why})" for name, why in level.items()]
        return state, said
    ends = cluster.ends()
    name = min(take, key=lambda n: (ends.get(n, 0), state["pending"].index(n)))
    cluster.reboot(name, f"{reason} {state['round']}")
    state["pending"].remove(name)
    state["current"] = {"node": name, "issued": now, "why": take[name]}
    state["passed_over"] = {**{n: f"out of service ({why})" for n, why in out.items()}, **level}
    said.append(f"{name}: asked to reboot when empty ({take[name]}; {jobs_until(ends.get(name, 0), now)})")
    said += [f"{n}: passed over for now, {why}" for n, why in state["passed_over"].items()]
    return state, said


def jobs_until(end, now):
    """How long a node's jobs may still run, in words."""
    if not end:
        return "no job on it"
    if end == math.inf:
        return "a job on it has no end"
    return f"its jobs end within {max(end - now, 0) / 3600:.0f} h"


def metrics(state, now):
    """The textfile lines of STATE (the module's docstring)."""
    current = state.get("current")
    lines = [
        series("rolling_updates_round_start_timestamp_seconds", {}, int(state.get("started") or 0)),
        series("rolling_updates_last_success_timestamp_seconds", {}, int(now)),
    ]
    counts = {"done": len(state.get("done") or []), "up_to_date": len(state.get("up_to_date") or []),
              "skipped": len(state.get("skipped") or []), "pending": len(state.get("pending") or []),
              "current": 1 if current else 0}  # fmt: skip
    lines += [series("rolling_updates_nodes", {"state": k}, v) for k, v in sorted(counts.items())]
    if current:
        lines.append(series("rolling_updates_node", {"node": current["node"], "state": "current"}, 1))
    lines += [series("rolling_updates_node", {"node": s["node"], "state": "skipped"}, 1)
              for s in state.get("skipped") or []]  # fmt: skip
    if state.get("failed"):
        lines.append(series("rolling_updates_failed", state["failed"], 1))
    return "".join(line + "\n" for line in sorted(lines))


CONFIG_KEYS = {"nodes": list, "reason": str, "state": str, "textfile": str}
CONFIG_OPTIONAL = {"textfile_kept": str, "prometheus_url": str}
CONFIG_RETIRED = {"scontrol": "2026-12-06"}  # Slurm is read through cluster_tools.slurm
USAGE = "usage: rolling-updates CONFIG.json start|step|status"


def load_config(path):
    """The config roles/rolling_updates writes (cluster_tools.config)."""
    cfg = config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL, CONFIG_RETIRED)
    if not all(isinstance(n, str) and n for n in cfg["nodes"]):
        raise config.ConfigError(f"{path}: nodes is a list of node names")
    return cfg


def main(argv=None, cluster=None, now=None, facts=None):
    argv = sys.argv if argv is None else argv
    if len(argv) != 3 or argv[2] not in ("start", "step", "status"):
        print(USAGE, file=sys.stderr)
        return CANNOT_RUN

    def body():
        cfg = load_config(argv[1])
        at = time.time() if now is None else now
        state = load(cfg["state"])
        if argv[2] == "status":
            print(json.dumps(state, indent=1, sort_keys=True))
            return 0
        if argv[2] == "start":
            new = start(state, cfg["nodes"], at)
            said = (
                [f"round {new['round']} begins over {len(new['pending'])} nodes"] if new is not state else []
            )
            state = new
        else:
            state, said = step(state, cluster or Slurm(), cfg["reason"], at,
                               facts or (lambda: read_facts(cfg.get("prometheus_url", ""))))  # fmt: skip
        save(cfg["state"], state)
        for line in said:
            print(f"rolling-updates: {line}")
        write_textfile(cfg["textfile"], metrics(state, at), cfg.get("textfile_kept", ""))
        return 0

    return run_main("rolling-updates", body)


if __name__ == "__main__":
    sys.exit(main())
