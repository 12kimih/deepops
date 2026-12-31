"""rolling_updates: the compute nodes' monthly update, one node at a time, through Slurm.

    rolling-updates CONFIG.json start     begin this month's round (its timer, monthly)
    rolling-updates CONFIG.json step      move the round on (its timer, hourly)
    rolling-updates CONFIG.json status    say where the round stands; change nothing
    rolling-updates CONFIG.json check     refuse (exit 1) unless slurmctld runs the
                                          update's reboot program with its ResumeTimeout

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
  take the node as having updates, and say so. A node that boots an image (Warewulf)
  is upgraded in its image, never by its reboot program: what it has to do is to boot
  its image's newest build, and one that runs it has nothing (a round rebooted each such
  node every month for "updates unknown", 2026-12-26);
- of the rest, the node whose jobs end soonest is taken (an idle one first, a job
  without an end last, the configured order between equals), so the round waits least.

Jobs of the QoS the config names (requeue_qos: the ones every other may preempt) are not waited for:
Slurm requeues those it can start again, a batch job submitted with --requeue or by JobRequeue,
once no other job is left on the node, never before: their GPUs would idle beside the others.

A node passed over is looked at again at the next pick: an update published or a drain
lifted while the round runs still reaches it. When no node is left to take the round
ends: those still out are skipped and named, the others are up to date.

A node that comes back drained or down for another reason (NHC found a GPU missing), or
whose reboot Slurm gave up on, stops the round: it stays as it is for an admin, and the
round goes on only after `start` for the next month.

Where the config names the GPU diagnostics' own (diag_config, cluster_tools.gpu_diag_idle),
each GPU node is diagnosed once it is back, before anyone's job: a reservation holds it
from before its reboot, and frees it after: the node is empty then anyway. A diagnosis
failed twice drains the node and stops the round, since what the update installed may have
caused it; one that could not run is said, and the round goes on.

Armed only on the reboot program it was made for. With any other RebootProgram (Slurm's
own `/bin/systemctl reboot`) each node would reboot without upgrading, and the round
would count it done. So `check` (the role, before it enables the timers), `start` and
every pick read slurmctld's own `scontrol show config` and refuse unless RebootProgram is
the config's reboot_program and ResumeTimeout is at least its resume_timeout: the time
the upgrade and the reboot may take together (roles/os_updates_defaults). Slurm runs
RebootProgram with no time limit (slurmd req.c: max_wait -1) and marks a node DOWN,
"reboot timed out", when it has not registered within ResumeTimeout (slurm.conf(5),
scontrol(1); slurmctld power_save.c); the node keeps its drain and its nextstate, and
with ReturnToService=2 the next registration returns it to service, booted or not
(node_mgr.c validate_node_specs). A node whose reboot timed out, or that is in service
again without having booted, stops the round with Slurm's reason: its update is not
known to have happened, and a node that left the round late is not the next one's
business.

What a step is about to do is in the state before it does it: a node's hold and its request
for a reboot (one Slurm turned out not to have taken is freed at the next step, never left
in its reservation), and a node that is done.

The state (the round, the nodes done, up to date, skipped, the one in progress and why
it was taken, why each pending one was last passed over, a failure) is kept in a JSON
file, which `status` prints; the metrics in a node_exporter textfile:

  rolling_updates_round_start_timestamp_seconds   when this round began (0: none yet)
  rolling_updates_nodes{state}                    done, up_to_date, skipped, pending, current
  rolling_updates_node_info{node}                 the nodes a round updates (1 each)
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

from . import config, gpu_diag_idle, slurm, vocab
from .cli import run_main
from .disk_report import host_of
from .exits import CANNOT_RUN
from .files import alone, read_state, write_atomic, write_textfile
from .prom import series
from .prometheus import Error as PrometheusError
from .prometheus import Prometheus

# States while Slurm is still taking the node through its reboot.
REBOOTING = {"REBOOT_REQUESTED", "REBOOT_ISSUED"}
# States that, after the node came back, mean it did not return to service.
NOT_BACK = {"DRAIN", "DRAINED", "DRAINING", "DOWN", "FAIL", "FAILING"}
# What slurmctld appends to a node's reason when it has not registered within
# ResumeTimeout of the reboot (scontrol(1) reboot; slurmctld power_save.c).
TIMED_OUT = "reboot timed out"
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
# The image a node boots, as its Warewulf server has it (label node); the nodes that run an
# earlier build of theirs (roles/prometheus rules/os-updates.yml); and that a node says which
# packages it runs, without which nobody knows whether it is behind.
IMAGE, BEHIND, REPORTS = (
    "warewulf_node_image_info",
    "deepops:node_image_behind:info",
    "os_updates_packages_digest_info",
)
FACTS_QUERY = f'{{__name__=~"{"|".join([*FACTS, IMAGE, BEHIND, REPORTS])}", kind=~"all|"}}'
# A measurement older than this says nothing of today: os_updates measures daily, at
# every boot and after every dpkg run.
FRESH = 2 * 86400
# How long a node is held for its diagnosis past the end of its jobs and its reboot: a
# step comes each hour. A job without an end is waited for this long at most.
HELD_MARGIN = 3 * 3600
# How long a start or a step waits for the other: the start's unit gives it five minutes, and a
# step may be diagnosing a node for longer.
STATE_WAIT = 240
HELD_NO_END = 30 * 86400


def flags(node):
    return {f.upper() for f in node["state"]}


def out_of_service(node):
    """Why NODE is not one to ask a reboot of now ("" when it is): closed to new jobs or
    unusable by Slurm's own classes (vocab.node_schedulable), or already rebooting."""
    if vocab.node_schedulable(node["state"]) and not flags(node) & REBOOTING:
        return ""
    return node["reason"] or vocab.node_state(node["state"])


def judge(facts, why, now):
    """(has updates, why) of a node whose update facts are FACTS (FACTS' values, or fewer; for
    one that boots an image: image, behind, reports) at NOW; WHY says why none could be read at all. Only a fresh, whole measurement, from
    package lists within their declared age, of no package and no reboot is "nothing to
    do"."""
    if facts is None:
        return True, f"its updates unknown ({why}): taken as pending"
    if image := facts.get("image"):
        if not facts.get("reports"):
            return True, f"which build of its image {image} it runs is unknown: taken as pending"
        if facts.get("behind"):
            return True, f"an earlier build of its image {image}"
        return False, f"it runs the last build of its image {image}"
    missing = sorted(set(FACTS.values()) - set(facts))
    if missing:
        return True, f"its updates unknown (no {', '.join(missing)} in Prometheus): taken as pending"
    if facts["apt_ok"] != 1:
        return True, "its updates unknown (its package manager could not plan the upgrade): taken as pending"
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
        name = r["metric"].get("__name__")
        if name == IMAGE:
            out.setdefault(r["metric"]["node"], {})["image"] = r["metric"]["image"]
            continue
        host = out.setdefault(host_of(r["metric"]), {})
        if name in (BEHIND, REPORTS):
            host["behind" if name == BEHIND else "reports"] = True
            continue
        fact = FACTS.get(name)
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

    def jobs(self, requeue=()):
        """(when each node's last job ends, slurm.job_ends, of those a round waits for, {node: [the
        record of each it does not: one of a QoS in REQUEUE that Slurm can start again, no part of
        a heterogeneous job, whose other parts are on other nodes]})."""
        waited, back = [], {}
        for job in slurm.load("jobs")["jobs"]:
            again = job.get("requeue") and job.get("batch_flag") and not slurm.num(job.get("het_job_id"))
            if job.get("qos") not in requeue or not again:
                waited.append(job)
            elif vocab.job_holds(job["job_state"]):
                for node in slurm.hostnames(job["nodes"]):
                    back.setdefault(node, []).append(job)
        return slurm.job_ends(waited), back

    def requeue(self, jobs):
        slurm.requeue(jobs)

    def reboot(self, name, reason):
        slurm.run("scontrol", "reboot", "ASAP", "nextstate=RESUME", f"reason={reason}", name)

    def settings(self):
        """{RebootProgram, ResumeTimeout (seconds)} slurmctld runs on (scontrol show
        config)."""
        return reboot_settings(slurm.run("scontrol", "show", "config"))


def reboot_settings(show):
    """{RebootProgram, ResumeTimeout} of `scontrol show config` text: the program as
    listed ("(null)" when unset: ""), the timeout in seconds ("900 sec"; INFINITE: inf)."""
    out = {"RebootProgram": "", "ResumeTimeout": 0}
    for line in show.splitlines():
        key, sep, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if sep and key == "RebootProgram":
            out[key] = "" if value == "(null)" else value
        elif sep and key == "ResumeTimeout":
            word = value.split(" ", 1)[0]
            out[key] = math.inf if word.upper() == "INFINITE" else int(word) if word.isdigit() else 0
    return out


def unarmed(cfg, settings):
    """Why the round may not ask Slurm for a reboot on SETTINGS (reboot_settings) under
    CFG, as lines; [] when it may."""
    want, at_least = cfg.get("reboot_program", ""), cfg.get("resume_timeout", 0)
    if not want:
        return ["its config names no reboot_program: rerun playbooks/slurm-cluster/rolling-updates.yml"]
    out = []
    if settings["RebootProgram"] != want:
        out.append(
            f"slurmctld's RebootProgram is {settings['RebootProgram'] or 'unset'}, not {want}: "
            "each node would reboot without its upgrade"
        )
    if settings["ResumeTimeout"] < at_least:
        out.append(
            f"slurmctld's ResumeTimeout is {settings['ResumeTimeout']} s, less than the {at_least} s "
            "the upgrade and the reboot may take: a node still upgrading would be marked DOWN"
        )
    return out


def node_of(record):
    """{state, reason, boot} of a node record of Slurm's JSON."""
    return {"state": list(record["state"] or []), "reason": record["reason"] or "",
            "boot": slurm.num(record["boot_time"]) or 0}  # fmt: skip


def round_of(now):
    """The round a start at NOW begins: its month, YYYY-MM."""
    return datetime.fromtimestamp(now).strftime("%Y-%m")


def load(path, holding=False):
    """The state at PATH, {} for none. A damaged one is no round (the next start begins one):
    which node was in progress is not known, so none is asked for beside it. HOLDING its
    lock, about to write it anew, it is set aside first."""
    return read_state(path, "rolling-updates", "no round is under way", holding) or {}


def save(path, state):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, json.dumps(state, indent=1, sort_keys=True) + "\n")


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


def gone_wrong(node, booted, reason):
    """Why the node in the round did not come back as asked ("" when it may still), of its
    Slurm record NODE, whether it BOOTED since the reboot was issued, and the round's
    REASON."""
    f = flags(node)
    if booted and not f & (NOT_BACK | REBOOTING):
        return ""
    if f & REBOOTING:
        return ""  # Slurm still waits for its jobs, or reboots it
    if TIMED_OUT in node["reason"]:
        return f"{node['reason']}: it did not register again within ResumeTimeout"
    if booted and node["reason"].startswith(reason):
        return ""  # back, its health check not run yet: Slurm resumes it
    if not booted and not f & NOT_BACK:
        return "in service again without having rebooted"
    return node["reason"] or vocab.node_state(node["state"])


class Diagnosis:
    """The GPU diagnosis of the node in the round (cluster_tools.gpu_diag_idle), by the
    config at PATH; none where PATH is empty or its component is not deployed."""

    def __init__(self, path, resume_timeout=0):
        self.cfg = gpu_diag_idle.load_config(path) if path and Path(path).exists() else None
        self.resume_timeout = resume_timeout

    def hold(self, name, end, now):
        """Hold NAME, whose jobs end at END (0: none), from now to its diagnosis. Returns
        (held, why not: "" when there is nothing to diagnose)."""
        if self.cfg is None:
            return False, ""
        wait = HELD_NO_END if end == math.inf else max(end - now, 0)
        try:
            node = gpu_diag_idle.read_node(name)
            if node is None or not gpu_diag_idle.node_gres(node):
                return False, ""
            gpu_diag_idle.hold_for_reboot(name, self.cfg, wait + self.resume_timeout + HELD_MARGIN)
        except slurm.Error as e:
            return False, str(e)
        return True, ""

    def run(self, name):
        """The record of NAME, held since before its reboot (gpu_diag_idle.diagnose_held)."""
        if self.cfg is None:  # its component went while the node was in the round
            return {"result": "error", "failed": [], "why": "no diagnosis is deployed here"}
        return gpu_diag_idle.diagnose_held(name, self.cfg)

    def release(self, name):
        if self.cfg is not None:
            gpu_diag_idle.release(gpu_diag_idle.update_reservation_of(self.cfg, name))


def clear(cluster, name, requeue):
    """The jobs of NAME that a round does not wait for (Slurm.jobs) requeued, once no other is left
    on it. Returns what it did, as lines; what Slurm refused is asked again at the next step."""
    ends, back = cluster.jobs(requeue) if requeue else ({}, {})
    jobs = back.get(name)
    if name in ends or not jobs:
        return []
    named = ", ".join(slurm.address(j) for j in jobs)
    try:
        cluster.requeue(jobs)
    except slurm.Error as e:
        return [f"{name}: jobs {named} not requeued: {e}"]
    return [f"{name}: jobs {named} requeued"]


def step(state, cluster, reason, now, facts=lambda: (None, "not asked"), cfg=None, keep=lambda state: None,
         diagnosis=None):  # fmt: skip
    """STATE moved on once: the node in progress read (back, still going, or failed), then
    the next node asked for, if none is in progress and slurmctld runs the reboot program
    CFG names (unarmed). CLUSTER is a Slurm; FACTS() gives the nodes' update facts
    (read_facts), asked only when a node is to be picked. KEEP(state) saves the state
    before a node is held and asked for ("asking"): slurmctld may take a request whose answer
    never came, and that node is then found in progress, not out of service with another asked
    for beside it; one it did not take is freed of its hold. It saves a node done, too, or what
    fails after it would have the node diagnosed again. DIAGNOSIS (a Diagnosis; None: none) holds the node before its reboot and
    judges its GPUs once it is back. Returns (state, [what it did], [why no node may be asked for])."""
    said, requeue = [], (cfg or {}).get("requeue_qos", ())
    if not state.get("round") or state.get("failed"):
        return state, said, []
    state = json.loads(json.dumps(state))
    nodes = cluster.nodes()
    asking = state.pop("asking", None)
    if asking:
        node = nodes.get(asking["node"])
        if node and (
            flags(node) & REBOOTING or node["reason"].startswith(reason) or node["boot"] > asking["issued"]
        ):
            state["pending"].remove(asking["node"])
            state["current"] = asking
            said.append(f"{asking['node']}: asked to reboot, though the answer never came")
        else:
            said.append(f"{asking['node']}: its reboot was not taken")
            if asking.get("held") and diagnosis:
                diagnosis.release(asking["node"])
                nodes = cluster.nodes()  # without its hold
    current = state.get("current")
    if current:
        node = nodes.get(current["node"]) or {
            "state": ["DOWN"],
            "reason": "not a node Slurm knows",
            "boot": 0,
        }
        booted = node["boot"] > current["issued"]
        wrong = gone_wrong(node, booted, reason)
        if wrong:
            state["failed"] = {"node": current["node"], "reason": wrong}
            state["current"] = None
            if current.get("held") and diagnosis:
                diagnosis.release(current["node"])
            said.append(f"{current['node']}: did not come back ({wrong}): the round stops")
            return state, said, []
        if not booted or flags(node) & (NOT_BACK | REBOOTING):
            return state, said + ([] if booted else clear(cluster, current["node"], requeue)), []
        if current.get("held") and diagnosis:
            rec = diagnosis.run(current["node"])
            detail = ", ".join(x for x in (",".join(rec["failed"]), rec["why"]) if x)
            said.append(
                f"{current['node']}: GPU diagnosis: {rec['result']}{f' ({detail})' if detail else ''}"
            )
            if rec["result"] == "fail":
                state["failed"] = {
                    "node": current["node"],
                    "reason": f"its GPUs failed their diagnosis ({detail})",
                }
                state["current"] = None
                return state, said, []
        state["done"].append(current["node"])
        state["current"] = None
        said.append(f"{current['node']}: updated and back")
        keep(state)
    if not state["pending"]:
        return state, said, []
    refused = unarmed(cfg, cluster.settings()) if cfg is not None else []
    if refused:
        return state, said + [f"no node asked to reboot: {why}" for why in refused], refused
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
        return state, said, []
    ends, _ = cluster.jobs(requeue)
    name = min(take, key=lambda n: (ends.get(n, 0), state["pending"].index(n)))
    asked = {"node": name, "issued": now, "why": take[name]}
    keep({**state, "asking": {**asked, "held": True} if diagnosis else asked})
    if diagnosis:
        asked["held"], why = diagnosis.hold(name, ends.get(name, 0), now)
        if why:
            said.append(f"{name}: not held for its GPU diagnosis: {why}")
    cluster.reboot(name, f"{reason} {state['round']}")
    state["pending"].remove(name)
    state["current"] = asked
    state["passed_over"] = {**{n: f"out of service ({why})" for n, why in out.items()}, **level}
    said.append(f"{name}: asked to reboot when empty ({take[name]}; {jobs_until(ends.get(name, 0), now)})")
    said += clear(cluster, name, requeue)
    said += [f"{n}: passed over for now, {why}" for n, why in state["passed_over"].items()]
    return state, said, []


def jobs_until(end, now):
    """How long a node's jobs may still run, in words."""
    if not end:
        return "no job on it"
    if end == math.inf:
        return "a job on it has no end"
    return f"its jobs end within {max(end - now, 0) / 3600:.0f} h"


def metrics(state, now, nodes=()):
    """The textfile lines of STATE (the module's docstring); NODES: those a round updates."""
    current = state.get("current")
    lines = [
        series("rolling_updates_round_start_timestamp_seconds", {}, int(state.get("started") or 0)),
        series("rolling_updates_last_success_timestamp_seconds", {}, int(now)),
    ]
    counts = {"done": len(state.get("done") or []), "up_to_date": len(state.get("up_to_date") or []),
              "skipped": len(state.get("skipped") or []), "pending": len(state.get("pending") or []),
              "current": 1 if current else 0}  # fmt: skip
    lines += [series("rolling_updates_nodes", {"state": k}, v) for k, v in sorted(counts.items())]
    lines += [series("rolling_updates_node_info", {"node": n}, 1) for n in nodes]
    if current:
        lines.append(series("rolling_updates_node", {"node": current["node"], "state": "current"}, 1))
    lines += [series("rolling_updates_node", {"node": s["node"], "state": "skipped"}, 1)
              for s in state.get("skipped") or []]  # fmt: skip
    if state.get("failed"):
        lines.append(series("rolling_updates_failed", state["failed"], 1))
    return "".join(line + "\n" for line in sorted(lines))


CONFIG_KEYS = {"nodes": list, "reason": str, "state": str, "textfile": str}
# reboot_program and resume_timeout: the round is armed only where slurmctld runs that
# program with at least that ResumeTimeout (unarmed); a config without them arms nothing.
CONFIG_OPTIONAL = {"textfile_kept": str, "prometheus_url": str, "reboot_program": str, "resume_timeout": int,
                   "diag_config": str, "requeue_qos": list}  # fmt: skip
CONFIG_RETIRED = {"scontrol": "2026-12-06"}  # Slurm is read through cluster_tools.slurm
USAGE = "usage: rolling-updates CONFIG.json start|step|status|check"


def load_config(path):
    """The config roles/rolling_updates writes (cluster_tools.config)."""
    cfg = config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL, CONFIG_RETIRED)
    if not all(isinstance(n, str) and n for n in cfg["nodes"]):
        raise config.ConfigError(f"{path}: nodes is a list of node names")
    return cfg


def main(argv=None, cluster=None, now=None, facts=None):
    argv = sys.argv if argv is None else argv
    if len(argv) != 3 or argv[2] not in ("start", "step", "status", "check"):
        print(USAGE, file=sys.stderr)
        return CANNOT_RUN

    def body():
        cfg = load_config(argv[1])
        if argv[2] == "status":
            print(json.dumps(load(cfg["state"]), indent=1, sort_keys=True))
            return 0
        # The start and the step timers both read, change and write the state: each holds
        # it from its load to its save (cluster_tools.files.held), or a step saving what it
        # read before a start would lose the month's round, and a start saving what it read
        # before a step would drop the node just asked to reboot, so two drain at once.
        with alone(cfg["state"], argv[2], STATE_WAIT):
            return act(cfg)

    def act(cfg):
        at = time.time() if now is None else now
        state = load(cfg["state"], holding=argv[2] != "check")
        cluster_ = cluster or Slurm()
        refused = []
        if argv[2] in ("check", "start"):
            refused = unarmed(cfg, cluster_.settings())
            for why in refused:
                print(f"rolling-updates: not armed: {why}", file=sys.stderr)
            if argv[2] == "check" or refused:
                return 1 if refused else 0
            new = start(state, cfg["nodes"], at)
            said = (
                [f"round {new['round']} begins over {len(new['pending'])} nodes"] if new is not state else []
            )
            state = new
        else:
            state, said, refused = step(state, cluster_, cfg["reason"], at,
                                        facts or (lambda: read_facts(cfg.get("prometheus_url", ""))), cfg,
                                        keep=lambda s: save(cfg["state"], s),
                                        diagnosis=Diagnosis(cfg.get("diag_config", ""), cfg.get("resume_timeout", 0)))  # fmt: skip
        save(cfg["state"], state)
        for line in said:
            print(f"rolling-updates: {line}")
        write_textfile(cfg["textfile"], metrics(state, at, cfg["nodes"]), cfg.get("textfile_kept", ""))
        return 1 if refused else 0

    return run_main("rolling-updates", body)


if __name__ == "__main__":
    sys.exit(main())
