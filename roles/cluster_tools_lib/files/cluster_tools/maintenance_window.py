"""maintenance: a maintenance window carried out at its start with nobody at the keyboard
(roles/maintenance_window, docs/deepops/maintenance-window.md).

    maintenance-window CONFIG tick      every few minutes: the metrics, the notices to
                                        people whose jobs it will cancel, and the run
                                        when the window's start has come
    maintenance-window CONFIG works     the works now (an administrator's command, when
                                        the works are not armed), what it takes said first;
                                        only of a confirmed window between its start and end
    maintenance-window CONFIG check     what would refuse a work now or hold the window's end; changes nothing
    maintenance-window CONFIG needs     what the works need stopped, as JSON (the role
                                        reserves the nodes only when all jobs must stop)
    maintenance-window CONFIG confirm   an administrator's go-ahead: the window runs at its
                                        start only once given (see below)
    maintenance-window CONFIG extend MINUTES
                                        the window's end moved MINUTES past it,
                                        while the administrators' own work is under way
    maintenance-window CONFIG call-off  the window ended as it stands and the cluster open:
                                        nothing more is stopped or done

A window is stated once (the site's schedule): its start and end, and the works it
carries. From that come the Slurm reservation (no job starts that would still run at the
start), this tool's run, its lines in Slack and the docs' notice. A window that passed
without its run, or was never reserved, is a metric an alert reads; nothing hangs on a
person being awake (the window of 2026-12-05 passed unmet: every step was a hand step at
02:00).

Each work says what it needs stopped (needs()): all jobs, or the jobs working under a
path (a running job whose working directory, script, output or error file is the path
or below it; nothing else of a job is known to Slurm); the login sessions of the people
it changes something for. The window stops the union and nothing more, so a window
whose works move a directory ends a few jobs and takes minutes, and only one that takes
a filesystem away closes the cluster.

A window takes the cluster only with a person's go-ahead given for it: `confirm`, run by
an administrator before the start, records who said so for this start, end and these
works (a window moved or changed needs it again). Whatever takes something (a cancel, an
end of sessions, a work, an extension) asks Run.may_take right before it does, whoever
started it and whatever the state file says of how far the window came: the window is
confirmed as it stands, begun, not past its end, not over. One that loses its go-ahead
under way (its works or end changed) takes nothing more, keeps its reservation until the
end that was confirmed, for work may be half done on the nodes, and asks for `confirm` or
`call-off`. The alert MaintenanceWindowUnconfirmed
calls the administrators from a week before. At a start not confirmed the run calls the
window off: the reservation goes, nothing is cancelled, the status channel says the
cluster is open, and the administrators hear why (2026-12-21: a window stated a week
before started at its hour while the person responsible had forgotten it, and nothing had
asked them again).

The run, on the server at a confirmed start:

  1. says the start in Slack;
  2. cancels the jobs the works need gone;
  3. carries each work in order (WORKS), each only once what it needs stopped is seen
     stopped: Slurm is read again and lists none of its jobs running (unstopped), and
     a work ends the login sessions it needs ended at the step its own order asks
     (end_sessions), going on only when every one ended. A stop that failed (Slurm
     silent, scancel refused, a job or a session that outlived its wait) skips the
     work, as does anything else unexpected: nothing is repaired and what it left is
     put back (Skip). A state nobody can vouch for holds the cluster closed and calls
     the administrators (Hold);
  4. finishes: each work's own finish (it follows what is there, not what the run meant
     to do, so it is the same after a work done, a work skipped and a run a reboot
     interrupted), a proof that logins work, then the reservation removed (the cluster
     is open as soon as the work ends) and the end said in Slack.

Nothing here touches sshd, its settings or the PAM stack, and no login is refused: the
window cannot lock anyone out. This run's own session is never ended.

The config's mode is every enforcer's (cluster_tools.enforcement): enforce does the above;
report runs the same steps, lists what it would cancel, end and change, says it in words
that say nothing is taken yet, and cancels, ends and carries nothing (the works end not
done). Each function that takes calls enforcement.require() itself.

Everything this runs from is on the local disk: the package, the config, the state.
Python 3.9 or newer, standard library only.
"""

import hashlib
import json
import os
import pwd
import re
import shlex
import signal
import socket
import sys
import time
from contextlib import contextmanager

from . import (
    cards,
    config,
    dates,
    enforcement,
    job_cgroup,
    move_to_owners,
    notices,
    order,
    private_dirs,
    proc,
    procfs,
    rich,
    slurm,
)
from .cli import run_main
from .vocab import rule_cancel_comment
from .exits import CANNOT_RUN, OK, CannotRun
from .files import held, write_atomic, write_textfile
from .i18n import tr
from .prom import key, render
from .slack import Error as SlackError
from .slack import DmLog, Slack, member, mentioning
from .accounts import is_person, service_uids, uid_min, unnamed

# The window the host really has (roles/maintenance_window): a rehearsal shares nothing with it.
LIVE = "/etc/cluster-tools/maintenance-window.json"
CONFIG_KEYS = {
    "name": str,  # the reservation's
    "start": str,  # YYYY-MM-DDTHH:MM, the host's local time; "" for no window
    "end": str,
    "works": list,
    "armed": bool,  # the run carries the works itself; else an administrator runs `works`
    "state_file": str,
    "textfile": str,
}
CONFIG_OPTIONAL = {
    "title": str,  # what the Slack lines call the window
    "token_file": str,
    "channel": str,  # where the start, an extension and the end are said
    "admin_channel": str,
    "dm_log_channel": str,
    "admin_group_id": str,
    "members": dict,  # {login: Slack member ID or email}, for the notices to job owners
    # Whether a person is told (cluster_tools.notices CHANNELS): none sends the job owners
    # no DM, and their notices go to the administrators' record alone (dm_log_channel); the
    # cancels at the start are the same either way. Default slack.
    "notify_medium": str,
    "email_domain": str,
    "command": list,  # this tool with its config, as an administrator runs it
    "sshd_ports": list,
    "login_users": list,  # logins whose key file must be readable at the end
    "job_wait_seconds": int,
    "extend_minutes": int,
    "hold_hours": int,
    "notify_day_hours": int,
    # enforce, or report: the window is worked out, listed and told as it would run, in
    # words that say nothing is taken, and no job is cancelled, no session ended and no
    # work carried (cluster_tools.enforcement, every rule that takes something's switch).
    "mode": str,
    # A rehearsal: the works on directories made for it, all in the state file's directory
    # (check_rehearsal). Slurm, Slack, people's sessions and the start of a window are never
    # touched (roles/maintenance_window, rehearse.yml).
    "rehearsal": bool,
}
# dry_run silenced Slack alone and no role set it: mode (report) is the switch now.
CONFIG_RETIRED = {"dry_run": "2026-12-10"}
# unconfirmed: called off at its start, never confirmed (Run.call_off); final, as done
# and skipped are.
PHASES = ("idle", "running", "waiting", "done", "skipped", "held", "unconfirmed")
FINAL = ("done", "skipped", "unconfirmed")
DEFAULTS = {
    "title": "Maintenance",
    "job_wait_seconds": 300,
    "extend_minutes": 60,
    "hold_hours": 24,
    "notify_day_hours": 24,
    "mode": enforcement.ENFORCE,
    "notify_medium": notices.SLACK,
}
TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")
TIME_FORMAT = "%Y-%m-%dT%H:%M"
TIMEOUT = 120
POLL = 5
SESSION_WAIT = 30  # seconds for the processes of ended login sessions to be gone
KILL_WAIT = 5  # and for those killed after it (one stuck in the kernel stays longer)
LOCK_WAIT = 30  # seconds an administrator's command waits for a look of the timer to end
# Seconds before a confirmed window's start at which the status channel hears of it again.
REMIND_BEFORE = (24 * 3600, 3600)
NOTIFY_EVERY = 1800  # seconds between two looks for jobs whose owners are told
ALL = "all"  # a work's need: every job stops
NOTICE_KIND = "maintenance-cancel"
NOTICE_TITLE = "점검에 따른 잡 취소 예정"
# The DM after the start's cancel, and the rule its AdminComment mark
# names (cluster_tools.ladder, vocab.rule_cancel_comment): the MailProg then sends no end
# notice of its own.
CANCELLED_KIND = "maintenance-cancelled"
CANCELLED_TITLE = "점검에 따른 잡 취소"
CANCEL_RULE = "maintenance-window"
MOVE_KIND = "maintenance-move"
MOVE_TITLE = "점검에 따른 경로 변경"
# The Slack post class of the window's own lines (cluster_tools.slack.CLASSES).
EVENT = "event"
# The states of a job that is running or holds its nodes, and of one still to start.
RUNNING = ("RUNNING", "SUSPENDED", "COMPLETING")
WAITING = ("PENDING",)


class Skip(Exception):
    """A work not carried: something was not as expected, and nothing was changed that
    the finish does not put back. str() is one line on why."""


class Hold(Exception):
    """A state nobody can vouch for: the cluster stays closed and the administrators are
    called. str() is one line on why."""


class Unanswered(Hold):
    """Slurm does not say how the reservation stands: not known to be open, nor a reason to
    keep the cluster closed for longer. The next look asks again."""


class Error(CannotRun):
    """A config or a host the tool refuses, said plainly."""


class Unreadable(CannotRun):
    """The window's state cannot be read, or is damaged: what stands in it is not known."""


class Refused(Error):
    """The window may not take what it was about to (Run.may_take)."""


# --- Times and texts ------------------------------------------------------------------


def when(text):
    """TEXT (YYYY-MM-DDTHH:MM, the host's local time) as Unix time."""
    return time.mktime(time.strptime(text, TIME_FORMAT))


def is_time(text):
    """Whether TEXT is a minute as a window states it, of a day there is."""
    try:
        return bool(TIME.fullmatch(text)) and time.strptime(text, TIME_FORMAT) is not None
    except ValueError:
        return False


def stamp(seconds):
    return time.strftime(TIME_FORMAT, time.localtime(seconds))


def day(seconds):
    """ "2026-12-09(수) 02:00": a moment people plan by, as dates.weekday_minute writes it."""
    return dates.weekday_minute(seconds)


def span(start, end):
    """ "2026-12-09(수) 02:00부터 10:00까지", the end's day too when it is another."""
    return f"{day(start)}부터 {dates.moment(end, start, weekday=True)}까지"


# The status channel's lines, in its language (cards.in_status).
@cards.in_status
def line_ahead(title, start, end):
    return f"{title} upcoming: {day(start)}, expected to end {dates.moment(end, start, weekday=True)}"


@cards.in_status
def line_start(title, start, end):
    return f"{title} started: {day(start)}, expected to end {dates.moment(end, start, weekday=True)}"


@cards.in_status
def line_extended(title, end):
    return f"{title} extended: expected to end {day(end)}"


def line_held(title):
    return f"{title} extended: no end time yet"


def line_called_off(title):
    return f"{title} cancelled: nothing was done, the cluster is open"


@cards.in_status
def line_end(title, now):
    return f"{title} ended: {day(now)}, the cluster is open"


def notice_text(start, end, jobs):
    """The DM to a person whose JOBS (ids) will still run at the window's start."""
    listed = ", ".join(f"`{j}`" for j in jobs)
    return f"점검: {span(start, end)}\n취소 시각: {day(start)}\n잡: {listed}"


def cancelled_text(start, jobs):
    """The DM to a person whose JOBS (ids) the window's start cancelled."""
    listed = ", ".join(f"`{j}`" for j in jobs)
    return f"점검 시작: {day(start)}\n취소된 잡: {listed}"


def move_text(start, end, moves, fates):
    """The DM to a person whose jobs work under a directory the window moves: MOVES
    [(old path, new path)], and what happens to each job by how it stands (FATES:
    "cancel" the ids running at the start by their time limit, "pending" the ids still to
    start), a line and a list each. A job whose limit ends before the window ("before")
    is not listed: nothing happens to it."""
    paths = "\n".join(f"기존 경로: `{old}`\n새 경로: `{new}`" for old, new in moves)
    groups = (
        ("cancel", f"점검 시작 시 실행 중인 잡: {day(start)} 취소"),
        ("pending", "대기 중인 잡: 점검 시작 시 실행 중인 경우 취소, 점검 후 기존 경로 사용 불가"),
    )
    lines = [f"점검: {span(start, end)}", paths]
    for name, said in groups:
        if fates.get(name):
            lines += [said, "- " + ", ".join(f"`{j}`" for j in fates[name])]
    return "\n".join(lines)


# --- Config -----------------------------------------------------------------------------


def load_config(path):
    cfg = {**DEFAULTS, **config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL, retired=CONFIG_RETIRED)}
    cfg["mode"] = enforcement.mode(cfg["mode"], "mode", path)
    for name in ("start", "end"):
        if cfg[name] and not is_time(cfg[name]):
            raise config.ConfigError(f"{path}: {name} is YYYY-MM-DDTHH:MM or empty, not {cfg[name]!r}")
    if bool(cfg["start"]) != bool(cfg["end"]):
        raise config.ConfigError(f"{path}: a window has a start and an end, or neither")
    if cfg["start"] and when(cfg["end"]) <= when(cfg["start"]):
        raise config.ConfigError(f"{path}: the window ends ({cfg['end']}) after it starts ({cfg['start']})")
    notices.channel(cfg["notify_medium"], "notify_medium", path)
    for work in cfg["works"]:
        if not isinstance(work, dict) or work.get("kind") not in WORKS:
            raise config.ConfigError(f"{path}: a work is one of {', '.join(WORKS)}, not {work!r}")
        try:
            WORKS[work["kind"]].check(work)
        except (KeyError, TypeError, ValueError, CannotRun) as e:
            raise config.ConfigError(f"{path}: work {work['kind']}: {e}") from None
    if cfg.get("rehearsal"):
        check_rehearsal(cfg, path)
    return cfg


def places(cfg):
    """[path] of every place the tool with CFG writes in or takes from, but the settings file
    of pam_namespace."""
    out = [cfg["state_file"], cfg["textfile"]]
    for work in cfg["works"]:
        out += [work[k] for k in ("source", "home_root") if work.get(k)]
        out += [*(work.get("paths") or []), *(work.get("nested") or [])]
    return [os.path.realpath(p) for p in map(str, out) if p]


def check_rehearsal(cfg, path):
    """Refuse a rehearsal that is not one: it asks for no go-ahead, so nothing of it may be
    the live window's (LIVE) or outside the directory of its own state file."""

    def refuse(why):
        raise config.ConfigError(f"{path}: rehearsal: {why}")

    tree = os.path.realpath(os.path.dirname(cfg["state_file"]))
    if tree == "/":
        refuse("its state file needs a directory made for it")
    for place in places(cfg):
        if not under(place, [tree]):
            refuse(f"{place} is not in {tree}, the directory made for it")
    settings = [w for w in cfg["works"] if w["kind"] == PrivateDirs.kind]
    for work in settings:
        for line in work["conf_text"].splitlines():
            for named in line.split("#", 1)[0].split()[:2]:
                if not under(os.path.realpath(named), [tree]):
                    refuse(f"{work['conf_file']} would name {named}, which is not in {tree}")
        try:
            with open(work["conf_file"]) as f:
                if f.read() != work["conf_text"]:
                    refuse(f"{work['conf_file']} holds other settings: it would take them away")
        except FileNotFoundError:
            pass
    try:
        with open(LIVE) as f:
            live = {"works": [], "state_file": "", "textfile": "", **json.load(f)}
        theirs, held_by = places(live), {w.get("conf_file") for w in live["works"]}
    except FileNotFoundError:
        return
    except (OSError, ValueError, TypeError, AttributeError) as e:
        refuse(f"{LIVE} cannot be read, so whether it is another window's is not known: {e}")
    if cfg["name"] == live.get("name"):
        refuse(f"the name {cfg['name']} is the live window's")
    for place in theirs:
        if under(place, [tree]) or under(tree, [place]):
            refuse(f"{tree} holds or is in {place}, the live window's")
    for work in settings:
        if work["conf_file"] in held_by:
            refuse(f"{work['conf_file']} is the live window's")


# --- The host: every side effect, so the run is tested without one ---------------------


class Host:
    def now(self):
        return time.time()

    def sleep(self, seconds):
        time.sleep(seconds)

    def log(self, text):
        print(f"{stamp(self.now())} {text}", flush=True)

    def run(self, argv, timeout=TIMEOUT, check=True):
        return proc.run(argv, timeout=timeout, check=check, capture_output=True, text=True)

    def outcome(self, argv, timeout=TIMEOUT):
        return proc.outcome(argv, timeout=timeout)

    def read(self, path):
        with open(path, errors="replace") as f:
            return f.read()

    def write(self, path, text, mode=0o644):
        write_atomic(path, text, mode)

    def exists(self, path):
        return os.path.lexists(path)

    def jobs(self):
        """Every job as Slurm's JSON gives it (scontrol show jobs)."""
        return slurm.load("jobs")["jobs"]

    def slurm(self, *cmd, timeout=TIMEOUT):
        """(returncode, stdout, stderr) of a Slurm client command, through
        cluster_tools.slurm, the one caller of Slurm; never raises."""
        return slurm.step(*cmd, timeout=timeout)

    def own_user(self):
        """The UID whose login session this run is in, or None (a system unit's run):
        that person's sessions are never ended by the run they carry."""
        m = re.search(r"/user-(\d+)\.slice", self.read("/proc/self/cgroup"))
        return int(m.group(1)) if m else None

    def logged_in(self):
        """[(uid, login)] of everyone with a session or a manager (loginctl), or None
        when loginctl does not answer: unknown, never nobody."""
        rc, out, _ = self.outcome(["loginctl", "list-users", "--no-legend"], timeout=60)
        if rc != 0:
            return None
        rows = [line.split() for line in out.splitlines()]
        return [(int(r[0]), r[1]) for r in rows if len(r) >= 2 and r[0].isdigit()]

    def first_uid(self):
        return uid_min()

    def service_uids(self):
        return service_uids()

    def session_groups(self, uid):
        """{cgroup directory: inode} of the login sessions and the manager of UID now. A
        session opened later is another directory, or the same name with another inode."""
        base, out = f"/sys/fs/cgroup/user.slice/user-{uid}.slice", {}
        try:
            for entry in os.scandir(base):
                if entry.is_dir(follow_symlinks=False):
                    out[entry.path] = entry.stat(follow_symlinks=False).st_ino
        except OSError:  # none
            pass
        return out

    def manager_failed(self, uid):
        """Whether the systemd manager of UID (user@UID.service) is failed."""
        rc, out, _ = self.outcome(["systemctl", "is-failed", f"user@{uid}.service"])
        return out.strip() == "failed"

    def populated(self, group, inode):
        """Whether the cgroup GROUP, still the one INODE names, holds a process."""
        try:
            return os.stat(group).st_ino == inode and "populated 1" in self.read(f"{group}/cgroup.events")
        except OSError:  # gone
            return False

    def end_group(self, group, inode, force=False):
        """SIGTERM to every process of the cgroup GROUP, still the one INODE names; with
        FORCE the kernel kills them all at once (cgroup.kill), one just forked included."""
        try:
            if os.stat(group).st_ino != inode:
                return
            if force:
                with open(f"{group}/cgroup.kill", "w") as f:
                    f.write("1")
                return
            for base, _, _ in os.walk(group):
                for pid in self.read(f"{base}/cgroup.procs").split():
                    procfs.signal_held(
                        int(pid),
                        signal.SIGTERM,
                        lambda pid=pid, base=base: pid in self.read(f"{base}/cgroup.procs").split(),
                    )
        except OSError:  # gone; what still stands is seen by populated()
            pass

    def outside_sessions(self, keep):
        """{login: count} of the processes of people (by UID, but the logins KEEP) that
        run in no login session and no Slurm job: a cron job's, a web service's
        per-user server's. `loginctl terminate-user` does not end them, and no session stack
        gives them a directory of their own."""
        out, services = {}, service_uids()
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                cgroup, status = self.read(f"/proc/{pid}/cgroup"), self.read(f"/proc/{pid}/status")
            except OSError:  # gone meanwhile
                continue
            uid = next((int(line.split()[1]) for line in status.splitlines() if line.startswith("Uid:")), 0)
            if not is_person(uid, services=services) or job_cgroup.classify(cgroup)[0] != "none":
                continue
            if re.search(r"/user-\d+\.slice", cgroup):
                continue
            try:
                login = pwd.getpwuid(uid).pw_name
            except KeyError:
                continue
            if login not in keep:
                out[login] = out.get(login, 0) + 1
        return out

    def sshd_addresses(self, port):
        """The addresses the SSH server takes PORT on, by its own settings (`sshd -T`: one
        "listenaddress ADDRESS:PORT" each): a port may be open at one address alone, so
        the loopback answers for none of the others. A wildcard is asked at the loopback."""
        rc, out, _ = self.outcome(["sshd", "-T"], timeout=60)
        pairs = re.findall(r"(?m)^listenaddress \[?([^\]\s]+?)\]?:(\d+)$", out) if rc == 0 else []
        wildcard = {"0.0.0.0": "127.0.0.1", "::": "::1"}
        return [wildcard.get(address, address) for address, at in pairs if int(at) == port]

    def banner(self, address, port):
        """Whether an SSH server answers on PORT of ADDRESS, one of this host's (its
        banner: no login is attempted, so nothing counts it as a failed one)."""
        try:
            with socket.create_connection((address, port), timeout=10) as s:
                s.settimeout(10)
                return s.recv(64).startswith(b"SSH-")
        except OSError:
            return False

    def readable_as(self, login, path):
        """Whether LOGIN can read PATH: sshd reads a person's key file as that person."""
        rc, _, _ = self.outcome(["runuser", "-u", login, "--", "test", "-r", path], timeout=60)
        return rc == 0

    def home(self, login):
        return pwd.getpwnam(login).pw_dir

    def inode_as(self, login, path):
        """PATH's inode as a new session of LOGIN sees it (su, as root: the interactive
        session stack a login passes, with the plain shell so nothing of the person's
        runs), or None when it could not be read."""
        rc, out, _ = self.outcome(
            ["su", "-s", "/bin/sh", login, "-c", f"stat -c %i {shlex.quote(path)}"], timeout=60
        )
        return int(out) if rc == 0 and out.strip().isdigit() else None


# --- Reading what Slurm says -------------------------------------------------------------


def reservation(text):
    """{Key: value} of `scontrol show reservation NAME --oneliner`, {} for none."""
    out = {}
    for token in text.split():
        name, sep, value = token.partition("=")
        if sep:
            out[name] = value
    return out if out.get("ReservationName") else {}


def under(path, roots):
    """Whether PATH is one of ROOTS or below one, by whole components."""
    path = str(path or "")
    return any(path == root or path.startswith(root.rstrip("/") + "/") for root in roots)


def job_paths(job):
    """The paths a job works with: its directory, its script, its output and error files."""
    return [job.get(k) for k in ("current_working_directory", "command", "standard_output", "standard_error")]


def job_states(job):
    states = job.get("job_state") or []
    return set(states if isinstance(states, list) else [states])


def affected(jobs, need, start):
    """{user: [job id]} of the JOBS a window whose works need NEED (ALL, or paths) stopped
    cancels at START: those running then, by their end time, that the need covers. A
    path covers a job whose working directory, script, output or error file (job_paths)
    is the path or below it: what Slurm knows of where a job works. A job that only
    reads there by a path inside its script is not known, and not cancelled."""
    out = {}
    for job in sorted(jobs, key=order.record):
        end = slurm.num(job.get("end_time"))
        if not job_states(job) & set(RUNNING) or (end is not None and end <= start):
            continue
        if need == ALL or any(under(p, need) for p in job_paths(job)):
            out.setdefault(job["user_name"], []).append(str(job["job_id"]))
    return out


def affected_ids(jobs, need):
    """affected()'s ids whatever their end, everyone's in one list, as every list has jobs."""
    ids = {j for mine in affected(jobs, need, float("-inf")).values() for j in mine}
    return [str(j["job_id"]) for j in sorted(jobs, key=order.record) if str(j["job_id"]) in ids]


def check_settings(work, needed, optional=None):
    """Refuse a WORK with a setting it does not know, or one of another kind than its own."""
    known = {**needed, **(optional or {})}
    extra = sorted(set(work) - {"kind", *known})
    if extra:
        raise ValueError(f"{', '.join(extra)}: not a setting of this work")
    for name, kind in known.items():
        if (name in needed or name in work) and not isinstance(work.get(name), kind):
            raise ValueError(f"{name} is missing or not a {kind.__name__}")


# --- The works ---------------------------------------------------------------------------
#
# A work: check(settings) refuses a setting it does not know; needs() says what must
# stop for it ({"jobs": ALL or [paths], "sessions": the logins that keep theirs, or None
# when no session need end}); done(run) reads from the system whether it is done;
# refusals(run) what would refuse it now; carry(run) does it (Skip, Hold); finish(run)
# puts back what it took away, whatever happened; after(run) follows a work done;
# tells(run, jobs) is what people are told of it before the window, [(kind, user, title,
# text, the job ids it speaks of)], each sent once when the window is first seen and once
# a day before.


class MoveToOwners:
    """A directory everyone wrote into, each top-level entry moved into its owner's home
    (cluster_tools.move_to_owners: a rename each), the empty directory removed."""

    kind = "move_to_owners"

    @staticmethod
    def check(work):
        check_settings(work, move_to_owners.CONFIG_KEYS, move_to_owners.CONFIG_OPTIONAL)
        move_to_owners.check({k: work[k] for k in move_to_owners.CONFIG_KEYS}, "work")

    def __init__(self, work):
        self.cfg = {k: v for k, v in work.items() if k != "kind"}
        self.label = f"{self.kind} {self.cfg['source']}"

    def needs(self):
        return {"jobs": [self.cfg["source"]], "sessions": None}

    def tells(self, run, jobs):
        """Each person with a job, running or still to start, that works under an entry
        to be moved, with the entry's new path and what happens to each job (move_text): a
        job script that names the old path fails after the window. Each message ends with
        the ids it speaks of, so the window's own notice of a cancel leaves them out."""
        try:
            moves = {m["path"]: m["to"] for m in move_to_owners.plan(self.cfg)["move"]}
        except (OSError, CannotRun):
            return []
        start, end = run.start, when(run.cfg["end"])
        told = {}
        for job in sorted(jobs, key=order.record):
            states = job_states(job)
            if not states & set(RUNNING + WAITING):
                continue
            hit = sorted(old for old in moves if any(under(p, [old]) for p in job_paths(job)))
            if not hit:
                continue
            mine = told.setdefault(
                job["user_name"], {"cancel": [], "before": [], "pending": [], "moves": set()}
            )
            limit = slurm.num(job.get("end_time"))
            fate = (
                "pending"
                if not states & set(RUNNING)
                else "before"
                if limit is not None and limit <= start
                else "cancel"
            )
            mine[fate].append(str(job["job_id"]))
            mine["moves"].update(hit)
        return [
            (
                MOVE_KIND,
                user,
                MOVE_TITLE,
                move_text(
                    start,
                    end,
                    [(old, moves[old]) for old in sorted(mine["moves"])],
                    {k: mine[k] for k in ("cancel", "before", "pending")},
                ),
                {j for k in ("cancel", "before", "pending") for j in mine[k]},
            )
            for user, mine in sorted(told.items())
        ]

    def done(self, run):
        try:
            plan = move_to_owners.plan(self.cfg)
        except (OSError, CannotRun):
            return False
        return not plan["move"] and not (
            self.cfg.get("remove_source") and os.path.lexists(self.cfg["source"])
        )

    def refusals(self, run):
        try:
            plan = move_to_owners.plan(self.cfg)
        except (OSError, CannotRun) as e:
            return [str(e)]
        return [f"stays, its owner is no active person: {p}" for p in plan["kept"]] + [
            f"stays, its destination exists or is not its owner's own directory: {p}" for p in plan["blocked"]
        ]

    def carry(self, run):
        run.take(f"move the entries of {self.cfg['source']}")
        try:
            done = move_to_owners.apply(self.cfg)
        except (OSError, CannotRun) as e:
            raise Skip(str(e)) from None
        for move in done["moved"]:
            run.host.log(f"{self.label}: {move['path']} -> {move['to']}")
        for path in done["kept"] + done["blocked"]:
            run.note(
                f"{self.label}: {path} stays (owner not an active person, its destination exists, its place there is not the owner's own, or it cannot be renamed)"
            )

    def finish(self, run):
        pass

    def after(self, run):
        pass


class PrivateDirs:
    """Each login's own /tmp and /var/tmp from now on (cluster_tools.private_dirs): the
    settings pam_namespace reads are written, and each person's own entries of the shared
    directories move into their instance, so every path they use stays.

    The order leaves no session looking at the shared directories while its entries
    move out of them, and nothing to undo by hand:

      1. the settings are written: every session opened from here on is private (its
         directories empty until step 4, for the seconds between);
      2. a new session of each sample login is seen to get its own instance (su: the
         session stack a login passes); if not, the settings are taken back and the work
         is skipped with nothing ended and nothing moved;
      3. every session still open is ended (but of the accounts that keep the shared
         directories): the ones from before step 1 hold the shared view for as long as
         they live, so none may outlive the switch. When one does (loginctl silent or
         refused, processes that outlive the kill), the settings are taken back and the
         work is skipped with nothing moved;
      4. each person's own entries are renamed into their instance; a session opened
         meanwhile sees them appear. A work cut short before every entry was gone
         through (an error, a fault) takes the settings back too.

    A whole tree under a top-level entry moves by that one rename (a workspace of
    thousands of files, its virtual environments and git worktrees): in the person's
    next login it is at the same absolute path, so what is stored inside it still
    points right. Outside a login (a service, cron, another person) the old path is gone.
    """

    kind = "private_dirs"

    @staticmethod
    def check(work):
        check_settings(
            work,
            {"conf_file": str, "conf_text": str, "paths": list, "excluded": list},
            {"nested": list, "session_stack": str},
        )
        if not work["conf_file"].startswith("/") or not work["conf_text"].strip():
            raise ValueError("conf_file is an absolute path and conf_text its content")
        if not work["paths"] or not all(str(p).startswith("/") for p in work["paths"]):
            raise ValueError("paths are absolute directories")
        try:
            private_dirs.check_nested(work["paths"], list(work.get("nested") or []))
        except private_dirs.Error as e:
            raise ValueError(f"nested: {e}") from None

    def __init__(self, work):
        self.work = work
        self.label = self.kind
        self.parent = private_dirs.PARENT

    def needs(self):
        # A login keeps the /tmp it opened with: every session of a person whose
        # directories change ends (step 3 of carry), so none is left looking at the
        # shared ones.
        return {"jobs": [], "sessions": list(self.work["excluded"])}

    def tells(self, run, jobs):
        return []

    def done(self, run):
        # The settings alone do not say that the entries moved: carry() marks its start in
        # the window's state and takes the mark away once it went through every entry.
        return private_dirs.active(self.work["conf_file"]) and self.label not in run.state["work"]

    def refusals(self, run):
        out = []
        for path in self.work["paths"]:
            parent = private_dirs.instance_parent(path)
            if not os.path.isdir(parent):
                out.append(f"{parent} is missing (roles/login_private_dirs makes it)")
        stack = self.work.get("session_stack", private_dirs.SESSION_STACK)
        if not private_dirs.in_login_stack(stack):
            out.append(f"pam_namespace is not in {stack} (roles/login_private_dirs turns it on at a deploy)")
        return out

    def unproven(self, run):
        """Whose new session does not see their own instance, [] when each sample login
        does (the window's login_users that get their own): the proof, without logging in
        over the network as anyone, that pam_namespace does what the settings say."""
        out = []
        for login in run.cfg.get("login_users") or []:
            if login in self.work["excluded"]:
                continue
            for path in self.work["paths"]:
                seen, theirs = run.host.inode_as(login, path), private_dirs.instance(path, login)
                if seen is None or not os.path.isdir(theirs) or seen != os.stat(theirs).st_ino:
                    out.append(f"a new session of {login} does not get its own {path}")
        return out

    def carry(self, run):
        run.take("switch the private directories on")
        refused = self.refusals(run)
        if refused:
            raise Skip("; ".join(refused))
        # Without a login to prove it with, nobody's session ends and nothing moves: a
        # switch that did not take would leave every person's entries out of their sight.
        if not [u for u in run.cfg.get("login_users") or [] if u not in self.work["excluded"]]:
            raise Skip("no login to prove it with (the window's login_users, none of them excluded)")
        # The settings stay only with every entry gone through: a work cut short (a
        # session that did not end, an error, a fault) takes them back, so no login
        # opens on an instance its entries never reached.
        activated = through = False
        try:
            private_dirs.check_parents(self.work["paths"], self.parent)
            run.began(self.label)
            wrote = private_dirs.activate(self.work["conf_file"], self.work["conf_text"])
            activated = True
            wrong = self.unproven(run)
            if wrong:
                if wrote:
                    run.ended(self.label)
                raise Skip("; ".join(wrong))
            # A session left open keeps the shared view while its entries would move out
            # of it: nothing moves unless every one ended.
            if not run.end_sessions(self.work["excluded"]):
                raise Skip(
                    "not every login session ended (the notes say whose): nothing moved, the settings taken back"
                )
            run.take("move people's entries into their own directories")
            moved = private_dirs.migrate(
                self.work["paths"],
                self.work["excluded"],
                owned=self.parent,
                nested=self.work.get("nested") or [],
            )
            run.host.log(f"{self.label}: {len(moved['moved'])} entries moved into their owners' instances")
            run.ended(self.label)
            through = True
            for path in moved["blocked"]:
                run.note(f"{self.label}: {path} stays in the shared directory (the instance has the name)")
            for path, why in moved["failed"]:
                run.note(f"{self.label}: {path} stays in the shared directory ({why})")
            # What runs outside a session is not ended and keeps the shared directories:
            # its owner's entries moved away from under it, so an administrator hears whose.
            stray = {} if run.rehearsal else run.host.outside_sessions(self.work["excluded"])
            if stray:
                whose = ", ".join(f"{login} {n}" for login, n in sorted(stray.items()))
                run.note(
                    f"{self.label}: processes outside a login session (a cron job, a per-user server) "
                    f"still see the shared directories, without the entries moved: {whose}"
                )
        except (OSError, CannotRun) as e:
            raise Skip(str(e)) from None
        finally:
            if activated and not through:
                self.take_back(run)

    def take_back(self, run):
        """The settings gone, said when they could not be: never in place of what cut the work
        short, which is what the administrators need first."""
        try:
            private_dirs.deactivate(self.work["conf_file"])
        except OSError as e:
            run.note(
                f"{self.label}: {self.work['conf_file']} could not be removed ({e.strerror}): each login "
                "opens on its own directories, whose entries did not all move; remove it by hand"
            )

    def finish(self, run):
        """A run that was killed, or cut off by a reboot, took nothing back itself: with its mark
        still there and the settings on, every login opened on an instance its entries had
        not reached."""
        if self.label in run.state["work"] and private_dirs.active(self.work["conf_file"]):
            run.note(f"{self.label}: cut short before every entry had moved: the settings taken back")
            self.take_back(run)

    def after(self, run):
        pass


class ByHand:
    """What the administrators do on the nodes themselves with every job stopped: a
    driver branch, firmware, a kernel every node reboots into. The run at the start stops
    every job and calls them; their `works` once it is done is the statement that it is,
    and opens the cluster. Its end opens the cluster as well, the work said not done: a
    work under way is extended by those doing it (`extend`), and nobody doing it is no
    reason to keep the cluster closed (2026-12-21: a by_hand window nobody started would
    have stayed closed, a day at a time, until someone came). A node an administrator
    left half through it is theirs to drain."""

    kind = "by_hand"
    by_hand = True

    @staticmethod
    def check(work):
        check_settings(work, {}, {"what": str})
        if not work.get("what", "").strip():
            raise ValueError("what: what the administrators do, in a few words")

    def __init__(self, work):
        self.work = work
        self.label = f"{self.kind} {work['what']}"

    def needs(self):
        return {"jobs": ALL, "sessions": None}

    def tells(self, run, jobs):
        return []

    def done(self, run):
        return "end" in run.state["marks"].get(self.label, {})

    def refusals(self, run):
        return []

    def carry(self, run):
        run.take("record the administrators' work as done")
        run.mark(self.label, "begin")
        run.mark(self.label, "end")

    def finish(self, run):
        pass

    def after(self, run):
        pass


WORKS = {w.kind: w for w in (MoveToOwners, PrivateDirs, ByHand)}


# --- The run -----------------------------------------------------------------------------


class Run:
    def __init__(self, cfg, host=None, slack=None):
        self.cfg, self.host = cfg, host or Host()
        self.works = [WORKS[w["kind"]](w) for w in cfg["works"]]
        self.start = when(cfg["start"]) if cfg["start"] else None
        # A rehearsal has no reservation, no jobs and no sessions of its own: every call
        # to Slurm and logind is left out, so it can never reach the real window's.
        self.rehearsal = bool(cfg.get("rehearsal"))
        # On report the run takes nothing (cluster_tools.enforcement): each function that
        # takes calls require() itself.
        self.mode = cfg.get("mode", enforcement.ENFORCE)
        self.acts = enforcement.acts(self.mode)
        self._slack = slack
        try:
            self.state = self.load()
        except Unreadable as e:
            # The run ends here, at every look, and a window under way stands still with it.
            self.call(
                "critical",
                "Maintenance cannot read its own record",
                effect="Nothing is stopped, done or opened until it can: one under way keeps the cluster "
                "closed until its reservation ends, and one to come does not start.",
                now=f"{e}.",
                todo="Put the file right. Moved away, the maintenance begins anew at the next look.",
            )
            raise

    # what the works need stopped

    def needs(self):
        """The union of the works' needs: {"jobs": ALL or sorted paths, "sessions": None,
        or the logins every work that ends sessions leaves alone}."""
        jobs, keep = set(), None
        for need in (w.needs() for w in self.works):
            jobs = ALL if ALL in (jobs, need["jobs"]) else jobs | set(need["jobs"])
            if need["sessions"] is not None:
                keep = set(need["sessions"]) if keep is None else keep & set(need["sessions"])
        return {
            "jobs": jobs if jobs == ALL else sorted(jobs),
            "sessions": None if keep is None else sorted(keep),
        }

    def outstanding(self):
        """needs() of a window still to be carried. One that ended (done, or its work
        skipped) needs nothing: the cluster opened, and the role, which reserves the nodes
        for what this says, would close it again at any later deploy."""
        if self.state["phase"] in FINAL:
            return {"jobs": [], "sessions": None}
        return self.needs()

    # state

    def load(self):
        """The window's state, a new one where there is none. One that is damaged or cannot be
        read ends the run (Unreadable): whether the logins are closed, what a work has begun
        and whether the administrators gave their go-ahead stand in it alone."""
        path = self.cfg["state_file"]
        try:
            state = json.loads(self.host.read(path))
        except FileNotFoundError:
            state = {}
        except ValueError as e:
            state, why = None, f"not JSON ({e})"
        except OSError as e:
            state, why = None, f"not read ({e.strerror})"
        else:
            why = "not a JSON object"
        if not isinstance(state, dict):
            raise Unreadable(
                f"{path}: {why}: nothing done; put it right, or move it away to begin the window anew"
            )
        if state.get("window") != self.cfg["start"]:
            state = {"window": self.cfg["start"], "phase": "idle", "told": state.get("told", {}),
                     "work": state.get("work", {})}  # fmt: skip
        if state.get("phase") == "idle" and not state.get("prepared"):
            state["end"] = self.cfg["end"]  # one changed before the start is the end now
        for name, empty in (
            ("steps", []),
            ("marks", {}),
            ("told", {}),
            ("work", {}),
            ("notes", []),
            ("skipped", []),
        ):
            state.setdefault(name, empty)
        state.setdefault("end", self.cfg["end"])
        return state

    def save(self):
        os.makedirs(os.path.dirname(self.cfg["state_file"]), exist_ok=True)
        self.host.write(
            self.cfg["state_file"], json.dumps(self.state, indent=1, sort_keys=True) + "\n", 0o600
        )

    def phase(self, phase, why=""):
        self.state.update(phase=phase, why=why, at=self.host.now())
        self.save()
        self.metrics()

    def step(self, text):
        self.host.log(text)
        self.state["steps"].append([stamp(self.host.now()), text])
        self.save()

    def mark(self, name, edge):
        """A step that must be seen to end: begun and not ended, the finish holds."""
        self.state["marks"].setdefault(name, {})[edge] = self.host.now()
        self.step(f"{name}: {edge}")

    def began(self, label):
        """The work LABEL changes things from here on; until ended() it is not done,
        whatever the system shows. Kept from one window to the next."""
        self.state["work"][label] = self.host.now()
        self.save()

    def ended(self, label):
        self.state["work"].pop(label, None)
        self.save()

    def interrupted(self, name):
        mark = self.state["marks"].get(name, {})
        return "begin" in mark and "end" not in mark

    def note(self, text):
        """Something an administrator should read that does not stop the window; kept with its
        state, for the look that ends it may be another one."""
        self.host.log(f"note: {text}")
        if text not in self.state["notes"]:
            self.state["notes"].append(text)

    def end(self):
        return when(self.state["end"])

    # the go-ahead

    def window_id(self):
        """What a confirmation is given for: the start, the end and the works (their
        labels, not the settings the roles derive, such as the logins a move knows)."""
        return [self.cfg["start"], self.cfg["end"], [w.label for w in self.works]]

    def given(self):
        """The window the go-ahead on record is for (window_id), [] for none."""
        record = self.state.get("confirmed")
        window = record.get("window") if isinstance(record, dict) else None
        return window if isinstance(window, list) else []

    def confirmed(self):
        return self.given() == self.window_id()

    def under_way(self):
        """Whether the window's start ran and it is not over: something may be stopped, and a
        work half done."""
        return self.state["phase"] not in FINAL and (
            self.state["phase"] != "idle" or bool(self.state.get("prepared"))
        )

    def may_take(self, by=""):
        """Why this window may take nothing now, "" when it may. The one answer for every
        step that takes (take()), read from the clock, the config and the go-ahead on record,
        never from how far the state file says the window came. A rehearsal takes only what
        was made for it (check_rehearsal), so nothing that is taken BY a program of the host:
        the live scontrol, scancel or loginctl knows no rehearsal."""
        if self.rehearsal:
            return f"it is a rehearsal, and {by} is the live cluster's" if by else ""
        if not self.start:
            return "no window is set"
        if self.state["phase"] in FINAL:
            return f"it is over ({self.state['phase']})"
        if not self.acts:
            return f"it is on {self.mode}"
        if self.host.now() < self.start:
            return f"it starts at {self.cfg['start']}"
        if self.host.now() >= self.end():
            return f"it ended at {self.state['end']}"
        if not self.confirmed():
            return f"it is not confirmed as it is set now (`{self.command()} confirm`)"
        return ""

    def take(self, what, by=""):
        """Refused unless the window may do WHAT now, BY a program of the host. Each function that takes calls it right
        before it does, so a step never rests on what an earlier one looked at, and a new one
        that forgets it fails test_maintenance_window.py (Taking)."""
        enforcement.require(self.mode, what)
        why = self.may_take(by)
        if why:
            raise Refused(f"the window {self.cfg['start']} may not {what}: {why}")

    def confirm(self, who):
        """WHO's go-ahead for this window, kept with its state until the window changes. One
        under way that changed takes it again, and its new end with it."""
        if not self.start:
            raise Error("no window is set: nothing to confirm")
        if self.state["phase"] in FINAL or (self.under_way() and self.confirmed()):
            raise Error(f"the window is {self.state['phase']}: its start has run, nothing to confirm")
        end = self.state["end"] if self.under_way() else self.cfg["end"]
        if self.host.now() >= min(when(end), when(self.cfg["end"])):
            raise Error(f"the window ended at {end}: nothing to confirm")
        before = self.given()
        self.state["confirmed"] = {"window": self.window_id(), "by": who, "at": stamp(self.host.now())}
        self.step(f"confirmed by {who}")
        if self.under_way() and before[1:2] != [self.cfg["end"]]:
            self.extend(when(self.cfg["end"]))
        self.metrics()

    # Slack: a window never fails for it

    def slack(self):
        if self._slack is None:
            token = ""
            if self.cfg.get("token_file") and not self.rehearsal:
                try:
                    token = self.host.read(self.cfg["token_file"]).strip()
                except OSError as e:
                    self.host.log(f"slack: {self.cfg['token_file']}: {e.strerror}: nobody is told anything")
                    token = ""
            places = {self.cfg.get("channel", ""): "status", self.cfg.get("admin_channel", ""): "admin"}
            log = self.cfg.get("dm_log_channel", "")
            self._slack = (
                Slack(
                    token,
                    places=places,
                    dm_log=DmLog(log) if log else None,
                    tells=self.tells_people(),
                    admins=self.admin_mention(),
                )
                if token
                else False
            )
        return self._slack

    def admin_mention(self):
        """The administrators' group as a message mentions it, or "" where the site has none."""
        group = self.cfg.get("admin_group_id", "")
        return f"<!subteam^{group}>" if group else ""

    def tells_people(self):
        """Whether the cluster tells a person anything (notify_medium, cluster_tools.notices)."""
        return notices.tells(self.cfg.get("notify_medium", notices.SLACK))

    def worded(self, text):
        """TEXT as people read it: on report, with the words that say nothing is taken yet."""
        return text if self.acts else f"{text}\n{tr(enforcement.REPORT_ONLY)}"

    def say(self, text):
        """One line in the status channel, as the notice promised."""
        text = cards.in_status(self.worded)(text)
        self.host.log(f"says: {text}")
        if self.slack() and self.cfg.get("channel"):
            try:
                self.slack().post(self.cfg["channel"], text, cls=EVENT)
            except (SlackError, OSError) as e:
                self.host.log(f"slack: {e}")

    def call(self, severity, what, effect="", now="", todo=""):
        """What the administrators must know or do, in the form of an alert (cards.call),
        mentioning their group, each thing once."""
        planned = f"Planned for {dates.minute(self.start)}" if self.start else ""
        text, blocks = cards.call(severity, what, planned, effect, now, todo)
        said = " ".join(rich.read(blocks).split())
        self.host.log(f"calls the administrators: {said}")
        if self.slack() and self.cfg.get("admin_channel"):
            try:
                self.slack().post(
                    self.cfg["admin_channel"],
                    *mentioning(self.admin_mention(), text, blocks),
                    cls="action",
                    key=f"maintenance:{hashlib.sha256(said.encode()).hexdigest()[:16]}",
                )
            except (SlackError, OSError) as e:
                self.host.log(f"slack: {e}")

    # Slurm

    def jobs(self):
        """Every job, or None when Slurm gives no answer."""
        try:
            return self.host.jobs()
        except (slurm.Error, OSError) as e:
            self.host.log(f"slurm: {e}")
            return None

    def cancel_jobs(self, need):
        """The jobs NEED covers (ALL, or paths) cancelled, and waited for to be gone."""
        if not need:
            return
        jobs = self.jobs()
        if jobs is None:
            self.note("Slurm did not answer: no job was cancelled")
            return
        ids = affected_ids(jobs, need)
        if not ids:
            return
        where = "" if need == ALL else f" working under {', '.join(need)}"
        if not self.acts:
            self.note(
                f"on {self.mode}: {len(ids)} jobs{where} would be cancelled ({', '.join(ids)}); none was"
            )
            return
        self.take(f"cancel {len(ids)} jobs{where}", by="scancel")
        self.step(f"cancel {len(ids)} jobs{where}")
        targets = [j for j in jobs if str(j["job_id"]) in ids]
        # Marked by the same request, as every cancel of the cluster's (cluster_tools.ladder):
        # the person's DM after is the one notice of it. A request for each mark took minutes
        # for thousands of jobs, which ran on meanwhile.
        # A component 0 of a heterogeneous job takes the whole job: it cannot go alone.
        rc, _, err = slurm.cancel(targets, self.host.slurm, rule_cancel_comment(CANCEL_RULE))
        if rc != 0:
            self.note(
                f"scancel failed ({(err.strip().splitlines() or [f'exit {rc}'])[-1]}): the jobs still running are waited for"
            )
        deadline = self.host.now() + self.cfg["job_wait_seconds"]
        while self.host.now() < deadline:
            left = self.jobs()
            if left is not None and not affected(
                [j for j in left if str(j["job_id"]) in ids], ALL, float("-inf")
            ):
                break
            self.host.sleep(POLL)
        else:
            self.note("jobs were still ending when the works began")
        self.tell_cancelled(affected(targets, ALL, float("-inf")))

    def tell_cancelled(self, by_user):
        """After the start's cancel: each person whose jobs it cancelled (BY_USER: {user:
        [job id]}), one DM of them, once per window (a DM of what was
        done); where the cluster tells no one, the administrators' record alone, as
        notify()."""
        if not by_user or not self.slack():
            return
        if not notices.made(self.cfg.get("notify_medium", notices.SLACK), self.cfg.get("dm_log_channel")):
            return
        told, cache = self.state["told"], self.state.setdefault("members", {})
        for user, ids in sorted(by_user.items()):
            told_key = f"{self.cfg['start']}|cancelled|{user}"
            if told_key in told:
                continue
            text = cancelled_text(self.start, ids)
            try:
                slack_id = member(
                    self.slack(), user, self.cfg.get("members", {}), self.cfg.get("email_domain", ""), cache
                )
                self.slack().dm(
                    slack_id,
                    text,
                    [cards.title(CANCELLED_TITLE), *rich.blocks(text)],
                    kind=CANCELLED_KIND,
                    login=user,
                )
                told[told_key] = self.host.now()
            except (SlackError, OSError) as e:
                self.host.log(f"slack: {user}: {e}")
        self.save()

    def unstopped(self, need):
        """Why the jobs NEED covers (ALL, or paths) are not known to be gone, "" when they
        are: Slurm read now and listing none of them running. A rehearsal has no jobs."""
        if not need or self.rehearsal:
            return ""
        jobs = self.jobs()
        if jobs is None:
            return "Slurm did not answer: whether its jobs still run is not known"
        ids = affected_ids(jobs, need)
        if not ids:
            return ""
        where = "" if need == ALL else f" under {', '.join(need)}"
        listed = ", ".join(ids[:10]) + (f" and {len(ids) - 10} more" if len(ids) > 10 else "")
        return f"{len(ids)} jobs still run{where} ({listed})"

    def reservation(self):
        """The window's reservation, {} when Slurm says there is none, None when it does not
        say: read as none, a silent Slurm had the cluster said open behind a reservation that
        stood."""
        if self.rehearsal:
            return {}
        rc, out, _ = self.host.slurm(
            "scontrol", "show", "reservation", self.cfg["name"], "--oneliner", timeout=60
        )
        if rc != 0 and f"Reservation {self.cfg['name']} not found" in out:
            return {}
        return reservation(out) or None if rc == 0 else None

    def extend(self, until):
        """The window's end (and the reservation, when there is one) moved to UNTIL; whether
        it was: an end the reservation does not have is none."""
        self.take(f"keep the cluster closed until {stamp(until)}", by="scontrol")
        there = self.reservation()
        if there != {}:
            rc, _, err = self.host.slurm(
                "scontrol", "update", f"ReservationName={self.cfg['name']}", f"EndTime={stamp(until)}"
            )
            if rc != 0:
                self.note(f"the reservation {self.cfg['name']} was not extended: {err}")
                return False
        self.state["end"] = stamp(until)
        self.save()
        return True

    def tick(self):
        """Called before each work (carry): a work begun within ten minutes of the
        window's end extends it by extend_minutes, and says so, so the window's end people
        read is never one already gone while a work runs. Past its end no work begins
        (may_take). A rehearsal has no window of its own to extend."""
        if self.rehearsal or self.may_take():
            return
        if self.host.now() >= self.end() - 600:
            until = self.end() + self.cfg["extend_minutes"] * 60
            if self.extend(until):
                self.say(line_extended(self.cfg["title"], until))
                self.metrics()

    def open(self):
        """The reservation gone, as Slurm says it: nothing else is an open cluster."""
        there, err = self.reservation(), ""
        if there:
            rc, _, err = self.host.slurm("scontrol", "delete", f"ReservationName={self.cfg['name']}")
            there = {} if rc == 0 else self.reservation()
            if there == {}:
                self.step("reservation removed")
        if there is None:
            raise Unanswered(f"Slurm does not say whether the reservation {self.cfg['name']} stands")
        if there:
            raise Hold(f"the reservation {self.cfg['name']} could not be removed: {err}")

    # sessions

    def end_sessions(self, keep):
        """Every login session (and own systemd manager) of a person ended, but of the
        logins KEEP, of the system's accounts, and of whoever carries this run. A work
        calls it at the step its order asks; a rehearsal ends no one's. logind leaves
        alone a session it already counts as closing, which is what a detached tmux or
        screen lives in (2026-12-09: 20 people's outlived a window), so each group of
        processes seen before is told to end too. They still write and remove files as
        they end: they are waited for, SESSION_WAIT seconds at most (someone who logs in
        again meanwhile finds an empty /tmp), and what is left then is killed. A session
        opened meanwhile is another group and goes on. A person's systemd manager given
        less time to stop than its processes took (Ubuntu's user@.service: 5 s) is left
        failed by this ending of it (2026-12-09: two people's, HostUserManagersFailed
        for 4 h): once their processes are gone, that failure is cleared, and said.

        Whether every session it was to end ended: False when loginctl did not list who
        is logged in, the site facts do not say who is a service, an end was refused, or processes outlived the kill (each noted)."""
        if self.rehearsal:
            return True
        users = self.host.logged_in()
        if users is None:
            self.note("loginctl did not list who is logged in: no login session was ended")
            return False
        ended, failed, groups = [], [], {}
        try:
            ending = self.to_end(users, keep)
        except config.ConfigError as e:  # who is a service is not known (cluster_tools.accounts)
            self.note(f"{e}: no login session was ended")
            return False
        for uid, login in ending:
            groups[login] = self.host.session_groups(uid)
            self.take(f"end the login sessions of {login}", by="loginctl")
            rc, _, err = self.host.outcome(["loginctl", "terminate-user", str(uid)], timeout=TIMEOUT)
            (ended if rc == 0 else failed).append(login)
            if rc == 0:
                self.take(f"end the processes of {login}'s login sessions", by="loginctl")
                for group, inode in groups[login].items():
                    self.host.end_group(group, inode)
        if ended:
            self.step(f"ended the login sessions of {len(ended)} people")
        if failed:
            self.note(f"loginctl terminate-user failed for {', '.join(failed)}: their sessions may still run")
        deadline, killed = self.host.now() + SESSION_WAIT, False
        while True:
            left = [u for u in ended if any(self.host.populated(g, i) for g, i in groups[u].items())]
            if not left:
                self.clear_managers(users, ended)
                return not failed
            if self.host.now() >= deadline and not killed:
                self.take(f"kill what is left of the login sessions of {', '.join(left)}", by="loginctl")
                for login in left:
                    for group, inode in groups[login].items():
                        self.host.end_group(group, inode, force=True)
                deadline, killed = self.host.now() + KILL_WAIT, True
                continue
            if self.host.now() >= deadline:
                self.note(f"processes of ended login sessions were still running: {', '.join(left)}")
                self.clear_managers(users, [u for u in ended if u not in left])
                return False
            self.host.sleep(1)

    def to_end(self, users, keep):
        """[(uid, login)] of USERS (loginctl's) whose sessions end_sessions ends: not the
        logins KEEP, the system's accounts, deepops' services (cluster_tools.accounts), one
        without a name (accounts.unnamed: it may be one of KEEP), or whoever carries this
        run."""
        mine, first, services = self.host.own_user(), self.host.first_uid(), self.host.service_uids()
        return [
            (uid, login)
            for uid, login in users
            if uid >= first
            and uid not in services
            and login not in keep
            and not unnamed(login)
            and uid != mine
        ]

    def clear_managers(self, users, logins):
        """The failed systemd managers of LOGINS (of USERS, [(uid, login)]), which this run
        stopped, cleared and said."""
        uids = dict((login, uid) for uid, login in users)
        cleared = [login for login in logins if self.host.manager_failed(uids[login])]
        for login in cleared:
            self.host.outcome(["systemctl", "reset-failed", f"user@{uids[login]}.service"])
        if cleared:
            self.note(f"the systemd managers of {', '.join(cleared)} failed to stop in time; cleared")

    # the proof that people can log in again

    def logins_work(self):
        """What stands between people and a login, [] for nothing: the SSH server answers
        on each of its ports, wherever it takes them, and each sample person's key file
        is readable as them."""
        out = []
        for port in map(int, self.cfg.get("sshd_ports") or []):
            addresses = self.host.sshd_addresses(port)
            if not addresses:
                out.append(f"the SSH server's settings (sshd -T) name no address for port {port}")
            out += [
                f"no SSH server answers on port {port} of {address}"
                for address in addresses
                if not self.host.banner(address, port)
            ]
        for login in self.cfg.get("login_users") or []:
            try:
                keys = os.path.join(self.host.home(login), ".ssh", "authorized_keys")
            except KeyError:
                continue
            if self.host.exists(keys) and not self.host.readable_as(login, keys):
                out.append(f"{login} cannot read {keys}")
        return out

    # the window

    def prepare(self):
        """The start: said, then the jobs the works need gone are cancelled. The sessions
        a work needs ended are its own to end, where its order asks."""
        if self.rehearsal:
            raise Error("a rehearsal never cancels a job or ends a session")
        if self.acts:
            self.take("close the cluster")
        self.say(line_start(self.cfg["title"], self.start, self.end()))
        self.cancel_jobs(self.needs()["jobs"])
        self.state["prepared"] = True
        self.save()

    def carry(self):
        """Each work in order; [(label, why)] of the one skipped. Hold passes up. A work
        is carried only once Slurm, read again, lists none of the jobs it needs gone
        running: the cancel at the start may have failed, been refused, or left jobs
        still ending, and a work that went on regardless would move a directory under a
        running job. Between works the window's end is looked at (tick). On report no
        work is carried: each is listed with what would stop it now (reported)."""
        if not self.acts:
            return self.reported()
        for work in self.works:
            if work.done(self):
                self.host.log(f"{work.label}: done already")
                continue
            self.tick()
            self.step(f"work {work.label}")
            try:
                running = self.unstopped(work.needs()["jobs"])
                if running:
                    raise Skip(f"not carried: {running}")
                self.take(f"carry {work.label}")
                work.carry(self)
            except (Skip, Refused) as e:
                self.host.log(f"{work.label}: skipped: {e}")
                # what one work could not have, a later one may rely on: stop here
                return [(work.label, str(e))]
        return []

    def reported(self):
        """[(label, why)] of each work not done, none carried: the run on report. What
        each would meet now is said (meets)."""
        out = []
        for work in self.works:
            if work.done(self):
                continue
            seen = self.meets(work)
            self.step(f"work {work.label}: on {self.mode}, not carried")
            out.append(
                (work.label, f"on {self.mode}, not carried" + (f" ({'; '.join(seen)})" if seen else ""))
            )
        return out

    def meets(self, work):
        """What WORK would meet now, a line each: the jobs still running that it needs gone,
        the sessions it would end, what would refuse it."""
        seen = []
        running = self.unstopped(work.needs()["jobs"])
        if running:
            seen.append(running)
        keep = work.needs()["sessions"]
        if keep is not None and not self.rehearsal:
            users = self.host.logged_in()
            if users is None:
                seen.append("loginctl did not list who is logged in")
            else:
                try:
                    logins = sorted(login for _, login in self.to_end(users, keep))
                except config.ConfigError as e:
                    logins = []
                    seen.append(f"{e}: no login session would end")
                if logins:
                    seen.append(f"the login sessions of {', '.join(logins)} would end")
        try:
            seen += work.refusals(self)
        except Skip as e:
            seen.append(str(e))
        return seen

    def only_finishes(self):
        """Whether `works` would carry nothing: the works began before, so what is left is the
        proof of logins and the opening, which take nothing."""
        return self.state["phase"] in ("running", "held") and bool(self.state.get("carried"))

    def told_first(self):
        """What `works` takes, a line each, for the person who runs it."""
        if self.only_finishes():
            return ["the works began before: none is carried again, the window finishes and opens"]
        out = []
        if not self.state.get("prepared") and not self.rehearsal and self.needs()["jobs"]:
            out.append(f"cancels: {self.unstopped(self.needs()['jobs']) or 'no job'}")
        for work in self.works:
            said = "done already" if work.done(self) else "; ".join(self.meets(work)) or "ready"
            out.append(f"carries {work.label}: {said}")
        return out

    def finish(self, skipped=()):
        """Everything back as its real state takes it, then the cluster opened. Hold
        passes up: the caller keeps the cluster closed."""
        skipped = [tuple(s) for s in self.state["skipped"]] + [
            s for s in skipped if [*s] not in self.state["skipped"]
        ]
        self.state["skipped"] = [[*s] for s in skipped]
        self.save()
        for work in self.works:
            work.finish(self)
        for work in self.works:
            if work.done(self):
                work.after(self)
        problems = self.logins_work()
        if problems:
            raise Hold("; ".join(problems))
        self.open()
        undone = [w.label for w in self.works if not w.done(self) or w.label in dict(skipped)]
        self.say(line_end(self.cfg["title"], self.host.now()))
        if undone or self.state["notes"]:
            reasons = "; ".join(f"{label}: {why}" for label, why in skipped)
            now = [f"Not done: {', '.join(undone)}{f' ({reasons})' if reasons else ''}."] if undone else []
            self.call(
                "warning" if undone else "info",
                "Maintenance over, but not all work was done" if undone else "Maintenance over",
                effect="The cluster is open.",
                now=" ".join([*now, *(f"{n}." for n in self.state["notes"])]),
                todo="Do the rest in another maintenance and tell people." if undone else "Nothing.",
            )
        self.phase("skipped" if undone else "done", "; ".join(f"{a}: {b}" for a, b in skipped))

    def hold(self, why):
        """Closed until an administrator: the window's end far out, the administrators
        called. One that may take nothing more (past its end), or has no reservation of its own
        (a rehearsal), is not closed for longer."""
        self.host.log(f"held: {why}")
        ends = self.may_take(by="scontrol")
        if not ends and self.extend(self.host.now() + self.cfg["hold_hours"] * 3600):
            self.say(line_held(self.cfg["title"]))
        self.call(
            "critical",
            "Maintenance stopped, cluster closed",
            effect="Nobody can run jobs until it is finished.",
            now=f"{why}." + (f" Its reservation is not extended: {ends}." if ends else ""),
            todo=f"Fix the cause, then run `{self.command()} works`, which finishes it and opens the cluster.",
        )
        self.phase("held", why)

    def keep_held(self):
        """The end of a held window kept ahead of the clock, however long it is held: it
        moved once, and a window held past hold_hours opened by itself with the work not
        done (2026-12-16: seen twelve hours before). Nothing is said again; the alert
        MaintenanceWindowHeld stands."""
        now, hours = self.host.now(), self.cfg["hold_hours"] * 3600
        if now >= self.end() - hours / 2 and not self.may_take():
            self.extend(now + hours)

    def command(self):
        return " ".join(self.cfg.get("command") or ["maintenance-window", "CONFIG"])

    def works_now(self, finish_only=False):
        """The works and the finish: the armed run's second half, or an administrator's
        command (the start's cancel first, when it never ran). Never carries a work
        twice: a run interrupted after the works began only finishes, as does one asked
        to (FINISH_ONLY)."""
        resumed = finish_only or self.only_finishes()
        self.phase("running")
        try:
            skipped = []
            if not resumed:
                # An administrator's `works` on a window whose start never ran (the host
                # was down, the timer off: MaintenanceWindowNotRun) stops first what the
                # works need stopped, as the start would have.
                if not self.state.get("prepared") and not self.rehearsal:
                    self.prepare()
                self.state["carried"] = True
                self.save()
                skipped = self.carry()
            self.finish(skipped)
        except Refused as e:  # its start: nothing was taken, the next look goes on from here
            self.host.log(str(e))
            return CANNOT_RUN
        except Unanswered as e:
            self.call(
                "warning",
                "Maintenance over, but the cluster may still be closed",
                effect="People are told that it is open only once Slurm says so.",
                now=f"{e}.",
                todo="Nothing at once: every look asks Slurm again. If it lasts, `systemctl status slurmctld`.",
            )
            self.save()
            return CANNOT_RUN
        except Hold as e:
            self.hold(str(e))
            return CANNOT_RUN
        except Exception as e:  # noqa: BLE001  (a fault of this tool: closed and said, never half-open)
            self.hold(f"{type(e).__name__}: {e}")
            raise
        return OK

    def call_off(self):
        """The start of a window nobody confirmed: nothing stopped, nothing done, the
        reservation removed and the cluster said open. A reservation that cannot be
        removed leaves the phase idle, so the next look tries again."""
        try:
            self.open()
        except Hold as e:
            self.call(
                "warning",
                "Maintenance not confirmed, cluster still closed",
                effect="Nobody can run jobs, though nothing is being done.",
                now=f"{e}.",
                todo="Nothing at once: every look tries again to open it. If it lasts, `systemctl status slurmctld`.",
            )
            return CANNOT_RUN
        self.say(line_called_off(self.cfg["title"]))
        self.call(
            "warning",
            "Maintenance called off, as nobody confirmed it",
            effect="The cluster is open. Nothing was stopped or done.",
            todo="If it is still needed, set a new one in the schedule, tell people, and confirm it before "
            f"its start with `{self.command()} confirm`.",
        )
        self.phase("unconfirmed", "never confirmed")
        return OK

    def called_off(self, who):
        """WHO's word that the window ends as it stands, before its start or under way: the
        cluster open, nothing more stopped or done. No proof of logins holds it back."""
        if not self.start:
            raise Error("no window is set: nothing to call off")
        if self.state["phase"] in FINAL:
            raise Error(f"the window is over ({self.state['phase']}): nothing to call off")
        try:
            self.open()
        except Hold as e:
            raise Error(str(e)) from None
        for work in self.works:  # what a run that was cut off left on
            try:
                work.finish(self)
            except Hold as e:
                self.note(f"{work.label}: {e}")
        begun = self.under_way()
        self.say(
            line_end(self.cfg["title"], self.host.now()) if begun else line_called_off(self.cfg["title"])
        )
        self.step(f"called off by {who}")
        self.call(
            "info",
            f"Maintenance called off by {who}",
            effect="The cluster is open.",
            now=" ".join([self.stands(), *(f"{n}." for n in self.state["notes"])]),
            todo="If it is still needed, set a new one in the schedule and tell people.",
        )
        self.phase("skipped" if begun else "unconfirmed", f"called off by {who}")

    def stands(self):
        """What of the window was done and what was not, for the administrators."""
        done = [w.label for w in self.works if w.done(self)]
        left = [w.label for w in self.works if not w.done(self)]
        if self.state.get("prepared"):
            start = "Its start ran: the jobs its works need gone were cancelled."
        elif self.under_way():
            start = "Its start was cut short: some of the jobs its works need gone may be cancelled."
        else:
            start = "Nothing was stopped."
        return f"{start} Done: {', '.join(done) or 'no work'}. Not done: {', '.join(left) or 'nothing'}."

    def lost(self):
        """A window under way without a go-ahead for what it is now: it takes nothing more,
        and stays closed until the end that was confirmed, for a work may be half done on the
        nodes. The administrators are told once for each such window."""
        if self.state.get("lost") != self.window_id():
            self.call(
                "critical",
                "Maintenance changed while it runs, cluster closed",
                effect="Nothing more is done, and nobody can run jobs until "
                f"{dates.minute(self.end())}, when the cluster opens.",
                now=self.stands(),
                todo=f"`{self.command()} confirm` goes on with it as it is set now. "
                f"`{self.command()} call-off` opens the cluster.",
            )
            self.state["lost"] = self.window_id()
            self.save()
        return OK

    def run(self):
        """The window at its start (tick calls it once the start has come). Only a
        confirmed window takes anything; on report nothing is taken, so none is needed."""
        if self.acts and not self.confirmed():
            return self.call_off()
        if not self.state.get("prepared"):
            self.phase("running")
            try:
                self.prepare()
            except Refused as e:
                self.host.log(str(e))
                return CANNOT_RUN
            except Exception as e:  # noqa: BLE001
                self.hold(f"{type(e).__name__}: {e}")
                raise
        hand = [w.work["what"] for w in self.by_hand()]
        if not self.cfg["armed"] or hand:
            if self.state["phase"] != "waiting":
                self.call(
                    "info",
                    "Maintenance started, waiting for its work",
                    effect="Every job was stopped, and nobody can run one until it is finished.",
                    now=f"Work: {'; '.join(hand)}." if hand else "Its work does not run by itself.",
                    todo=f"{'Do the work, then run' if hand else 'Run'} `{self.command()} works`, which "
                    f"{'finishes' if hand else 'does the work, finishes'} and opens the cluster.",
                )
                self.phase("waiting")
            return OK
        return self.works_now()

    def by_hand(self):
        return [w for w in self.works if getattr(w, "by_hand", False)]

    def lapse(self):
        """A window whose end came with its works never run or never said done, its run cut
        short, or its go-ahead gone: finished as it stands, and the cluster open. Those under
        way with a work extend the window (`extend`); nobody is kept out for a work nobody is
        doing."""
        if self.acts and not self.confirmed():
            self.note(
                "the window's end came and it was not confirmed as it is set now, so nothing more was "
                f"taken. {self.stands()}"
            )
        elif self.state["phase"] != "waiting":
            self.note(f"the window's end came on a run that was cut short or held. {self.stands()}")
        else:
            self.note(self.never_said_done())
        return self.works_now(finish_only=True)

    def never_said_done(self):
        return (
            "the window's end came before the administrators said their work done, and the "
            "cluster opened: a node still rebooting or down takes no job until it is back and "
            "healthy, and one left half through the work is yours to drain; a work under way "
            f"keeps the cluster closed with `{self.command()} extend MINUTES`"
            if self.by_hand()
            else "the window's end came and its works were never run"
        )

    def extend_by(self, minutes):
        """An administrator's extension of a window under way: its end MINUTES past the
        end, said in the status channel."""
        if self.state["phase"] not in ("waiting", "running"):
            raise Error(f"the window is {self.state['phase']}: only one under way is extended")
        until = self.end() + minutes * 60
        if not self.extend(until):
            raise Error(f"not extended, it still ends {self.state['end']}: {self.state['notes'][-1]}")
        self.say(line_extended(self.cfg["title"], until))
        self.metrics()

    # the notice to people whose jobs the window cancels

    def remind(self):
        """A line a day and an hour before the start (REMIND_BEFORE), each once: people
        plan by it, so only of a window that will run (acts, confirmed). A window stated or
        confirmed late gets the one line that still fits."""
        left = self.start - self.host.now()
        due = [b for b in REMIND_BEFORE if left <= b and b not in self.state.get("reminded", [])]
        if not (due and self.acts and self.confirmed()):
            return
        self.say(line_ahead(self.cfg["title"], self.start, self.end()))
        self.state["reminded"] = [*self.state.get("reminded", []), *due]
        self.save()

    def notify(self):
        """Before the start: each person whose job the window cancels, and what each work
        has to tell (tells()), once when the window is first seen and once a day before;
        where the cluster tells no one (notify_medium none), in the administrators' record
        alone, and not at all without one. Only a notice: the start cancels what it
        cancels whether or not anyone was told. On report nothing will be taken, so nobody
        is told (a DM only of what is done); the administrators' line
        says what would be."""
        if not self.acts:
            return
        if not notices.made(self.cfg.get("notify_medium", notices.SLACK), self.cfg.get("dm_log_channel")):
            return
        if not (self.slack() and self.start and self.host.now() < self.start):
            return
        # Slurm is asked for every job only this often: the two points are days apart.
        if self.host.now() - self.state.get("looked", 0) < NOTIFY_EVERY:
            return
        jobs = self.jobs()
        if jobs is None:
            return
        self.state["looked"] = self.host.now()
        need, end = self.needs()["jobs"], when(self.cfg["end"])
        # What a work tells of its own jobs says their cancel too: one fact, told once.
        messages, spoken = [], set()
        for work in self.works:
            for kind, user, title, text, ids in work.tells(self, jobs):
                messages.append((kind, user, title, self.worded(text)))
                spoken |= {(user, j) for j in ids}
        for user, ids in sorted(affected(jobs, need, self.start).items()):
            left = [j for j in ids if (user, j) not in spoken]
            if left:
                messages.append(
                    (NOTICE_KIND, user, NOTICE_TITLE, self.worded(notice_text(self.start, end, left)))
                )
        point = "day" if self.host.now() >= self.start - self.cfg["notify_day_hours"] * 3600 else "set"
        by_key = {
            f"{self.cfg['start']}|{point}|{kind}|{user}": (kind, user, title, text)
            for kind, user, title, text in messages
        }
        told, cache = self.state["told"], self.state.setdefault("members", {})
        for told_key in notices.due(list(by_key), told, self.host.now(), clear=None, seen=False):
            kind, user, title, text = by_key[told_key]
            assert notices.KINDS[kind] == notices.EVENT, kind  # each is told once per point
            try:
                slack_id = member(
                    self.slack(), user, self.cfg.get("members", {}), self.cfg.get("email_domain", ""), cache
                )
                # Told only once Slack confirmed it (Slack.dm: NotDelivered for a person not
                # linked, or a dry run), so the next run tries again.
                self.slack().dm(
                    slack_id, text, [cards.title(title), *rich.blocks(text)], kind=kind, login=user
                )
                told[told_key] = self.host.now()
            except (SlackError, OSError) as e:
                self.host.log(f"slack: {user}: {e}")
        self.save()

    # metrics

    def metrics(self):
        label = {"window": self.cfg["name"]}
        values = {key("maintenance_window_last_success_timestamp_seconds", **label): self.host.now()}
        if self.start:
            # On report nothing is closed: the role makes no reservation.
            needed = self.needs()["jobs"] == ALL and self.acts
            res = (self.reservation() if needed else None) or {}
            reserved = (
                bool(res)
                and res.get("StartTime", "")[:16] <= self.cfg["start"]
                and res.get("EndTime", "")[:16] >= self.cfg["end"]
            )
            values.update(
                {
                    key("maintenance_window_start_timestamp_seconds", **label): self.start,
                    key("maintenance_window_end_timestamp_seconds", **label): self.end(),
                    key("maintenance_window_reservation_needed", **label): int(needed),
                    key("maintenance_window_reserved", **label): int(reserved),
                    key("maintenance_window_armed", **label): int(self.cfg["armed"]),
                }
            )
            if self.acts:  # on report nothing is taken, and no go-ahead is asked for
                values[key("maintenance_window_confirmed", **label)] = int(self.confirmed())
            for phase in PHASES:
                values[key("maintenance_window_phase", phase=phase, **label)] = int(
                    self.state["phase"] == phase
                )
            for work in self.works:
                values[key("maintenance_window_work_done", work=work.label, **label)] = int(work.done(self))
        write_textfile(self.cfg["textfile"], render(values))

    def tick_now(self):
        """One tick: the notices, the run when its time has come, the metrics."""
        if self.rehearsal:
            raise Error("a rehearsal runs its works alone (the works command)")
        if not self.start:
            self.metrics()
            return OK
        now, phase = self.host.now(), self.state["phase"]
        status = OK
        if phase in FINAL:
            pass
        elif not self.under_way():
            if now < self.start:
                self.remind()
                self.notify()
            elif now < self.end():
                status = self.run()
        elif now >= self.end():  # Slurm ended the reservation then, whatever the run was at
            status = self.lapse()
        elif self.acts and not self.confirmed():
            status = self.lost()
        elif now < self.start:  # the clock went back
            pass
        elif phase == "held":
            self.keep_held()
        elif phase == "running" and self.state.get("carried"):  # a reboot or a fault cut it short
            status = self.works_now()
        elif phase != "waiting":
            status = self.run()
        self.metrics()
        return status


# --- Commands ----------------------------------------------------------------------------


@contextmanager
def only_run(cfg, who, wait=0):
    """The window's run held by this process alone (a lock beside the state file) while the
    block runs. Yields "" then, or the holder's own words when another process still has
    it after WAIT seconds. The lock goes with the process, however it ends, so a phase
    "running" read under it is a run that was interrupted, never one an administrator or
    the timer is carrying. The lock is cluster_tools.files.held, every state file's."""
    with held(cfg["state_file"], who, wait) as holder:
        yield holder


def check(cfg, host=None):
    """What would refuse each work now, a line each, then what would hold the window at its
    end (logins_work); the status is 1 when anything would."""
    run = Run(cfg, host)
    refused = 0
    for work in run.works:
        if work.done(run):
            print(f"{work.label}: done")
            continue
        try:
            problems = work.refusals(run)
        except Skip as e:
            problems = [str(e)]
        refused += bool(problems)
        print(f"{work.label}: {'; '.join(problems) if problems else 'ready'}")
    problems = run.logins_work()
    print(f"logins: {'; '.join(problems) if problems else 'ready'}")
    return 1 if refused or problems else OK


def works(run):
    """An administrator's `works`: what it takes, said, then the works. The go-ahead on
    record is all it asks for, and nothing stands in for it."""
    for line in run.told_first():
        print(line)
    why = run.may_take()
    if why and (run.state["phase"] in FINAL or (run.acts and not run.only_finishes())):
        raise Refused(f"nothing done: the window {run.cfg['start']}: {why}")
    return run.works_now()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    usage = __doc__.split("\n\n")[1]
    commands = ("tick", "works", "check", "needs", "confirm", "call-off")
    minutes = argv[2] if len(argv) == 3 and argv[1] == "extend" else None
    if not ((len(argv) == 2 and argv[1] in commands) or ((minutes or "").isdigit() and int(minutes) > 0)):
        print(usage, file=sys.stderr)
        return CANNOT_RUN
    path, command = argv[:2]

    def go():
        cfg = load_config(path)
        if command == "check":
            return check(cfg)
        if command == "needs":
            print(json.dumps(Run(cfg).outstanding(), sort_keys=True))
            return OK
        # The state is read under the lock: what another run wrote until now is in it.
        with only_run(cfg, command, wait=0 if command == "tick" else LOCK_WAIT) as holder:
            if command == "tick":
                return OK if holder else Run(cfg).tick_now()
            if holder:
                raise Error(f"the window is being carried by {holder}: nothing done")
            run = Run(cfg)
            if not run.start:
                raise Error(f"{path}: no window is set")
            who = os.environ.get("SUDO_USER") or pwd.getpwuid(os.getuid()).pw_name
            if command == "call-off":
                run.called_off(who)
                print(f"called off by {who}: {run.cfg['start']}; the cluster is open")
                return OK
            if command == "confirm":
                run.confirm(who)
                print(
                    f"confirmed by {who}: {run.cfg['start']} to {run.cfg['end']}, {'; '.join(w.label for w in run.works)}"
                )
                return OK
            if command == "extend":
                run.extend_by(int(minutes))
                print(f"the window ends {run.state['end']}")
                return OK
            status = works(run)
            run.metrics()
            return status

    with proc.unwound():  # a work takes back what it had begun, at a stop and at the unit's time too
        return run_main("maintenance-window", go)


if __name__ == "__main__":
    sys.exit(main())
