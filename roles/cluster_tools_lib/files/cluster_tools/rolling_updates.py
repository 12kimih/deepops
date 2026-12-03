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

One node is in the round at a time. A node already drained, down or failed (an admin's,
NHC's) is skipped and named. A node that comes back drained or down for another reason
(NHC found a GPU missing), or whose reboot Slurm gave up on, stops the round: it stays
as it is for an admin, and the round goes on only after `start` for the next month.

The state (the round, the nodes done, skipped, the one in progress, a failure) is kept
in a JSON file; the metrics in a node_exporter textfile:

  rolling_updates_round_start_timestamp_seconds   when this round began (0: none yet)
  rolling_updates_nodes{state}                    done, skipped, pending, current
  rolling_updates_node{node,state}                current, skipped (1 each)
  rolling_updates_failed{node,reason}             the node the round stopped on (1)
  rolling_updates_last_success_timestamp_seconds      the last step or start that ran
"""

import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

from . import config, proc
from .cli import run_main
from .exits import CANNOT_RUN
from .files import write_textfile
from .prom import series

# Node states a node outside the round may be in that keep it out (a drain or a fault).
OUT = {
    "DRAIN",
    "DRAINED",
    "DRAINING",
    "DOWN",
    "FAIL",
    "FAILING",
    "MAINT",
    "REBOOT_REQUESTED",
    "REBOOT_ISSUED",
}
# States while Slurm is still taking the node through its reboot.
REBOOTING = {"REBOOT_REQUESTED", "REBOOT_ISSUED"}
# States that, after the node came back, mean it did not return to service.
NOT_BACK = {"DRAIN", "DRAINED", "DRAINING", "DOWN", "FAIL", "FAILING"}


class Slurm:
    """What a step asks of Slurm, through scontrol (a test gives its own)."""

    def __init__(self, scontrol="scontrol", timeout=60):
        self.scontrol, self.timeout = scontrol, timeout

    def node(self, name):
        """{state: set, reason: str, boot: Unix time or 0} of node NAME."""
        out = proc.run([self.scontrol, "show", "node", "-o", name], timeout=self.timeout,
                       capture_output=True, text=True).stdout  # fmt: skip
        return parse_node(out)

    def reboot(self, name, reason):
        proc.run([self.scontrol, "reboot", "ASAP", "nextstate=RESUME", f"reason={reason}", name],
                 timeout=self.timeout, capture_output=True, text=True)  # fmt: skip


def parse_node(line):
    """{state, reason, boot} of a `scontrol show node -o` line."""
    state = re.search(r"\bState=(\S+)", line)
    reason = re.search(r"\bReason=(.*?)(?: \[[^\]]*\])?(?= \w+=|$)", line)
    boot = re.search(r"\bBootTime=(\S+)", line)
    try:
        boot_ts = (
            datetime.fromisoformat(boot[1]).timestamp() if boot and boot[1] not in ("None", "Unknown") else 0
        )
    except ValueError:
        boot_ts = 0
    states = set(re.split(r"[+*~#!%$@^-]+", state[1])) - {""} if state else set()
    return {"state": states, "reason": reason[1].strip() if reason else "", "boot": boot_ts}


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
    return {"round": round_of(now), "started": now, "pending": list(nodes), "done": [], "skipped": [],
            "current": None, "failed": None}  # fmt: skip


def step(state, slurm, reason, now):
    """STATE moved on once: the node in progress read (back, still going, or failed), then
    the next node asked for, if none is in progress. Returns (state, [what it did])."""
    said = []
    if not state.get("round") or state.get("failed"):
        return state, said
    state = json.loads(json.dumps(state))
    current = state.get("current")
    if current:
        node = slurm.node(current["node"])
        booted = node["boot"] > current["issued"]
        if booted and not (node["state"] & (NOT_BACK | REBOOTING)):
            state["done"].append(current["node"])
            state["current"] = None
            said.append(f"{current['node']}: updated and back")
        elif node["state"] & REBOOTING or (not booted and not node["state"] & {"DOWN", "FAIL"}):
            return state, said  # Slurm still waits for its jobs, or reboots it
        elif node["reason"].startswith(reason):
            return state, said  # back, its health check not run yet: Slurm resumes it
        else:
            state["failed"] = {
                "node": current["node"],
                "reason": node["reason"] or "+".join(sorted(node["state"])),
            }
            state["current"] = None
            said.append(
                f"{current['node']}: did not come back ({state['failed']['reason']}): the round stops"
            )
            return state, said
    while state["pending"] and not state.get("current"):
        name = state["pending"].pop(0)
        node = slurm.node(name)
        if node["state"] & OUT:
            state["skipped"].append(
                {"node": name, "reason": node["reason"] or "+".join(sorted(node["state"]))}
            )
            said.append(f"{name}: skipped, already {'+'.join(sorted(node['state']))} ({node['reason']})")
            continue
        slurm.reboot(name, f"{reason} {state['round']}")
        state["current"] = {"node": name, "issued": now}
        said.append(f"{name}: asked to reboot when empty")
    return state, said


def metrics(state, now):
    """The textfile lines of STATE (the module's docstring)."""
    current = state.get("current")
    lines = [
        series("rolling_updates_round_start_timestamp_seconds", {}, int(state.get("started") or 0)),
        series("rolling_updates_last_success_timestamp_seconds", {}, int(now)),
    ]
    counts = {"done": len(state.get("done") or []), "skipped": len(state.get("skipped") or []),
              "pending": len(state.get("pending") or []), "current": 1 if current else 0}  # fmt: skip
    lines += [series("rolling_updates_nodes", {"state": k}, v) for k, v in sorted(counts.items())]
    if current:
        lines.append(series("rolling_updates_node", {"node": current["node"], "state": "current"}, 1))
    lines += [series("rolling_updates_node", {"node": s["node"], "state": "skipped"}, 1)
              for s in state.get("skipped") or []]  # fmt: skip
    if state.get("failed"):
        lines.append(series("rolling_updates_failed", state["failed"], 1))
    return "".join(line + "\n" for line in sorted(lines))


CONFIG_KEYS = {"nodes": list, "reason": str, "state": str, "textfile": str}
CONFIG_OPTIONAL = {"textfile_kept": str, "scontrol": str}
USAGE = "usage: rolling-updates CONFIG.json start|step|status"


def load_config(path):
    """The config roles/rolling_updates writes (cluster_tools.config)."""
    cfg = config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL)
    if not all(isinstance(n, str) and n for n in cfg["nodes"]):
        raise config.ConfigError(f"{path}: nodes is a list of node names")
    return cfg


def main(argv=None, slurm=None, now=None):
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
            state, said = step(state, slurm or Slurm(cfg.get("scontrol", "scontrol")), cfg["reason"], at)
        save(cfg["state"], state)
        for line in said:
            print(f"rolling-updates: {line}")
        write_textfile(cfg["textfile"], metrics(state, at), cfg.get("textfile_kept", ""))
        return 0

    return run_main("rolling-updates", body)


if __name__ == "__main__":
    sys.exit(main())
