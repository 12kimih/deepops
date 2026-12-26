"""files: writing a file so a reader sees the old one or the new one, never half of it;
reading the state a program keeps so one that cannot be read is never taken for none and
written over (read_state, take_state); listing a directory so one that cannot be read is
never taken for an empty one (listed, matching); moving an entry out of a directory others write in
only if it is the one looked at (rename_seen), never over one somebody made meanwhile
(rename_new); and making a directory or a link for a person where they write, given to
them only as the one made (made_directory, made_link). Python 3.9 or newer, standard
library only.
"""

import ctypes
import errno
import fcntl
import fnmatch
import glob
import json
import os
import stat
import sys
import tempfile
import time
from contextlib import contextmanager

from . import dates, prom
from .exits import NoAnswer


def write_atomic(path, text, mode=0o644):
    """Replace PATH with TEXT: a temporary file in the same directory, fsync, rename,
    then fsync the directory, so the rename itself survives a power cut. An OSError names
    PATH, never the temporary file."""
    directory = os.path.dirname(os.path.abspath(path))
    try:
        fd, tmp = tempfile.mkstemp(prefix=f".{os.path.basename(path)}-", dir=directory)
    except OSError as e:
        raise OSError(e.errno, e.strerror, path) from None
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:  # whatever the locale
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException as e:
        os.unlink(tmp)
        if isinstance(e, OSError):
            raise OSError(e.errno, e.strerror, path) from None
        raise
    sync_directory(directory)


def sync_directory(path):
    """What was made in, renamed into or removed from the directory PATH is on its disk: a
    record that says so may be written now."""
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def held_open(path, dir_fd=None):
    """The lstat of PATH (an entry of any kind, never followed), which stays open meanwhile:
    a filesystem gives the inode of a removed file to the next one made, ext4 at once, so
    only of an entry held open do a device and an inode say that another is the same."""
    fd = os.open(path, os.O_PATH | os.O_NOFOLLOW, dir_fd=dir_fd)
    try:
        yield os.fstat(fd)
    finally:
        os.close(fd)


def same(st, seen):
    """Whether two stats are of one entry that is still its owner's. One of the two is of an
    entry held open (held_open)."""
    return (st.st_dev, st.st_ino, st.st_uid) == (seen.st_dev, seen.st_ino, seen.st_uid)


# renameat2(2): the directory of a path given alone, and its flag that replaces nothing.
# fchownat(2): the flag that takes the open descriptor itself for the entry.
_AT_FDCWD, _RENAME_NOREPLACE, _AT_EMPTY_PATH = -100, 1, 0x1000
_libc = ctypes.CDLL(None, use_errno=True)


def set_aside(path):
    """Move the damaged state file PATH to PATH.bad.<time>, never written over, so what it
    holds can be read back by a person; its new name. For the one that holds its lock, or a
    whole file another process has just put there would go instead."""
    aside = f"{path}.bad.{int(time.time())}"
    os.replace(path, aside)
    return aside


class Damaged(OSError):
    """The state file PATH is there and is not what a program wrote (WHY): it stays as it is and
    is refused until a person puts it back or, with nothing to put back, moves it away."""

    def __init__(self, path, why):
        what = f"{why}; left as it is, and refused until it is put back or, to begin without it, moved: mv {path} {path}.bad"
        super().__init__(errno.EBADMSG, what, path)


def read_state(path, who, then="starting afresh", holding=False, refuse=False):
    """The state a program keeps in PATH (a JSON object), or None where it has none: no file
    yet, or a damaged one (no JSON, or no object), which is said on stderr as WHO's, with what
    the run does THEN. A run that writes the file after is HOLDING it (its lock, or it is the
    only one that writes it): the damaged file is set aside first. One that is there and
    cannot be read (an I/O error, no permission) raises its OSError: taken for none, what it
    holds was written over by the next save. REFUSE: a damaged one raises too (Damaged), for a
    state that people would be told or billed by again without it."""
    try:
        with open(path) as f:
            state = json.load(f)
    except FileNotFoundError:
        return None
    except ValueError as e:
        why = f"not JSON ({e})"
    else:
        if isinstance(state, dict):
            return state
        why = "not a JSON object"
    if refuse:
        raise Damaged(path, why)
    damaged(path, who, why, then, holding)
    return None


def damaged(path, who, why, then, holding):
    """Say that the state file PATH of WHO is damaged (WHY) and what the run does THEN; the
    file set aside first by the one HOLDING it (read_state)."""
    aside = f"; set aside as {set_aside(path)}" if holding else ""
    print(f"{who}: {path}: {why}{aside}, {then}", file=sys.stderr)


def take_state(path, who, then):
    """read_state for the one holding PATH whose work goes on without it: (the state, {} for
    none; whether it may be written). One that cannot be read is said and stays as it is."""
    try:
        return read_state(path, who, then, holding=True) or {}, True
    except OSError as e:
        print(f"{who}: {path}: {e.strerror}; left as it is and not written, {then}", file=sys.stderr)
        return {}, False


def listed(directory, suffix):
    """The files of DIRECTORY that end in SUFFIX, sorted, none where there is no directory. One
    that cannot be read raises its OSError: Path.glob takes it for an empty one."""
    try:
        names = os.listdir(directory)
    except FileNotFoundError:
        return []
    return [os.path.join(directory, name) for name in sorted(names) if name.endswith(suffix)]


def matching(pattern):
    """The paths PATTERN (glob's) matches, sorted, none where there is no directory to look
    in. A directory it has to list and that cannot be read raises its OSError: glob.glob
    takes it for an empty one, and what is judged by its files is then found well."""
    if not glob.has_magic(pattern):
        return [pattern] if os.path.lexists(pattern) else []
    head, name = os.path.split(pattern)
    out = []
    for here in matching(head) if glob.has_magic(head) else [head]:
        if not glob.has_magic(name):
            out += [p for p in [os.path.join(here, name)] if os.path.lexists(p)]
            continue
        try:
            names = os.listdir(here or os.curdir)
        except (FileNotFoundError, NotADirectoryError):
            continue
        shown = names if name.startswith(".") else [n for n in names if not n.startswith(".")]
        out += [os.path.join(here, n) for n in fnmatch.filter(shown, name)]
    return sorted(out)


def rename_new(src, dst, src_dir_fd=None, dst_dir_fd=None):
    """Rename SRC to DST (each relative to its directory descriptor, when given), which must
    not be there: FileExistsError when it is. A plain rename replaces what somebody makes at
    DST between a look that finds nothing and the rename, and root's does so in a sticky
    directory too. Where the kernel, its C library or the filesystem has no such rename this
    is an OSError that says so: never a plain rename in its place."""
    here = [_AT_FDCWD if fd is None else fd for fd in (src_dir_fd, dst_dir_fd)]
    call = getattr(_libc, "renameat2", None)
    code = errno.ENOSYS
    if call is not None:
        if call(here[0], os.fsencode(src), here[1], os.fsencode(dst), _RENAME_NOREPLACE) == 0:
            return
        code = ctypes.get_errno()
    why = os.strerror(code)
    if code in (errno.ENOSYS, errno.EINVAL, errno.ENOTSUP):
        why = f"no rename here that replaces nothing ({why})"
    raise OSError(code, why, src, None, dst)


def rename_seen(src, dst, seen, src_dir_fd=None, dst_dir_fd=None):
    """Rename SRC to DST (each relative to its directory descriptor, when given) and keep
    the move only if what arrived is the entry SEEN, the stat of one held open since it was
    looked at (held_open): the same device, inode and owner. Whether it moved. DST must not
    be there (rename_new).

    Root that looks at an entry of a directory everyone writes in (sticky /tmp) and then
    renames it by name moves whatever has the name by then: its owner can remove it and
    another person's program make a new one of that name in between. Nothing renames by
    descriptor, so what arrived is looked at after the rename, and one that is not SEEN
    is renamed back at once. Where SRC is taken again by then it stays at DST, and the
    OSError says so: neither of the two entries is lost."""
    rename_new(src, dst, src_dir_fd, dst_dir_fd)
    st = os.stat(dst, dir_fd=dst_dir_fd, follow_symlinks=False)
    if same(st, seen):
        return True
    try:
        rename_new(dst, src, dst_dir_fd, src_dir_fd)
    except FileExistsError:
        why = "it changed hands while it was moved and stays where it went: its name is taken again"
        raise OSError(errno.EEXIST, why, src, None, dst) from None
    return False


def give(fd, uid, gid):
    """The entry open as FD, of any kind, UID's and GID's (-1 leaves one as it is): of a link
    itself too (held open with O_PATH), which no other call reaches but by its name."""
    whose = [ctypes.c_uint(n & 0xFFFFFFFF) for n in (uid, gid)]
    if _libc.fchownat(fd, b"", *whose, _AT_EMPTY_PATH) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def made_directory(name, uid, gid, mode=0o700, dir_fd=None):
    """A new directory NAME (relative to DIR_FD, when given) of UID's and GID's with MODE: its
    descriptor. FileExistsError when the name is taken.

    Who writes in the directory above can put another one in its place before it is open.
    So only what is open is given, and only while it is still this process' own account's
    with nothing in it, as it was made: a directory of anybody else's stays as it is, an
    empty one too, and the OSError says so."""
    os.mkdir(name, 0o700, dir_fd=dir_fd)
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
    try:
        if os.fstat(fd).st_uid != os.geteuid() or os.listdir(fd):
            raise OSError(errno.ESTALE, "another has the name of the directory just made", name)
        os.fchown(fd, uid, gid)
        os.fchmod(fd, mode)
    except BaseException:
        os.close(fd)
        raise
    return fd


def made_link(to, name, uid, gid, dir_fd=None):
    """A new link NAME (relative to DIR_FD, when given) to TO, of UID's and GID's. As for
    made_directory only what is held open is given, and only when it is the link as it was
    made: where its directory's owner put something else in its place by then, that stays
    as it is."""
    os.symlink(to, name, dir_fd=dir_fd)
    try:
        fd = os.open(name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
    except FileNotFoundError:
        return
    try:
        st = os.fstat(fd)
        if stat.S_ISLNK(st.st_mode) and st.st_uid == os.geteuid() and os.readlink("", dir_fd=fd) == to:
            give(fd, uid, gid)
    finally:
        os.close(fd)


def write_textfile(path, text, kept=""):
    """A node_exporter textfile: PATH, in node_exporter's textfile directory (a tmpfs,
    empty after a boot), and KEPT, its copy on disk, which roles/textfile_keep puts back
    into PATH at boot. Written whenever the metrics are, so a reboot after a daily run
    keeps that run's result (and its last success) instead of losing the series until
    the next run. Without KEPT, only PATH. Each is atomic; missing directories are made."""
    for target in (kept, path):
        if target:
            os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
            write_atomic(target, text)


def read_textfile(path, kept=""):
    """The metrics last written (write_textfile): PATH, else KEPT (after a boot, before
    the restore), else ""."""
    for source in (path, kept):
        if source and os.path.exists(source):
            with open(source) as f:
                return f.read()
    return ""


def count_in_textfile(path, add=None, put=None, first=None, drop=()):
    """Add ADD ({prom.key: number}) to the counters in the textfile PATH and set PUT
    ({prom.key: value}) and FIRST where PATH has none yet, take out each key of DROP
    (returned: those that were there), the rest kept: read back with prom.parse, written with
    write_atomic, under a lock beside it (PATH.lock), so the runs of one producer never
    lose each other's counts. Counters start again from 0 after the file is gone (a
    reboot of a tmpfs, a component removed), which Prometheus' rate and increase allow.
    StillHeld when another run has it for COUNT_WAIT seconds: a count is written in no time,
    and what it counts is not to wait for it."""
    with _locked(path + ".lock", path, "count", COUNT_WAIT) as holder:
        if holder:
            raise StillHeld(path, COUNT_WAIT, holder)
        values = prom.parse(read_textfile(path))
        for k, n in (add or {}).items():
            values[k] = _number(values.get(k, 0)) + n
        values.update(put or {})
        values = {**(first or {}), **values}
        dropped = [k for k in drop if values.pop(k, None) is not None]
        write_atomic(path, prom.render(values))
        return dropped


# How long a count waits for another run's.
COUNT_WAIT = 10


class StillHeld(NoAnswer, OSError):
    """Another process had the lock of PATH for all of WAIT seconds; HOLDER is what it says of
    itself. An OSError too: whoever goes on without a file it cannot write goes on here."""

    def __init__(self, path, wait, holder):
        super().__init__(f"{path} is still held after {wait} s by {holder}")

    __str__ = Exception.__str__


def taken(lock, wait):
    """Whether the lock of the open file LOCK is this process' alone now, asked for WAIT
    seconds at most."""
    until, pause = time.monotonic() + wait, 0.001  # most are held for no longer
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if time.monotonic() >= until:
                return False
        time.sleep(pause)
        pause = min(2 * pause, 0.2)


def _lock_file(lock_path, path):
    """The lock file LOCK_PATH of PATH open, made where missing, mode 0600. Whoever can open a
    file can hold its lock, reading being enough, so one that others may read is closed to
    them; and one root made is given to the account whose PATH is, or that account's own
    runs could not open it: the directory's owner, and where several accounts write in it
    (the textfiles of the producers that are not root) the owner of PATH itself."""
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        st, me = os.fstat(fd), os.geteuid()
        owner = os.stat(os.path.dirname(os.path.abspath(path)))
        if owner.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            owner = os.stat(path) if os.path.exists(path) else st
        if me == 0 and st.st_uid != owner.st_uid:
            os.fchown(fd, owner.st_uid, owner.st_gid)
        if me in (0, st.st_uid) and stat.S_IMODE(st.st_mode) != 0o600:
            os.fchmod(fd, 0o600)
    except BaseException:
        os.close(fd)
        raise
    return fd


@contextmanager
def _locked(lock_path, path, who, wait):
    """held() with the lock file LOCK_PATH, in a directory that is there."""
    with open(_lock_file(lock_path, path), "r+") as lock:
        if not taken(lock, wait):
            yield lock.read().strip() or "another process"
            return
        lock.truncate(0)
        since = dates.minute(time.time())
        lock.write(f"`{who}`, PID {os.getpid()}, since {since}")
        lock.flush()
        yield ""


@contextmanager
def held(path, who, wait):
    """PATH (a state file) held by this process alone while the block runs: an exclusive
    flock on PATH.lock, made beside it (_lock_file, with its directory). Yields "" once
    held, or the holder's own words when another process still has it after WAIT
    seconds: nobody waits without an end. The holder's words (WHO, the PID, since when) are
    written into the lock file. The lock goes with the process, however it ends. A
    state read, changed and written back under it never loses another process's
    change: every writer of a state file takes it around its load, act and save."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with _locked(path + ".lock", path, who, wait) as holder:
        yield holder


@contextmanager
def alone(path, who, wait, lock_path=None):
    """held(), for whoever can do nothing without it: StillHeld where another process has PATH
    for WAIT seconds. LOCK_PATH: the lock file, where it is not PATH.lock."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with _locked(lock_path or path + ".lock", path, who, wait) as holder:
        if holder:
            raise StillHeld(path, wait, holder)
        yield


def _number(value):
    n = float(value)
    return int(n) if n.is_integer() else n
