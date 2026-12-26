"""The host's record of what deepops installed (roles/component_record), as its writers share
it: reading and writing the file, what an item is, and a claim (what a writer that is no
component wrote). library/component_record.py does the rest, a component's own life.

The file is written whole and swapped in, so a reader never finds half of one.
"""

import json
import os
import re
import stat
import tempfile

from ansible.module_utils import fstypes, path_placement

KINDS = ("package", "unit", "container", "file", "dir", "tree", "mount", "edit")
PATHS = ("file", "dir", "tree", "mount", "edit")
# What a name of each kind is: a package (or a shell pattern of packages, as host_baseline
# takes them, with an architecture), a systemd unit (systemd.unit(5) names, escapes
# included), a container.
NAMES = {
    "package": re.compile(r"[A-Za-z0-9*?\[][A-Za-z0-9+._~:*?\[\]-]*"),
    "unit": re.compile(r"[A-Za-z0-9][A-Za-z0-9:_.\\@-]*"),  # a name without a suffix is a service
    "container": re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*"),
}


def malformed(item):
    """Why ITEM is no item a removal may act on, or "" (a pure function, for the tests).
    A path is absolute and normalised, never / itself; a name is its kind's shape. A
    record item that is neither (a template's text, a task result's repr) once made a
    component's real file an orphan, and the file was removed."""
    kind, sep, ident = str(item).partition(":")
    if not sep or kind not in KINDS:
        return f"not KIND:ID with KIND one of {', '.join(KINDS)}"
    if not ident or any(c in ident for c in "\n\r\t\0"):
        return "an empty name, or one with a control character"
    if kind in PATHS:
        if (
            not ident.startswith("/")
            or ident.startswith("//")
            or os.path.normpath(ident) != ident
            or ident == "/"
        ):
            return "not an absolute, normalised path below /"
        if kind == "tree" and ident.count("/") < 2:
            return "a tree directly below /"
        return ""
    return "" if NAMES[kind].fullmatch(ident) else f"not the name of a {kind}"


def silent_shares(items):
    """The mounts below which ITEMS name a file, a directory or a tree (a CUDA tree on the
    shared software prefix) and which do not answer: each is looked at from here on, and a
    look there would not return."""
    table = path_placement.mounts(path_placement.mount_text())
    network = path_placement.network_types(fstypes.SHARED_PROMQL)
    paths = {i.partition(":")[2] for i in items if i.startswith(("file:/", "dir:/", "tree:/"))}
    found = [path_placement.placement(path, table, network) for path in paths]
    return path_placement.silent({f["mount"] for f in found if f["network"]}, path_placement.ANSWER_SECONDS)


def said(silent):
    """The mounts of silent_shares, as a refusal says them."""
    return path_placement.said(silent, path_placement.ANSWER_SECONDS)


def a_directory(path):
    """Whether PATH is a directory on this host, its link not followed."""
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def load(path):
    try:
        with open(path) as f:
            data = json.load(f)
    except FileNotFoundError:
        data = {}
    except ValueError as e:  # cut short, or edited by hand
        raise ValueError(f"{path} is not JSON ({e}): mend it, or restore it from a backup") from None
    if not isinstance(data, dict):
        raise ValueError(f"{path} is not a component record: a mapping is expected")
    data.setdefault("components", {})
    data.setdefault("items", {})
    if (
        not isinstance(data["components"], dict)
        or not isinstance(data["items"], dict)
        or not all(
            isinstance(owners, list) and all(isinstance(o, str) for o in owners)
            for owners in data["items"].values()
        )
    ):
        raise ValueError(f"{path} is not a component record: components and items must be mappings")
    return data


def dump(record):
    """The record file's text: what is written and what a diff compares."""
    return json.dumps(record, indent=1, sort_keys=True) + "\n"


def write(path, record):
    """RECORD as PATH's new content."""
    os.makedirs(os.path.dirname(path), mode=0o755, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
    with os.fdopen(fd, "w") as f:
        f.write(dump(record))
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def bookkeeping(record):
    """RECORD without its source digests: what a change to the host is judged by (a new
    digest alone is bookkeeping, as roles/deploy_record's is, never a change)."""
    return {
        "components": {
            n: {k: v for k, v in e.items() if k != "source"} for n, e in record["components"].items()
        },
        "items": record["items"],
    }


def refused(data, name, items):
    """Why NAME's claim of ITEMS cannot go into the record DATA, or ""."""
    if name in data["components"]:
        return f"{name} is a component: it records its items with begin and present"
    bad = [f"{i!r} ({malformed(i)})" for i in items if malformed(i)]
    bad += [
        f"{i!r} (a directory on this host)" for i in items if i.startswith("file:") and a_directory(i[5:])
    ]
    return f"{name}: malformed items, nothing done: {'; '.join(bad)}" if bad else ""


def claimed(data, claims):
    """DATA with each of CLAIMS ({owner: its items}) exactly what its owner claims: an item it
    claimed before and no longer lists leaves its claim, and the record with its last owner."""
    owners = {item: set(names) for item, names in data["items"].items()}
    for name, items in claims.items():
        for item, names in owners.items():
            if item not in items:
                names.discard(name)
        for item in items:
            owners.setdefault(item, set()).add(name)
    return {**data, "items": {item: sorted(names) for item, names in sorted(owners.items()) if names}}
