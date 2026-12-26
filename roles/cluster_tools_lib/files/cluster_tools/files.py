"""files: writing a file so a reader sees the old one or the new one, never half of it;
and moving an entry out of a directory others write in only if it is the one looked at
(rename_seen), never over one somebody made meanwhile (rename_new). Python 3.9 or newer,
standard library only.
"""

import ctypes
import errno
import fcntl
import os
import tempfile
import time
from contextlib import contextmanager

from . import dates, prom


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
    dfd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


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


# renameat2(2): the directory of a path given alone, and its flag that replaces nothing.
_AT_FDCWD, _RENAME_NOREPLACE = -100, 1
_libc = ctypes.CDLL(None, use_errno=True)


def set_aside(path):
    """Move the damaged state file PATH to PATH.bad.<time>, never written over, so what it
    holds can be read back by a person; its new name. For the one that holds its lock, or a
    whole file another process has just put there would go instead."""
    aside = f"{path}.bad.{int(time.time())}"
    os.replace(path, aside)
    return aside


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
    if (st.st_dev, st.st_ino, st.st_uid) == (seen.st_dev, seen.st_ino, seen.st_uid):
        return True
    try:
        rename_new(dst, src, dst_dir_fd, src_dir_fd)
    except FileExistsError:
        why = "it changed hands while it was moved and stays where it went: its name is taken again"
        raise OSError(errno.EEXIST, why, src, None, dst) from None
    return False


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
    reboot of a tmpfs, a component removed), which Prometheus' rate and increase allow."""
    with open(path + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        values = prom.parse(read_textfile(path))
        for k, n in (add or {}).items():
            values[k] = _number(values.get(k, 0)) + n
        values.update(put or {})
        values = {**(first or {}), **values}
        dropped = [k for k in drop if values.pop(k, None) is not None]
        write_atomic(path, prom.render(values))
        return dropped


@contextmanager
def held(path, who, wait=None):
    """PATH (a state file) held by this process alone while the block runs: an exclusive
    flock on PATH.lock, made beside it (mode 0600, with its directory). Yields "" once
    held, or the holder's own words when another process still has it after WAIT
    seconds (None: as long as it takes). The holder's words (WHO, the PID, since when) are
    written into the lock file. The lock goes with the process, however it ends. A
    state read, changed and written back under it never loses another process's
    change: every writer of a state file takes it around its load, act and save."""
    lock_path = path + ".lock"
    os.makedirs(os.path.dirname(os.path.abspath(lock_path)), exist_ok=True)
    with open(os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600), "r+") as lock:
        if wait is None:
            fcntl.flock(lock, fcntl.LOCK_EX)
        else:
            deadline = time.monotonic() + wait
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        yield lock.read().strip() or "another process"
                        return
                    time.sleep(0.2)
        lock.truncate(0)
        since = dates.minute(time.time())
        lock.write(f"`{who}`, PID {os.getpid()}, since {since}")
        lock.flush()
        yield ""


def _number(value):
    n = float(value)
    return int(n) if n.is_integer() else n
