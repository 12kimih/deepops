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

    read(path, default)          -> the document, or DEFAULT when absent or damaged (said); one
                                 that cannot be read raises, and a database that does not
                                 answer (StateError). HOLDING it, to write it after, a damaged
                                 file is set aside first (files.read_state)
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
and files.alone between processes, the database's too (one host runs the program at a
time, so the lock of that host holds; Galera has no lock across hosts).
The database is reached with the mariadb client as the process's own account
(unix_socket), each document as hex, so no text of it is ever SQL.
"""

import json
import os
import re
import sys
import threading
from contextlib import contextmanager

from . import mariadb
from .config import ConfigError
from .exits import NoAnswer
from .files import StillHeld, alone, read_state, write_atomic

_LOCKS = {}
_GUARD = threading.Lock()
_DB = {}
_IN_DB = set()
TABLE = "documents"
# How long a cycle waits for another's: longer than a round that asks every host.
WAIT = 600


class StateError(NoAnswer):
    """The database did not answer as it should (it is still starting, or down): the same
    call later may work, so never a config error (config.ConfigError)."""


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
        raise ConfigError(f"state database {db.get('database')!r} is no plain name")
    names = [_name(p) for p in paths]
    if len(set(names)) != len(names):
        raise ConfigError(f"two state documents share a file name: {sorted(paths)}")
    _DB.update(db)
    have = {row[0] for row in _sql(f"SELECT name FROM {TABLE}")}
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
    """The rows of STATEMENT in the state database (cluster_tools.mariadb)."""
    try:
        return mariadb.run(_DB["database"], _DB["socket"], statement)
    except mariadb.Error as e:
        raise StateError(f"state {e}") from None


def _get(name):
    """The document NAME holds in the database, or None."""
    rows = _sql(f"SELECT HEX(doc) FROM {TABLE} WHERE name = {mariadb.hexed(name)}")
    return json.loads(bytes.fromhex(rows[0][0]).decode()) if rows else None


def _put(name, data):
    _sql(
        f"REPLACE INTO {TABLE} (name, doc) VALUES ({mariadb.hexed(name)}, {mariadb.hexed(json.dumps(data))})"
    )


def read(path, default, holding=False):
    if _kept(path):
        # A database that does not answer raises: read as empty, a record of what was
        # posted or told would be done again.
        try:
            doc = _get(_name(path))
        except ValueError:
            return default
        return default if doc is None else doc
    doc = read_state(path, "cluster-bot", holding=holding)
    return default if doc is None else doc


def write(path, data, mode=0o600):
    if _kept(path):
        _put(_name(path), data)
        return
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, mode=0o700, exist_ok=True)
    write_atomic(path, json.dumps(data), mode)


@contextmanager
def locked(path, default, mode=0o600, *, partial=False, who="cluster-bot"):
    """The document at PATH (DEFAULT, a dict, when absent), held under the file's lock
    while the caller changes it in place, then written atomically. When the caller
    raises, nothing is written, unless PARTIAL: then what it changed so far is written
    and its error raised after, for a caller whose every change records an action already
    taken (a ban passed to a host), which a failure later in the round must not undo, nor
    a stop (any BaseException: cluster_bot.rounds Stopped, KeyboardInterrupt).
    files.StillHeld when another cycle has it for WAIT seconds; WHO is told to that one."""
    key = os.path.abspath(path)
    with _GUARD:
        lock = _LOCKS.setdefault(key, threading.RLock())
    if not lock.acquire(timeout=WAIT):
        raise StillHeld(path, WAIT, "another thread of this program")
    try:
        os.makedirs(os.path.dirname(key) or ".", mode=0o700, exist_ok=True)
        with alone(key, who, WAIT):
            doc = _current(path, default)
            try:
                yield doc
            except BaseException:
                if partial:
                    write(path, doc, mode)
                raise
            write(path, doc, mode)
    finally:
        lock.release()


def _current(path, default):
    """The document at PATH for locked(): DEFAULT when there is none; one that is no JSON
    object (damaged) is set aside as PATH.bad.<time> and said, never written over, so the
    held requests or records it holds can be read back; one that cannot be read raises."""
    doc = _get(_name(path)) if _kept(path) else read_state(path, "cluster-bot", holding=True)
    return default if doc is None else doc
