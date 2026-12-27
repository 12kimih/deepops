"""scratch_space: the fast scratch space's cleanup, and what each person sees of it.

    python3 -m cluster_tools.scratch_space CONFIG.json purge [--check]
                    (root, a daily timer) find, list, remove
    python3 -m cluster_tools.scratch_space CONFIG.json serve
                    (root, the service scratch-cleanup of roles/cluster_bot_access) the
                    record of the last run's removals, as JSON: SSH_ORIGINAL_COMMAND
                    `removed`, nothing else
    show(...)       what of a person's is due to go, and when (usage storage)

The scratch space is for data in use. What nobody has used for stale_days (by the
cleanup's clock, cluster_tools.cleanup: by default the latest of access, modification and
change times) is listed in its owner's list file. A listed unit gets a removal date, grace_days
ahead, and its owner a notice of it; it goes on that date unless it is used before then.
Without a fill level every listed unit gets its date at once. With one (above_fill) dates are given only while the filesystem is fuller than that: to the units
unused longest, as many as bring it down to down_to_fill; the rest stay listed without a
date, and nothing is removed while there is room.

What goes is a unit, never part of one (docs/slurm-cluster/scratch.md, "What goes"):
  - a directory whose every entry is unused (its files by the clock, its directories by
    their modification time) and one person's: the highest such below the person's own
    directory or a collaboration folder, removed whole;
  - under a directory with anything in use, each stale file and each such directory of
    its, one by one (mixed: split, the default), unless the directory, or one above it
    below the top, is whole: it holds a marker (markers: a repository's .git, a Python
    environment's pyvenv.cfg or conda-meta, a dataset's index, a project's build file;
    or the keep marker, off by default): then nothing under it goes while any of it is
    in use. With mixed keep no directory with anything in use loses anything.
A unit goes only when it is still the one listed and, read whole again just before,
nothing of it was used since: a file used meanwhile keeps all of it.

A file read over NFS from a client's page cache is not seen as used: the client checks
its attributes and reads its cached copy, so the server's access time stays (nfs(5),
"File timestamp maintenance"). A job that keeps re-reading the same files for weeks
could have them taken mid-run. So a unit whose date has come is not removed while its
owner has a running or suspended Slurm job: it is deferred once, by stale_days more,
marked so in the list and the metrics, and goes on that date whatever runs then (never
a standing exemption). When Slurm cannot be read, nothing is removed that run. The
clock must be one the filesystem records: on a noatime mount the access clock is unknown
(cleanup.clock_known), and then nothing is listed or removed.
A unit goes only after a notice that reached its owner: the DM that it is listed is
sent elsewhere (cluster_tools.usage_report --morning), which records when each first reached
its person and exports it (TOLD, read from Prometheus), and whose has not yet (MISSED). A
unit is removed when that record shows a notice delivered while it was on the list and
grace_days or more ago (a removal waits for a delivered notice, its
grace counted from the delivery; a person not linked to Slack keeps their files, counted
for the administrators). The record holds each person's latest notice only, and a person
whose list grows is told again a week apart (usage_report purge_again), so each unit
keeps in the state file the first notice the record showed since it got its date
("told", first_told): its grace period runs from that one, never restarted by a later
notice of what was listed since. Files with no such notice yet stay and are counted
(scratch_space_purge_untold_files), and when the record cannot be read nothing is
removed that run (notice_required, cluster_removal_requires_notice: false only where the
site tells its people another way; a unit then goes on its removal date).
A run that finds the filesystem at above_fill or under takes every date back (people
made the room themselves): a unit dated again later gets a new date and a new notice.
Fuller than that on the date, the dated units go unused longest first, each counted off
the fill by its size, until it is at down_to_fill or below. A run that cannot read the
fill gives no date and removes nothing.
Using it is the only way to keep it: the next run finds it in use and drops it from
the list. The date of a unit is kept in the state file while the unit stays as it was
(its files and bytes), so the grace period starts when it was dated, never earlier.

mode (cluster_tools.enforcement): enforce removes; report does all of the above but
remove: it lists and measures, nobody is told (a DM only of what is
done), and it counts what it would have removed (scratch_space_purge_would_remove_*); the function
that removes refuses but on enforce. Dates set on report are no notice of a removal:
the first run on enforce starts every clock again.

Only each active person's own directory (<root>/<login>) and the collaboration folders
(<projects>/<name>/...) are looked at, every file counted to its owner: the roster's
person with its UID, else in a person's own directory that person, but never a file of
root or a system account (below UID_MIN of /etc/login.defs, or deepops' service accounts:
cluster_tools.accounts): such a file is nobody's,
never removed, and keeps the folder it is in. Nothing is
followed through a symbolic link and nothing on another filesystem is entered; a person's
own directory, a collaboration folder itself and the list files are never removed. Names
may hold any bytes. With projects_kept the collaboration folders are walked and measured
alone: nothing in them is listed or removed, and each one's last use is exported for the
administrators (cluster_tools.cleanup project_values, ProjectFolderUnused), with

  scratch_space_purge_projects_kept                           1 with projects_kept

The list file, <root>/<login>/<list_name>, is rewritten each run (gone when nothing is
listed): one line per unit, its removal date (- for none), its size, its file count and
its path (a folder's ends in /). A walk cut short leaves what it did not reach as it was listed,
never removed until a walk sees it again. `usage storage` reads it, and looks at each file
entry again, so a file used since the list was written shows as spared at once. The
usage report (cluster_tools.usage_report --morning) tells each person once per new
removal date, from this run's textfile metrics:

  scratch_space_purge_listed_files{user}            files listed (in their units)
  scratch_space_purge_listed_bytes{user}            their size
  scratch_space_purge_due_files{user}               of them, with a removal date
  scratch_space_purge_deferred_files{user}          of those, deferred once for running jobs
  scratch_space_purge_due_bytes{user}               their size
  scratch_space_purge_next_timestamp_seconds{user}  the earliest removal date
  scratch_space_purge_listed_timestamp_seconds{user} when their newest date was given
  scratch_space_purge_untold_files{user}            files whose date has come, kept for
                                                    want of a delivered notice old enough
  scratch_space_purge_above_fill                    above_fill (0: off)
  scratch_space_purge_down_to_fill                  down_to_fill (0: off)
  scratch_space_purge_fill_ratio                    the fill the run judged by (above_fill set)
  scratch_space_purge_notice_known                  1 when the notices' record was read
  scratch_space_purge_enforced                      1 on enforce, 0 on report
  scratch_space_purge_clock_known{clock}            0 when the filesystem does not record it
  scratch_space_purge_removed_files, scratch_space_purge_removed_bytes   this run
  scratch_space_purge_user_removed_files{user}, scratch_space_purge_user_removed_bytes{user},
  scratch_space_purge_user_removed_timestamp_seconds{user}
                                                    what this run removed of each person,
                                                    and when (the DM after it, sent by
                                                    cluster_tools.usage_report --alerts)
  scratch_space_purge_would_remove_files, scratch_space_purge_would_remove_bytes
                                                    this run, on report
  scratch_space_purge_scanned_files, scratch_space_purge_truncated
  scratch_space_purge_stale_days
  scratch_space_last_success_timestamp_seconds
  disk_cleanup_candidate_bytes, disk_cleanup_candidate_unused_days (the cleanup_top
  folders most worth cleaning, cluster_tools.cleanup, from the same walk)
  disk_folder_bytes, disk_folder_files, disk_folder_rest_* (each person's folders by
  size, cluster_tools.cleanup Folders.sized, from the same walk)

Each run also writes what it removed of each person, by top-level unit, to a record
of root's alone (removed, 0600; never a metric: every user reads those):
{"at": the run's time as the metrics give it, "people": {login: [[unit, bytes, files],
...]}}, largest first, a unit the first name below the person's own directory or a
collaboration folder (a folder's path ends in /). The DM after the run lists them
(cluster_tools.usage_report --alerts): on another host it reads the record through the
service above, over the key roles/cluster_bot_access authorizes for it alone
(removed_record), and matches it to the metrics by "at" (removed_units).

Memory: the walk holds the directories on its way down and, per directory, its stale
units until the directory is read whole (a wholly stale tree collapses into one unit);
max_entries bounds the entries one run looks at.

Python 3.9 or newer, standard library only.
"""

import errno
import grp
import json
import os
import re
import stat
import sys
import time
from collections import defaultdict

from . import bot_serve, cleanup, config, enforcement, proc, shares, slurm, vocab
from .cleanup import dir_use, last_use
from .cli import run_main
from .exits import CANNOT_RUN
from .files import write_atomic, write_textfile
from .prom import key, render
from .prometheus import Error as PrometheusError
from .prometheus import Prometheus
from .render import size
from .accounts import service_uids, uid_min, unnamed

DAY = 86400
LIST_NAME = ".purge-list"
NO_DATE = "-"  # a list line's date while its entry has none
HEADER = "# scratch space purge list"

CONFIG_KEYS = {
    "root": str,
    "textfile_kept": str,
    "projects": str,
    "people": dict,
    "list_name": str,
    "stale_days": int,
    "grace_days": int,
    "max_entries": int,
    "cleanup_top": int,
    "state": str,
    "textfile": str,
}
# notice_required (true): a unit goes only once its owner's notice is recorded as
# delivered; prometheus_url, where that record is read; notice_host, this host as the
# record names it (none: any host's record of the person counts). mode: enforce or
# report (cluster_tools.enforcement). clock: cluster_tools.cleanup CLOCKS. markers: the
# names that make the directory holding one whole (null: MARKERS). mixed: split or keep. keep_marker: a
# name people may put in a directory to keep it whole ("": none). above_fill: removal
# dates are given, and kept, only while the filesystem is fuller than this fraction (null:
# off); down_to_fill: to as many units as bring it down to this one (null: above_fill).
# removed: the record of each run's removals by person ("": none kept). projects_kept:
# the collaboration folders are walked and measured, never listed nor removed (false, the
# default of an older config: they are cleaned as a person's directory is).
CONFIG_OPTIONAL = {"notice_required": bool, "prometheus_url": str, "notice_host": str, "mode": str,
                   "clock": str, "markers": (list, type(None)), "mixed": str, "keep_marker": str,
                   "above_fill": (int, float, type(None)), "down_to_fill": (int, float, type(None)),
                   "removed": str, "projects_kept": bool}  # fmt: skip
# A directory that holds one of these is one thing, never taken apart while any of it is
# in use: version control (.git is a file in a worktree or submodule), Python
# environments (venv's pyvenv.cfg, conda's conda-meta), JavaScript and Rust and
# Python projects, build trees, and datasets with an index (Hugging Face datasets'
# save_to_disk files and hub cache, Zarr v2 and v3, LMDB, Parquet dataset metadata). A
# marker in a plain folder only keeps more: it never makes anything go.
MARKERS = [".git", ".hg", ".svn", "pyvenv.cfg", "conda-meta", "node_modules", "package.json",
           "pyproject.toml", "setup.py", "Cargo.toml", "CMakeLists.txt", "CMakeCache.txt",
           "dataset_info.json", "dataset_dict.json", "snapshots", ".zgroup", ".zarray", "zarr.json",
           "data.mdb", "_metadata", "_common_metadata"]  # fmt: skip
MIXED_SPLIT, MIXED_KEEP = "split", "keep"
CONFIG_DEFAULTS = {"notice_required": True, "prometheus_url": "", "notice_host": "", "mode": enforcement.ENFORCE,
                   "clock": cleanup.ACCESS, "markers": MARKERS, "mixed": MIXED_SPLIT, "keep_marker": "",
                   "above_fill": None, "down_to_fill": None, "removed": "", "projects_kept": False}  # fmt: skip
# The state file's layout: 2 since the cleanup removes by unit (2026-12-06), 3 since a unit
# is listed before it has a date (2026-12-08).
STATE_VERSION = 3
# When each person's latest notice of their listed files first reached them, and 1 for
# whom one has reached no one yet, as the sender exports them (cluster_tools.usage_report
# purge_notices): {scratch_host, user}.
TOLD = "slurm_usage_report_purge_told_timestamp_seconds"
MISSED = "slurm_usage_report_purge_undelivered"
# The refresh watch, gone with the owner's decision (refreshing access times is allowed).
CONFIG_RETIRED = {"burst_files": "2026-11-29", "burst_share": "2026-11-29", "burst_window": "2026-11-29"}


def load_config(path):
    """The config roles/scratch_space writes (cluster_tools.config)."""
    cfg = {**CONFIG_DEFAULTS, **config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL, CONFIG_RETIRED)}
    if cfg["stale_days"] < 1 or cfg["grace_days"] < 1:
        raise config.ConfigError(f"{path}: stale_days and grace_days are 1 or more")
    # A slash at the end is no part of the name: with it no path was below the root, so the
    # walk opened directories by path, through a link too, and a stranger's file was nobody's.
    cfg["root"], cfg["projects"] = (cfg[key].rstrip("/") for key in ("root", "projects"))
    if not (cfg["root"].startswith("/") and cfg["projects"].startswith("/")):
        raise config.ConfigError(f"{path}: root and projects are absolute paths below /")
    if cfg["removed"] and not cfg["removed"].startswith("/"):
        raise config.ConfigError(f"{path}: removed is an absolute path or empty")
    cfg["mode"] = enforcement.mode(cfg["mode"], "mode", path)
    cfg["markers"] = MARKERS if cfg["markers"] is None else cfg["markers"]
    if cfg["clock"] not in cleanup.CLOCKS or cfg["mixed"] not in (MIXED_SPLIT, MIXED_KEEP):
        raise config.ConfigError(
            f"{path}: clock is one of {', '.join(cleanup.CLOCKS)} and mixed split or keep"
        )
    if (
        not all(isinstance(m, str) and m and "/" not in m for m in cfg["markers"])
        or "/" in cfg["keep_marker"]
    ):
        raise config.ConfigError(f"{path}: markers and keep_marker are names, not paths")
    high, low = cfg["above_fill"], cfg["down_to_fill"]
    for level in (high, low):
        if level is not None and (isinstance(level, bool) or not 0 < level < 1):
            raise config.ConfigError(
                f"{path}: above_fill and down_to_fill are null (off) or fractions above 0 and below 1"
            )
    if low is not None and (high is None or low > high):
        raise config.ConfigError(f"{path}: down_to_fill goes with an above_fill no lower than it")
    cfg["down_to_fill"] = high if low is None else low
    return cfg


class Host:
    """The filesystem the tool reads and changes: replaced in the tests."""

    def lstat(self, path):
        return os.lstat(path)

    def running_users(self):
        """Logins with a job that holds its allocation (vocab.job_holds: running, still
        configuring, suspended, completing...), or None when Slurm cannot be read or has no
        name for whose one of them is (accounts.unnamed: the directory does not answer it),
        so whose files are in use is not known (the purge then removes nothing)."""
        try:
            jobs = slurm.load("jobs")["jobs"]
        except slurm.Error:
            return None
        users = {j["user_name"] for j in jobs if vocab.job_holds(j["job_state"])}
        return None if any(map(unnamed, users)) else users

    def told(self, cfg):
        """{login: (when their latest notice of listed files first reached them, whether
        one has reached them not yet)}, or None when the record cannot be read (no
        Prometheus set, no answer): the purge then removes nothing."""
        if not cfg["prometheus_url"]:
            return None
        try:
            tried, lost = (Prometheus(cfg["prometheus_url"]).query(name) for name in (TOLD, MISSED))
        except PrometheusError:
            return None

        def mine(rows):
            return [(r["metric"]["user"], float(r["value"][1])) for r in rows if r["metric"].get("user")
                    and (not cfg["notice_host"] or r["metric"].get("scratch_host") == cfg["notice_host"])]  # fmt: skip

        missed = {user for user, _ in mine(lost)}
        out = {}
        for user, at in mine(tried):
            out[user] = (max(out.get(user, (0.0,))[0], at), user in missed)
        return out

    def fill(self, root):
        """(bytes in use, bytes in all) of the filesystem ROOT is on, as df counts its use:
        in use is what is not available to an unprivileged writer (statvfs f_bavail)."""
        st = os.statvfs(root)
        return (st.f_blocks - st.f_bavail) * st.f_frsize, st.f_blocks * st.f_frsize

    def folder_members(self, folder):
        """The logins of a collaboration folder's group (one group each), or None when it
        cannot be read."""
        try:
            return set(grp.getgrgid(os.lstat(folder).st_gid).gr_mem)
        except (OSError, KeyError):
            return None

    root = None  # set by scan: directories under it are read without following a link

    def scandir(self, path):
        """PATH's entries; under the root reached as open_parent does, so a directory
        swapped for a link while the walk runs lists nothing of another person's."""
        if not (self.root and path.startswith(self.root + os.sep)):
            return cleanup.scandir(path)
        fd, name = self.open_parent(self.root, path)
        try:
            return cleanup.scandir(name, os.O_NOFOLLOW, dir_fd=fd)
        finally:
            os.close(fd)

    def open_parent(self, root, path):
        """(directory fd, name) of PATH under ROOT, reached one component at a time
        without following a link nor leaving ROOT's filesystem: a directory a user swaps
        for a link between the scan and the removal leads nowhere (OSError)."""
        parts = os.path.relpath(path, root).split(os.sep)
        if parts[0] in ("", ".", ".."):
            raise OSError(errno.EINVAL, "not under the root", path)
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        fd = os.open(root, flags)
        try:
            dev = os.fstat(fd).st_dev
            for part in parts[:-1]:
                child = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = child
                if os.fstat(fd).st_dev != dev:
                    raise OSError(errno.EXDEV, "another filesystem", path)
        except BaseException:
            os.close(fd)
            raise
        return fd, parts[-1]

    def remove_unit(self, root, path, entry, judge, mode):
        """Remove the unit at PATH (ENTRY: a file, or a directory with all under it) if it
        is still the one the scan saw (device, inode, owner) and JUDGE (st, is_dir) finds
        nothing of it used or another's: None when it went, else why not. A directory is
        read whole first and removed only when all of it passes; then removed from its
        deepest entries up, each judged again (a file used between the two reads stops it
        there, the rest kept). Nothing is followed through a link nor another filesystem
        entered. Refused unless MODE is enforce (cluster_tools.enforcement)."""
        enforcement.require(mode, f"remove {escape(path)}")
        fd, name = self.open_parent(root, path)
        try:
            st = os.stat(name, dir_fd=fd, follow_symlinks=False)
            kind = "folder" if entry.get("dir") else "file"
            if (st.st_dev, st.st_ino, st.st_uid) != tuple(entry["ident"]):
                return f"it is no longer the {kind} that was listed"
            if not entry.get("dir"):
                if not (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)):
                    return f"it is no longer the {kind} that was listed"
                why = judge(st, False)
                if why:
                    return why
                os.unlink(name, dir_fd=fd)
                return None
            if not stat.S_ISDIR(st.st_mode):
                return f"it is no longer the {kind} that was listed"
            why = judge(st, True)
            if why:
                return why
            dfd = cleanup.open_dir(name, os.O_NOFOLLOW, dir_fd=fd)
            try:
                why = _tree(dfd, st.st_dev, judge, remove=False)
                if why:
                    return why
                why = _tree(dfd, st.st_dev, judge, remove=True)
                if why:
                    return f"{why} (found while removing: the rest of it is kept)"
            except RecursionError:
                return "nested too deep to read whole"
            finally:
                os.close(dfd)
            os.rmdir(name, dir_fd=fd)
            return None
        finally:
            os.close(fd)

    def rmdir(self, root, path):
        fd, name = self.open_parent(root, path)
        try:
            os.rmdir(name, dir_fd=fd)
        finally:
            os.close(fd)

    def write_list(self, directory, name, text, uid):
        """TEXT as DIRECTORY/NAME, owned by UID, readable by all, without following a link
        the directory's owner may have put there: a new file opened in the directory
        itself (no link followed to reach it), then renamed over the name."""
        dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for _ in range(10):
                tmp = f".{name}.{os.urandom(6).hex()}"
                try:
                    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=dfd)
                    break
                except FileExistsError:
                    continue
            else:
                raise OSError(f"{directory}: no temporary name for {name}")
            try:
                with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape") as f:
                    f.write(text)
                    f.flush()
                    os.fsync(f.fileno())
                    os.fchown(f.fileno(), uid, -1)
                    os.fchmod(f.fileno(), 0o644)
                os.rename(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
            except BaseException:
                try:
                    os.unlink(tmp, dir_fd=dfd)
                except OSError:
                    pass
                raise
        finally:
            os.close(dfd)

    def remove_list(self, directory, name):
        dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.unlink(name, dir_fd=dfd)
        except FileNotFoundError:
            pass
        finally:
            os.close(dfd)


def _tree(dfd, dev, judge, remove):
    """Every entry under the open directory DFD on device DEV, judged (JUDGE(st, is_dir):
    None or why it must stay), deepest first; with REMOVE each is removed once judged
    (its contents first). None when all of it passed (and, with REMOVE, went), else why
    not, at the first entry that did not."""
    with os.scandir(dfd) as entries:
        found = [e.name for e in entries]
    for name in found:
        st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
        if st.st_dev != dev:
            return f"{escape(name)}: another filesystem"
        if stat.S_ISDIR(st.st_mode):
            why = judge(st, True)
            if why:
                return f"{escape(name)}: {why}"
            cfd = cleanup.open_dir(name, os.O_NOFOLLOW, dir_fd=dfd)
            try:
                why = _tree(cfd, dev, judge, remove)
            finally:
                os.close(cfd)
            if why:
                return f"{escape(name)}/{why}"
            if remove:
                os.rmdir(name, dir_fd=dfd)
        elif stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode):
            why = judge(st, False)
            if why:
                return f"{escape(name)}: {why}"
            if remove:
                os.unlink(name, dir_fd=dfd)
        else:
            return f"{escape(name)}: neither a file nor a directory"
    return None


# What would end a line, or steer the terminal it is shown on: the control characters, and the
# two separators str.splitlines cuts at.
_CONTROL = re.compile(r"[\\\x00-\x1f\x7f-\x9f\u2028\u2029]")
_ESCAPED = re.compile(r"\\(x[0-9a-f]{2}|u[0-9a-f]{4}|.)")
_SHORT = {"\\": "\\", "\t": "t", "\n": "n", "\r": "r"}
_LONG = {v: k for k, v in _SHORT.items()}


def escape(path):
    """PATH (str, any bytes as surrogates) on one line, whoever reads or shows it: backslash,
    tab, newline and carriage return as \\\\, \\t, \\n and \\r, any other control character or
    line separator as \\xNN or \\uNNNN."""

    def short(m):
        c = m[0]
        return "\\" + (_SHORT.get(c) or (f"x{ord(c):02x}" if ord(c) < 256 else f"u{ord(c):04x}"))

    return _CONTROL.sub(short, path)


def unescape(text):
    """The path escape() wrote as TEXT."""
    return _ESCAPED.sub(
        lambda m: _LONG.get(m[1]) or (chr(int(m[1][1:], 16)) if len(m[1]) > 1 else m[1]), text
    )


def projects_of(host, cfg):
    """The collaboration folders' names under the projects directory."""
    try:
        return sorted(e.name for e in host.scandir(cfg["projects"]))
    except OSError:
        return []


def tops(host, cfg):
    """[(directory, login or None, is_own)]: each active person's directory, and each
    collaboration folder (files there count to their owners)."""
    out = []
    for login in sorted(cfg["people"]):
        out.append((os.path.join(cfg["root"], login), login, True))
    try:
        for entry in sorted(host.scandir(cfg["projects"]), key=lambda e: e.name):
            out.append((os.path.join(cfg["projects"], entry.name), None, False))
    except OSError:
        pass
    return out


def owner_rule(cfg, login, own, first, services=frozenset()):
    """OWNER(uid): whose a file with that UID counts as under a top: the roster's person
    with it, else in a person's own directory that person when the UID is a person's
    account's (FIRST, login.defs UID_MIN, or above, and none of deepops' SERVICES:
    cluster_tools.accounts), else nobody (None, never removed): root's and a system
    account's files are never a person's to lose."""
    login_of = {int(uid): name for name, uid in cfg["people"].items()}
    return lambda uid: login_of.get(uid, login if own and uid >= first and uid not in services else None)


class _Dir:
    """A directory of the walk while its entries are read: what is under it so far."""

    __slots__ = ("path", "st", "todo", "units", "newest", "owners", "files", "bytes", "complete", "whole")

    def __init__(self, path, st, owner):
        self.path, self.st, self.todo, self.units = path, st, None, {}
        self.newest, self.owners, self.files, self.bytes = 0.0, {owner}, 0, 0
        self.complete = True  # every entry under it seen, all files or directories
        self.whole = False  # a marker says it is one thing: never taken apart


def scan(host, cfg, now, folders=None):
    """What may go: ({path: unit} of the stale units, entries looked at, whether the
    budget ran out, the paths the walk did not finish). A unit is {user, bytes, files,
    used, ident, dir}: a directory whose every entry is unused since the cutoff and
    one person's (the highest such below a top), or a stale file of a person's in a
    directory that is not. Under a directory with anything in use (or unknown) what
    else is stale goes unit by unit, except where the directory or one above it below
    the top is whole (a marker in it: a repository, an environment, a dataset; or the
    keep marker) or mixed is keep: then nothing under it goes. FOLDERS (cleanup.Folders)
    is given every file and directory as the walk passes."""
    clock, cutoff = cfg["clock"], now - cfg["stale_days"] * DAY
    markers, keep = set(cfg["markers"]), cfg["keep_marker"]
    root_st = host.lstat(cfg["root"])
    dev = root_st.st_dev
    host.root = cfg["root"]
    units, unseen = {}, set()
    budget = [cfg["max_entries"]]
    first, services = uid_min(), service_uids()
    for top, login, own in tops(host, cfg):
        if budget[0] <= 0:
            unseen.add(top)
            continue
        try:
            st = host.lstat(top)
        except OSError:
            continue
        if not stat.S_ISDIR(st.st_mode) or st.st_dev != dev:
            continue
        owner = owner_rule(cfg, login, own, first, services)
        skip = {os.path.join(top, cfg["list_name"])} if own else set()
        stack = [_Dir(top, st, owner(st.st_uid))]
        while stack:
            d = stack[-1]
            if d.todo is None:
                d.todo = []
                _read(host, d, dev, skip, budget, unseen, owner, clock, cutoff, markers, keep, folders)
            if d.todo and budget[0] <= 0:
                unseen.update(path for path, _ in d.todo)
                d.todo, d.complete = [], False
            if d.todo:
                path, cst = d.todo.pop()
                stack.append(_Dir(path, cst, owner(cst.st_uid)))
                continue
            stack.pop()
            if not stack:  # the top: never a unit itself, each of its units its own
                if own or not cfg.get("projects_kept"):  # a kept collaboration folder: measured alone
                    units.update(d.units)
                continue
            _close(d, stack[-1], cfg, clock, cutoff, folders)
    return units, cfg["max_entries"] - budget[0], budget[0] <= 0, unseen


def _read(host, d, dev, skip, budget, unseen, owner, clock, cutoff, markers, keep, folders):
    """D's entries: its files counted (and each stale one of a known person a unit of its
    own for now), its directories queued; the budget spent one entry each."""
    try:
        entries = host.scandir(d.path)
    except OSError:
        d.complete = False
        return
    for entry in entries:
        if budget[0] <= 0:
            d.complete = False
            unseen.add(d.path)
            return
        budget[0] -= 1
        child = os.path.join(d.path, entry.name)
        if child in skip:
            continue
        if entry.name in markers:
            d.whole = True
        if keep and entry.name == keep:
            d.whole, d.complete = True, False  # kept whole and never stale
        try:
            st = host.lstat(child)
        except OSError:
            d.complete = False
            continue
        if st.st_dev != dev:
            d.complete = False  # another filesystem: never entered nor removed through
            continue
        if stat.S_ISDIR(st.st_mode):
            d.todo.append((child, st))
            continue
        if not (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)):
            d.complete = False  # a socket, a fifo, a device: not the cleanup's
            continue
        who, used = owner(st.st_uid), last_use(st, clock)
        if folders is not None:
            folders.add(child, who, st.st_size, used)
        d.newest = max(d.newest, used)
        d.owners.add(who)
        d.files += 1
        d.bytes += st.st_size
        if used < cutoff and who is not None:
            d.units[child] = (who, st.st_size, used, (st.st_dev, st.st_ino, st.st_uid))


def _close(d, parent, cfg, clock, cutoff, folders):
    """D read whole: what of it goes to PARENT. All of it stale and one person's: D is one
    unit. Else, when D is whole (a marker) or mixed is keep, nothing of it; else its
    units, each its own."""
    own = dir_use(d.st, clock)
    if folders is not None:
        folders.touch(d.path, own)
    newest = max(d.newest, own)
    stale = d.complete and newest < cutoff
    people = d.owners - {None}
    if stale and len(d.owners) == 1 and people:
        found = {
            d.path: (next(iter(people)), d.bytes, newest, (d.st.st_dev, d.st.st_ino, d.st.st_uid), d.files)
        }
    elif d.whole or (not stale and cfg["mixed"] == MIXED_KEEP):
        found = {}
    else:
        found = d.units
    parent.units.update(found)
    parent.newest = max(parent.newest, newest)
    parent.owners |= d.owners
    parent.files += d.files
    parent.bytes += d.bytes
    parent.complete = parent.complete and d.complete


def unit_entry(found):
    """A unit as scan's tuple -> the plan's fields."""
    if len(found) == 5:
        who, nbytes, used, ident, files = found
        return {"user": who, "bytes": nbytes, "files": files, "used": used, "ident": list(ident), "dir": True}
    who, nbytes, used, ident = found
    return {"user": who, "bytes": nbytes, "files": 1, "used": used, "ident": list(ident), "dir": False}


def load_state(path):
    """The plan of the last run: {"version", "mode", "due"}; a state of the cleanup that
    judged file by file (no version) is read as none: each clock starts again."""
    try:
        with open(path) as f:
            state = json.load(f)
    except FileNotFoundError:
        return {"version": STATE_VERSION, "mode": None, "due": {}}
    except (OSError, ValueError) as e:
        raise RuntimeError(f"{path}: {e}") from None
    if not isinstance(state.get("due"), dict):
        raise RuntimeError(f"{path}: no due mapping")
    if state.get("version") != STATE_VERSION:
        return {
            "version": STATE_VERSION,
            "mode": None,
            "due": {},
            "restarted": "the plan of an older cleanup",
        }
    return state


def restart_why(state, mode):
    """Why every clock starts again this run, or None: the plan is an older cleanup's, or
    the cleanup now removes and the dates were set while it only reported (a date said
    with "nothing is removed" is no notice of a removal)."""
    if state.get("restarted"):
        return state["restarted"]
    if enforcement.acts(mode) and state.get("due") and not enforcement.acts(state.get("mode")):
        return f"the dates were set on {state.get('mode')}"
    return None


def under(path, prefixes):
    """Whether PATH is one of PREFIXES or below one."""
    d = path
    while True:
        if d in prefixes:
            return True
        up = os.path.dirname(d)
        if up == d:
            return False
        d = up


def plan(cfg, units, state, unseen, now, restart=False):
    """{path: {user, due, dated, since, bytes, files, ident, dir}}: every unit with its
    removal date (due; None: listed without one) and when it was given (dated), kept from
    STATE for a unit listed before as it is now (same kind, files and bytes: its owner was
    told of that); a new or changed one has none yet (schedule). With RESTART none has. An
    entry of STATE under a path the walk did not finish (UNSEEN) stays as it was without
    its identity, so it cannot go until a walk sees it again."""
    before = {} if restart else state.get("due", {})
    due = {}
    for path, found in units.items():
        u = unit_entry(found)
        old = before.get(path)
        same = isinstance(old, dict) and all(old.get(k) == u[k] for k in ("dir", "files", "bytes"))
        u["due"], u["dated"] = (old.get("due"), old.get("dated")) if same else (None, None)
        u["since"] = old.get("since", now) if same else now
        if same and old.get("told") is not None:
            u["told"] = old["told"]  # the first notice since its date (first_told)
        if same and old.get("deferred"):
            u["deferred"] = old["deferred"]  # once only: the date it was moved
        due[path] = u  # used: when it was last used, for the fill's order (oldest first)
    for path, old in before.items():
        if path not in due and isinstance(old, dict) and under(path, unseen):
            due[path] = {**old, "ident": None}
    return due


def schedule(host, cfg, due, now, say):
    """Give and take removal dates in DUE (plan), and say how full the filesystem is:
    (bytes in use, bytes in all), or None without a fill level. Without one every unit
    without a date gets it. With one: at above_fill or under every date is taken back;
    over it, the units unused longest get one until those dated bring the fill down to
    down_to_fill. A date is grace_days ahead; of a unit deferred before, no earlier than its
    deferral said. OSError when the fill cannot be read: no date changes."""

    def date(entry):
        entry["dated"] = now
        entry["due"] = now + cfg["grace_days"] * DAY
        if entry.get("deferred"):
            entry["due"] = max(entry["due"], entry["deferred"] + cfg["stale_days"] * DAY)

    high = cfg.get("above_fill")
    if high is None:
        for entry in due.values():
            if entry["due"] is None:
                date(entry)
        return None
    used, total = host.fill(cfg["root"])
    if total <= 0:
        raise OSError(errno.EINVAL, "it reports no size")
    low = cfg.get("down_to_fill") or high
    say(f"{cfg['root']} is {100 * used / total:.1f}% full; over {100 * high:g}% the units unused longest get a"
        f" removal date, down to {100 * low:g}%")  # fmt: skip
    if used <= high * total:
        taken = [entry for entry in due.values() if entry["due"] is not None]
        for entry in taken:
            entry["due"] = entry["dated"] = None
        if taken:
            say(f"{len(taken)} removal dates taken back: there is room again")
        return used, total
    soon = now + cfg["grace_days"] * DAY  # what goes by then counts; one deferred past it does not
    left = used - sum(e.get("bytes", 0) for e in due.values() if e["due"] is not None and e["due"] <= soon)
    for path in sorted((p for p in due if due[p]["due"] is None), key=lambda p: (due[p].get("used", 0.0), p)):
        if left <= low * total:
            break
        date(due[path])
        left -= due[path].get("bytes", 0)
    return used, total


def judge_for(cfg, entry, now):
    """JUDGE(st, is_dir) for removing ENTRY: why an entry under it must stay (in use since
    the cutoff by the cleanup's clock, another's, root's or a system account's (owner_rule),
    the keep marker's place), or None."""
    cutoff, first, services = now - cfg["stale_days"] * DAY, uid_min(), service_uids()
    owners = {int(uid) for login, uid in cfg["people"].items() if login == entry["user"]}
    others = {int(uid) for login, uid in cfg["people"].items() if login != entry["user"]}
    in_own = os.path.dirname(entry_path_top(cfg, entry)) == cfg["root"]

    def judge(st, is_dir):
        used = dir_use(st, cfg["clock"]) if is_dir else last_use(st, cfg["clock"])
        if used >= cutoff:
            return f"used {time.strftime('%Y-%m-%d', time.localtime(used))}"
        if st.st_uid in owners:
            return None
        if st.st_uid < first or st.st_uid in services:
            return "root's or a system account's"
        if in_own and st.st_uid not in others:
            return None
        return "another person's"

    return judge


def first_told(due, told):
    """Record in each dated unit of DUE (plan) the first notice TOLD (Host.told) shows at
    or after its date, as "told": its grace period runs from that one. TOLD holds each
    person's latest notice only, and a person is told again while their list grows, so
    a unit judged by the latest notice never went while its owner's list kept growing."""
    for entry in due.values():
        dated = entry.get("dated")
        if dated is None:
            entry.pop("told", None)  # its date taken back: a new one gets a new notice
            continue
        if entry.get("told") is not None and entry["told"] >= dated:
            continue
        at, _ = told.get(entry["user"], (None, False))
        if at is not None and at >= dated:
            entry["told"] = at


def entry_path_top(cfg, entry):
    """The top (a person's directory or a collaboration folder) ENTRY's path is under."""
    path = entry["path"]
    base = cfg["projects"] if path.startswith(cfg["projects"] + os.sep) else cfg["root"]
    return os.path.join(base, os.path.relpath(path, base).split(os.sep)[0])


def remove(host, cfg, due, now, check, say, fill=None):
    """Remove each due unit whose date has come (read again first: a directory whole),
    then the directories that removal emptied, deepest first. Returns {removed, bytes,
    untold: {login: files kept for want of a notice}, known: whether the notices' record
    was read, would: files a run on report would have removed, would_bytes}. A unit of
    a person with a running job is deferred once instead; nothing goes when Slurm is
    unreadable. With notice_required a unit goes only when its owner's notice first
    reached them since it got its date and grace_days or more ago (Host.told); nothing goes
    when that record cannot be read. With FILL (schedule: above_fill) the units whose date
    has come go unused longest first, each counted off the fill by its size, until it is at
    down_to_fill; the rest keep their dates. On report (cluster_tools.enforcement) each unit that would go is
    said and counted, and nothing is removed."""
    used_bytes, total_bytes = fill or (None, None)
    out = {**NOTHING_DONE, "people": {}, "units": {}, "fill": used_bytes / total_bytes if fill else None}
    grace = cfg["grace_days"] * DAY
    parents, untold = set(), defaultdict(int)
    acts = enforcement.acts(cfg["mode"])
    ready = [p for p in sorted(due) if due[p]["due"] is not None and due[p]["due"] <= now]
    if fill:
        ready.sort(key=lambda p: due[p].get("used", 0.0))  # unused longest first
    told = host.told(cfg) if cfg["notice_required"] and acts else {}
    if told is None:
        if ready:
            say("the record of the notices could not be read: nothing is removed this run "
                "(a file goes only after a notice)")  # fmt: skip
        out["known"] = False
        return out
    busy = host.running_users() if ready else set()
    if busy is None:
        say(
            "Slurm could not be read, or names no user for a job: nothing is removed this run"
            " (a running job's files must not go)"
        )
        return out
    members = {}

    def busy_with(path, owner):
        """Who keeps PATH busy: its owner, or in a collaboration folder any member (a
        member's job may read a colleague's files); unreadable members count as busy."""
        if owner in busy:
            return owner
        rel = os.path.relpath(path, cfg["projects"]).split(os.sep)
        if rel[0] in ("", ".", ".."):
            return None
        folder = os.path.join(cfg["projects"], rel[0])
        if folder not in members:
            members[folder] = host.folder_members(folder)
        if members[folder] is None:
            return f"a member of {rel[0]} (its group cannot be read)"
        holders = sorted(members[folder] & busy)
        return f"{holders[0]} (a member of {rel[0]})" if holders else None

    first_told(due, told)
    for path in ready:
        entry = due[path]
        if not entry.get("ident"):
            continue  # kept from a cut-short walk: removed only once a walk has seen it again
        if cfg["notice_required"] and acts:
            at = entry.get("told")
            if at is None or at < entry["dated"] or at + grace > now:
                untold[entry["user"]] += entry.get("files", 1)
                continue
        if fill and used_bytes <= (cfg.get("down_to_fill") or cfg["above_fill"]) * total_bytes:
            break  # room enough: the next run takes the other dates back, or goes on with them
        who = busy_with(path, entry["user"])
        if who and not entry.get("deferred"):
            entry["due"], entry["deferred"] = now + cfg["stale_days"] * DAY, now
            say(f"defer {label(path, entry)}: {who} has running jobs; it goes on its new date")
            continue
        if not acts:
            say(f"would remove {label(path, entry)} (on {cfg['mode']}: nothing is removed)")
            out["would"] += entry.get("files", 1)
            out["would_bytes"] += entry.get("bytes", 0)
            if used_bytes is not None:
                used_bytes -= entry.get("bytes", 0)
            continue
        say(f"remove {label(path, entry)}")
        if not check:
            try:
                why = host.remove_unit(cfg["root"], path, entry, judge_for(cfg, {**entry, "path": path}, now),
                                       cfg["mode"])  # fmt: skip
            except OSError as e:
                say(f"could not remove {escape(path)}: {e.strerror}")
                continue
            if why:
                say(f"keep {escape(path)}: {why}")
                continue
        out["removed"] += entry.get("files", 1)
        out["bytes"] += entry.get("bytes", 0)
        mine = out["people"].setdefault(entry["user"], {"files": 0, "bytes": 0})
        mine["files"] += entry.get("files", 1)
        mine["bytes"] += entry.get("bytes", 0)
        unit = out["units"].setdefault(entry["user"], {}).setdefault(top_unit(cfg, path, entry), [0, 0])
        unit[0] += entry.get("bytes", 0)
        unit[1] += entry.get("files", 1)
        if used_bytes is not None:
            used_bytes -= entry.get("bytes", 0)  # its size: the next run measures again
        parents.add(os.path.dirname(path))
        del due[path]
    if not check and acts:
        keep = {os.path.join(cfg["root"], login) for login in cfg["people"]} | {cfg["root"], cfg["projects"]}
        for d in sorted(parents, key=len, reverse=True):
            # Up from each emptied directory to the person's own or the folder itself:
            # rmdir takes only an empty one, so a directory something else is in stays.
            while (
                d not in keep and os.path.dirname(d) != cfg["projects"] and d.startswith(cfg["root"] + os.sep)
            ):
                try:
                    host.rmdir(cfg["root"], d)
                except OSError:
                    break
                say(f"remove the emptied directory {escape(d)}")
                d = os.path.dirname(d)
    for login, n in sorted(untold.items()):
        say(f"keep {n} files of {login} whose date has come: no notice of it reached them"
            f" {cfg['grace_days']} days ago or more")  # fmt: skip
    out["untold"] = dict(untold)
    return out


def top_unit(cfg, path, entry):
    """The unit a DM names for a removal of PATH (ENTRY): the first name below the person's
    own directory or the collaboration folder it is in, a folder's ending in /, shown on
    one line (escape) and with any byte that is no UTF-8 as \\xNN."""
    top = entry_path_top(cfg, {"path": path})
    rel = os.path.relpath(path, top).split(os.sep)
    shown = escape(os.path.join(top, rel[0])) + (os.sep if len(rel) > 1 or entry.get("dir") else "")
    return os.fsencode(shown).decode("utf-8", "backslashreplace")


def removed_text(done, now):
    """The record of a run's removals (DONE, remove): {"at", "people": {login: [[unit,
    bytes, files], ...]}}, each person's units largest first."""
    people = {
        login: sorted(([u, b, n] for u, (b, n) in units.items()), key=lambda r: (-r[1], r[0]))
        for login, units in sorted(done.get("units", {}).items())
    }
    return json.dumps({"at": int(now), "people": people}, sort_keys=True)


def removed_units(record, user, at):
    """USER's units in RECORD (removed_text) as [{"part", "bytes", "files"}], largest
    first, when RECORD is of the run at AT (the metrics' time of it); None when it is of
    another run or no record."""
    if not isinstance(record, dict) or record.get("at") != int(at):
        return None
    rows = (record.get("people") or {}).get(user) or []
    try:
        found = [{"part": str(u), "bytes": int(b), "files": int(n)} for u, b, n in rows]
    except (TypeError, ValueError):
        return None
    return sorted(found, key=lambda p: (-p["bytes"], p["part"]))


# How long the DM side waits for a cleanup host's answer (removed_record).
REMOVED_TIMEOUT = 30
# The service the cleanup host offers (roles/scratch_space, roles/cluster_bot_access) and
# its one request.
SERVICE, REMOVED = "scratch-cleanup", "removed"


def removed_record(where, host, timeout=REMOVED_TIMEOUT):
    """The record of the last run on HOST, as WHERE (the usage report's scratch_removed:
    {"record", "hosts": {host: address}, "key", "user", "known_hosts"}) reaches it: read
    here when HOST's address is "" (this host), else asked of its dispatcher over the
    key. Raises OSError or ValueError with why it could not."""
    if host not in where.get("hosts", {}):
        raise ValueError(f"{host} is no scratch host the report knows")
    address = where["hosts"][host]
    if not address:
        try:
            with open(where["record"], encoding="utf-8") as f:
                record = json.load(f)
        except FileNotFoundError:
            return {}
        if not isinstance(record, dict):
            raise ValueError(f"{where['record']} holds no record")
        return record
    argv = bot_serve.client_argv(address, where["key"], where["user"], where["known_hosts"],
                                 f"{SERVICE} {REMOVED}")  # fmt: skip
    try:
        done = proc.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    except proc.TimeoutExpired:
        raise OSError(f"{host} did not answer within {timeout} s") from None
    if done.returncode != 0:
        last = ([line for line in done.stderr.splitlines() if line.strip()] or [f"exit {done.returncode}"])[
            -1
        ]
        raise OSError(f"{host}: {last.strip()[:200]}")
    record = json.loads(done.stdout)
    if not isinstance(record, dict):
        raise ValueError(f"{host} answered no record: {done.stdout.strip()[:80]!r}")
    return record


def serve(cfg, original):
    """The answer to the service's request ORIGINAL (`removed`, nothing else): the record
    as JSON, {} before the first run."""
    bot_serve.request(original, {REMOVED: (0,)})
    if not cfg["removed"]:
        raise bot_serve.Error("this host keeps no record of the cleanup's removals")
    try:
        with open(cfg["removed"], encoding="utf-8") as f:
            return json.dumps(json.load(f), sort_keys=True)
    except FileNotFoundError:
        return "{}"


def label(path, entry):
    """A unit as the run says it: a folder with its files counted."""
    return f"{escape(path)}/ ({entry.get('files', 1)} files)" if entry.get("dir") else escape(path)


def list_entries(due):
    """{login: [(due or None, bytes, files, path)]}: each person's list entries, one per
    unit (a folder's path ends in /)."""
    out = defaultdict(list)
    for path, entry in due.items():
        shown = path + os.sep if entry.get("dir") else path
        out[entry["user"]].append((entry["due"], entry.get("bytes", 0), entry.get("files", 1), shown))
    return out


def list_text(cfg, entries, held, now):
    """A person's list file: a header, then one line per entry, earliest first, those
    without a date last."""
    head = [
        f"{HEADER}, written {time.strftime('%Y-%m-%d %H:%M', time.localtime(now))}",
        f"# stale_days={cfg['stale_days']} grace_days={cfg['grace_days']} mode={cfg['mode']} clock={cfg['clock']}"
        + (f" above_fill={cfg['above_fill']:g}" if cfg.get("above_fill") is not None else ""),
        "# An entry with a DATE goes then unless used before (read or written). A PATH ending in /",
        "# is a folder: it goes whole, with its FILES files, and using any file in it keeps it",
        "# whole. `usage storage` shows the list with what was used since. DATE<TAB>BYTES<TAB>FILES<TAB>PATH",
    ]
    if cfg.get("above_fill") is not None:
        head.append(f"# While the filesystem is over {100 * cfg['above_fill']:g}% full the entries unused longest get"
                    f" a DATE, {cfg['grace_days']} days ahead, and you a DM. -: no DATE, nothing goes.")  # fmt: skip
    if not enforcement.acts(cfg["mode"]):
        head.append(f"# The cleanup is on {cfg['mode']}: nothing is removed. DATE is when it would go.")
    if held:
        head.append(f"# {held} were deferred once because you had running jobs: they go on their date"
                    " even if jobs still run then, unless used.")  # fmt: skip
    lines = [
        f"{time.strftime('%Y-%m-%d', time.localtime(when)) if when else NO_DATE}\t{nbytes}\t{n}\t{escape(p)}"
        for when, nbytes, n, p in sorted(entries, key=lambda e: (e[0] or float("inf"), e[3]))
    ]
    return "\n".join(head + lines) + "\n"


def write_lists(host, cfg, due, now, say):
    """Each active person's list file, or none where nothing of theirs is due."""
    mine = list_entries(due)
    held = defaultdict(int)
    for entry in due.values():
        held[entry["user"]] += entry.get("files", 1) if entry.get("deferred") else 0
    for login, uid in sorted(cfg["people"].items()):
        directory = os.path.join(cfg["root"], login)
        try:
            if not stat.S_ISDIR(host.lstat(directory).st_mode):
                continue
            if mine.get(login):
                text = list_text(cfg, mine[login], held[login], now)
                host.write_list(directory, cfg["list_name"], text, int(uid))
            else:
                host.remove_list(directory, cfg["list_name"])
        except OSError as e:
            say(f"could not write the list of {login}: {e}")


def metrics(cfg, due, done, scanned, truncated, now, candidates=(), sized=((), {}), clock_known=True,
            projects=None):  # fmt: skip
    values = cleanup.values(cfg["root"], candidates, now, sized) if candidates is not None else {}
    if projects is not None:  # kept: each one's last use (cleanup.project_values)
        values.update(cleanup.project_values(cfg["root"], projects, cfg["stale_days"]))
    per, listed = defaultdict(lambda: [0, 0, None, 0, 0]), defaultdict(lambda: [0, 0])
    for entry in due.values():
        listed[entry["user"]][0] += entry.get("files", 1)
        listed[entry["user"]][1] += entry.get("bytes", 0)
        if entry["due"] is None:
            continue
        p = per[entry["user"]]
        p[0] += entry.get("files", 1)
        p[1] += entry.get("bytes", 0)
        p[2] = entry["due"] if p[2] is None else min(p[2], entry["due"])
        p[3] += entry.get("files", 1) if entry.get("deferred") else 0
        p[4] = max(p[4], entry["dated"])
    for user, (n, nbytes) in sorted(listed.items()):
        values[key("scratch_space_purge_listed_files", user=user)] = n
        values[key("scratch_space_purge_listed_bytes", user=user)] = nbytes
    for user, (n, nbytes, nxt, held, dated) in sorted(per.items()):
        values[key("scratch_space_purge_due_files", user=user)] = n
        values[key("scratch_space_purge_deferred_files", user=user)] = held
        values[key("scratch_space_purge_due_bytes", user=user)] = nbytes
        values[key("scratch_space_purge_next_timestamp_seconds", user=user)] = int(nxt)
        values[key("scratch_space_purge_listed_timestamp_seconds", user=user)] = int(dated)
        values[key("scratch_space_purge_untold_files", user=user)] = done["untold"].get(user, 0)
    values[key("scratch_space_purge_notice_known")] = int(done["known"])
    values[key("scratch_space_purge_above_fill")] = cfg.get("above_fill") or 0
    values[key("scratch_space_purge_down_to_fill")] = cfg.get("down_to_fill") or cfg.get("above_fill") or 0
    if done.get("fill") is not None:
        values[key("scratch_space_purge_fill_ratio")] = round(done["fill"], 4)
    values[key("scratch_space_purge_removed_files")] = done["removed"]
    values[key("scratch_space_purge_removed_bytes")] = done["bytes"]
    for user, mine in sorted(done.get("people", {}).items()):
        values[key("scratch_space_purge_user_removed_files", user=user)] = mine["files"]
        values[key("scratch_space_purge_user_removed_bytes", user=user)] = mine["bytes"]
        values[key("scratch_space_purge_user_removed_timestamp_seconds", user=user)] = int(now)
    values[key("scratch_space_purge_would_remove_files")] = done["would"]
    values[key("scratch_space_purge_would_remove_bytes")] = done["would_bytes"]
    values[key("scratch_space_purge_enforced")] = int(enforcement.acts(cfg.get("mode", enforcement.ENFORCE)))
    values[key("scratch_space_purge_clock_known", clock=cfg.get("clock", cleanup.ACCESS))] = int(clock_known)
    values[key("scratch_space_purge_scanned_files")] = scanned
    values[key("scratch_space_purge_truncated")] = int(truncated)
    values[key("scratch_space_purge_stale_days")] = cfg["stale_days"]
    values[key("scratch_space_purge_projects_kept")] = int(cfg.get("projects_kept", False))
    values[key("scratch_space_last_success_timestamp_seconds")] = int(now)
    return render(values)


NOTHING_DONE = {"removed": 0, "bytes": 0, "untold": {}, "known": True, "would": 0, "would_bytes": 0,
                "fill": None}  # fmt: skip


def purge(host, cfg, now, check=False, say=print, clock_known=cleanup.clock_known):
    """One daily run; with CHECK, says what it would remove and changes nothing. First of
    all the filesystem must record what the clock reads (cleanup.clock_known): where it
    does not, nothing is listed or removed, every list goes and every clock starts again
    once it does."""
    shares.require(cfg["root"])
    known, how = clock_known(cfg["root"], cfg["clock"])
    say(f"clock: {cfg['clock']} ({how}); mode: {cfg['mode']}")
    state = load_state(cfg["state"])
    folders = cleanup.Folders([os.path.join(cfg["root"], login) for login in cfg["people"]]
                              + [os.path.join(cfg["projects"], d) for d in projects_of(host, cfg)])  # fmt: skip
    units, scanned, truncated, unseen = scan(host, cfg, now, folders)
    if not known:
        say(f"the {cfg['clock']} clock is unknown here: nothing is listed or removed this run")
        due, done, candidates = {}, dict(NOTHING_DONE), []
    else:
        why = restart_why(state, cfg["mode"])
        if why:
            say(f"every date starts again: {why}")
        candidates = folders.ranked(now, cfg["stale_days"], cfg["cleanup_top"])
        due = plan(cfg, units, state, unseen, now, restart=bool(why))
        try:
            fill = schedule(host, cfg, due, now, say)
        except OSError as e:
            say(f"the fill of {cfg['root']} could not be read ({e.strerror}): no date is given and nothing is"
                " removed this run")  # fmt: skip
            done = dict(NOTHING_DONE)
        else:
            done = remove(host, cfg, due, now, check, say, fill)
    if truncated:
        say(f"the walk stopped at max_entries ({cfg['max_entries']}): what it did not reach keeps its dates")
    if check:
        return
    write_atomic(
        cfg["state"], json.dumps({"version": STATE_VERSION, "mode": cfg["mode"], "due": due}), mode=0o600
    )
    if cfg.get("removed"):
        write_atomic(cfg["removed"], removed_text(done, now), mode=0o600)
    write_lists(host, cfg, due, now, say)
    write_textfile(
        cfg["textfile"],
        metrics(
            cfg,
            due,
            done,
            scanned,
            truncated,
            now,
            candidates,
            folders.sized(),
            known,
            folders.under(cfg["projects"]) if known and cfg.get("projects_kept") else None,
        ),
        cfg["textfile_kept"],
    )


# What a person sees.


def list_row(line):
    """(due date, bytes, files, path) of one entry line of a list file, or None for a
    comment. A path ending in / is a folder of FILES files."""
    if line.startswith("#"):
        return None
    parts = line.rstrip("\n").split("\t", 3)
    if len(parts) != 4:
        return None
    return parts[0], int(parts[1]), int(parts[2]), unescape(parts[3])


def read_list(text, settings=None):
    """(stale_days, [(due date, bytes, files, path)]) of a list file's TEXT; SETTINGS
    (a dict), when given, gets its header's words (stale_days, mode, clock, above_fill)."""
    stale, rows = None, []
    for line in text.splitlines():
        if line.startswith("#"):
            for word in line[1:].split():
                name, sep, value = word.partition("=")
                if sep and name in ("stale_days", "mode", "clock", "above_fill"):
                    if settings is not None:
                        settings[name] = value
                    if name == "stale_days":
                        stale = int(value)
            continue
        row = list_row(line)
        if row:
            rows.append(row)
    return stale, rows


def summarize_list(lines):
    """(files, bytes, first due date or None) of a list file's LINES: the totals `usage
    disk` gives for the entries past the ones it shows."""
    n, total, first = 0, 0, None
    for line in lines:
        row = list_row(line)
        if row:
            n, total = n + row[2], total + row[1]
            if row[0] != NO_DATE:
                first = row[0] if first is None or row[0] < first else first
    return n, total, first


def show(host, root, login, now, list_name=LIST_NAME, top=None):
    """What of LOGIN's is due to go, each entry looked at again (a file by the list's
    clock, a folder by its own modification time; a file used deep in a folder shows at
    the next run): (text, exit status). With TOP, only the first TOP entries are
    looked at and listed (the counts say the rest)."""
    path = os.path.join(root, login, list_name)
    said = {}
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            if top is None:
                stale, rows = read_list(f.read(), said)
                listed = None
            else:
                head_lines = []
                for line in f:
                    head_lines.append(line)
                    if sum(1 for x in head_lines if not x.startswith("#")) >= top:
                        break
                stale, rows = read_list("".join(head_lines), said)
                rest_n, rest_b, _ = summarize_list(f)
                listed = (
                    (sum(r[2] for r in rows) + rest_n, sum(r[1] for r in rows) + rest_b) if rest_n else None
                )
    except FileNotFoundError:
        return f"Nothing of yours on {root} is due for removal.\n", 0
    stale = stale or 60
    cutoff = now - stale * DAY
    clock = said.get("clock", cleanup.ACCESS)
    acts = enforcement.acts(said.get("mode", enforcement.ENFORCE))
    out, due_n, due_b, open_n, open_b, spared = [], 0, 0, 0, 0, 0
    for date, nbytes, n, p in rows:
        folder = p.endswith(os.sep)
        try:
            st = host.lstat(p.rstrip(os.sep) if folder else p)
        except OSError:
            status = "gone"
        else:
            used = dir_use(st, clock) if folder else last_use(st, clock)
            if used >= cutoff:
                status = f"spared (used {time.strftime('%Y-%m-%d', time.localtime(used))})"
                spared += 1
            elif date == NO_DATE:
                status = "listed, no date"
                open_n += n
                open_b += nbytes
            else:
                status = f"goes {date}" if acts else f"would go {date}"
                due_n += n
                due_b += nbytes
        out.append(f"{status:<26} {size(nbytes):>8} {n:>9,}  {escape(p)}")
    whole = " A folder (ending in /) goes whole, and using any file in it keeps it whole."
    try:  # the list is its owner's file: a header word they changed is no level
        level = float(said.get("above_fill", ""))
    except ValueError:
        level = None
    if level:
        whole += (f" While {root} is over {100 * level:g}% full the files unused longest get a date, and you a DM;"
                  " without a date nothing goes.")  # fmt: skip
    if not acts:
        whole += f" The cleanup is on {said.get('mode')}: nothing is removed; each date is when it would go."
    head = (
        f"Files of yours on {root} unused for {stale} days: each with a date goes then unless you use it"
        f" (read or write) before. {due_n:,} due ({size(due_b)}), {open_n:,} without a date ({size(open_b)}),"
        f" {spared} spared since the list was written." + whole
    )
    if listed:
        head = (
            f"Files of yours on {root} unused for {stale} days: {listed[0]:,} listed ({size(listed[1])}),"
            f" each with a date going then unless you use it (read or write) before.{whole} The first {len(rows)}"
            " entries:"
        )
    return "\n".join([head, "", f"{'STATUS':<26} {'SIZE':>8} {'FILES':>9}  PATH", *out]) + "\n", 0


USAGE = "python3 -m cluster_tools.scratch_space CONFIG.json purge [--check] | serve"


def main(argv=None):
    """The cleanup, as root from its timer (scratch-space-purge.service): what each person
    sees of it is usage storage (cluster_tools.disk_usage, through show above)."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[1:] not in (["purge"], ["purge", "--check"], ["serve"]):
        print(f"usage: {USAGE}", file=sys.stderr)
        return CANNOT_RUN

    def run():
        if argv[1] == "serve":
            print(serve(load_config(argv[0]), os.environ.get("SSH_ORIGINAL_COMMAND")))
            return 0
        purge(Host(), load_config(argv[0]), time.time(), check=argv[2:] == ["--check"])
        return 0

    return run_main("scratch-space-purge", run)


if __name__ == "__main__":
    sys.exit(main())
