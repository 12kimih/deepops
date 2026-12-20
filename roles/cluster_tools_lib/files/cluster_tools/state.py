"""The state of a program that runs on one host at a time (the cluster bot's held
requests, reminders sent, people's choices): small JSON documents read whole and replaced
atomically, so a crash mid-write leaves the previous one, never half of it.

    configure(db)                once at the start: with DB ({"database", "socket",
                                 "documents": [path, ...]}), those documents live in that
                                 MariaDB database (table
                                 documents, a row each, named by its file name), so a host
                                 that takes the program over (roles/galera: every failover
                                 host holds a copy) finds them; each one's file the database
                                 lacks is moved in first. Any other path, or without DB,
                                 is its file.

    read(path, default)          -> the document, or DEFAULT when absent or unreadable (a
                                 database that does not answer raises StateError)
    write(path, data, mode=0o600)   its directory is made (0700) when missing
    with locked(path, default, mode) as doc:   change DOC (a dict) in place; written at
                                 the end, under one lock for the whole read, change, write
                                 (a damaged file is set aside first, never written over)
    with locked(path, default, partial=True) as doc:   also written when the caller raises
                                 or is stopped, then that raised: a round whose changes record
                                 what it already did on other hosts

The bot's handlers run on threads (slack_bolt), and a second process may run beside it:
two read-change-write cycles that interleave lose one (a request approved twice is
applied twice). Every cycle goes through locked(): a lock per file within the process
and an flock on <path>.lock between processes, the database's too (one host runs the
program at a time, so the lock of that host holds; Galera has no lock across hosts).
The database is reached with the mariadb client as the process's own account
(unix_socket), each document as hex, so no text of it is ever SQL.
"""

import fcntl
import json
import os
import re
import sys
import tempfile
import threading
import time
from contextlib import contextmanager, suppress

from . import proc

_LOCKS = {}
_GUARD = threading.Lock()
_DB = {}
_IN_DB = set()
DB_TIMEOUT = 30
TABLE = "documents"


class StateError(Exception):
    """The database did not answer as it should."""


def configure(db):
    """Keep DB's documents in its database ({"database", "socket", "documents"}), every
    path in its file without one (None or {}). Each document the database lacks whose
    file exists is moved in."""
    _DB.clear()
    _IN_DB.clear()
    if not db:
        return
    paths = list(db.get("documents") or ())
    if not re.fullmatch(r"[A-Za-z0-9_]+", db.get("database", "")):
        raise StateError(f"state database {db.get('database')!r} is no plain name")
    names = [_name(p) for p in paths]
    if len(set(names)) != len(names):
        raise StateError(f"two state documents share a file name: {sorted(paths)}")
    _DB.update(db)
    have = set(_sql(f"SELECT name FROM {TABLE}").splitlines())
    for path in paths:
        name = _name(path)
        if name in have:
            continue
        try:
            with open(path) as f:
                doc = json.load(f)
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as e:
            print(f"state: {path} not moved into the database: {e}", file=sys.stderr)
            continue
        _put(name, doc)
    _IN_DB.update(os.path.abspath(p) for p in paths)


def _name(path):
    return os.path.basename(path)


def _kept(path):
    """Whether PATH's document is the database's."""
    return bool(_DB) and os.path.abspath(path) in _IN_DB


def _sql(statement):
    argv = ["mariadb", "--batch", "--skip-column-names", f"--socket={_DB['socket']}", _DB["database"],
            "-e", statement]  # fmt: skip
    try:
        return proc.run(argv, timeout=DB_TIMEOUT, capture_output=True, text=True).stdout
    except (proc.CalledProcessError, proc.TimeoutExpired, OSError) as e:
        raise StateError(f"state database {_DB['database']}: {getattr(e, 'stderr', '') or e}") from None


def _hex(text):
    return text.encode().hex()


def _get(name):
    """The document NAME holds in the database, or None."""
    out = _sql(f"SELECT HEX(doc) FROM {TABLE} WHERE name = UNHEX('{_hex(name)}')").strip()
    return json.loads(bytes.fromhex(out).decode()) if out else None


def _put(name, data):
    _sql(
        f"REPLACE INTO {TABLE} (name, doc) VALUES (UNHEX('{_hex(name)}'), UNHEX('{_hex(json.dumps(data))}'))"
    )


def read(path, default):
    if _kept(path):
        # A database that does not answer raises: read as empty, a record of what was
        # posted or told would be done again.
        try:
            doc = _get(_name(path))
        except ValueError:
            return default
        return default if doc is None else doc
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write(path, data, mode=0o600):
    if _kept(path):
        _put(_name(path), data)
        return
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".", suffix=".tmp")  # 0600 from the start
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        with suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


@contextmanager
def locked(path, default, mode=0o600, *, partial=False):
    """The document at PATH (DEFAULT, a dict, when absent), held under the file's lock
    while the caller changes it in place, then written atomically. When the caller
    raises, nothing is written, unless PARTIAL: then what it changed so far is written
    and its error raised after, for a caller whose every change records an action already
    taken (a ban passed to a host), which a failure later in the round must not undo, nor
    a stop (any BaseException: cluster_bot.rounds Stopped, KeyboardInterrupt)."""
    key = os.path.abspath(path)
    with _GUARD:
        lock = _LOCKS.setdefault(key, threading.RLock())
    with lock:
        os.makedirs(os.path.dirname(key) or ".", mode=0o700, exist_ok=True)
        with open(f"{key}.lock", "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            doc = _current(path, default)
            try:
                yield doc
            except BaseException:
                if partial:
                    write(path, doc, mode)
                raise
            write(path, doc, mode)


def _current(path, default):
    """The document at PATH for locked(): DEFAULT when there is none; one that is no JSON
    object (damaged) is set aside as PATH.bad.<time> and said, never written over, so the
    held requests or records it holds can be read back; one that cannot be read raises."""
    if _kept(path):
        doc = _get(_name(path))
        return default if doc is None else doc
    try:
        with open(path) as f:
            doc = json.load(f)
    except FileNotFoundError:
        return default
    except ValueError as e:
        doc, why = None, f"not JSON ({e})"
    else:
        why = "not a JSON object"
    if isinstance(doc, dict):
        return doc
    aside = f"{path}.bad.{int(time.time())}"
    os.replace(path, aside)
    print(f"cluster-bot: {path}: {why}; set aside as {aside}, starting afresh", file=sys.stderr)
    return default
