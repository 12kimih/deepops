"""Which filesystem a path is on, asked of the mount table and of the links on the way, never
of the path itself. Python 3.9+, standard library only.

Anything that looks at a path below a hard NFS mount whose server is gone waits for that
server: stat, [ -e ], os.path.realpath, and findmnt --target too, which walks up from the
path with a stat of each step (measured on util-linux 2.37 to 2.41, 2026-12-26: it never
came back, while findmnt --mountpoint and --kernel answered at once). So the mount table
is read as text, and a link is followed only where its own directory is this host's.

Run on a host by plugins/action/path_filesystem.py (for roles), and installed beside
break-glass-check, which imports it (roles/break_glass).

    python3 path_placement.py PATTERN PATH...
        {PATH: {place, mount, fstype, network}} as JSON: where PATH leads, the mount that is
        on, its type, and whether PATTERN (the network types, as alternatives each matched
        whole: 'network' | fstype_patterns) names it. A PATH that does not exist is placed
        where it would be.
"""

import json
import os
import re
import sys

MOUNTINFO = "/proc/self/mountinfo"


def mounts(text):
    """[(mount point, type)] of a mountinfo TEXT, longest mount point first; of two on one
    point the last, which hides the other, first."""
    out = []
    for line in text.splitlines():
        left, _, right = line.partition(" - ")
        fields, after = left.split(), right.split()
        if len(fields) >= 5 and after:  # a space or a tab in a name is an octal escape
            point = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4])
            out.append((point, after[0]))
    return sorted(reversed(out), key=lambda m: len(m[0]), reverse=True)


def mount_above(path, table):
    """The (mount point, type) of TABLE (mounts) that PATH is on, by its name alone;
    ("", "unknown") where none is."""
    path = os.path.normpath(path)
    for point, kind in table:
        if path == point or path.startswith(point.rstrip("/") + "/"):
            return point, kind
    return "", "unknown"


def fstype(path, table):
    return mount_above(path, table)[1]


def network_types(pattern):
    """PATTERN as one expression that matches a type whole."""
    return re.compile(f"(?:{pattern})")


def local(path, table, network):
    """Whether PATH lies on a filesystem of this host's own, and its type: none of
    NETWORK's types, and placed (an unknown one may be anything)."""
    kind = fstype(path, table)
    return network.fullmatch(kind) is None and kind != "unknown", kind


def lands(path, table, network, root=""):
    """Where PATH leads once each link on its way is followed (/home may be a link to
    another filesystem, and a home one of its own), read from the links alone and never
    past a mount of NETWORK's types. ROOT: the links are read under it (tests)."""
    todo, here, links = [p for p in path.split("/") if p], "/", 0
    while todo:
        name = todo.pop(0)
        if name in (".", ".."):
            here = os.path.dirname(here) if name == ".." else here
            continue
        here = os.path.join(here, name)
        if not local(here, table, network)[0] or links > 40:  # the kernel's own limit
            return os.path.join(here, *todo)
        try:
            link = os.readlink(root + here)
        except OSError:  # no link, or nothing there
            continue
        links += 1
        here = "/" if link.startswith("/") else os.path.dirname(here)
        todo = [p for p in link.split("/") if p] + todo
    return here


def placement(path, table, network, root=""):
    """{place, mount, fstype, network} of PATH, an absolute one."""
    if not path.startswith("/"):
        raise ValueError(f"{path!r} is not an absolute path")
    place = lands(path, table, network, root)
    point, kind = mount_above(place, table)
    return {"place": place, "mount": point, "fstype": kind, "network": network.fullmatch(kind) is not None}


def main(argv):
    with open(MOUNTINFO, encoding="utf-8", errors="surrogateescape") as f:
        table = mounts(f.read())
    network = network_types(argv[0])
    print(json.dumps({path: placement(path, table, network) for path in argv[1:]}))


if __name__ == "__main__":
    main(sys.argv[1:])
