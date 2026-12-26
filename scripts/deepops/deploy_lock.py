"""The deploy locks, standard library only. plugins/callback/run_lock.py holds them for a
run's whole life; scripts/deepops/sync.py holds the checkouts locks exclusive while it
moves the shared checkouts, so no run reads them while they move and none starts
meanwhile.

Two kinds: a deploy's lock is the cluster's, across accounts and clones; a checkouts
lock is the clone's, so only the runs that read a clone hold its sync back (a test
play run from a commit hook's copy of the tree never meets the shared checkout's).

Two places:
- SHARED (/run/deepops-locks), every administrator's on this host: root's, its group
  the administrators' (roles/deploy_lock lays it down, mode 3770). It holds a lock per
  cluster (the system ID the inventory declares, cluster_info.name), taken exclusive by
  a run that changes hosts, whatever account or clone it runs from, and a lock per
  checkout a run reads, which sync.py takes exclusive.
- LOCKS (~/.cache/deepops/run-locks, 0700), one account's: a lock per inventory (its
  paths), and a lock per checkout a run of the account reads. It is the whole of the
  locking where SHARED is missing (a fresh machine) or this account cannot use it.
DEEPOPS_RUN_LOCKS and DEEPOPS_SHARED_LOCKS put them elsewhere: scripts/check.sh puts
both in its own scratch, so the plays its tests run never touch an operator's locks.

flock(2): "A shared or exclusive lock can be placed on a file regardless of the mode in
which the file was opened." Whoever can open a lock file can hold it and stop every
deploy, so neither directory lets anyone else in (no bits for others). The kernel
releases a lock when its process ends however it ends: there are no pid files, a dead
holder never blocks. Only on a local filesystem: /run is tmpfs (flock(2) on NFS: "in
order to place an exclusive lock, the file must be opened for writing")."""

import datetime
import fcntl
import hashlib
import os
import pwd
import re
import stat
import time

LOCKS = os.environ.get("DEEPOPS_RUN_LOCKS") or os.path.expanduser("~/.cache/deepops/run-locks")
# roles/deploy_lock's deploy_lock_dir (a test keeps the two equal). DEEPOPS_SHARED_LOCKS
# points it elsewhere (tests): a directory given so may be the caller's own.
SYSTEM_SHARED = "/run/deepops-locks"
# Where deploy_runs.py notes the runs that did not end well: roles/deploy_lock's
# deploy_lock_runs_dir, the same administrators'.
SYSTEM_RUNS = "/var/lib/deepops/deploy-runs"
SHARED = os.environ.get("DEEPOPS_SHARED_LOCKS", SYSTEM_SHARED)
SYSTEM_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


def shared_dir(path=None):
    """(the shared directory, None) when this account can use it, else (None, why not). PATH:
    another one of the administrators' (deploy_runs.py's notes), held to the same."""
    path = path or SHARED
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None, f"{path} does not exist (roles/deploy_lock makes it: playbooks/utilities/ara-server.yml)"
    owners = {0} if path in (SYSTEM_SHARED, SYSTEM_RUNS) else {0, os.getuid()}
    if not stat.S_ISDIR(st.st_mode) or st.st_uid not in owners:
        return None, f"{path} is not a directory owned by root"
    if st.st_mode & 0o007:
        return None, f"{path} lets every account in (mode {stat.S_IMODE(st.st_mode):04o})"
    if not os.access(path, os.R_OK | os.W_OK | os.X_OK):
        return None, f"this account cannot write {path} (it is not in the directory's group)"
    return path, None


def lock_path(inventory, base=None):
    """The lock of a set of inventory sources (paths or host lists), the same for every
    spelling of the same paths."""
    sources = sorted(os.path.realpath(s) if os.path.exists(s) else s for s in inventory or ())
    return os.path.join(base or LOCKS, f"{_digest(chr(0).join(sources))}.lock")


def cluster_path(system_id, base):
    """The lock of one cluster, named by its system ID."""
    name = system_id if SYSTEM_ID.fullmatch(system_id) else _digest(system_id)
    return os.path.join(base, f"cluster-{name}.lock")


def checkout_of(path):
    """The git checkout (its top directory, real path) that holds PATH, or None."""
    here = os.path.realpath(path)
    here = here if os.path.isdir(here) else os.path.dirname(here)
    while True:
        if os.path.exists(os.path.join(here, ".git")):
            return here
        parent = os.path.dirname(here)
        if parent == here:
            return None
        here = parent


def checkout_path(checkout, base):
    """The lock of one checkout (its real path) in BASE. Not *.lock: the per-inventory
    locks are the *.lock files."""
    return os.path.join(base, f"checkout-{_digest(os.path.realpath(checkout))}.flock")


def _digest(text):
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _open(path):
    """An open lock file. Never O_CREAT on a file that exists: with fs.protected_regular
    2 the kernel refuses that on another account's file in a group-writable sticky
    directory. Never through a link. A file this account cannot write is opened read
    only: flock needs no more, and the holder's text is then not written."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    while True:
        try:
            return os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
        except PermissionError:
            return os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except FileNotFoundError:
            pass
        try:
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        except FileExistsError:
            continue  # another run made it meanwhile
        # The directory's group (setgid: the administrators) opens it too; the umask
        # may have taken that away.
        group = os.stat(os.path.dirname(path)).st_mode & 0o070
        os.fchmod(fd, 0o660 if group else 0o600)
        return fd


def acquire(path, holder, shared=False):
    """The open lock, or the text of the run holding it. A shared lock (holder None)
    leaves the file's text alone: many hold it at once, and only an exclusive holder
    says who it is (holders() names the others)."""
    fd = _open(path)
    try:
        fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
    except BlockingIOError:
        with open(fd, closefd=True) as held:
            text = held.read().strip()
        return None, text or "; ".join(holders(path)) or "a run that did not say who it is"
    if not shared:
        try:
            os.ftruncate(fd, 0)
            os.pwrite(fd, holder.encode(), 0)
        except OSError:
            pass  # opened read only: held, unnamed
    return fd, None


def await_lock(path, holder, wait=0, say=print, every=5):
    """acquire() exclusive, trying again for WAIT seconds while another run holds it, said
    once: (the open lock, None), or (None, the text of the run still holding it)."""
    until, told = time.monotonic() + wait, False
    while True:
        fd, held_by = acquire(path, holder)
        if held_by is None or time.monotonic() >= until:
            return fd, held_by
        if not told:
            say(f"waiting for another run to end ({held_by})")
            told = True
        time.sleep(min(every, max(0, until - time.monotonic())))


def holders(path, locks="/proc/locks"):
    """Who holds PATH's lock, from the kernel's table of locks (proc(5) /proc/locks: the
    pid that took it, then the device as hex major:minor and the inode): account and
    command line, or the pid alone where /proc does not show its process."""
    try:
        st = os.stat(path)
        with open(locks) as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    found = []
    for line in lines:
        fields = line.split()
        if len(fields) < 6 or "->" in fields or fields[1] != "FLOCK":
            continue  # a waiter, or not an flock
        try:
            major, minor, inode = fields[5].split(":")
            key = (int(major, 16), int(minor, 16), int(inode))
        except ValueError:
            continue
        if key == (os.major(st.st_dev), os.minor(st.st_dev), st.st_ino):
            found.append(_process(fields[4]))
    return found


def _process(pid):
    try:
        uid = os.stat(f"/proc/{pid}").st_uid
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            command = f.read().replace(b"\0", b" ").decode(errors="replace").strip()
    except OSError:
        return f"pid {pid}"
    try:
        account = pwd.getpwuid(uid).pw_name
    except KeyError:
        account = str(uid)
    return f"{account}, pid {pid}: {command}" if command else f"{account}, pid {pid}"


def _checkouts(checkouts, base, shared_base, take):
    """TAKE on each of CHECKOUTS' locks, the account's and, where the shared directory is
    usable, the shared one: the open locks, or (all released) why some could not be."""
    paths = sorted({checkout_path(c, base or LOCKS) for c in checkouts})
    shared, _ = shared_dir(shared_base)
    if shared:
        paths += sorted({checkout_path(c, shared) for c in checkouts})
    held, busy = [], []
    for path in paths:
        fd, by = take(path)
        if fd is None:
            busy.append(by)
        else:
            held.append(fd)
    if busy:
        for fd in held:
            os.close(fd)
        return [], busy
    return held, []


def since():
    """The holder text's start: "since <ISO time>", which held_for() reads back."""
    return "since " + datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def held_for(text, now=None):
    """TEXT (a holder's) with how long it has held, from its "since <ISO time>"."""
    m = re.search(r"since (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:[+-]\d\d:\d\d|Z))", text)
    try:
        start = datetime.datetime.fromisoformat(m.group(1)) if m else None
    except ValueError:
        start = None
    if start is None:
        return text
    now = now or datetime.datetime.now().astimezone()
    return f"{text}; held for {int((now - start).total_seconds())} s"


def share_checkouts(checkouts=(), base=None, shared_base=None, wait=0, say=None):
    """The checkouts locks held shared (a run reads the checkouts), or the texts of the
    sync moving them. A sync is short by design: WAIT seconds it is waited for, said once
    through SAY, before its texts are returned."""
    deadline = time.monotonic() + wait
    while True:
        held, moving = _checkouts(checkouts, base, shared_base, lambda p: acquire(p, None, shared=True))
        if not moving or time.monotonic() >= deadline:
            return held, [held_for(m) for m in moving]
        if say:
            say(
                f"waiting up to {wait} s for the checkouts to finish moving ({'; '.join(map(held_for, moving))})"
            )
            say = None
        time.sleep(1)


def share_held(fds):
    """The exclusive locks FDS held shared from now on: runs may start, another sync
    may not move the checkouts (flock(2): a lock on a file already locked is converted;
    the conversion is not atomic, so a sync waiting may move them in between)."""
    for fd in fds:
        fcntl.flock(fd, fcntl.LOCK_SH)


def hold_checkouts(holder, checkouts=(), base=None, shared_base=None):
    """The checkouts locks held exclusive (nothing reads them), or who reads them: the
    runs of every account holding them shared."""

    def take(path):
        fd, _ = acquire(path, holder)
        return (fd, None) if fd is not None else (None, "; ".join(holders(path)) or "a run")

    return _checkouts(checkouts, base, shared_base, take)
