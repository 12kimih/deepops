"""cleanup: the folders worth cleaning on a filesystem, one way for every scanner.

    walk(host, top, dev, skip, budget[, dirs]) -> (path, lstat) of every file under TOP
    folders = Folders(bases)                 add(path, owner, size, used) per file
    folders.ranked(now, stale_days, top)     -> the TOP folders, most worth cleaning first
    values(filesystem, ranked, now)          -> their textfile metrics (cluster_tools.prom)
    folders.under(parent)                    -> each collaboration folder's last use
    project_values(filesystem, uses, stale_days) -> their metrics (ProjectFolderUnused)

A folder is a directory one level below a base (a person's directory, a collaboration
folder): /home/alice/old-runs, /scratch/projects/vision/cache. Its size is its files'
total, its last use the newest of its files' (last_use: by its clock) and of its
directories' (dir_use), its owner whoever holds most of its bytes. It is worth cleaning when it has gone
unused past the stale period: ranked by size times the days past it, so a large folder
long unused comes first. The figures are exported as metrics, one series per folder:

  disk_cleanup_candidate_bytes{filesystem, path, user}
  disk_cleanup_candidate_unused_days{filesystem, path, user}
  disk_cleanup_scan_timestamp_seconds{filesystem}

and the daily disk report (cluster_tools.disk_report) lists them; nothing is removed
here. The same walk sizes every folder, so nobody walks their own tree to find what
is large (a du of a home on a server of hard disks is the load the scan exists to
spare): each person's SIZED_TOP largest folders with their file counts, and the rest of
theirs as one figure, one series per folder:

  disk_folder_bytes{filesystem, path, user}    disk_folder_files{filesystem, path, user}
  disk_folder_rest_bytes{filesystem, user}     disk_folder_rest_files{filesystem, user}
  disk_folder_rest_folders{filesystem, user}

which `usage storage` lists (cluster_tools.disk_usage). The collaboration folders the
cluster keeps (no cleanup removes from them: the scratch space's with
scratch_space_projects_kept, the shared space's always) are each told to the
administrators once unused past the stale period, from the same walk:

  project_folder_last_used_timestamp_seconds{filesystem, project}
  project_folder_stale_seconds{filesystem} The scanners: cluster_tools.disk_quota (scan, weekly, the home server) and
cluster_tools.scratch_space (its daily purge walk, no second one).

When a file was last used is a clock (CLOCKS), each cleanup's setting:
  access         the latest of its access, modification and status change times (a
                 directory: its modification and change times; its access time moves
                 with anyone's listing)
  modification   the later of its modification and status change times (a directory's
                 too): writes, creation, renames and copies in; reads never count
Both count the status change time: a move from another filesystem (mv, rsync -a, cp -a)
keeps the access and modification times the data had there, often months old, and only
the change time says it arrived; without it data moved in today would be due at once.
The access clock is only as good as the filesystem's record of reads, which
clock_known() reads from the mount table (/proc/self/mountinfo) before anything is
judged: noatime records none, so there it is unknown and a cleanup removes nothing; an
NFS mount keeps its access times on its server, whose options this host cannot see, so
there too. relatime (mount(8), the kernel's relatime_need_update) records a read when
the access time is not later than the modification or change time, or is a day old or
more; strictatime every read. Even a recorded clock misses reads an NFS client serves
from its own cache: nfs(5), "File timestamp maintenance": "application reads, which
normally update atime, are not reflected to the server where a file's atime is actually
maintained" (docs/slurm-cluster/scratch.md says what that means for a cleanup).
Python 3.9 or newer, standard library only.
"""

import os
import stat
from collections import defaultdict

from .prom import key

DAY = 86400
# How many of a person's folders are sized one by one: a bound on the series a home
# with thousands of entries makes; the rest of theirs is one figure, so the sum is whole.
SIZED_TOP = 50


def open_dir(path, flags=0, dir_fd=None):
    """A descriptor of the directory PATH whose listing leaves no trace. Reading a directory
    moves its access time (relatime: once a day), so a walk of a large tree without this
    writes an inode per directory, through the journal, and keeps a directory that
    systemd-tmpfiles ages by access from ever aging. O_NOATIME is for the directory's
    owner and root (open(2)); anyone else's walk reads without it."""
    flags |= os.O_RDONLY | os.O_DIRECTORY
    try:
        return os.open(path, flags | os.O_NOATIME, dir_fd=dir_fd)
    except PermissionError:
        return os.open(path, flags, dir_fd=dir_fd)


def scandir(path, flags=0, dir_fd=None):
    """os.scandir of PATH read through open_dir. Its entries are good for their name and
    type alone: their own stat and path belong to a descriptor closed by then."""
    fd = open_dir(path, flags, dir_fd)
    try:
        return os.scandir(fd)  # on a duplicate of its own
    finally:
        os.close(fd)


def names(path, flags=0, dir_fd=None):
    """The names in the directory PATH, read through open_dir."""
    with scandir(path, flags, dir_fd) as entries:
        return [e.name for e in entries]


class Disk:
    """What walk() reads through where no host of the caller's stands in."""

    lstat = staticmethod(os.lstat)
    scandir = staticmethod(scandir)


def walk(host, top, dev, skip, budget, dirs=None):
    """(path, lstat) of every regular file and symbolic link under TOP (str) on device
    DEV, never following a link nor entering another filesystem, SKIP (paths) left out and
    the shares mounted there too, unasked (shares.below);
    BUDGET ([n]) counts the entries looked at down to 0, which stops the walk. DIRS, when
    given, is called (path, lstat) for each directory below TOP it enters. HOST has
    scandir and lstat (Disk's, or a test's).

    What it holds is the directories still to enter (depth first, so the siblings on
    the way down) and one directory's entry at a time: a directory's listing is read as
    it streams, never kept whole (a directory of millions of files is millions of
    entries). Most of the memory a walk of a large tree is charged for is the kernel's,
    not this: each inode and directory entry it looks up stays in the kernel's caches,
    charged to the walk's cgroup (Documentation/admin-guide/cgroup-v2.rst, "Memory":
    "Kernel data structures such as dentries and inodes"), which the units that walk
    bound with MemoryHigh= (the weekly home scan's peaked at 107 GiB without it)."""
    from . import shares  # it reads the types below

    skip = {*skip, *shares.below(top)}
    stack = [top]
    while stack:
        path = stack.pop()
        try:
            entries = host.scandir(path)
        except OSError:
            continue
        try:
            for entry in entries:
                if budget[0] <= 0:
                    return
                budget[0] -= 1
                child = os.path.join(path, entry.name)
                if child in skip:
                    continue
                try:
                    st = host.lstat(child)
                except OSError:
                    continue
                if st.st_dev != dev:
                    continue
                if stat.S_ISDIR(st.st_mode):
                    stack.append(child)
                    if dirs is not None:
                        dirs(child, st)
                elif stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode):
                    yield child, st
        except OSError:
            continue  # the directory went while it was read
        finally:
            close = getattr(entries, "close", None)
            if close:
                close()


# The clocks a cleanup may judge by, its setting's values (see the module's text).
ACCESS, MODIFICATION = "access", "modification"
CLOCKS = (ACCESS, MODIFICATION)
# Filesystems whose access times live on another host: not knowable from here.
from .fstypes import NETWORK_FSTYPES as REMOTE_TYPES  # noqa: E402  (the one list, plugins/module_utils)

MOUNTINFO = "/proc/self/mountinfo"


def last_use(st, clock=ACCESS):
    """When a file was last used by CLOCK: written or its inode changed (created, renamed,
    moved in from another filesystem with its old times kept), and by the access clock
    read too."""
    if clock == MODIFICATION:
        return max(st.st_mtime, st.st_ctime)
    return max(st.st_atime, st.st_mtime, st.st_ctime)


def dir_use(st, clock=ACCESS):
    """When a directory was last used, by either CLOCK: an entry made, removed or renamed
    in it (its modification time) or its inode changed (moved in, its owner or mode set).
    Never its access time: anyone's listing of it moves that."""
    return max(st.st_mtime, st.st_ctime)


def unescape_mount(field):
    """A mountinfo path field: spaces, tabs, newlines and backslashes are octal escapes."""
    out, i = [], 0
    while i < len(field):
        if field[i] == "\\" and field[i + 1 : i + 4].isdigit():
            out.append(chr(int(field[i + 1 : i + 4], 8)))
            i += 4
        else:
            out.append(field[i])
            i += 1
    return "".join(out)


def mount_of(path, text=None):
    """(mount point, filesystem type, per-mount options, superblock options) of the mount
    PATH is on, from /proc/self/mountinfo (TEXT, a test's): the longest mount point above
    PATH, the last mounted where several share one. None when nothing matches. PATH's links
    are followed without asking a share anything (shares.lands): os.path.realpath waited for
    a file server that was gone, and a backup's other destinations with it."""
    from . import path_placement, shares  # shares reads the types below

    if text is None:
        text = path_placement.mount_text(MOUNTINFO)
    path = shares.lands(path, text)
    best = None
    for fields, rest in path_placement.rows(text):
        if len(rest) < 3:
            continue
        point = unescape_mount(fields[4])
        if not (path == point or path.startswith(point.rstrip("/") + "/")):
            continue
        if best is None or len(point) >= len(best[0]):
            best = (point, rest[0], set(fields[5].split(",")), set(rest[2].split(",")))
    return best


def clock_known(path, clock, text=None):
    """(whether the filesystem PATH is on records what CLOCK reads, why not or how), from
    the mount table. The modification clock always is; the access clock not on a noatime
    mount (no reads recorded) nor on a network filesystem (its server keeps the times)."""
    if clock == MODIFICATION:
        return True, "modification and change times"
    try:
        found = mount_of(path, text)
    except OSError as e:
        return False, f"the mount table cannot be read: {e}"
    if found is None:
        return False, f"{path} is on no mount in {MOUNTINFO}"
    point, fstype, opts, _ = found
    if fstype in REMOTE_TYPES or fstype.startswith("fuse"):
        return (
            False,
            f"{point} is {fstype}: its access times are kept by its server, whose options are not seen here",
        )
    if "noatime" in opts:
        return False, f"{point} is mounted noatime: reads are not recorded"
    kind = "relatime" if "relatime" in opts else "strictatime"
    return True, f"access and modification times, {point} {kind}"


class Folders:
    """Each folder's size, last use and bytes per owner, from its files."""

    def __init__(self, bases):
        # Deepest first, so a base inside another (a projects directory) wins.
        self.bases = sorted((b.rstrip("/") for b in bases), key=lambda b: -len(b))
        self.size = defaultdict(int)
        self.files = defaultdict(int)
        self.used = defaultdict(float)
        self.owners = defaultdict(lambda: defaultdict(int))

    def folder(self, path):
        """PATH's folder: its base and the first component below it (the base itself for
        a file directly in it), or None outside every base."""
        for base in self.bases:
            if path.startswith(base + "/"):
                rest = path[len(base) + 1 :]
                return os.path.join(base, rest.split("/", 1)[0]) if "/" in rest else base
        return None

    def add(self, path, owner, size, used):
        name = self.folder(path)
        if name is None:
            return
        self.size[name] += size
        self.files[name] += 1
        self.used[name] = max(self.used[name], used)
        self.owners[name][owner] += size

    def touch(self, path, used):
        """A directory at PATH used at USED (dir_use): its folder's last use, no file."""
        name = self.folder(path)
        if name is not None:
            self.used[name] = max(self.used[name], used)

    def under(self, parent):
        """{name: last use} of each folder directly under PARENT (a collaboration
        folder) that the walk found anything in: its newest file or directory."""
        out = {}
        for path, used in self.used.items():
            rel = os.path.relpath(path, parent)
            if rel not in (".", "..") and not rel.startswith(".." + os.sep):
                name = rel.split(os.sep)[0]
                out[name] = max(out.get(name, 0), used)
        return out

    def owner(self, name):
        """Who holds most of folder NAME's bytes (the last by name where they tie): None
        where that is no person (root, a service), as the caller names such files' owner."""
        return max(self.owners[name].items(), key=lambda kv: (kv[1], kv[0] or ""))[0]

    def ranked(self, now, stale_days, top):
        """[{path, user, bytes, unused_days}] of the TOP folders unused past STALE_DAYS,
        by bytes times the days past it, most first."""
        out = []
        for name, nbytes in self.size.items():
            unused = int((now - self.used[name]) // DAY)
            user = self.owner(name)
            if unused <= stale_days or nbytes <= 0 or user is None:  # nobody's to clean
                continue
            out.append({"path": name, "user": user, "bytes": nbytes, "unused_days": unused})
        out.sort(key=lambda c: (-(c["bytes"] * (c["unused_days"] - stale_days)), c["path"]))
        return out[:top]

    def sized(self, top=SIZED_TOP):
        """([{path, user, bytes, files}], {user: {folders, bytes, files}}): every person's
        TOP largest folders, each person's largest first, and the rest of theirs summed.
        A folder is its owner's (who holds most of its bytes); a base's own files (those
        directly in it) are the folder of the base's path."""
        mine = defaultdict(list)
        for name, nbytes in self.size.items():
            user = self.owner(name)
            if user is not None:
                mine[user].append((nbytes, name))
        listed, rest = [], {}
        for user in sorted(mine):
            ordered = sorted(mine[user], key=lambda f: (-f[0], f[1]))
            listed += [
                {"path": n, "user": user, "bytes": b, "files": self.files[n]} for b, n in ordered[:top]
            ]
            if ordered[top:]:
                rest[user] = {
                    "folders": len(ordered[top:]),
                    "bytes": sum(b for b, _ in ordered[top:]),
                    "files": sum(self.files[n] for _, n in ordered[top:]),
                }
        return listed, rest


def values(filesystem, ranked, now, sized=((), {})):
    """The metrics of FILESYSTEM's RANKED folders and of its SIZED ones (Folders.sized),
    as {key: value} (cluster_tools.prom)."""
    out = {}
    listed, rest = sized
    for f in listed:
        labels = {"filesystem": filesystem, "path": f["path"], "user": f["user"]}
        out[key("disk_folder_bytes", **labels)] = f["bytes"]
        out[key("disk_folder_files", **labels)] = f["files"]
    for user, r in rest.items():
        for figure in ("bytes", "files", "folders"):
            out[key(f"disk_folder_rest_{figure}", filesystem=filesystem, user=user)] = r[figure]
    for c in ranked:
        labels = {"filesystem": filesystem, "path": c["path"], "user": c["user"]}
        out[key("disk_cleanup_candidate_bytes", **labels)] = c["bytes"]
        out[key("disk_cleanup_candidate_unused_days", **labels)] = c["unused_days"]
    out[key("disk_cleanup_scan_timestamp_seconds", filesystem=filesystem)] = int(now)
    return out


def project_values(filesystem, uses, stale_days):
    """{key: value} of each kept collaboration folder's last use on FILESYSTEM (USES,
    Folders.under) and the time after which one counts as unused (ProjectFolderUnused)."""
    out = {key("project_folder_stale_seconds", filesystem=filesystem): int(stale_days * DAY)}
    for name, used in sorted(uses.items()):
        out[key("project_folder_last_used_timestamp_seconds", filesystem=filesystem, project=name)] = int(
            used
        )
    return out
