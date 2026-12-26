"""shares: a path that may be on another host's filesystem, without waiting for that host.

    at(path)                    -> {place, mount, fstype, network}: what PATH is on
    lands(path)                 -> where PATH leads, its links followed
    own(path)                   -> whether PATH is on a filesystem of this host's own
    answers(path, seconds)      -> whether what PATH is on answers in that time
    require(path, ...)          -> NoAnswer, naming the mount, where it does not

A stat, a realpath or an exists() below a hard NFS mount whose server is gone does not
return: a tool that asked one so held its timer until the unit's time ran out (hours for a
backup), and the destinations, rules and people after it with it. The kernel's mount table
says what a path is on, and a filesystem is asked whether it answers by a child with a time
of its own (path_placement, the one file the roles use too). So:

  a tool whose work is this host's own    asks own() or at() and leaves the share alone
  a tool whose work is on the share       calls require() before it touches it

Python 3.9 or newer, standard library only.
"""

import os

from . import path_placement
from .exits import NoAnswer
from .fstypes import SHARED_PROMQL
from .path_placement import ANSWER_SECONDS as SECONDS

NETWORK = path_placement.network_types(SHARED_PROMQL)


def table(text=None):
    """The mount table (TEXT, a test's), as path_placement reads it."""
    if text is None:
        with open(path_placement.MOUNTINFO, encoding="utf-8", errors="surrogateescape") as f:
            text = f.read()
    return path_placement.mounts(text)


def at(path, text=None):
    return path_placement.placement(os.fspath(path), table(text), NETWORK)


def lands(path, text=None):
    return at(path, text)["place"]


def own(path, text=None):
    found = at(path, text)
    return found["mount"] != "" and not found["network"]


def answers(path, seconds=SECONDS):
    found = at(path)
    return not found["network"] or not path_placement.silent([found["mount"]], seconds)


def require(*paths, seconds=SECONDS):
    """Each of PATHS answers, or NoAnswer says which mount does not: asked before the first
    look at a share, since nothing after it has a time of its own."""
    found = {path: at(path) for path in paths}
    silent = path_placement.silent({f["mount"] for f in found.values() if f["network"]}, seconds)
    if silent:
        raise NoAnswer(path_placement.said(silent, seconds))
