"""login_leftovers: what people leave behind on a login node over time, told apart from
what they keep running on purpose, each kind judged by a rule of its own.

    procs = read(proc_root)                       every process: {pid: Proc}
    present = sessions(loginctl)                  {uid: ...} of the people logged in now
    found = judge(cfg, procs, present, state, now, ended_logins)
                                                  [Found], the state carried to the next run
    values = run(cfg, kept, now, log)             one run of the rule: the series it publishes

A login node is where people keep work running on purpose after they log out: a tmux or
screen session, a `nohup` training launcher, an `srun` that waits for its job. logind's
KillUserProcesses=yes would end all of it at logout (logind.conf(5): it "will break
tools like screen and tmux, unless they are moved out of the session scope"), and
StopIdleSessionSec (systemd 252) stops a whole session by its idle hint, which an SSH
session does not report. So both stay off and this judges each process by what can be
seen of it: logind's sessions (who is logged in now: an SSH or a terminal session,
State active or online; a cron job's session is no one at the keyboard), the process
tree (a terminal multiplexer's server and everything under it, an editor's server and
everything under it), the process's state and the CPU its tree used over time.

Kinds (KINDS), each with its threshold and its own mode (enforce, report or off,
cluster_tools.enforcement), and the reason it gives in the record:

  former       every process of someone whose login has ended (the roster's
               people_login_expires: left, or past their end and its grace), or whose
               account is gone: ended at once
  stopped      a process stopped (state T, Ctrl-Z) for STOPPED_HOURS, under no multiplexer
               and no editor's server (those are judged with their tree): ended
  ide          an editor's or notebook's server (VS Code, Cursor, Windsurf, VSCodium,
               JetBrains' remote IDE: by the executable's path in the owner's home;
               Jupyter: by its command) whose owner has had no login for IDE_HOURS and
               whose tree used no CPU over that time: the tree is ended. The editor
               starts the server again at the next connection
  multiplexer  a tmux, screen, zellij, abduco or dtach server (by its executable, a
               process with no terminal) none of whose clients (the same program with a
               terminal) the owner ran for MULTIPLEXER_DAYS and whose tree used no CPU
               over that time: the tree is ended. A mosh-server has no client here: the
               owner's last login counts
  idle         a process of someone with no login for IDLE_HOURS, under no multiplexer
               and no editor's server, whose tree used no CPU over that time (a nohup or
               setsid program left waiting, an agent CLI of a closed connection): the
               tree is ended
  zombie       a process that has exited and that its parent has not reaped for
               ZOMBIE_MINUTES: nothing can end a zombie; its parent is sent SIGCHLD (a
               person's process, never PID 1 or a systemd manager), and goes itself
               when another kind ends it (the parent is then a leftover)
  stuck        a process in uninterruptible sleep (state D) for STUCK_MINUTES: no signal
               ends it, and it usually waits on storage (an NFS server, a failing disk):
               reported to the administrators only, never acted on

Never judged by the tree kinds: a tree with a Slurm client in it (srun, salloc, sattach,
sbatch --wait: the job is the work, and ending the client ends the job), the user
manager (user@UID.service: logind stops it after the last session), and the processes
of an sshd session. Used no CPU: its tree (the process and every descendant, with the
CPU of the children each reaped) used less than CPU_PERCENT of one CPU in every run's
interval since then (STATE remembers the tree's CPU time and when it last ran above it).
A person's presence and a multiplexer's clients are remembered in STATE too: on the first
run a host knows nothing, so every span starts then, never earlier. Time the rule did not
run (GAP: the watch stopped, its host suspended) counts for no span either: a login of
those hours was seen by nobody.

Mode report: everything is found, published and written to the record (a line in this
unit's journal, the rule, the kind and the reason, once when a process first crosses
its threshold); nothing is signalled. Enforce: the processes found are ended
(cluster_tools.forbidden: SIGTERM, SIGKILL after its grace, each judged again first,
the owner's presence asked again just before), each line saying what was done. Series:

  host_evidence_login_leftover_processes{user, kind, process, mode}
      processes past a threshold still there (report, or not ended), by the command of
      the top of their tree (a zombie's: its parent's)
  host_evidence_login_stuck_processes{user, process}
      processes in state D for STUCK_MINUTES or longer
  rule_ended_timestamp_seconds{rule="login-leftovers", user, kind, process}
      when one was ended (for an hour after)

Python 3.9 or newer, standard library only.
"""

import json
import os
import pwd
import re
import signal
import sys
from collections import defaultdict
from dataclasses import dataclass, field

from . import accounts, dates, enforcement, files, forbidden, job_cgroup, proc, procfs, prom
from .accounts import name_of
from .config import ConfigError
from .procfs import read as _read

RULE = "login-leftovers"
KINDS = ("former", "stopped", "ide", "multiplexer", "idle", "zombie")
# What a site sets for each kind beside its mode (roles/host_evidence), and the default.
THRESHOLDS = {"zombie_minutes": 60, "stuck_minutes": 30, "stopped_hours": 72, "ide_hours": 12,
              "idle_hours": 24, "multiplexer_days": 30, "cpu_percent": 1.0}  # fmt: skip
CONFIG_KEYS = {"modes": dict, "state": str, "people_uids": list}
NUMBER = (int, float)
CONFIG_OPTIONAL = {"zombie_minutes": NUMBER, "stuck_minutes": NUMBER, "stopped_hours": NUMBER, "ide_hours": NUMBER,
                   "idle_hours": NUMBER, "multiplexer_days": NUMBER, "cpu_percent": NUMBER,
                   "ended_logins": dict, "loginctl": str}  # fmt: skip
SERIES = "host_evidence_login_leftover_processes"
STUCK = "host_evidence_login_stuck_processes"
# The programs a terminal multiplexer's server and clients run, by their executable.
MULTIPLEXERS = frozenset({"tmux", "screen", "zellij", "abduco", "dtach", "mosh-server"})
# A server none of whose clients runs on this host: its owner's last login counts.
CLIENTLESS = frozenset({"mosh-server"})
# Where an editor installs its server in its user's home (VS Code's Remote docs:
# "~/.vscode-server"; the others' forks name theirs the same way; JetBrains' remote IDE
# under its cache).
IDE_DIRS = (".vscode-server", ".vscode-server-insiders", ".cursor-server", ".windsurf-server",
            ".vscodium-server", ".cache/JetBrains/RemoteDev")  # fmt: skip
JUPYTER = re.compile(r"(^|/)jupyter-(lab|notebook|server)$")
# Slurm's clients that wait for a job: the job is the work.
SLURM_CLIENTS = frozenset({"srun", "salloc", "sattach", "sbatch"})
# What an SSH login runs as its owner: the session itself, never a leftover.
SESSION = frozenset({"sshd", "sshd-session"})
SESSION_SCOPE = re.compile(r"/user\.slice/user-(\d+)\.slice/session-([^/]+)\.scope(?:/|$)")
USER_SLICE = re.compile(r"/user\.slice/user-(\d+)\.slice(?:/|$)")
MANAGER = re.compile(r"/user\.slice/user-\d+\.slice/user@\d+\.service(?:/|$)")
TIMEOUT = 15
HOUR = 3600.0
# Seconds without a run after which the time between is not counted (a run is each minute).
GAP = 600


@dataclass
class Proc:
    pid: int
    ppid: int
    uid: int
    state: str
    tty: int
    start: str
    cpu: float  # seconds: its own and its reaped children's
    comm: str
    cgroup: str
    exe: str
    argv: list
    children: list = field(default_factory=list)

    @property
    def key(self):
        return f"{self.pid}:{self.start}"


@dataclass
class Found:
    kind: str
    uid: int
    top: Proc  # the process the rule names (a tree's top; a zombie's parent)
    procs: list  # the processes it ends (the tree), none for zombie and stuck
    reason: str
    count: int = 1


def read(proc_root="/proc"):
    """{pid: Proc} of every process now, with its children; root's to read in full (exe)."""
    tick = os.sysconf("SC_CLK_TCK")
    out = {}
    for name in os.listdir(proc_root):
        if not name.isdigit():
            continue
        base = os.path.join(proc_root, name)
        stat, status, cgroup = _read(f"{base}/stat"), _read(f"{base}/status"), _read(f"{base}/cgroup")
        if stat is None or status is None:
            continue
        rest = forbidden.stat_fields(stat)
        uid = procfs.uid(status)
        if uid is None:
            continue
        try:
            exe = os.readlink(f"{base}/exe").removesuffix(" (deleted)")
        except OSError:  # a kernel thread, a zombie, or gone
            exe = ""
        argv = [a for a in (_read(f"{base}/cmdline") or "").split("\0") if a][:4]
        out[int(name)] = Proc(
            pid=int(name), ppid=int(rest[1]), uid=uid, state=rest[0], tty=int(rest[4]), start=rest[19],
            cpu=sum(int(v) for v in rest[11:15]) / tick, comm=stat[stat.index("(") + 1 : stat.rindex(")")],
            cgroup=(cgroup or "").strip(), exe=exe, argv=argv,
        )  # fmt: skip
    for p in out.values():
        if p.ppid in out:
            out[p.ppid].children.append(p)
    return out


def sessions(loginctl="loginctl"):
    """{uid: [session ids]} of the people at a login now: logind's sessions in state
    active or online that are remote (SSH) or on a terminal; a cron job's is nobody's.
    None when logind does not answer (said on stderr): then nobody counts as gone."""
    try:
        ids = proc.run([loginctl, "list-sessions", "--no-legend", "--no-pager"], timeout=TIMEOUT,
                       capture_output=True, text=True).stdout.split("\n")  # fmt: skip
        ids = [line.split()[0] for line in ids if line.strip()]
        if not ids:
            return {}
        # One -p a property: systemd 252 prints nothing for a comma-separated list.
        props = [arg for name in ("Id", "User", "State", "Remote", "TTY", "Type") for arg in ("-p", name)]
        text = proc.run([loginctl, "show-session", "--no-pager", *props, *ids], timeout=TIMEOUT,
                        capture_output=True, text=True).stdout  # fmt: skip
    except (OSError, proc.CalledProcessError, proc.TimeoutExpired) as e:
        print(f"host-evidence: {RULE}: logind: {e}", file=sys.stderr)
        return None
    out = defaultdict(list)
    for block in text.split("\n\n"):
        s = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        here = s.get("Remote") == "yes" or s.get("TTY") or s.get("Type") in ("tty", "x11", "wayland", "mir")
        if s.get("User", "").isdigit() and s.get("State") in ("active", "online") and here:
            out[int(s["User"])].append(s.get("Id", ""))
    return dict(out)


def _home(uid):
    try:
        return pwd.getpwuid(uid).pw_dir
    except KeyError:
        return None


def is_ide(p, home):
    """Whether P is an editor's or a notebook's server: its executable inside one of
    IDE_DIRS of HOME (the exe link's path, which a program cannot rename), or Jupyter's
    command."""
    if home and accounts.in_home(p.exe, home, IDE_DIRS):
        return True
    return any(JUPYTER.search(a) for a in p.argv[:3])


def program(p):
    return os.path.basename(p.exe) if p.exe else ""


def tree(p):
    """P and every descendant, each once: /proc is read one process at a time, so a pid
    used again meanwhile could make parents that form a circle, and a walk without end."""
    out, todo, seen = [], [p], set()
    while todo:
        q = todo.pop()
        if id(q) in seen:
            continue
        seen.add(id(q))
        out.append(q)
        todo.extend(q.children)
    return out


def _span(seconds):
    """A span as the record says it: 26h, 3d 2h, 45m."""
    minutes = int(seconds // 60)
    days, minutes = divmod(minutes, 1440)
    hours, minutes = divmod(minutes, 60)
    parts = [
        f"{days}d" if days else "",
        f"{hours}h" if hours else "",
        f"{minutes}m" if minutes and not days else "",
    ]
    return " ".join(x for x in parts if x) or "0m"


def config(cfg, where=""):
    """CFG (the login_leftovers part of host_evidence's config) checked: each kind's mode
    (enforce, report or off), the thresholds with their defaults filled in."""
    for key_, kind in CONFIG_KEYS.items():
        if not isinstance(cfg.get(key_), kind):
            raise ConfigError(f"{where}: login_leftovers.{key_} is needed ({kind.__name__})")
    unknown = set(cfg) - set(CONFIG_KEYS) - set(CONFIG_OPTIONAL)
    if unknown or set(cfg["modes"]) != set(KINDS):
        raise ConfigError(f"{where}: login_leftovers: modes of {', '.join(KINDS)}, "
                                      f"no other key ({', '.join(sorted(unknown)) or 'modes'})")  # fmt: skip
    modes = {k: enforcement.mode(v, f"login_leftovers.modes.{k}", where, enforcement.SETTINGS)
             for k, v in cfg["modes"].items()}  # fmt: skip
    for k in THRESHOLDS:
        v = cfg.get(k, THRESHOLDS[k])
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
            raise ConfigError(f"{where}: login_leftovers.{k} is a positive number, not {v!r}")
    return {**THRESHOLDS, **cfg, "modes": modes}


def load_state(path):
    """What the last run remembered: {seen, clients, procs, told}; empty when there is
    none or it does not read (said on stderr): the spans then start again."""
    text = _read(path)
    try:
        state = json.loads(text) if text else {}
    except ValueError:
        print(f"host-evidence: {RULE}: {path} does not read; every span starts again", file=sys.stderr)
        state = {}
    return {
        k: state.get(k) if isinstance(state.get(k), dict) else {}
        for k in ("seen", "clients", "procs", "told")
    }


def leave_out(state, now):
    """STATE with the time since the last run left out of every span, where that was more
    than GAP ago: who logged in meanwhile, and what worked, nobody saw."""
    gap = now - max((p.get("at", now) for p in state["procs"].values()), default=now)
    if gap <= GAP:
        return
    for times in (state["seen"], state["clients"]):
        for name in times:
            times[name] = min(now, float(times[name]) + gap)
    for p in state["procs"].values():
        for name in ("busy", "since"):
            if name in p:
                p[name] = min(now, p[name] + gap)


def ended_login(uid, ended_logins, today):
    """The day UID's login ended ("YYYY-MM-DD", ENDED_LOGINS, the roster's), or None."""
    day = ended_logins.get(str(uid))
    return day if day and day <= today else None


def judge(cfg, procs, present, state, now, ended_logins=None, today=None, homes=_home):
    """[Found] of PROCS ({pid: Proc}) by the kinds of CFG (config()), with PRESENT
    ({uid: sessions}, or None where logind did not answer) and STATE (load_state, updated
    in place for the next run)."""
    low, high = map(int, cfg["people_uids"])
    today = today or dates.day(now)
    ended_logins = ended_logins or {}
    leave_out(state, now)
    fraction = cfg["cpu_percent"] / 100.0
    people = {p.pid: p for p in procs.values() if low <= p.uid <= high and USER_SLICE.search(p.cgroup)
              and job_cgroup.classify(p.cgroup)[0] == "none"}  # fmt: skip
    uids = {p.uid for p in people.values()}
    # Presence: when each person last had a login (now, where they have one).
    seen = state["seen"]
    for uid in uids:
        if present is None or uid in present:
            seen[str(uid)] = now
        seen.setdefault(str(uid), now)
    for uid in list(seen):
        if int(uid) not in uids:
            del seen[uid]
    # A multiplexer's clients: when the owner last ran one of that program.
    clients = state["clients"]
    servers = []
    for p in people.values():
        name = program(p)
        if name in MULTIPLEXERS:
            if p.tty == 0:
                servers.append(p)
            else:
                clients[f"{p.uid} {name}"] = now
    for p in servers:
        name = program(p)
        if name in CLIENTLESS:
            clients[f"{p.uid} {name}"] = float(seen[str(p.uid)])
        clients.setdefault(f"{p.uid} {name}", now)
    live = {f"{p.uid} {program(p)}" for p in servers}
    for k in [k for k in clients if k not in live]:
        del clients[k]
    # CPU of each tree over time, and how long each state has lasted.
    tree_cpu = {}

    def cpu_of(p):
        if p.pid not in tree_cpu:
            tree_cpu[p.pid] = sum(q.cpu for q in tree(p))
        return tree_cpu[p.pid]

    before, after = state["procs"], {}
    for p in people.values():
        last = before.get(p.key) or {}
        cpu, busy = cpu_of(p), now
        if "cpu" in last and now > last.get("at", now):
            busy = now if cpu - last["cpu"] > fraction * (now - last["at"]) else last.get("busy", now)
        since = last.get("since", now) if last.get("st") == p.state else now
        after[p.key] = {"cpu": cpu, "at": now, "busy": busy, "since": since, "st": p.state}
    state["procs"] = after

    def idle_for(p):
        return now - after[p.key]["busy"]

    def state_for(p):
        return now - after[p.key]["since"]

    def away(uid):
        return now - float(seen[str(uid)])

    def has_client(p):
        return any(program(q) in SLURM_CLIENTS for q in tree(p))

    found, taken = [], set()

    def add(kind, top, members, reason):
        members = [q for q in members if q.pid in people and q.pid not in taken and q.comm not in SESSION]
        if members:
            taken.update(q.pid for q in members)
            found.append(Found(kind, top.uid, top, members, reason, len(members)))

    # former: everything of someone whose login ended.
    for uid in sorted(uids):
        day = ended_login(uid, ended_logins, today)
        if day:
            mine = sorted((p for p in people.values() if p.uid == uid), key=lambda p: p.pid)
            for p in mine:
                if p.ppid not in people or people[p.ppid].uid != uid:
                    add("former", p, tree(p), f"login ended {day}")
    # The trees people keep on purpose, their tops.
    home = {uid: homes(uid) for uid in uids}
    ides = {p.pid for p in people.values() if is_ide(p, home[p.uid])}
    ide_tops = [people[pid] for pid in ides if people[pid].ppid not in ides]
    # A kept tree, and the shells of the same person that started it (an editor's
    # launcher waits on it), are no one's leftover.
    kept = set()
    for p in servers + ide_tops:
        kept.update(q.pid for q in tree(p))
        up = people.get(p.ppid)
        while up is not None and up.uid == p.uid and up.pid not in kept:
            kept.add(up.pid)
            up = people.get(up.ppid)
    managed = {p.pid for p in people.values() if MANAGER.search(p.cgroup)}
    # stopped: a process stopped for long, outside the trees kept on purpose (a job
    # suspended in a multiplexer's pane is its session's, judged with it).
    for p in sorted(people.values(), key=lambda p: p.pid):
        if p.pid not in kept and p.state == "T" and state_for(p) >= cfg["stopped_hours"] * HOUR:
            add("stopped", p, [p], f"stopped (state T) for {_span(state_for(p))}")
    cpu_words = f"CPU under {cfg['cpu_percent']:g}% of a core"
    for p in sorted(ide_tops, key=lambda p: p.pid):
        span = min(away(p.uid), idle_for(p))
        if span >= cfg["ide_hours"] * HOUR and not has_client(p):
            add(
                "ide",
                p,
                tree(p),
                f"editor or notebook server, no login of its owner and {cpu_words} for {_span(span)}",
            )
    for p in sorted(servers, key=lambda p: p.pid):
        span = min(now - clients[f"{p.uid} {program(p)}"], idle_for(p))
        if span >= cfg["multiplexer_days"] * 24 * HOUR and not has_client(p):
            what = "no login of its owner" if program(p) in CLIENTLESS else "no client attached"
            add("multiplexer", p, tree(p), f"{program(p)} server, {what} and {cpu_words} for {_span(span)}")
    loose = {pid: p for pid, p in people.items() if pid not in kept and pid not in managed}
    for p in sorted(loose.values(), key=lambda p: p.pid):
        if p.ppid in loose and loose[p.ppid].uid == p.uid:
            continue  # judged with its parent's tree
        span = min(away(p.uid), idle_for(p))
        if span >= cfg["idle_hours"] * HOUR and not has_client(p):
            add("idle", p, tree(p), f"no login of its owner for {_span(away(p.uid))}, under no multiplexer or "
                f"editor, {cpu_words} for {_span(idle_for(p))}")  # fmt: skip
    # zombie: by parent, each parent once.
    unreaped = defaultdict(list)
    for p in people.values():
        if p.state == "Z" and state_for(p) >= cfg["zombie_minutes"] * 60:
            unreaped[p.ppid].append(p)
    for ppid, dead in sorted(unreaped.items()):
        parent = procs.get(ppid)
        if parent is None:
            continue
        longest = max(state_for(p) for p in dead)
        found.append(Found("zombie", dead[0].uid, parent, [], f"{len(dead)} exited process(es) unreaped by "
                           f"{parent.comm} (pid {ppid}) for {_span(longest)}", len(dead)))  # fmt: skip
    # stuck: reported.
    for p in sorted(people.values(), key=lambda p: p.pid):
        if p.state == "D" and state_for(p) >= cfg["stuck_minutes"] * 60:
            found.append(
                Found("stuck", p.uid, p, [], f"in uninterruptible sleep (state D) for {_span(state_for(p))}")
            )
    return found


def reapable(parent, low, high):
    """Whether a zombie's PARENT may be sent SIGCHLD: a person's process, never PID 1 or
    a systemd manager."""
    return (
        parent.pid != 1
        and low <= parent.uid <= high
        and parent.comm != "systemd"
        and not MANAGER.search(parent.cgroup)
    )


def nudge(parent, proc_root="/proc"):
    """Send SIGCHLD to PARENT (a Proc) while it is still that process: whether it was sent."""
    try:
        fd = os.pidfd_open(parent.pid)
    except OSError:
        return False
    try:
        if forbidden.gone(proc_root, parent.pid, parent.start):
            return False
        signal.pidfd_send_signal(fd, signal.SIGCHLD)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def run(
    cfg,
    kept,
    now,
    log=lambda line: print(f"host-evidence: {line}", file=sys.stderr),
    proc_root="/proc",
    present_now=sessions,
    names=name_of,
    **how,
):
    """One run on CFG (config()): judge, act per kind's mode, remember; the series to
    publish. KEPT: the last textfile's series (prom.parse), whose ends stand an hour."""
    state = load_state(cfg["state"])
    procs = read(proc_root)
    loginctl = cfg.get("loginctl", "loginctl")
    found = [f for f in judge(cfg, procs, present_now(loginctl), state, now, cfg.get("ended_logins"))
             if f.kind == "stuck" or cfg["modes"][f.kind] != enforcement.OFF]  # fmt: skip
    low, high = map(int, cfg["people_uids"])
    told, still = state["told"], {}
    values, ended = {}, []
    acting = [f for f in found if f.kind in ("former", "stopped", "ide", "multiplexer", "idle")
              and enforcement.acts(cfg["modes"][f.kind])]  # fmt: skip
    # A person who logged in meanwhile is there again: the absence kinds wait.
    again = present_now(loginctl) if any(f.kind in ("ide", "multiplexer", "idle") for f in acting) else {}
    for f in found:
        user = names(f.uid)
        mode = cfg["modes"].get(f.kind, enforcement.REPORT)
        mark = f"{f.kind} {f.top.key}"
        still[mark] = told.get(mark, now)
        first = mark not in told
        if f.kind == "stuck":
            values[prom.key(STUCK, user=user, process=f.top.comm)] = (
                values.get(prom.key(STUCK, user=user, process=f.top.comm), 0) + 1
            )
            if first:
                log(f"{RULE}: stuck: {f.top.comm} (pid {f.top.pid}) of {user}: {f.reason}; not acted on")
            continue
        done = False
        absent = f.kind not in ("ide", "multiplexer", "idle") or (again is not None and f.uid not in again)
        if f in acting and absent:
            done = end_login(RULE, f, user, proc_root, log, **how)
            if done:
                ended.append({"user": user, "kind": f.kind, "process": f.top.comm})
        elif f.kind == "zombie" and enforcement.acts(mode) and reapable(f.top, low, high):
            if nudge(f.top, proc_root) and first:
                log(f"{RULE}: zombie: SIGCHLD to {f.top.comm} (pid {f.top.pid}) of {user}: {f.reason}")
        elif first:
            would = "would end" if f.kind != "zombie" else "would send SIGCHLD to"
            if f.kind == "zombie" and not reapable(f.top, low, high):
                would = "left to"
            log(f"{RULE}: {f.kind}: {would} {f.top.comm} (pid {f.top.pid}) of {user} ({mode}): {f.reason}")
        if not done:
            k = prom.key(SERIES, user=user, kind=f.kind, process=f.top.comm, mode=mode)
            values[k] = values.get(k, 0) + f.count
    state["told"] = still
    try:
        files.write_atomic(cfg["state"], json.dumps(state, sort_keys=True) + "\n", 0o600)
    except OSError as e:
        print(f"host-evidence: {RULE}: {e}", file=sys.stderr)
    values.update(forbidden.ended_series(RULE, ended, kept, now))
    return values


def end_login(rule, f, user, proc_root, log, **how):
    """End the processes of F (Found) of USER for RULE, the children first, each judged
    again (still that process, that owner's, in their user slice and no job): whether
    every one is gone."""

    def end_one(item):
        p = item["proc"]

        def judge():
            cgroup = _read(os.path.join(proc_root, str(p.pid), "cgroup")) or ""
            status = _read(os.path.join(proc_root, str(p.pid), "status")) or ""
            if (
                procfs.uid(status) != p.uid
                or not USER_SLICE.search(cgroup)
                or job_cgroup.classify(cgroup)[0] != "none"
            ):
                raise PermissionError(f"process {p.pid} is no longer {user}'s login process")

        return forbidden.end(p.pid, p.start, judge, proc_root, **how)

    # Whose login has ended is on the site's list by number: the directory may know it no more.
    listed = f.kind == "former"
    items = [{"proc": p, "user": user, "listed": listed, "what": f"{f.kind}: {p.comm} (pid {p.pid}), {f.reason}"}
             for p in reversed(f.procs)]  # fmt: skip
    _, left = forbidden.act(enforcement.ENFORCE, rule, items, end_one, log)
    return not left
