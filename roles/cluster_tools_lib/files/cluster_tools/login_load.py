"""login_load: what a person runs on a login node that loads what every host shares: the
scheduler, asked over and over, and the shared storage, weighed file by file.

    seen = sample(proc_root)                      how often each program asked Slurm the same
                                                  question within SAMPLE seconds
    found = judge(cfg, procs, seen, sizes, state, now)
                                                  [login_leftovers.Found], STATE carried to the next run
    values = run(cfg, kept, now, log)             one run of the rule: the series it publishes

slurmctld holds a person's requests to a rate (SlurmctldParameters=rl_enable) and the
client waits and asks again, so a loop goes on for days, refused tens of thousands of
times a day (`watch -n 1 squeue`, 2026-12-23), and every refusal is an answer slurmctld
gives. A tool that weighs a tree reads every entry of it from the file servers, hours
long on a large one, which each person's `usage storage` answers at once. Both are known
to an administrator only as an alert; this ends the program.

Kinds (KINDS), each with its own mode (enforce, report or off, cluster_tools.enforcement):

  polling    a program that asks Slurm the same question (question(): one of CLIENTS and its
             arguments) more often than every slurm.ASK_SECONDS, in every run for
             POLLING_MINUTES: it and what it started are ended. Counted by what happens,
             never by a name: `watch`, a shell script and a Python loop alike. The program is
             the nearest ancestor of the clients that was there before the sample, the same
             person's; the clients' own shells come and go. By the question, not the client:
             one redraw of `sq` asks several things of each cluster it shows, and counted by
             the client the rule ended an `sq -i` at an interval sq itself offers
  tree-size  a program that weighs a tree (SIZE_PROGRAMS, by its executable) with a
             directory of a shared file system open (its type one of the config's), running
             for SIZE_SECONDS or longer: ended. Not one that a schedule started (scheduled():
             cron, at, a systemd service of the person's): nobody waits for it, and what
             started it reads its answer. A nightly backup compared two sizes before it
             mirrored; its du ended, it read none and passed over that check (2026-12-26)

Never ended: the shell that leads a session on a terminal (ending it ends the person's
session): a loop typed at its prompt is published alone. Only a person's login processes
are judged, in their user slice and in no Slurm job. A span starts again when a run does
not find the program (one run missed is forgiven: GAP). Series:

  host_evidence_login_load_processes{user, kind, process, mode}
      programs past the threshold still there (report, or not ended), by their command
  rule_ended_timestamp_seconds{rule="login-load", user, kind, process}
      when one was ended (for an hour after)

Python 3.9 or newer, standard library only.
"""

import json
import os
import re
import sys
import time
from collections import Counter, defaultdict

from . import enforcement, files, forbidden, job_cgroup, procfs, prom, slurm
from .accounts import name_of
from .cleanup import unescape_mount
from .config import ConfigError, without
from .login_leftovers import USER_SLICE, Found, end_login, program, read, tree

RULE = "login-load"
KINDS = ("polling", "tree-size")
# Slurm's commands that ask the daemons something and exit, by their executable.
CLIENTS = frozenset(
    {"squeue", "sinfo", "sacct", "sstat", "sprio", "sshare", "sdiag", "scontrol", "sacctmgr", "sreport"}
)
SIZE_PROGRAMS = frozenset({"du", "ncdu", "dust", "gdu", "dua", "diskus", "pdu", "dutree", "erd"})
THRESHOLDS = {"polling_minutes": 10, "size_seconds": 60}
RETIRED = {"polling_per_minute": "2026-12-26"}  # slurm.ASK_SECONDS, what sq keeps to as well
CONFIG_KEYS = {"modes": dict, "state": str, "people_uids": list, "filesystems": list}
SERIES = "host_evidence_login_load_processes"
SAMPLE = 10.0  # seconds one sample watches, and how often it looks
STEP = 0.2
# How often a program that keeps to slurm.ASK_SECONDS may ask within one sample: its first
# question falls anywhere in it.
ALLOWED = int(SAMPLE / slurm.ASK_SECONDS) + 1
# An argument that only numbers one thing of many (a job's id, a time): a loop over the
# jobs asks the same question of each.
NUMBER = re.compile(r"^(-\w|[\w-]+=)?\d[\d_.,:T+-]*$")
GAP = 150.0  # seconds between two runs that found it, at most, for one span
INTERACTIVE = frozenset({"bash", "zsh", "sh", "dash", "fish", "tcsh", "csh", "ksh"})


def config(cfg, where=""):
    """CFG (the login_load part of host_evidence's config) checked: each kind's mode, the
    thresholds with their defaults filled in."""
    cfg = without(cfg, RETIRED)
    for key_, kind in CONFIG_KEYS.items():
        if not isinstance(cfg.get(key_), kind):
            raise ConfigError(f"{where}: login_load.{key_} is needed ({kind.__name__})")
    unknown = set(cfg) - set(CONFIG_KEYS) - set(THRESHOLDS)
    if unknown or set(cfg["modes"]) != set(KINDS):
        raise ConfigError(
            f"{where}: login_load: modes of {', '.join(KINDS)}, no other key ({', '.join(sorted(unknown)) or 'modes'})"
        )
    for k in THRESHOLDS:
        v = cfg.get(k, THRESHOLDS[k])
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
            raise ConfigError(f"{where}: login_load.{k} is a positive number, not {v!r}")
    modes = {k: enforcement.mode(v, f"login_load.modes.{k}", where, enforcement.SETTINGS)
             for k, v in cfg["modes"].items()}  # fmt: skip
    return {**THRESHOLDS, **cfg, "modes": modes}


def _stat(proc_root, pid):
    """(comm, parent's pid, start time) of PID, or None once it is gone."""
    text = procfs.read(os.path.join(proc_root, str(pid), "stat"))
    if not text:
        return None
    rest = forbidden.stat_fields(text)
    return text[text.index("(") + 1 : text.rindex(")")], int(rest[1]), rest[19]


def question(proc_root, pid, comm):
    """What the client PID (COMM) asks Slurm: its name and arguments, a number in them as
    any number; COMM alone once it is gone."""
    words = (procfs.read(os.path.join(proc_root, str(pid), "cmdline")) or "").split("\0")[1:]
    return " ".join([comm, *(NUMBER.sub(r"\1#", w) for w in words if w)])


def sample(proc_root="/proc", seconds=SAMPLE, step=STEP, clock=time.monotonic, sleep=time.sleep):
    """{"pid:start" of a program that was there before the sample: how often it asked the
    question it asked most (question(), of CLIENTS) within SECONDS, itself or through
    children of its own}. Only what started meanwhile is looked at each STEP: a process
    takes the client's name when it runs it."""

    def pids():
        return {int(n) for n in os.listdir(proc_root) if n.isdigit()}

    there = pids()
    parents, clients = {}, {}
    until = clock() + seconds
    while clock() < until:
        for pid in pids() - there:
            if pid in clients:
                continue
            got = _stat(proc_root, pid)
            if got is None:
                continue
            comm, parent, _ = got
            parents[pid] = parent
            if comm in CLIENTS:
                clients[pid] = question(proc_root, pid, comm)
        sleep(step)
    out = defaultdict(Counter)
    for pid, asked in clients.items():
        up, hops = parents.get(pid), 0
        while up and up not in there and hops < 64:  # its shells, which came and went
            up, hops = parents.get(up), hops + 1
        got = _stat(proc_root, up) if up else None
        if got:
            out[f"{up}:{got[2]}"][asked] += 1
    return {key: max(asked.values()) for key, asked in out.items()}


def shared_mounts(filesystems, mounts="/proc/self/mounts"):
    """The mount points of the file systems of the types FILESYSTEMS."""
    out = []
    with open(mounts) as f:
        for line in f:
            fields = line.split()
            if len(fields) > 2 and fields[2] in filesystems:
                out.append(unescape_mount(fields[1]))
    return out


def reads_shared(pid, mounts, proc_root="/proc"):
    """Whether PID has a directory under one of MOUNTS open now, by the flag it was opened
    with (procfs.opened): a stat of it would wait for a file server that does not answer."""
    base = os.path.join(proc_root, str(pid), "fd")
    try:
        numbers = os.listdir(base)
    except OSError:
        return False
    for fd in numbers:
        try:
            path = os.readlink(os.path.join(base, fd))
        except OSError:  # closed meanwhile
            continue
        if any(path == m or path.startswith(m.rstrip("/") + "/") for m in mounts):
            said = procfs.opened(proc_root, pid, fd)
            if said and said[0] & os.O_DIRECTORY:
                return True
    return False


def leads_a_terminal(p, procs):
    """Whether P is the shell a person types at: a shell on a terminal whose parent is on
    none, or on another (sshd, a multiplexer's server)."""
    up = procs.get(p.ppid)
    return p.tty != 0 and program(p) in INTERACTIVE and (up is None or up.tty != p.tty)


# The daemons that start a person's scheduled commands, and a unit of the person's own
# systemd manager (a timer's service) in a process's cgroup.
SCHEDULERS = frozenset({"cron", "crond", "atd"})
OWN_SERVICE = re.compile(r"/user@\d+\.service/.*\.service(/|$)")


def scheduled(p, procs):
    """Whether a schedule started P: a scheduler's daemon is among its ancestors, or it runs
    in a service of the person's own on no terminal (a desktop's terminal is one too)."""
    if p.tty == 0 and OWN_SERVICE.search(p.cgroup):
        return True
    hops = 0
    while p is not None and hops < 64:
        if p.comm in SCHEDULERS:
            return True
        p, hops = procs.get(p.ppid), hops + 1
    return False


def judge(cfg, procs, seen, sizes, state, now, uptime):
    """[Found] of PROCS ({pid: Proc}): SEEN (sample()), SIZES the pids of the size programs
    that read a shared file system, STATE ({key: {since, last}}) updated in place."""
    low, high = map(int, cfg["people_uids"])
    people = {p.key: p for p in procs.values() if low <= p.uid <= high and USER_SLICE.search(p.cgroup)
              and job_cgroup.classify(p.cgroup)[0] == "none"}  # fmt: skip
    found, spans = [], {}
    for key, count in sorted(seen.items()):
        if key not in people or count <= ALLOWED:
            continue
        before = state.get(key) or {}
        since = before["since"] if now - before.get("last", 0) <= GAP else now
        spans[key] = {"since": since, "last": now}
        if now - since >= cfg["polling_minutes"] * 60:
            p = people[key]
            found.append(Found("polling", p.uid, p, tree(p), f"asked the scheduler the same {count * 60 / SAMPLE:.0f} times "
                               f"a minute for {int((now - since) // 60)} minutes"))  # fmt: skip
    for key, span in state.items():  # missed once: kept until GAP has passed
        if key not in spans and key in people and now - span.get("last", 0) <= GAP:
            spans[key] = span
    state.clear()
    state.update(spans)
    for p in sorted(people.values(), key=lambda p: p.pid):
        ran = uptime - int(p.start) / os.sysconf("SC_CLK_TCK")
        if p.pid in sizes and ran >= cfg["size_seconds"] and not scheduled(p, procs):
            found.append(
                Found("tree-size", p.uid, p, tree(p), f"weighed a tree on shared storage for {int(ran)} s")
            )
    return found


def _uptime(proc_root):
    with open(os.path.join(proc_root, "uptime")) as f:
        return float(f.read().split()[0])


def _state(path):
    try:
        with open(path) as f:
            got = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        print(f"host-evidence: {RULE}: {path} does not read; every span starts again", file=sys.stderr)
        return {}
    return got if isinstance(got, dict) else {}


def run(cfg, kept, now, log=lambda line: print(f"host-evidence: {line}", file=sys.stderr), proc_root="/proc",
        names=name_of, look=sample, mounts=shared_mounts, **how):  # fmt: skip
    """One run on CFG (config()): sample, judge, act per kind's mode, remember; the series
    to publish. KEPT: the last textfile's series (prom.parse), whose ends stand an hour."""
    state = _state(cfg["state"])
    seen = look(proc_root) if cfg["modes"]["polling"] != enforcement.OFF else {}
    procs = read(proc_root)
    sizes = set()
    if cfg["modes"]["tree-size"] != enforcement.OFF:
        shared = mounts(cfg["filesystems"])
        sizes = {
            p.pid
            for p in procs.values()
            if program(p) in SIZE_PROGRAMS and reads_shared(p.pid, shared, proc_root)
        }
    values, ended = {}, []
    for f in judge(cfg, procs, seen, sizes, state, now, _uptime(proc_root)):
        user, mode, done = names(f.uid), cfg["modes"][f.kind], False
        if enforcement.acts(mode) and not leads_a_terminal(f.top, procs):
            done = end_login(RULE, f, user, proc_root, log, **how)
        if done:
            ended.append({"user": user, "kind": f.kind, "process": f.top.comm})
            state.pop(f.top.key, None)
        else:
            k = prom.key(SERIES, user=user, kind=f.kind, process=f.top.comm, mode=mode)
            values[k] = values.get(k, 0) + 1
    try:
        files.write_atomic(cfg["state"], json.dumps(state, sort_keys=True) + "\n", 0o600)
    except OSError as e:
        print(f"host-evidence: {RULE}: {e}", file=sys.stderr)
    values.update(forbidden.ended_series(RULE, ended, kept, now))
    return values
