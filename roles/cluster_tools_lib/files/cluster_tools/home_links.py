"""home_links: what programs fill in a person's home, kept on the host's data disk behind
links (roles/home_links). The home stays on the system disk with what people write there
themselves; each entry named (.cache and .local: caches, installs of one's own, programs'
state) lives in <root>/<login>/<entry>, so it can neither fill the system disk nor wait
on it.

    home-links run  [--config PATH]   make what is missing and move what is in the way
    home-links plan [--config PATH]   say what run would do; nothing changes

For each person's account (a UID from login.defs UID_MIN to UID_MAX, none of deepops'
services: cluster_tools.accounts) whose home is a
directory on a local filesystem, each entry is one of:

  linked     a link to <root>/<login>/<entry> (by where it leads): nothing to do
  made       none there: the directory in the root and the link are made
  moved      a directory: what it holds goes to the root (joined with what the root's
             directory holds already, the newer of two files kept), and it becomes the link
  waiting    a directory a process uses (its working or root directory, a file it
             holds open or has mapped, a container's by the names it has here, one bound
             into a container): a later run moves it
  no_room    a directory the data filesystem has no room for, its reserve kept
  conflict   left for a person to judge: the entry is a link elsewhere (a place the
             person chose) or no directory, or <root>/<login> or its entry is not the
             person's own directory

A move copies, then swaps: the content is copied beside the destination (with what the
destination held, the newer of two files kept), renamed into place, the entry renamed aside and replaced by the link, what was written into it
meanwhile copied over (newer files only), and the old directory removed. A move cut
short is finished by the next run (the entry's .home-links-old beside it); until the
swap the entry is untouched. Nothing is removed before what replaces it is in place: what
the destination held is set aside (.home-links-was) until then. Everything in a person's own directories is done as that
person (setpriv): root reads the accounts and the processes, and makes <root>/<login>
where it is missing, so no path a person controls can lead root's writes elsewhere.

CONFIG (JSON, roles/home_links): root, entries (names in a home), textfile; optional:
reserve (the fraction of the data filesystem kept free; 0.05).
Python 3.9 or newer, standard library only.
"""

import argparse
import json
import os
import stat
import sys
import time

from . import accounts, config, path_placement, proc, procfs, shares
from .cleanup import Disk, mount_of, unescape_mount, walk
from .cli import run_main
from .exits import CannotRun
from .files import held as held_alone
from .files import made_directory, write_atomic
from .fstypes import network_fstype

PATH = "/etc/cluster-tools/home-links.json"
# One run at a time (files.held: the lock is this path with .lock), the timer's or a person's.
LOCK = "/run/home-links"
CONFIG_KEYS = {"root": str, "entries": list, "textfile": str}
CONFIG_OPTIONAL = {"reserve": float}
RESERVE = 0.05
STATES = ("linked", "made", "moved", "waiting", "no_room", "conflict")
OLD = ".home-links-old"
NEW = ".home-links-new"
SETPRIV = "/usr/bin/setpriv"
TIMEOUT = 6 * 3600  # one entry's copy
# Run as the person: make the entry's directory in the root and link to it, or move the
# entry there (copy, swap, catch up, remove), or finish a move cut short.
SCRIPT = r"""
set -eu
src=$1 dst=$2 old=$1.home-links-old tmp=$2.home-links-new was=$2.home-links-was
# What the destination held, set aside by a swap that was cut short: it goes back, or into
# what took its place.
back() {
  if [ -d "$was" ] && [ ! -L "$was" ]; then
    if [ -e "$dst" ]; then
      cp -a -u -T -- "$was" "$dst"
      rm -rf -- "$was"
    else
      mv -T -- "$was" "$dst"
    fi
  fi
}
case $3 in
make)
  back
  mkdir -p -- "$dst"
  if [ ! -L "$src" ]; then ln -s -- "$dst" "$src"; fi
  ;;
move)
  if [ ! -e "$old" ] && [ ! -L "$old" ]; then
    back
    rm -rf -- "$tmp"
    cp -a -T -- "$src" "$tmp"
    if [ -d "$dst" ] && [ ! -L "$dst" ]; then
      cp -a -u -T -- "$dst" "$tmp"
      mv -T -- "$dst" "$was"
    fi
    mv -T -- "$tmp" "$dst"
    mv -T -- "$src" "$old"
  fi
  if [ ! -L "$src" ]; then ln -s -- "$dst" "$src"; fi
  cp -a -u -T -- "$old" "$dst"
  rm -rf -- "$was"
  rm -rf -- "$old"
  ;;
esac
"""


def load_config(path):
    cfg = config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL)
    names = cfg["entries"]
    bad = [n for n in names if not isinstance(n, str) or not n or "/" in n or n in (".", "..")]
    if bad or len(set(names)) != len(names):
        raise config.ConfigError(f"{path}: entries: names in a home, each once: {names!r}")
    if not os.path.isabs(cfg["root"]):
        raise config.ConfigError(f"{path}: root: an absolute path: {cfg['root']!r}")
    return cfg


def people(first=None, last=None):
    """[(login, uid, gid, home)]: the people (cluster_tools.accounts, the directory's too)
    with a home on this host's own disk: one on a share is not looked at, as a stat there waits
    for its file server. The directories of homes on a share are listed all the same (a home
    there may be a disk of this host's), so while one is silent this ends with its name."""
    return [
        (e.pw_name, e.pw_uid, e.pw_gid, e.pw_dir)
        for e in accounts.people(first, last)
        if e.pw_dir.startswith("/") and local(e.pw_dir) and os.path.isdir(e.pw_dir)
    ]


def local(path, mounts=None):
    """Whether PATH is on a filesystem of this host (not a network or shared one: a link
    there would lead to this host's disk on every host that mounts the home)."""
    found = mount_of(path, mounts)
    return bool(found) and not network_fstype(found[1])


def mount_table(text):
    """[(device, root, mount point)] of a mountinfo TEXT: ROOT is the directory of the
    filesystem that is mounted there."""
    return [(f[2], unescape_mount(f[3]), unescape_mount(f[4])) for f, _ in path_placement.rows(text)]


def _below(path, top):
    """What PATH has below TOP ("" for TOP itself), or None where it is not in it."""
    top = top.rstrip("/")
    return path[len(top) :] if path == (top or "/") or path.startswith(top + "/") else None


def here(path, theirs, ours):
    """The names PATH has on this host, PATH being one of a process whose mounts are THEIRS
    and this host's OURS (mount_table): a container has a home bound to another place."""
    held = [m for m in theirs if _below(path, m[2]) is not None]
    if not held:
        return []
    device, root, point = max(reversed(held), key=lambda m: len(m[2]))  # the last on one point is seen
    inside = os.path.normpath(root + "/" + _below(path, point))
    return [os.path.normpath(top + "/" + _below(inside, r)) for d, r, top in ours
            if d == device and _below(inside, r) is not None]  # fmt: skip


def _mounts(proc_root, pid):
    """(PID's mount namespace, its mount table); (None, []) where it cannot be read."""
    try:
        return (
            os.readlink(os.path.join(proc_root, pid, "ns/mnt")),
            mount_table(procfs.read(os.path.join(proc_root, pid, "mountinfo")) or ""),
        )
    except OSError:
        return None, []


def open_paths(proc_root="/proc"):
    """[(pid, path)]: every process's working and root directory, open files and mapped
    files, as /proc names them (every link resolved), read once for a whole run. A process
    in a mount namespace of its own (a container's) names them by its own mounts: each is
    given by its names on this host, and what is bound into it is in use as long as it runs."""
    found, (own, ours) = [], _mounts(proc_root, "self")
    for pid in os.listdir(proc_root):
        if not pid.isdigit():
            continue
        base = os.path.join(proc_root, pid)
        links = [os.path.join(base, "cwd"), os.path.join(base, "root")]
        try:
            links += [os.path.join(base, "fd", fd) for fd in os.listdir(os.path.join(base, "fd"))]
        except OSError:  # ended, or not readable
            pass
        paths = []
        for link in links:
            try:
                paths.append(os.readlink(link))
            except OSError:
                pass
        try:
            with open(os.path.join(base, "maps"), errors="replace") as f:
                for line in f:
                    fields = line.split(None, 5)
                    if len(fields) == 6 and fields[5].startswith("/"):
                        paths.append(fields[5].rstrip("\n"))
        except OSError:
            pass
        paths = {path.removesuffix(" (deleted)") for path in paths if path.startswith("/")}
        space, theirs = _mounts(proc_root, pid)
        if own and space and space != own:
            paths |= {point for _, _, point in theirs}
            paths = {name for path in paths for name in here(path, theirs, ours)}
        found += [(int(pid), path) for path in sorted(paths)]
    return found


def users(path, holds):
    """The PIDs of HOLDS (open_paths) at or below PATH."""
    path = shares.lands(path)
    return sorted(
        {pid for pid, target in holds if target == path or target.startswith(path.rstrip("/") + "/")}
    )


def size(path):
    """The bytes the tree at PATH takes on its disk (allocated blocks), on its filesystem
    only, links not followed; read through cleanup.walk, which moves no access time."""
    total = [os.lstat(path).st_blocks * 512]

    def add(_, st):
        total[0] += st.st_blocks * 512

    for _, st in walk(Disk, path, os.lstat(path).st_dev, (), [float("inf")], dirs=add):
        add(None, st)
    return total[0]


def room(path, need, reserve):
    """Whether the filesystem of PATH takes NEED bytes and keeps RESERVE of it free."""
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize - need >= reserve * st.f_blocks * st.f_frsize


def _own_dir(path, uid):
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    return stat.S_ISDIR(st.st_mode) and st.st_uid == uid


def judge(cfg, login, uid, home, entry, holds):
    """(state, detail) of one entry of one home: what run does with it (STATES)."""
    src = os.path.join(home, entry)
    dst = os.path.join(cfg["root"], login, entry)
    personal = _own_dir(os.path.join(cfg["root"], login), uid)
    if personal is False:
        return "conflict", f"{os.path.join(cfg['root'], login)} is not {login}'s own directory"
    if os.path.lexists(src + OLD):
        busy = users(src + OLD, holds)
        return ("waiting", f"used by {busy}") if busy else ("moved", "a move cut short is finished")
    if os.path.islink(src):
        if shares.lands(src) == shares.lands(dst):  # a link may lead to a share that is gone
            return ("linked", "") if _own_dir(dst, uid) else ("made", "the link's directory is made")
        return "conflict", f"a link to {os.readlink(src)}"
    if not os.path.lexists(src):
        if os.path.lexists(dst) and not _own_dir(dst, uid):
            return "conflict", f"{dst} is not {login}'s own directory"
        return "made", ""
    if not stat.S_ISDIR(os.lstat(src).st_mode):
        return "conflict", "not a directory"
    if os.path.lexists(dst) and not _own_dir(dst, uid):
        return "conflict", f"{dst} is not {login}'s own directory"
    busy = users(src, holds)
    if busy:
        return "waiting", f"used by {busy}"
    need = size(src)
    if not room(cfg["root"], need, cfg.get("reserve", RESERVE)):
        return "no_room", f"{need} bytes"
    return "moved", f"{need} bytes"


def as_person(uid, gid, action, src, dst):
    """Run SCRIPT's ACTION as the person (their UID, GID and groups)."""
    argv = [SETPRIV, f"--reuid={uid}", f"--regid={gid}", "--init-groups", "--reset-env",
            "/bin/sh", "-c", SCRIPT, "home-links", src, dst, action]  # fmt: skip
    proc.run(argv, timeout=TIMEOUT, capture_output=True, text=True)


def make_personal(root, login, uid, gid):
    """<root>/<login>, made the person's own (mode 0700) where it is missing."""
    try:
        os.close(made_directory(os.path.join(root, login), uid, gid))
    except FileExistsError:
        pass


def apply(cfg, plan_only=False, homes=None, proc_root="/proc", out=sys.stdout):
    """{state: count} over every entry of every local home; act on each unless PLAN_ONLY."""
    counts = dict.fromkeys(STATES, 0)
    holds = open_paths(proc_root)
    for login, uid, gid, home in people() if homes is None else homes:
        if not local(home):
            continue
        for entry in cfg["entries"]:
            state, detail = judge(cfg, login, uid, home, entry, holds)
            if state in ("made", "moved") and not plan_only:
                try:
                    make_personal(cfg["root"], login, uid, gid)
                    src, dst = os.path.join(home, entry), os.path.join(cfg["root"], login, entry)
                    as_person(uid, gid, "make" if state == "made" else "move", src, dst)
                except (OSError, proc.CalledProcessError, proc.TimeoutExpired) as e:
                    state, detail = "conflict", f"failed: {getattr(e, 'stderr', '') or e}".strip()
            counts[state] += 1
            if state != "linked":
                print(f"{login}\t{entry}\t{state}\t{detail}".rstrip(), file=out)
    return counts


def metrics(counts, now):
    lines = ["# HELP home_links_entries The entries of people's homes, by what home-links found.",
             "# TYPE home_links_entries gauge"]  # fmt: skip
    lines += [f'home_links_entries{{state="{s}"}} {counts[s]}' for s in STATES]
    lines += ["# HELP home_links_last_success_timestamp_seconds When home-links last ran.",
              "# TYPE home_links_last_success_timestamp_seconds gauge",
              f"home_links_last_success_timestamp_seconds {int(now)}"]  # fmt: skip
    return "\n".join(lines) + "\n"


def require_root(cfg):
    """The place of the entries is this host's own: asked before anything is looked at below
    it, which would wait for a share whose file server is gone."""
    if not local(cfg["root"]) or not os.path.isdir(cfg["root"]):
        raise CannotRun(f"{cfg['root']}: not a directory on a local filesystem")


def run(cfg, out=sys.stdout, lock=LOCK):
    require_root(cfg)
    with held_alone(lock, "home-links run", wait=0) as holder:
        if holder:
            raise CannotRun(f"another run is moving entries: {holder}")
        counts = apply(cfg, out=out)
    write_atomic(cfg["textfile"], metrics(counts, time.time()))
    print(json.dumps(counts, sort_keys=True), file=out)


def plan(cfg, out=sys.stdout):
    """What run would do, refused where run is."""
    require_root(cfg)
    print(json.dumps(apply(cfg, plan_only=True, out=out), sort_keys=True), file=out)


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="home-links", description="People's home entries on the data disk, as links."
    )
    ap.add_argument("action", nargs="?", choices=("run", "plan"), default="run")
    ap.add_argument("--config", default=PATH)
    args = ap.parse_args(sys.argv[1:] if argv is None else argv)

    def body():
        cfg = load_config(args.config)
        (run if args.action == "run" else plan)(cfg)

    return run_main("home-links", body)


if __name__ == "__main__":
    sys.exit(main())
