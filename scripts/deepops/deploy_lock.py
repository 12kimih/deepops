"""The deploy locks, standard library only. plugins/callback/run_lock.py holds, for a
run's whole life, the checkouts lock shared (every ansible-playbook run, previews too)
and, for a run that changes hosts, its inventory's lock exclusive.
scripts/deepops/sync.py holds the checkouts lock exclusive while it moves the shared
checkouts, so no run reads them while they move and none starts meanwhile. It is one
file every run uses, so a run against an inventory no run used before is held back too
(the per-inventory files only exist once a run made them; sync.py reads them only to
name who is running).

Scope: the locks of one operator (one home). A run under another account, or under
sudo with another HOME, holds its own and is not seen.

An flock, released by the kernel when its process ends however it ends, in the
operator's own ~/.cache/deepops/run-locks (0700): in a directory others can write, any
user could hold one and stop every deploy."""

import fcntl
import glob
import hashlib
import os

LOCKS = os.path.expanduser("~/.cache/deepops/run-locks")
# Not *.lock: hold_all's glob takes the per-inventory locks only.
CHECKOUTS = "checkouts.flock"


def lock_path(inventory, base=LOCKS):
    """The lock of a set of inventory sources (paths or host lists), the same for every
    spelling of the same paths."""
    sources = sorted(os.path.realpath(s) if os.path.exists(s) else s for s in inventory or ())
    digest = hashlib.sha256("\0".join(sources).encode()).hexdigest()[:16]
    return os.path.join(base, f"{digest}.lock")


def acquire(path, holder, shared=False):
    """The open lock, or the text of the run holding it. A shared lock (holder None)
    leaves the file's text alone: many hold it at once, and only an exclusive holder
    says who it is."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
    except BlockingIOError:
        with open(fd, closefd=True) as held:
            return None, held.read().strip() or "a run that did not say who it is"
    if not shared:
        os.ftruncate(fd, 0)
        os.pwrite(fd, holder.encode(), 0)
    return fd, None


def checkouts_path(base=None):
    return os.path.join(base or LOCKS, CHECKOUTS)


def share_checkouts(base=None):
    """The checkouts lock held shared (a run reads the checkouts), or the text of the
    sync moving them."""
    return acquire(checkouts_path(base), None, shared=True)


def hold_checkouts(holder, base=None):
    """The checkouts lock held exclusive (nothing reads them), or None while a run
    holds it shared (the file's text then is not theirs: hold_all names the runs)."""
    fd, _ = acquire(checkouts_path(base), holder)
    return fd


def hold_all(holder, base=None):
    """Every deploy lock there is, held (their open descriptors), or the runs holding
    some (their texts); a caller holding none of them releases what it got."""
    held, busy = [], []
    for path in sorted(glob.glob(os.path.join(base or LOCKS, "*.lock"))):
        fd, by = acquire(path, holder)
        if fd is None:
            busy.append(by)
        else:
            held.append(fd)
    return held, busy
