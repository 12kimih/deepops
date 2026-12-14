"""ssh_rate: how many new SSH sessions each person opens on a login node, and the one
decision on a new login (roles/ssh_rate, docs/deepops/ssh-rate.md).

    ssh-rate CONFIG account     PAM account (sshd): exit 77 refuses this new login
    ssh-rate CONFIG session     PAM open_session (sshd): counts this new session
    ssh-rate CONFIG metrics     the node_exporter textfile of every count and block

Run by pam_exec through ssh-rate-gate, which turns only exit 77 into a refusal and
every other end (an error, a timeout, a missing interpreter) into an allowed login: a
fault here never locks anyone out (pam_slurm_adopt did, 2026-11-20).

One file per person under state_dir (root's, a tmpfs), locked while read and written:
the times of their new sessions within the window and, while blocked, of their refused
attempts. Past refuse sessions within window_minutes, a new login is refused for
block_minutes (mode refuse; mode warn counts and refuses nothing); a client that keeps trying while refused (refuse more attempts within the
window) extends the block by block_minutes, up to block_max_minutes from its start, so a
person who stops is free when the block ends and only a loop stays out: the sessions
before a block's start never count toward the next one (with block_minutes below
window_minutes they are still in the window when it ends). Only a new SSH
connection passes PAM: the channels of a ControlMaster connection and open sessions are
never counted or refused. root, the system's accounts (below UID_MIN of
/etc/login.defs: services) and exempt_users (the roster's administrators) are never
counted.
Python 3.9 or newer, standard library only.
"""

import fcntl
import json
import math
import os
import pwd
import sys
import time

from . import dates
from .config import require
from .files import write_textfile
from .prom import key, render

CONFIG_KEYS = {
    "mode": str,
    "window_minutes": int,
    "refuse_sessions": int,
    "block_minutes": int,
    "block_max_minutes": int,
    "exempt_users": list,
    "state_dir": str,
    "textfile": str,
    "docs_url": str,
}
# The warn level, as a fraction of refuse_sessions (warn_sessions): optional only to the
# shared check (tests/cluster-tools-lib/test_config.py), load_config refuses a config
# without it.
CONFIG_OPTIONAL = {"warn_fraction": (int, float)}
# warn_sessions: the level as a count, which the role worked out apart from the docs
# (2026-12-09); every config since gives warn_fraction.
CONFIG_RETIRED = {"warn_sessions": "2026-12-10"}
REFUSE = 77  # the gate's one refusal; any other exit allows
# refuse: past the level a new login is refused; warn: counted and shown, never refused
# nor told (a first deploy that measures before it acts).
MODES = ("refuse", "warn")
MINUTE = 60
# The first words of the refusal, quoted by the user docs (site.json messages.ssh_rate).
REFUSED = "새 SSH 접속 차단"


def warn_sessions(refuse, fraction):
    """The sessions in the window at which a person is warned: FRACTION of REFUSE, up to a
    whole session (never past it by a float's last digit), at least one. The one reading,
    for the gate and the docs (rules.figures)."""
    return max(1, math.ceil(round(refuse * fraction, 9)))


def load_config(path):
    cfg = require(path, CONFIG_KEYS, CONFIG_OPTIONAL, CONFIG_RETIRED)
    if "warn_fraction" not in cfg:
        raise ValueError(f"{path}: warn_fraction is missing")
    cfg["warn_sessions"] = warn_sessions(cfg["refuse_sessions"], cfg["warn_fraction"])
    if cfg["mode"] not in MODES:
        raise ValueError(f"{path}: mode is one of {', '.join(MODES)}")
    if not 0 < cfg["warn_sessions"] <= cfg["refuse_sessions"]:
        raise ValueError(f"{path}: warn_sessions is above 0 and at most refuse_sessions")
    if not 0 < cfg["block_minutes"] <= cfg["block_max_minutes"]:
        raise ValueError(f"{path}: block_minutes is above 0 and at most block_max_minutes")
    return cfg


def _login_defs(name, default, path="/etc/login.defs"):
    try:
        with open(path) as f:
            for line in f:
                words = line.split()
                if len(words) >= 2 and words[0] == name and words[1].isdigit():
                    return int(words[1])
    except OSError:
        pass
    return default


def uid_min(path="/etc/login.defs"):
    """The first UID of a person's account, as the system's own tools read it."""
    return _login_defs("UID_MIN", 1000, path)


def uid_max(path="/etc/login.defs"):
    """The last UID of a person's account (above it: nobody, and what a container maps)."""
    return _login_defs("UID_MAX", 60000, path)


def exempt(login, cfg):
    """root, a system account (a service), or one of exempt_users."""
    if login in cfg["exempt_users"]:
        return True
    try:
        account = pwd.getpwnam(login)
    except KeyError:
        return True  # no such account: sshd refuses it on its own
    return account.pw_uid < uid_min()


class State:
    """A person's file, locked from open to close (with State(...) as s)."""

    def __init__(self, cfg, login):
        os.makedirs(cfg["state_dir"], mode=0o700, exist_ok=True)
        self.path = os.path.join(cfg["state_dir"], login)
        self.data = {}

    def __enter__(self):
        while True:
            self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            fcntl.flock(self.fd, fcntl.LOCK_EX)
            # The metrics run removes an empty file under this lock: one opened before
            # that and locked after is no longer the file at the path, and what was
            # written to it would be lost. Open the one there now.
            if self._at_path():
                break
            os.close(self.fd)
        text = os.read(self.fd, 1 << 20).decode() or "{}"
        try:
            self.data = json.loads(text)
        except ValueError:
            self.data = {}
        return self

    def _at_path(self):
        try:
            there = os.stat(self.path, follow_symlinks=False)
        except FileNotFoundError:
            return False
        held = os.fstat(self.fd)
        return (there.st_dev, there.st_ino) == (held.st_dev, held.st_ino)

    def save(self):
        os.lseek(self.fd, 0, os.SEEK_SET)
        os.ftruncate(self.fd, 0)
        os.write(self.fd, json.dumps(self.data).encode())

    def __exit__(self, *exc):
        os.close(self.fd)


def _recent(times, now, window):
    return [t for t in times or [] if now - t < window]


def decide(data, cfg, now):
    """(allowed, data after this attempt) for one new login, a pure function."""
    window, refuse = cfg["window_minutes"] * MINUTE, cfg["refuse_sessions"]
    data = {
        "sessions": _recent(data.get("sessions"), now, window),
        "refused": _recent(data.get("refused"), now, window),
        "blocked_until": float(data.get("blocked_until") or 0),
        "block_start": float(data.get("block_start") or 0),
    }
    if now < data["blocked_until"]:
        data["refused"].append(now)
        if len(data["refused"]) >= refuse:  # still looping: out for one more period
            cap = data["block_start"] + cfg["block_max_minutes"] * MINUTE
            data["blocked_until"] = min(data["blocked_until"] + cfg["block_minutes"] * MINUTE, cap)
            data["refused"] = []
        return False, data
    # Only the sessions since the last block started: those before it were answered by it.
    if len([t for t in data["sessions"] if t >= data["block_start"]]) >= refuse:
        data.update(blocked_until=now + cfg["block_minutes"] * MINUTE, block_start=now, refused=[now])
        return False, data
    data["refused"] = []
    return True, data


def refused_text(window, count, refuse, until):
    """The refusal's facts, as noun phrases (owner 2026-11-30), a line each: what is
    refused until when (UNTIL, HH:MM), then why: COUNT new sessions within WINDOW minutes
    against the refusal's level REFUSE (차단 기준: the disk's 한도 is another concept). The
    one wording of it, sshd's and the DM's (cluster_tools.usage_report)."""
    return f"{REFUSED}: {until}까지\n이유: 최근 {window}분 새 접속 {count}번 (차단 기준 {refuse}번)"


def message(data, cfg, now):
    """The refusal, in Korean, as sshd shows it to the person at NOW."""
    until = dates.moment(data["blocked_until"], now)
    count = max(len(data.get("sessions") or ()), cfg["refuse_sessions"])
    return f"{refused_text(cfg['window_minutes'], count, cfg['refuse_sessions'], until)}\n{cfg['docs_url']}"


def account(cfg, login, now):
    """The exit status for PAM account: REFUSE, with the message on stdout, or 0."""
    if cfg["mode"] != "refuse" or exempt(login, cfg):
        return 0
    with State(cfg, login) as s:
        allowed, s.data = decide(s.data, cfg, now)
        s.save()
    if allowed:
        return 0
    print(message(s.data, cfg, now))  # shown by sshd to a password login (the gate logs it)
    return REFUSE


def session(cfg, login, now):
    """Count one new session (PAM open_session)."""
    if exempt(login, cfg):
        return 0
    with State(cfg, login) as s:
        s.data["sessions"] = _recent(s.data.get("sessions"), now, cfg["window_minutes"] * MINUTE) + [now]
        s.save()
    return 0


def metrics(cfg, now):
    """Each person's new sessions within the window and, while blocked, when it ends:
    the count and the time only, never an address or a session's details."""
    window = cfg["window_minutes"] * MINUTE
    values = {
        key("ssh_rate_warn_sessions"): cfg["warn_sessions"],
        key("ssh_rate_refuse_sessions"): cfg["refuse_sessions"],
        key("ssh_rate_window_seconds"): window,
        key("ssh_rate_last_success_timestamp_seconds"): int(now),
    }
    for login in sorted(os.listdir(cfg["state_dir"])) if os.path.isdir(cfg["state_dir"]) else []:
        if login.startswith("."):
            continue
        with State(cfg, login) as s:
            n = len(_recent(s.data.get("sessions"), now, window))
            # warn refuses no one: a block left from refuse mode is none
            until = float(s.data.get("blocked_until") or 0) if cfg["mode"] == "refuse" else 0
            if not n and until <= now:
                s.data = {}
                s.save()
                os.unlink(s.path)  # nothing left to count: the next session starts it again
                continue
        values[key("ssh_rate_new_sessions", user=login)] = n
        if until > now:
            values[key("ssh_rate_blocked_until_seconds", user=login)] = int(until)
            values[key("ssh_rate_block_start_seconds", user=login)] = int(s.data.get("block_start") or 0)
    write_textfile(cfg["textfile"], render(values))
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 2 or argv[1] not in ("account", "session", "metrics"):
        print("usage: ssh-rate CONFIG account|session|metrics", file=sys.stderr)
        return 2
    cfg = load_config(argv[0])
    now = time.time()
    if argv[1] == "metrics":
        return metrics(cfg, now)
    # PAM's own items (pam_exec exports them): the service and the person logging in.
    if os.environ.get("PAM_SERVICE") != "sshd" or not os.environ.get("PAM_USER"):
        return 0
    login = os.environ["PAM_USER"]
    if "/" in login or login.startswith("."):
        return 0
    return account(cfg, login, now) if argv[1] == "account" else session(cfg, login, now)


if __name__ == "__main__":
    sys.exit(main())
