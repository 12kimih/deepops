"""login_procs: a person's processes on this node outside Slurm jobs, how much storage
I/O each did, and ending one.

    sample(uid, proc_root)             -> {key: {pid, comm, bytes, keep}} of UID's login processes
    slice_bytes(uid, cgroup_root)      -> bytes the user's slice moved on every disk (io.stat)
    named(now, slice_now, before)      -> [{key, pid, comm, part}] each one's part since BEFORE
    remember(now, slice_now)           -> what the next named() takes as BEFORE
    end(key, uid, proc_root, ...)      -> SIGTERM, then SIGKILL after GRACE: whether it is gone

The I/O rule (cluster_tools.io_report) charges a person's logins by their user slice's
io.stat, per disk, and the kernel keeps nothing finer by disk: a session's scope has no
io.stat unless the io controller is delegated below the slice, and a process's
/proc/<pid>/io counts the bytes it had the storage layer read and write (read_bytes,
write_bytes) on every disk together. So which processes a login's I/O came from is an
estimate, by those bytes: right where a person's logins load one disk, as on a login node
whose homes are the measured export, and it names a process that loaded another local
disk beside it. A reaped child's bytes move into its parent's (the kernel adds them at
wait()), so a loop of short commands shows as the script that runs it.

A login process is one in the user's user-<uid>.slice (cgroup v2), in no Slurm job
(cluster_tools.job_cgroup), running as that user. A key is "pid:start time", so a reused
pid is another process. KEEP marks the ones never ended: the leader of a session on a
terminal (a login shell, a terminal multiplexer's pane: ending it ends the person's
session, and the bytes of the commands it ran are in its count) and the programs a
session stands on (NEVER, by the process's name: a closed pane's bytes move into the
multiplexer's server). Both can be put on by a person who means to (a command run as a
pane's own, a process renamed): the rule then still tells them, and names no process.
A session's leader without a terminal (setsid, a command over SSH) is ended like any
other. end() opens the process by
pidfd, checks it is still that process and that user's, and signals through the pidfd,
so nothing else can take the pid between the check and the signal. Python 3.9 or newer,
standard library only.
"""

import os
import re
import signal
import time

from . import job_cgroup

USER_SLICE = re.compile(r"/user\.slice/user-(\d+)\.slice(?:/|$)")
# The programs a login session stands on, by the kernel's name of the process (comm).
NEVER = frozenset(
    {"sshd", "sshd-session", "systemd", "(sd-pam)", "login", "tmux: server", "screen", "mosh-server"}
)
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
    io = _fields(_read(f"{base}/io"))
    try:
        moved_ = int(io.get("read_bytes", 0)) + int(io.get("write_bytes", 0))
        uid = int(_fields(status).get("Uid", "").split()[0])
    except (ValueError, IndexError):
        return None
    return {"key": f"{pid}:{start}", "pid": int(pid), "uid": uid, "slice_uid": int(owner[1]), "comm": comm,
            "bytes": moved_, "keep": comm in NEVER or (session == str(pid) and terminal != "0"),
            "ended": rest[0] == "Z"}  # fmt: skip


def sample(uid, proc_root="/proc"):
    """{key: {pid, comm, bytes, keep}}: UID's login processes now, with the bytes each
    had the storage layer read and write since it started."""
    out = {}
    for pid in os.listdir(proc_root):
        if not pid.isdigit():
            continue
        row = describe(proc_root, pid)
        if row and row["uid"] == uid == row["slice_uid"] and not row["ended"]:
            out[row["key"]] = {k: row[k] for k in ("pid", "comm", "bytes", "keep")}
    return out


def named(now, slice_now, before):
    """[{key, pid, comm, part}]: the processes of NOW (sample) that may be ended, each
    with its part of what the user's logins moved since BEFORE ({"bytes": {key: bytes},
    "slice": bytes}, the earlier sample's and slice_bytes), the largest first. The whole
    is the more of what all their processes moved and what their slice did (SLICE_NOW),
    so I/O of processes that ended since is no one's. A process BEFORE does not know
    (started since) has no figure yet."""
    deltas = {key: p["bytes"] - before["bytes"][key] for key, p in now.items() if key in before["bytes"]}
    whole = sum(d for d in deltas.values() if d > 0)
    if slice_now is not None and before.get("slice") is not None:
        whole = max(whole, slice_now - before["slice"])
    rows = [{"key": key, "pid": now[key]["pid"], "comm": now[key]["comm"], "part": d / whole}
            for key, d in deltas.items() if d > 0 and not now[key]["keep"]]  # fmt: skip
    return sorted(rows, key=lambda r: (-r["part"], r["pid"]))


def remember(now, slice_now):
    """What a later named() needs of this sample: {"bytes": {key: bytes}, "slice"}."""
    return {"bytes": {key: p["bytes"] for key, p in now.items()}, "slice": slice_now}


def slice_bytes(uid, cgroup_root="/sys/fs/cgroup"):
    """The bytes UID's user slice read and wrote on every disk (io.stat rbytes, wbytes),
    or None where it has none: what its processes' bytes are a part of."""
    stat = _read(os.path.join(cgroup_root, "user.slice", f"user-{uid}.slice", "io.stat"))
    if stat is None:
        return None
    total = 0
    for line in stat.splitlines():
        values = dict(pair.split("=", 1) for pair in line.split()[1:] if "=" in pair)
        total += sum(int(values[k]) for k in ("rbytes", "wbytes") if values.get(k, "").isdigit())
    return total


def end(key, uid, proc_root="/proc", grace=GRACE, clock=time.monotonic, sleep=time.sleep):
    """End the login process KEY of UID: SIGTERM, then SIGKILL once GRACE seconds passed
    with it still there. Whether it is gone. It is signalled only while it is still that
    process (its start time), that user's, a login process and none of the kept ones;
    OSError when it cannot be signalled."""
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
        signal.pidfd_send_signal(fd, signal.SIGTERM)
        until = clock() + grace
        while clock() < until:
            row = describe(proc_root, pid)
            if row is None or row["key"] != key or row["ended"]:
                return True
            sleep(POLL)
        signal.pidfd_send_signal(fd, signal.SIGKILL)
        return True
    except ProcessLookupError:
        return True
    finally:
        os.close(fd)
