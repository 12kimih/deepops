"""node_recovery: power-cycle a Slurm node whose operating system is gone, through its BMC.

    node-recovery run CONFIG [--dry-run]   one look at every node with a BMC
    node-recovery publish CONFIG           the metrics from the kept state, as they are

A node is power-cycled only when all of these hold, checked in this order, each the
cheaper first:

  1. Slurm has had it NOT_RESPONDING (sinfo's `*`) for after_seconds, counted from the
     first run that saw it so (the state file), never from a guess of Slurm's, and anew from
     its slurmd's last registration, which says the node booted or slurmd started since;
  2. it is not one a plan or a person holds: no maintenance reservation, no reboot Slurm
     issued or was asked for, no power saving state, and no reason but Slurm's own (set
     by SlurmUser: "Not responding", "reboot timed out") or this tool's: a person or a
     health check that drained or downed a node may be at its console or in its BIOS.
     A reason slurmctld added a message to ("in BIOS : Not responding") is never Slurm's
     own: it records itself as the setter of the whole (vocab.node_reason);
  3. its last cycle, and the last time its BMC did not say the power was on (it was off,
     or the BMC had no power either), are cooldown_seconds ago or more: a node booting is
     left to boot, and after a power cut that boot first checks its file systems;
  4. it is silent on every way it is asked, at the address Slurm reaches it by: a ping, and
     a TCP connection to its SSH port, its slurmd's and its node_exporter's. Whatever comes
     back from the node itself is a sign of life and it is never cycled: a refused or reset
     connection is its kernel's answer as much as an accepted one, and so is its firewall's
     (slurmd stopped there is a person's to look at, SlurmNodeOutOfService says so). Nor is
     one that could not be asked on some way (no ping here, no route, no such host, a
     network that filters): that is no silence of the node's (unasked);
  5. its BMC says the chassis power is on (one powered off was switched off on purpose,
     or has lost its power: a cycle would not help). That the power is on says nothing of
     the operating system, so that it hangs is taken from time: the node was silent and its
     power on at every run for HUNG_SECONDS (its status is silent until then);
  6. it was cycled fewer than max_cycles times within window_seconds: one cycled that
     often is left DOWN, with a reason that says so (CAPPED), for a person (capped); it
     stays so until a person resumes it or sets another reason, whatever the window;
  7. no more than max_nodes nodes are due at once: more is a network, a switch, a power
     feed or this controller itself, never as many operating systems at the same time,
     and none is cycled (held).

On enforce the cycle is first written to the state file, whatever comes of it: one that
cannot be written is not done, and one the BMC did not confirm in time still starts the
cooldown and counts for the cap, for the node may be booting. Runs take turns (a lock on
the state file). The node is then set DOWN with a reason ("node-recovery: ..."), so Slurm
gives it no job and requeues or ends what it held, then its BMC power-cycles it. When the
node boots and slurmd registers, Slurm returns it to service by itself where
ReturnToService is 2; with 1 or 0 it stays DOWN for a person, as the site set. On report
every check runs and nothing is set or cycled: what would have been cycled is in the
metrics and the journal.

Every outcome of a node past after_seconds is a metric (node_recovery_status{node,status}),
and every cycle is counted and timestamped: the alerts in roles/prometheus
(rules/node-recovery.yml) tell the administrators of each cycle, each node left for them
(capped), each held run, each node report would have cycled, each that could not be asked
and each BMC that failed. The nodes are asked WORKERS at a time and none after
ASK_SECONDS, so a run ends within its unit's time with the whole cluster down.

CONFIG (roles/node_recovery): mode (enforce or report), after_seconds,
cooldown_seconds, max_cycles, window_seconds, max_nodes, ssh_port, exporter_port
(node_exporter's on the nodes; without it that way is not asked), cipher_suite,
slurm_user (SlurmUser, whose reasons are Slurm's own),
targets ({node: {address, user, password}}, the BMC of each node), textfile, state_file.
The BMC password reaches ipmitool in its environment (-E), never on its command line.
Python 3.9 or newer, standard library only.
"""

import errno
import json
import os
import re
import socket
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from . import config, enforcement, order, proc, slurm, vocab
from .cli import run_main
from .exits import CANNOT_RUN
from .files import alone, write_atomic
from .files import read_state as read_kept
from .prom import series

NUMBER = (int, float)
CONFIG_KEYS = {
    "mode": str,
    "after_seconds": NUMBER,
    "cooldown_seconds": NUMBER,
    "max_cycles": int,
    "window_seconds": NUMBER,
    "max_nodes": int,
    "ssh_port": int,
    "cipher_suite": int,
    "slurm_user": str,
    "targets": dict,
    "textfile": str,
    "state_file": str,
}
CONFIG_OPTIONAL = {"exporter_port": int}
# The reasons this tool sets: before a cycle, and on a node it leaves for a person.
REASON = "node-recovery: "
CAPPED = REASON + "left for a person: "
# Slurm's flags of a node a plan holds (vocab: Slurm's JSON words): a maintenance
# reservation, a reboot issued or asked for, and the power saving states.
PLANNED = frozenset(
    ("MAINTENANCE", "REBOOT_ISSUED", "REBOOT_REQUESTED", "POWER_DOWN", "POWERED_DOWN", "POWERING_DOWN",
     "POWERING_UP")
)  # fmt: skip
# What a run found for a node past after_seconds (node_recovery_status's status label).
STATUSES = ("planned", "person", "cooldown", "answers", "unasked", "off", "bmc_error", "silent", "capped",
            "held", "would_cycle", "cycled")  # fmt: skip
# For how long every run must have found a node silent with its power on.
HUNG_SECONDS = 300
# What an ask returns where the network says that nobody has the address: a dead node's silence.
NOWHERE = "nobody there"
# How many nodes are asked at a time, and how long after its begin a run still asks another
# (well within the unit's TimeoutStartSec: the last ones take PING_SECONDS + 3, TCP_SECONDS for
# each port and BMC_SECONDS more).
WORKERS = 32
ASK_SECONDS = 300
# How long a run waits for another, a person's beside the timer's: with all that a run may take
# after it (ASK_SECONDS, the last asks, the cycles) still within the unit's TimeoutStartSec.
STATE_WAIT = 60
# How long a probe or a BMC call may take, in seconds.
# Longer than the three seconds after which the kernel gives up finding the node on its own
# network and ping says "Destination Host Unreachable" (arp(7): mcast_solicit, retrans_time).
PING_SECONDS = 4
# ping(8): "If ping does not receive any reply packets at all it will exit with code 1 ...
# On other error it exits with code 2"; a ping that is missing or cannot start is 126 or 127
# (proc.outcome).
PING_REPLY, PING_NO_REPLY = 0, 1
TCP_SECONDS = 3
# What connect(2) fails with when the node itself said no: a reset to the first packet or after.
REFUSALS = (errno.ECONNREFUSED, errno.ECONNRESET, errno.ECONNABORTED, errno.EPIPE)
BMC_SECONDS = 30


def load_config(path):
    cfg = config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL)
    cfg["mode"] = enforcement.mode(cfg["mode"], "mode", path)
    if min(cfg["after_seconds"], cfg["cooldown_seconds"], cfg["window_seconds"]) <= 0:
        raise config.ConfigError(
            f"{path}: after_seconds, cooldown_seconds and window_seconds must be above 0"
        )
    if cfg["max_cycles"] < 1 or cfg["max_nodes"] < 1:
        raise config.ConfigError(f"{path}: max_cycles and max_nodes must be 1 or more")
    for key in ("ssh_port", "exporter_port"):
        if not 0 < cfg.get(key, 1) < 65536:  # the C library cuts a longer one to a port nobody meant
            raise config.ConfigError(f"{path}: {key} must be 1 to 65535")
    for node, bmc in cfg["targets"].items():
        if not isinstance(bmc, dict) or not all(
            isinstance(bmc.get(k), str) and bmc[k] for k in ("address", "user", "password")
        ):
            raise config.ConfigError(f"{path}: targets: {node} needs address, user and password")
    return cfg


# --- State -----------------------------------------------------------------------------


def read_state(path, holding=False):
    """{"nodes": {node: {since, silent, cycles: [times], total, last, unpowered}}}: a missing or damaged file
    is a fresh start (since counts again from this run, which only delays); one that cannot be
    read raises, and no node is cycled past a limit nobody can count (files.read_state)."""
    data = read_kept(path, "node-recovery", "every node is counted afresh", holding) or {}
    nodes = data.get("nodes")
    out = {}
    for name, rec in (nodes or {}).items():
        if not isinstance(rec, dict):
            continue
        cycles = [t for t in rec.get("cycles") or [] if isinstance(t, NUMBER)]
        out[name] = {
            "since": rec.get("since") if isinstance(rec.get("since"), NUMBER) else None,
            "silent": rec.get("silent") if isinstance(rec.get("silent"), NUMBER) else None,
            "cycles": cycles,
            "total": rec.get("total") if isinstance(rec.get("total"), int) else len(cycles),
            "last": max(cycles, default=rec.get("last") if isinstance(rec.get("last"), NUMBER) else 0),
            "unpowered": rec.get("unpowered") if isinstance(rec.get("unpowered"), NUMBER) else 0,
            "status": rec.get("status") if rec.get("status") in STATUSES else "",
        }
    return {"nodes": out}


# --- Checks ----------------------------------------------------------------------------


def not_responding(node):
    return "NOT_RESPONDING" in vocab.node_flags(node.get("state"))


def held(node, slurm_user):
    """What holds NODE from a cycle: "planned" (a reservation, a reboot, power saving),
    "person" (a reason someone other than Slurm and this tool set), "capped" (this tool
    left it for a person), or ""."""
    said = node.get("reason") or ""
    reason = vocab.node_reason(said)
    if vocab.node_flags(node.get("state")) & PLANNED:
        return "planned"
    if reason.startswith(CAPPED):
        return "capped"
    slurms = node.get("reason_set_by_user") == slurm_user and not vocab.node_reason_joined(said)
    if reason and not reason.startswith(REASON) and not slurms:
        return "person"
    return ""


def pinged(address, run=proc.outcome):
    """(True, "") when the host at ADDRESS answers a ping, be it with its firewall's no,
    (False, "") when nobody does, (False, NOWHERE) when its network says so, (None, why) when
    the ping could not ask it."""
    argv = ["ping", "-n", "-c", "1", "-W", str(PING_SECONDS), address]
    code, out, err = run(argv, timeout=PING_SECONDS + 3)
    if code == PING_REPLY:
        return True, ""
    if code != PING_NO_REPLY or err:  # "ping: sendmsg: Operation not permitted" ends with 1 too
        return None, err or out or f"ping ended with {code}"
    # "PING n1 (192.0.2.7) 56(84) bytes of data.", "From 192.0.2.1 icmp_seq=1 Destination Host Unreachable"
    asked, nobody = re.search(r"\(([^()]+)\)", out), ""
    for sender, said in re.findall(r"^From (\S+) icmp_seq=\d+ (.*)$", out, re.M):
        if asked and sender == asked[1]:
            return True, ""
        if said != "Destination Host Unreachable":
            return None, f"ping: {sender}: {said}"
        nobody = NOWHERE
    return False, nobody


def knocked(address, port, connect=socket.create_connection):
    """(True, "") when the host at ADDRESS takes or refuses a TCP connection to PORT, (False,
    "") when nothing comes back, (False, NOWHERE) when it is said that no such host is there,
    (None, why) when it could not be asked. Each address a name has is tried:
    socket.create_connection gives the failure of one alone."""
    silent, nobody, why = False, "", ""
    try:
        places = {info[4][0] for info in socket.getaddrinfo(address, port, type=socket.SOCK_STREAM)}
    except (OSError, UnicodeError) as e:  # UnicodeError: an address no host name can be
        return None, f"port {port}: {e}"
    for place in sorted(places):
        try:
            with connect((place, port), timeout=TCP_SECONDS):
                return True, ""
        except OSError as e:
            if e.errno in REFUSALS:
                return True, ""
            if isinstance(e, socket.timeout) or e.errno in (errno.ETIMEDOUT, errno.EHOSTUNREACH):
                silent, nobody = True, NOWHERE if e.errno == errno.EHOSTUNREACH else nobody
            else:
                why = f"port {port}: {e}"
    return (None, why) if why or not silent else (False, nobody)


def answers(address, ports, ping=pinged, knock=knocked):
    """(True, "") when the host at ADDRESS gives any sign of life, on a ping or on one of
    PORTS, (False, "") when it is silent on every way, and (None, why) when it gives none
    and could not be asked on some way: a live node whose ports are closed to this host
    looked dead without a ping."""
    alive, seen = ping(address)
    if alive:
        return True, ""
    unasked = [seen] if alive is None else []
    for port in ports:
        alive, why = knock(address, port)
        if alive:
            return True, ""
        if alive is None:
            unasked.append(why)
        elif why == NOWHERE != seen:
            # The kernel says the same (EHOSTUNREACH) for a firewall's "prohibited", which the
            # node's own may have sent: only what the ping was told too is nobody there.
            unasked.append(f"port {port}: no route to host, which the ping was not told")
    return (None, "; ".join(unasked)) if unasked else (False, "")


def bmc(target, cfg, action, run=proc.outcome):
    """(ok, ipmitool's output) of `chassis power ACTION` through TARGET's BMC. The
    password goes in the environment (-E reads IPMI_PASSWORD; IPMITOOL_PASSWORD would win,
    so it is dropped)."""
    env = {k: v for k, v in os.environ.items() if k not in ("IPMI_PASSWORD", "IPMITOOL_PASSWORD")}
    env["IPMI_PASSWORD"] = target["password"]
    argv = ["ipmitool", "-I", "lanplus", "-C", str(cfg["cipher_suite"]), "-H", target["address"],
            "-U", target["user"], "-E", "chassis", "power", action]  # fmt: skip
    code, out, err = run(argv, timeout=BMC_SECONDS, env=env)
    return code == 0, (out or err).strip()


def power_on(text):
    """True, False or None (unreadable) from `chassis power status`: "Chassis Power is on"."""
    words = text.lower().split()
    if words[-1:] == ["on"]:
        return True
    if words[-1:] == ["off"]:
        return False
    return None


def recent(cycles, now, window):
    return [t for t in cycles if now - t < window]


# --- The run ---------------------------------------------------------------------------


def registered(node, now):
    """When NODE's slurmd last registered, as far as Slurm keeps it: the start of the slurmd or
    of the node that it told then, whichever is later; 0 when unknown or, by the node's own
    clock, still to come."""
    told = [slurm.num(node.get(key)) or 0 for key in ("boot_time", "slurmd_start_time")]
    return max((t for t in told if t <= now), default=0)


def judged(name, rec, cfg, now, alive, power, text, log):
    """The status of the node NAME that nothing holds, from what it and its BMC said (look's
    PROBE); REC (its record) updated: silent and unpowered."""
    if alive is False and not power:
        rec["unpowered"] = now
    if alive is not False or not power:
        rec["silent"] = None
    if alive:
        return "answers"
    if alive is None:
        log(f"node-recovery: {name}: left alone, it could not be asked whether it is alive: {text}")
        return "unasked"
    if power is None:
        log(f"node-recovery: {name}: its BMC did not say the power state: {text}")
        return "bmc_error"
    if not power:
        return "off"
    rec["silent"] = rec["silent"] or now
    if now - rec["unpowered"] < cfg["cooldown_seconds"]:
        return "cooldown"
    if now - rec["silent"] < HUNG_SECONDS:
        return "silent"
    if len(recent(rec["cycles"], now, cfg["window_seconds"])) >= cfg["max_cycles"]:
        return "capped"
    return "due"


def look(nodes, kept, cfg, now, probe, log=print, clock=time.monotonic):
    """{node: status} of every node past after_seconds, from NODES (Slurm's) and KEPT
    (read_state's nodes, updated: since, silent, unpowered). PROBE(name, node) -> (answers:
    True, False or None when it could not be asked, power: True, False or None, the text of
    what failed): the checks that ask the node and its BMC, run only where every cheaper one
    passed, WORKERS at a time and none after ASK_SECONDS."""
    found, asking = {}, []
    for node in nodes:
        name = node["name"]
        if name not in cfg["targets"]:
            continue
        rec = kept.setdefault(
            name,
            {
                "since": None,
                "silent": None,
                "cycles": [],
                "total": 0,
                "last": 0,
                "unpowered": 0,
                "status": "",
            },
        )
        if not not_responding(node):
            rec["since"], rec["silent"], rec["status"] = None, None, ""
            continue
        rec["since"] = max(rec["since"] or now, registered(node, now))
        if now - rec["since"] < cfg["after_seconds"]:
            rec["silent"], rec["status"] = None, ""
            continue
        status = held(node, cfg["slurm_user"])
        if not status and rec["last"] and now - rec["last"] < cfg["cooldown_seconds"]:
            status = "cooldown"
        found[name] = status
        if status:
            rec["silent"] = None
        else:
            asking.append((name, node))
    until = clock() + ASK_SECONDS

    def ask(one):
        return probe(*one) if clock() < until else (None, None, "too many nodes to ask in one run")

    with ThreadPoolExecutor(WORKERS) as pool:
        said = list(pool.map(ask, asking))
    for (name, _), answer in zip(asking, said):
        found[name] = judged(name, kept[name], cfg, now, *answer, log)
    due = sorted((n for n, s in found.items() if s == "due"), key=order.host)
    if len(due) > cfg["max_nodes"]:
        log(f"node-recovery: {len(due)} nodes gone at once ({', '.join(due)}), more than {cfg['max_nodes']}: "
            "none is cycled")  # fmt: skip
        for name in due:
            found[name] = "held"
    return found


def set_down(name, reason, run=slurm.run):
    run("scontrol", "update", f"nodename={name}", "state=down", f"reason={reason}")


def act(found, nodes, kept, cfg, now, dry_run=False, log=print, bmc_call=bmc, down=set_down, save=None):
    """Cycle each due node (enforce), say what report would, and leave each capped node
    DOWN with its reason; FOUND is updated with what was done. SAVE() writes KEPT before a
    BMC is asked, and raises where it cannot: a cycle nobody would remember is repeated
    at every run, on a node that is booting."""
    by_name = {n["name"]: n for n in nodes}
    acting = enforcement.acts(cfg["mode"]) and not dry_run
    for name, status in sorted(found.items(), key=lambda r: order.host(r[0])):
        rec, node = kept[name], by_name[name]
        held_for = int(now - rec["since"])
        if status == "due" and not acting:
            found[name] = "would_cycle"
            log(f"node-recovery: {name}: would power-cycle it (not responding {held_for // 60} min, no answer, "
                f"power on; mode {cfg['mode']})")  # fmt: skip
        elif status == "due":
            before = rec["cycles"], rec["last"]
            rec["cycles"], rec["last"] = [*rec["cycles"], int(now)], int(now)
            if save:
                save()
            try:
                down(name, f"{REASON}power cycle: not responding {held_for // 60} min, no answer")
            except slurm.Error as e:
                rec["cycles"], rec["last"] = before  # its BMC was not asked
                found[name] = "bmc_error"
                log(f"node-recovery: {name}: not set DOWN, so not cycled: {e}")
                continue
            ok, text = bmc_call(cfg["targets"][name], cfg, "cycle")
            if not ok:
                found[name] = "bmc_error"
                log(f"node-recovery: {name}: set DOWN, but its BMC did not confirm the power cycle: {text}")
                continue
            rec["total"] += 1
            found[name] = "cycled"
            log(f"node-recovery: {name}: power-cycled through its BMC (not responding {held_for // 60} min, "
                f"cycle {len(recent(rec['cycles'], now, cfg['window_seconds']))} of {cfg['max_cycles']} "
                "within the window)")  # fmt: skip
        elif status == "capped":
            reason = f"{CAPPED}{cfg['max_cycles']} power cycles within {cfg['window_seconds'] / 3600:g} h"
            if rec["status"] != "capped":
                log(f"node-recovery: {name}: cycled {cfg['max_cycles']} times within the window: left DOWN")
            if acting and not (node.get("reason") or "").startswith(CAPPED):
                try:
                    down(name, reason)
                except slurm.Error as e:
                    log(f"node-recovery: {name}: its reason not set: {e}")
    for name, status in found.items():
        kept[name]["status"] = status


def textfile(kept, cfg, now):
    lines = [
        "# HELP node_recovery_last_success_timestamp_seconds When node-recovery last looked at every node.",
        "# TYPE node_recovery_last_success_timestamp_seconds gauge",
        series("node_recovery_last_success_timestamp_seconds", {}, int(now)),
        "# HELP node_recovery_enforced 1 when node-recovery power-cycles (enforce), 0 when it only reports.",
        "# TYPE node_recovery_enforced gauge",
        series("node_recovery_enforced", {}, int(enforcement.acts(cfg["mode"]))),
        "# HELP node_recovery_not_responding_since_seconds Since when Slurm has had the node NOT_RESPONDING.",
        "# TYPE node_recovery_not_responding_since_seconds gauge",
    ]
    lines += [series("node_recovery_not_responding_since_seconds", {"node": n}, int(r["since"]))
              for n, r in sorted(kept.items()) if r["since"]]  # fmt: skip
    lines += [
        "# HELP node_recovery_status 1 for what the last run found for a node NOT_RESPONDING past the threshold.",
        "# TYPE node_recovery_status gauge",
    ]
    lines += [series("node_recovery_status", {"node": n, "status": r["status"]}, 1)
              for n, r in sorted(kept.items()) if r["status"]]  # fmt: skip
    lines += [
        "# HELP node_recovery_cycles_total Power cycles node-recovery has done on the node.",
        "# TYPE node_recovery_cycles_total counter",
    ]
    lines += [series("node_recovery_cycles_total", {"node": n}, r["total"]) for n, r in sorted(kept.items())]
    lines += [
        "# HELP node_recovery_window_cycles Power cycles of the node within the window the cap counts.",
        "# TYPE node_recovery_window_cycles gauge",
    ]
    lines += [series("node_recovery_window_cycles", {"node": n}, len(recent(r["cycles"], now, cfg["window_seconds"])))
              for n, r in sorted(kept.items())]  # fmt: skip
    lines += [
        "# HELP node_recovery_last_cycle_timestamp_seconds When node-recovery last power-cycled the node.",
        "# TYPE node_recovery_last_cycle_timestamp_seconds gauge",
    ]
    lines += [series("node_recovery_last_cycle_timestamp_seconds", {"node": n}, int(r["last"]))
              for n, r in sorted(kept.items()) if r["last"]]  # fmt: skip
    return "\n".join(lines) + "\n"


def keep(cfg, kept, now):
    """KEPT written as the state (each node's cycles within the window alone, the total
    kept) and its metrics published."""
    for rec in kept.values():
        rec["cycles"] = recent(rec["cycles"], now, cfg["window_seconds"])
    os.makedirs(os.path.dirname(cfg["state_file"]), exist_ok=True)
    write_atomic(cfg["state_file"], json.dumps({"nodes": kept}, indent=1, sort_keys=True), mode=0o600)
    write_atomic(cfg["textfile"], textfile(kept, cfg, now))


def probe_with(cfg):
    def probe(name, node):
        ports = [cfg["ssh_port"], node.get("port"), cfg.get("exporter_port")]
        alive, why = answers(node.get("address") or name, [p for p in ports if p])
        if alive is not False:
            return alive, None, why
        ok, text = bmc(cfg["targets"][name], cfg, "status")
        return False, power_on(text) if ok else None, text

    return probe


def run(cfg, dry_run=False, now=None, log=print):
    if dry_run:
        return one_run(cfg, True, now, log)
    with alone(cfg["state_file"], "node-recovery", STATE_WAIT):
        return one_run(cfg, False, now, log)


def one_run(cfg, dry_run, now, log):
    now = time.time() if now is None else now
    kept = read_state(cfg["state_file"], holding=not dry_run)["nodes"]
    nodes = slurm.load("nodes")["nodes"]
    # A node gone from Slurm (renamed, removed) or from the targets is forgotten.
    present = {n["name"] for n in nodes} & set(cfg["targets"])
    kept = {n: r for n, r in kept.items() if n in present}
    found = look(nodes, kept, cfg, now, probe_with(cfg), log)
    act(found, nodes, kept, cfg, now, dry_run, log, save=lambda: keep(cfg, kept, now))
    if not dry_run:
        keep(cfg, kept, now)
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    args = [a for a in argv if a != "--dry-run"]
    if len(args) != 2 or args[0] not in ("run", "publish"):
        print("usage: node-recovery run|publish CONFIG [--dry-run]", file=sys.stderr)
        return CANNOT_RUN

    def body():
        cfg = load_config(args[1])
        if args[0] == "publish":
            now = time.time()
            write_atomic(cfg["textfile"], textfile(read_state(cfg["state_file"])["nodes"], cfg, now))
            return 0
        return run(cfg, dry_run="--dry-run" in argv)

    return run_main("node-recovery", body)


if __name__ == "__main__":
    sys.exit(main())
