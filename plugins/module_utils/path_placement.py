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
import stat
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


def _names(path):
    """The names on the way of PATH. A "." is none: left in what remains below a share, it hid
    that another is mounted there ("/net/./x" was taken for /net's, not for /net/x's)."""
    return [name for name in path.split("/") if name not in ("", ".")]


def lands(path, table, network, root=""):
    """Where PATH leads once each link on its way is followed (/home may be a link to
    another filesystem, and a home one of its own), read from the links alone and never
    past a mount of NETWORK's types. ROOT: the links are read under it (tests)."""
    todo, here, links = _names(path), "/", 0
    while todo:
        name = todo.pop(0)
        if name == "..":
            here = os.path.dirname(here)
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
        todo = _names(link) + todo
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


def below(top, table, network):
    """The mounts of NETWORK's types under TOP, as paths under TOP itself where that leads
    elsewhere: what a walk of TOP leaves out unasked, since even the lstat() that would say
    it is another filesystem waits for its file server."""
    place = lands(top, table, network).rstrip("/") + "/"
    return {
        os.path.join(top, point[len(place) :])
        for point, kind in table
        if point.startswith(place) and network.fullmatch(kind)
    }


class Silent(TimeoutError):
    """A look at a path that leads to a share that gives no answer."""


class Look:
    """What a path leads to, every link on the way followed, at no risk of waiting for a file
    server that is gone: os.path.isdir, isfile and exists (and an open) of a link into such a
    share do not return, however its own directory was asked before. Where it leads is told by
    the mount table, the share there is asked for an answer, once in a Look, and what is at
    the path by a process that is left behind if the server goes just then. NETWORK as
    elsewhere here; SECONDS for a share."""

    def __init__(self, network, seconds=ANSWER_SECONDS, text=None):
        self.table = mounts(mount_text() if text is None else text)
        self.network, self.seconds, self.asked = network, seconds, {}

    def at(self, path):
        return placement(os.fspath(path), self.table, self.network)

    def silent(self, path):
        """The share PATH leads to where that gives no answer, else "": what is there is not
        known then, which is not that nothing is."""
        at = self.at(path)
        if not at["network"]:
            return ""
        if at["mount"] not in self.asked:
            self.asked[at["mount"]] = bool(silent([at["mount"]], self.seconds))
        return at["mount"] if self.asked[at["mount"]] else ""

    def mode(self, path):
        """st_mode of what PATH leads to, 0 where nothing is; Silent where it cannot be told."""
        gone = self.silent(path)
        if gone:
            raise Silent(said([gone], self.seconds))
        at = self.at(path)
        if not at["network"]:
            try:
                return os.stat(path).st_mode
            except (OSError, ValueError):
                return 0
        argv = ["stat", "-L", "-c", "%f", "--", os.fspath(path)]
        child = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            out, _ = child.communicate(timeout=self.seconds)
        except subprocess.TimeoutExpired:
            child.kill()
            self.asked[at["mount"]] = True
            raise Silent(said([at["mount"]], self.seconds)) from None
        return int(out, 16) if child.returncode == 0 else 0

    def exists(self, path):
        return bool(self.mode(path))

    def is_dir(self, path):
        return stat.S_ISDIR(self.mode(path))

    def is_file(self, path):
        return stat.S_ISREG(self.mode(path))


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
