"""Which filesystem a path is on, asked of the mount table and of the links on the way, never
of the path itself; and whether a share answers, asked for a bounded time. The one way both
are asked: by the roles, the last-resort proof and cluster_tools (shares.py). Python 3.9+,
standard library only.

Anything that looks at a path below a hard NFS mount whose server is gone waits for that
server: stat, [ -e ], os.path.realpath, and findmnt --target too, which walks up from the
path with a stat of each step (measured on util-linux 2.37 to 2.41, 2026-12-26: it never
came back, while findmnt --mountpoint and --kernel answered at once). So the mount table
is read as text, and a link is followed only where its own directory is this host's.

What has to read a share asks first whether it answers (silent): statfs(2) goes to the
server each time, where a stat may be told from the client's cache, and it is asked by a
process of its own that is left behind when the kernel does not let go of it.

Run on a host by plugins/action/path_filesystem.py (for roles), shipped in cluster_tools
(roles/cluster_tools_lib), and installed beside break-glass-check, which imports it
(roles/break_glass).

    python3 path_placement.py PATTERN SECONDS PATH...
        {"paths": {PATH: {place, mount, fstype, network}}, "silent": [mount, ...]} as JSON:
        where PATH leads, the mount that is on, its type, and whether PATTERN (the network
        types, as alternatives each matched whole: 'network' | fstype_patterns) names it. A
        PATH that does not exist is placed where it would be. silent: with SECONDS above 0,
        the network mounts among them that did not answer in that time.
"""

import json
import os
import re
import subprocess
import sys
import time

MOUNTINFO = "/proc/self/mountinfo"
# How long a share may take to answer one statfs: a busy server takes milliseconds, one that
# comes back from a restart some seconds.
ANSWER_SECONDS = 20


def mount_text(path=MOUNTINFO):
    """The mount table as the kernel wrote it: any byte a name may hold (a person names their
    own FUSE mount), and no carriage return taken for the end of a line."""
    with open(path, "rb") as f:
        return f.read().decode("utf-8", "surrogateescape")


def rows(text):
    """[(the fields before " - ", those after: type, source, options)] of a mountinfo TEXT.
    The kernel escapes space, tab, newline and backslash in a name and nothing else, so the
    lines end at a newline and the fields at a space alone: splitlines() and split() cut at
    a form feed or U+2028 in a name too, and the mount was not in the table, what is below
    it taken for this host's own disk."""
    out = []
    for line in text.split("\n"):
        left, sep, right = line.partition(" - ")
        fields = left.split(" ")
        if sep and len(fields) >= 6:
            out.append((fields, right.split(" ")))
    return out


def mounts(text):
    """[(mount point, type)] of a mountinfo TEXT, longest mount point first; of two on one
    point the last, which hides the other, first."""
    out = []
    for fields, after in rows(text):
        if after[0]:
            point = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4])
            out.append((point, after[0]))
    return sorted(reversed(out), key=lambda m: len(m[0]), reverse=True)


def mount_above(path, table):
    """The (mount point, type) of TABLE (mounts) that PATH is on, by its name alone;
    ("", "unknown") where none is. PATH is taken as it is written: lands() has worked out
    each ".." on this host's side, and one left below a share is walked by the kernel
    through that share, so /net/.. is on /net and waits for its server."""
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


def silent(points, seconds):
    """Which of the mount POINTS give no answer within SECONDS, sorted: all asked at once, so
    several dead ones cost the time of one. An error is no answer (a server that knows the
    mount no more). A child the kernel holds past SIGKILL is left: it ends once the
    filesystem answers or goes."""
    asked = {
        point: subprocess.Popen(
            ["stat", "-f", "--", point],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        for point in set(points)
    }  # fmt: skip
    end, out = time.monotonic() + seconds, []
    for point, child in asked.items():
        try:
            if child.wait(max(end - time.monotonic(), 0.01)):
                out.append(point)
        except subprocess.TimeoutExpired:
            child.kill()
            out.append(point)
            try:
                child.wait(0.5)
            except subprocess.TimeoutExpired:
                pass
    return sorted(out)


def said(points, seconds):
    """What a tool or a task says of the mount POINTS that were silent for SECONDS."""
    return f"{', '.join(points)}: no answer within {seconds:g} s; its file server is gone or unreachable"


def main(argv):
    table = mounts(mount_text())
    network, seconds = network_types(argv[0]), float(argv[1])
    paths = {path: placement(path, table, network) for path in argv[2:]}
    shares = {at["mount"] for at in paths.values() if at["network"]} if seconds > 0 else ()
    print(json.dumps({"paths": paths, "silent": silent(shares, seconds)}))


if __name__ == "__main__":
    main(sys.argv[1:])
