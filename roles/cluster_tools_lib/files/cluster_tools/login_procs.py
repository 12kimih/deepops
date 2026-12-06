"""login_procs: a person's processes on this node outside Slurm jobs, how much storage
I/O each did, and ending one.

    devices(mount)                     -> (its filesystem's device, its disk "MAJ:MIN"), or None
    sample(uid, proc_root, device)     -> {key: {pid, comm, bytes, keep[, on]}} of UID's login processes
    slice_bytes(uid, cgroup_root, disk) -> bytes the user's slice moved (io.stat), on DISK or every disk
    named(now, slice_now, before)      -> [{key, pid, comm, part, measured}] each one's part since BEFORE
    remember(now, slice_now)           -> what the next named() takes as BEFORE
    end(key, uid, proc_root, ...)      -> SIGTERM, then SIGKILL after GRACE: whether it is gone,
                                          waited for after each

The I/O rule (cluster_tools.io_report) charges a person's logins by their user slice's
io.stat, per disk, and the kernel keeps nothing finer by disk: a session's scope has no
io.stat unless the io controller is delegated below the slice, and a process's
/proc/<pid>/io counts the bytes it had the storage layer read and write (read_bytes,
write_bytes) on every disk together. So which processes a login's I/O on one disk came
from is an estimate, held to what is known of that disk (devices(), 2026-12-06: by
every disk's bytes a build on the local disk was named for the shared one's load):

  - only a process that works in a directory on the mount's filesystem, or has a file
    of it open, at the sample can be named (on): one with no file there is never chosen;
  - the whole is the slice's bytes on that disk (io.stat's line of it): a person whose
    logins moved nothing there since the last sample has no process named;
  - a process's weight is its bytes, at most the slice's on that disk.

A part is measured only where every figure behind it was read: the slice's bytes on
the disk (its io.stat) now and at the last sample, and the bytes of each of the person's
processes on the mount (/proc/<pid>/io, root's to read). One unread figure leaves the
person's parts unmeasured (measured False): they are still said, and no process is
ended by them (cluster_tools.usage_report io).

What stays approximate: between two processes that both hold files on the mount, one
that moved its bytes on another disk still weighs as much as the slice moved on this
one; and a process that opened and closed its files between two samples is not seen
there. A reaped child's bytes move into its parent's (the kernel adds them at wait()),
so a loop of short commands shows as the script that runs it.

A login process is one in the user's user-<uid>.slice (cgroup v2), in no Slurm job
(cluster_tools.job_cgroup), running as that user. A key is "pid:start time", so a reused
pid is another process. KEEP marks the ones never ended: the leader of a session on a
terminal (a login shell, a terminal multiplexer's pane: ending it ends the person's
session, and the bytes of the commands it ran are in its count) and the programs a
session stands on (NEVER, by the process's name, a name or a shell-style pattern: a
closed pane's bytes move into the multiplexer's server), and an editor's server: a
process whose executable is the `node` in an editor server's folder in the user's home
(EDITOR_DIRS, by the path /proc/<pid>/exe gives, never the process's name, which Node.js
lets a program set; root's to read). What the editor
starts runs its own program (a terminal's shell, a search's rg) and is judged as any
other. All can be put on by a person who means to (a command run as a pane's own, a
process renamed): the rule then still tells them, and names no process.
A session's leader without a terminal (setsid, a command over SSH) is ended like any
other. end() opens the process by
pidfd, checks it is still that process and that user's, and signals through the pidfd,
so nothing else can take the pid between the check and the signal. Python 3.9 or newer,
standard library only.
"""

import fnmatch
import os
import pwd
import re
import signal
import time

from . import blockdev, job_cgroup

USER_SLICE = re.compile(r"/user\.slice/user-(\d+)\.slice(?:/|$)")
# The programs a login session stands on, by the kernel's name of the process (comm), a
# name or an fnmatch pattern: code-* is the VS Code CLI that runs its server.
NEVER = frozenset(
    {"sshd", "sshd-session", "systemd", "(sd-pam)", "login", "tmux: server", "tmux: client", "screen",
     "mosh-server", "code-*"}
)  # fmt: skip
# The folders in a user's home an editor's server is installed in (the VS Code docs'
# Remote troubleshooting: "rm -rf $HOME/.vscode-server # Or ~/.vscode-server-insiders",
# "the folder where the server was installed"); its node is kept by this path.
EDITOR_DIRS = (".vscode-server", ".vscode-server-insiders")
EDITOR_PROGRAM = "node"
# How long a process has to end after SIGTERM before SIGKILL, and how often it is looked at.
GRACE = 10.0
POLL = 0.2


def _read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:  # gone meanwhile, or not ours to read
        return None


def _fields(text):
    return dict(line.split(":", 1) for line in (text or "").splitlines() if ":" in line)


def describe(proc_root, pid):
    """{key, pid, uid, slice_uid, comm, bytes, keep, ended} of PID (ended: a zombie, not
    yet reaped), or None when it is gone, in a Slurm job or in no user slice."""
    base = os.path.join(proc_root, str(pid))
    cgroup, stat, status = _read(f"{base}/cgroup"), _read(f"{base}/stat"), _read(f"{base}/status")
    if cgroup is None or stat is None or status is None:
        return None
    kind, _ = job_cgroup.classify(cgroup)
    owner = USER_SLICE.search(cgroup)
    if kind != "none" or not owner:
        return None
    # comm may hold spaces and parentheses: the fields after it follow its last ")".
    comm = stat[stat.index("(") + 1 : stat.rindex(")")]
    rest = stat[stat.rindex(")") + 1 :].split()
    session, terminal, start = rest[3], rest[4], rest[19]  # fields 6, 7 and 22
    # Unread is unknown (None), never 0; a process gone meanwhile (its /proc entry too) is None.
    io = _fields(_read(f"{base}/io"))
    try:
        uid = int(_fields(status).get("Uid", "").split()[0])
        moved_ = int(io["read_bytes"]) + int(io["write_bytes"]) if io else None
    except (ValueError, IndexError, KeyError):
        return None
    if moved_ is None and not os.path.isdir(base):
        return None
    keep = kept_name(comm) or (session == str(pid) and terminal != "0") or editor_server(base, uid)
    return {"key": f"{pid}:{start}", "pid": int(pid), "uid": uid, "slice_uid": int(owner[1]), "comm": comm,
            "bytes": moved_, "keep": keep,
            "ended": rest[0] == "Z"}  # fmt: skip


def kept_name(comm):
    """Whether COMM is one of the programs a session stands on (NEVER: a name or a pattern)."""
    return any(fnmatch.fnmatchcase(comm, name) for name in NEVER)


def home_of(uid):
    """UID's home directory, or None where the account is not known."""
    try:
        return pwd.getpwuid(uid).pw_dir
    except KeyError:
        return None


def editor_server(base, uid):
    """Whether the process at BASE (/proc/<pid>) of UID is an editor's server: its
    executable, by the path its exe link gives, is an EDITOR_PROGRAM inside one of
    EDITOR_DIRS in UID's home. False where the link or the home cannot be read: judged
    as any other."""
    try:
        exe = os.readlink(os.path.join(base, "exe")).removesuffix(" (deleted)")  # replaced since it started
    except OSError:
        return False
    home = home_of(uid) if os.path.basename(exe) == EDITOR_PROGRAM else None
    if not home:
        return False
    roots = {os.path.join(h, d) for h in (home, os.path.realpath(home)) for d in EDITOR_DIRS}
    return any(exe.startswith(root + "/") for root in roots)


def devices(mount, sys_root="/sys"):
    """(the device of MOUNT's filesystem as a file's st_dev names it, the whole disk
    under it as a cgroup's io.stat does, "MAJ:MIN"), or None where MOUNT is on no block
    device of this host (an NFS mount: its I/O is no one process's here)."""
    try:
        disk = blockdev.whole_disk_of(mount, sys_root)
        return (os.stat(mount).st_dev, disk) if disk else None
    except OSError:
        return None


def has_file_on(proc_root, pid, device):
    """Whether PID works in a directory on DEVICE (st_dev) or has a file of it open now:
    where it can be reading and writing. False when its files cannot be read."""
    base = os.path.join(proc_root, str(pid))
    try:
        links = [os.path.join(base, "cwd")] + [os.path.join(base, "fd", n) for n in os.listdir(f"{base}/fd")]
    except OSError:
        return False
    for link in links:
        try:
            if os.stat(link).st_dev == device:
                return True
        except OSError:  # closed meanwhile, or not a file
            continue
    return False


def sample(uid, proc_root="/proc", device=None):
    """{key: {pid, comm, bytes, keep}}: UID's login processes now, with the bytes each
    had the storage layer read and write since it started (None where /proc/<pid>/io
    cannot be read); with DEVICE (a filesystem's st_dev) also "on", whether it holds a
    file there (has_file_on)."""
    out = {}
    for pid in os.listdir(proc_root):
        if not pid.isdigit():
            continue
        row = describe(proc_root, pid)
        if row and row["uid"] == uid == row["slice_uid"] and not row["ended"]:
            out[row["key"]] = {k: row[k] for k in ("pid", "comm", "bytes", "keep")}
            if device is not None:
                out[row["key"]]["on"] = has_file_on(proc_root, pid, device)
    return out


def named(now, slice_now, before):
    """[{key, pid, comm, part, measured}]: the processes of NOW (sample) that may be ended, each
    with its part of what the user's logins moved since BEFORE ({"bytes": {key: bytes},
    "slice": bytes}, the earlier sample's and slice_bytes), the largest first. Only a
    process on the mount counts (its "on"; every one where the sample did not look). The
    whole is the more of what those processes moved and what the slice did (SLICE_NOW:
    on the mount's disk, where the sample is of one), so I/O of processes that ended
    since is no one's; a process weighs at most what the slice moved, and where the
    slice moved nothing nobody is named. A process BEFORE does not know (started since)
    has no figure yet. measured: every figure behind the parts was read (the slice's now
    and BEFORE, and the bytes of every process on the mount now and BEFORE); where one
    was not, the parts are the processes' bytes alone and no process may be ended by
    them."""
    on = {key: p for key, p in now.items() if p.get("on", True)}
    measured = (slice_now is not None and before.get("slice") is not None
                and all(p["bytes"] is not None and before["bytes"].get(key, 0) is not None for key, p in on.items()))  # fmt: skip
    moved = None
    if slice_now is not None and before.get("slice") is not None:
        moved = slice_now - before["slice"]
        if moved <= 0:
            return []
    deltas = {key: p["bytes"] - before["bytes"][key] for key, p in on.items()
              if before["bytes"].get(key) is not None and p["bytes"] is not None}  # fmt: skip
    deltas = {key: d if moved is None else min(d, moved) for key, d in deltas.items() if d > 0}
    whole = sum(deltas.values())
    if moved is not None:
        whole = max(whole, moved)
    rows = [{"key": key, "pid": now[key]["pid"], "comm": now[key]["comm"], "part": d / whole, "measured": measured}
            for key, d in deltas.items() if not now[key]["keep"]]  # fmt: skip
    return sorted(rows, key=lambda r: (-r["part"], r["pid"]))


def remember(now, slice_now):
    """What a later named() needs of this sample: {"bytes": {key: bytes}, "slice"}."""
    return {"bytes": {key: p["bytes"] for key, p in now.items()}, "slice": slice_now}


def slice_bytes(uid, cgroup_root="/sys/fs/cgroup", disk=None):
    """The bytes UID's user slice read and wrote (io.stat rbytes, wbytes) on DISK
    ("MAJ:MIN"; on every disk without one), or None where it has no io.stat: what its
    processes' bytes are a part of. A disk the slice never touched is 0."""
    stat = _read(os.path.join(cgroup_root, "user.slice", f"user-{uid}.slice", "io.stat"))
    if stat is None:
        return None
    total = 0
    for line in stat.splitlines():
        words = line.split()
        if not words or (disk is not None and words[0] != disk):
            continue
        values = dict(pair.split("=", 1) for pair in words[1:] if "=" in pair)
        total += sum(int(values[k]) for k in ("rbytes", "wbytes") if values.get(k, "").isdigit())
    return total


def _gone(proc_root, pid, key):
    row = describe(proc_root, pid)
    return row is None or row["key"] != key or row["ended"]


def end(key, uid, proc_root="/proc", grace=GRACE, clock=time.monotonic, sleep=time.sleep):
    """End the login process KEY of UID: SIGTERM, then SIGKILL once GRACE seconds passed
    with it still there, then GRACE seconds more for it to go. Whether it is gone: a
    process in uninterruptible sleep (state D in proc(5): waiting on a disk, as when the
    I/O rule acts) takes no signal until that wait ends, so a sent SIGKILL is not an
    ended process. It is signalled only while it is still that process (its start time),
    that user's, a login process and none of the kept ones; OSError when it cannot be
    signalled."""
    pid = int(key.split(":")[0])
    try:
        fd = os.pidfd_open(pid)
    except ProcessLookupError:
        return True
    try:
        row = describe(proc_root, pid)
        if row is None or row["key"] != key or row["ended"]:
            return True  # ended, and the pid may be another's by now
        if row["uid"] != uid or row["slice_uid"] != uid or row["keep"]:
            raise PermissionError(f"process {pid} is not a login process of uid {uid} that may be ended")
        for sig in (signal.SIGTERM, signal.SIGKILL):
            signal.pidfd_send_signal(fd, sig)
            until = clock() + grace
            while not _gone(proc_root, pid, key):
                if clock() >= until:
                    break
                sleep(POLL)
            else:
                return True
        return False
    except ProcessLookupError:
        return True
    finally:
        os.close(fd)
