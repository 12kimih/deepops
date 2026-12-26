"""people_renumber: a host's own accounts moved onto the roster's numbers
(playbooks/utilities/people-renumber.yml). A host whose accounts were made by hand gives
the same person another UID than the roster's (and the other hosts'); roles/local_accounts
refuses to renumber an account, so the move is this one step, with nobody logged in.

    people-renumber plan  [--config PATH]               what would change; nothing changes
    people-renumber apply [--config PATH] [--spare PID]

For each roster person with an account here: their UID, the GID of their own group (the
group of their login's name) and their subordinate ID ranges (/etc/subuid, /etc/subgid,
lines they have already) become the roster's. apply, in this order:

  1. takes lckpwdf(3), held until the end, so that nothing changes an account meanwhile and
     the files of step 6 can be written; refuses when a number wanted is held by an account,
     group or range that is not moved (a service's, a person not in the roster's), when an
     entry has no numbers to read, when a directory step 5 would set aside has its place
     taken, or when an earlier apply stopped while it walked the files (its record says
     walking: the files are then partly moved and a second walk would move some twice; see
     the record)
  2. /run/nologin: nobody but root logs in until the end (pam_nologin(8))
  3. ends every process of an old UID or subordinate ID (TERM, then KILL), but those of
     PID --spare and its ancestors (the session that runs apply) and its own
  4. walks every local filesystem once (by device: a bind mount is the same files) and
     gives each file, directory and link its new owner and group, read from its owner
     before the walk (so a number one person leaves and another takes moves once); a file
     of several links once; the set-user-ID and set-group-ID bits chown(2) clears put back;
     POSIX ACL entries naming a moved number renumbered too; a file's capabilities, which
     chown clears too, put back
  5. renames each directory named by a moved UID (uid_dirs: enroot's and Podman's
     per-person ones) to the new UID's name; every old one is set aside first, so names
     that swap move once, and one already at a new name (made ahead for the roster's
     UID) is kept beside it, .before-renumber added
  6. writes /etc/passwd, /etc/group, /etc/subuid, /etc/subgid (each file replaced whole, the
     copies before it kept in the record)
  7. removes /run/nologin (also when a step failed: nobody, administrators included, could
     log in otherwise)

The session spared keeps running with its old UID: once apply returns, it ends (a new
login has the new one). The record (CONFIG record, root's): state.json with the plan, the
counts and walking or done.

CONFIG (JSON, the playbook): people ({login: {uid, gid}}), subids ({login: {start,
count}}), record (a directory); optional: workers (threads per filesystem, 16), uid_dirs
(absolute paths, {uid} in the last name), groups ({name: gid}: other local groups moved
too, a shared group made by hand that holds a number the roster gives a person).
Python 3.9 or newer, standard library only.
"""

import argparse
import ctypes
import datetime
import errno
import json
import os
import queue
import shutil
import signal
import stat
import struct
import sys
import threading
import time
from contextlib import contextmanager

from . import cleanup, config, files, path_placement, procfs, shares
from .cleanup import unescape_mount
from .cli import run_main
from .exits import CannotRun
from .files import write_atomic

PATH = "/etc/cluster-tools/people-renumber.json"
CONFIG_KEYS = {"people": dict, "subids": dict, "record": str}
CONFIG_OPTIONAL = {"workers": int, "uid_dirs": list, "groups": dict}
WORKERS = 16
NOLOGIN = "/run/nologin"
CLOSED = "Accounts are being renumbered; logins are back in a few minutes.\n"
ETC = "/etc"
DATABASES = ("passwd", "group", "subuid", "subgid")
# Filesystems that keep owners on disk; the others (tmpfs, proc, a network one) are not
# this host's files or are gone at the next boot.
LOCAL_FSTYPES = frozenset({"ext2", "ext3", "ext4", "xfs", "btrfs", "f2fs", "jfs"})
ACL_ACCESS, ACL_DEFAULT = "system.posix_acl_access", "system.posix_acl_default"
CAPABILITY = "security.capability"
ACL_USER, ACL_GROUP = 0x02, 0x08
# The fields of an entry that are numbers.
NUMBERS = {"passwd": (2, 3), "group": (2,), "subuid": (1, 2), "subgid": (1, 2)}
# What move_uid_dirs adds to a name while it moves, and for good to one made ahead.
ASIDE, KEPT = ".renumbering", ".before-renumber"


def load_config(path):
    cfg = config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL)
    for key, fields in (("people", ("uid", "gid")), ("subids", ("start", "count"))):
        bad = [
            k
            for k, v in cfg[key].items()
            if not isinstance(v, dict) or not all(isinstance(v.get(f), int) for f in fields)
        ]
        if bad:
            raise config.ConfigError(f"{path}: {key}: each a {{{', '.join(fields)}}} of numbers: {bad}")
    if not os.path.isabs(cfg["record"]):
        raise config.ConfigError(f"{path}: record: an absolute path: {cfg['record']!r}")
    bad = sorted(k for k, v in cfg.get("groups", {}).items() if not isinstance(v, int) or k in cfg["people"])
    if bad:
        raise config.ConfigError(f"{path}: groups: a GID each, of groups no person's own: {bad}")
    bad = [
        d
        for d in cfg.get("uid_dirs", [])
        if not isinstance(d, str) or not os.path.isabs(d) or "{uid}" not in os.path.basename(d)
    ]
    if bad:
        raise config.ConfigError(f"{path}: uid_dirs: absolute paths with {{uid}} in the last name: {bad}")
    return cfg


def read_lines(etc=ETC):
    """{database: [line, ...]} of the four files (a missing subuid or subgid: none). A line
    ends at a newline alone: splitlines() ends one at a form feed too, which a name may
    have."""
    out = {}
    for name in DATABASES:
        path = os.path.join(etc, name)
        try:
            with open(path, encoding="utf-8") as f:
                text = f.read()
        except FileNotFoundError:
            text = ""
        except UnicodeDecodeError as e:
            raise CannotRun(f"{path}: not UTF-8: {e}") from None
        out[name] = text.removesuffix("\n").split("\n") if text else []
    return out


def _fields(name, lines):
    """The fields of each entry of the database NAME, or CannotRun naming one without its
    numbers."""
    out = []
    for line in lines[name]:
        if not line or line.startswith("#"):
            continue
        fields = line.split(":")
        try:
            [int(fields[at]) for at in NUMBERS[name]]
        except (IndexError, ValueError):
            raise CannotRun(f"/etc/{name}: an entry without its numbers: {line!r}") from None
        out.append(fields)
    return out


def plan(cfg, lines):
    """{uids: {old: new}, gids: {old: new}, subuids: [[old_start, count, new_start]],
    subgids: [...], accounts: [[login, old, new]], groups: [[name, old, new]], refused:
    [why]} from CFG and LINES (read_lines). Numbers as the roster wants them; nothing that
    already matches."""
    people = cfg["people"]
    passwd, group = _fields("passwd", lines), _fields("group", lines)
    uids, gids, accounts, groups, refused = {}, {}, [], [], []
    for f in passwd:
        want = people.get(f[0])
        if want and int(f[2]) != int(want["uid"]):
            uids[int(f[2])] = int(want["uid"])
            accounts.append([f[0], int(f[2]), int(want["uid"])])
    others = cfg.get("groups", {})
    for f in group:
        want = int(people[f[0]]["gid"]) if f[0] in people else others.get(f[0])
        if want is not None and int(f[2]) != int(want):
            gids[int(f[2])] = int(want)
            groups.append([f[0], int(f[2]), int(want)])
    for f in passwd:
        if int(f[2]) not in uids and int(f[2]) in uids.values():
            refused.append(
                f"UID {f[2]} is wanted by {_who(accounts, int(f[2]))} and held by {f[0]}, which is not moved"
            )
    holders = {}
    for f in group:
        holders.setdefault(int(f[2]), []).append(f[0])
    for gid, names in sorted(holders.items()):
        if gid in gids and len(names) > 1:  # a file's group is a number: whose, no one can tell
            refused.append(f"GID {gid} is held by several groups ({', '.join(names)}); one moves")
    for f in group:
        if int(f[2]) not in gids and int(f[2]) in gids.values():
            refused.append(
                f"GID {f[2]} is wanted by {_who(groups, int(f[2]))} and held by group {f[0]}, which is not moved"
            )
    out = {"uids": uids, "gids": gids, "accounts": accounts, "groups": groups, "refused": refused}
    for name, key in (("subuid", "subuids"), ("subgid", "subgids")):
        out[key] = _ranges(name, _fields(name, lines), cfg["subids"], refused)
    return out


def _who(moves, number):
    return ", ".join(m[0] for m in moves if m[2] == number)


def _ranges(name, fields, subids, refused):
    moves, kept, wanted = [], [], []
    for f in fields:
        want = subids.get(f[0])
        start, count = int(f[1]), int(f[2])
        if not want:
            kept.append((f[0], start, count))
        elif (start, count) != (int(want["start"]), int(want["count"])):
            if count > int(want["count"]):
                refused.append(f"/etc/{name}: {f[0]} has {count} IDs, more than the {want['count']} wanted")
            moves.append([start, count, int(want["start"])])
            wanted.append((int(want["start"]), int(want["count"])))
    for owner, start, count in kept:
        for new, n in wanted:
            if new < start + count and start < new + n:
                refused.append(
                    f"/etc/{name}: the range wanted from {new} overlaps {owner}'s, which is not moved"
                )
    return moves


def mapper(ids, ranges):
    """A function ID -> its new number, or None when it does not move (a range that only
    grows moves none)."""
    ranges = sorted(r for r in ranges if r[0] != r[2])

    def new(number):
        if number in ids:
            return ids[number]
        for start, count, to in ranges:
            if start <= number < start + count:
                return to + number - start
        return None

    return new


def rewritten(lines, moves, subids):
    """LINES (read_lines) with MOVES (plan) applied: the four files as they will be. A range is
    its owner's line by the name (SUBIDS, the config's), never by where it starts: two lines
    may start at one number."""
    uid, gid = mapper(moves["uids"], []), mapper(moves["gids"], [])
    out = {}
    for name in DATABASES:
        out[name] = []
        for line in lines[name]:
            f = line.split(":")
            if line and not line.startswith("#") and len(f) >= 3:
                if name == "passwd":
                    f[2] = str(_or(uid(int(f[2])), f[2]))
                    f[3] = str(_or(gid(int(f[3])), f[3]))
                elif name == "group":
                    f[2] = str(_or(gid(int(f[2])), f[2]))
                elif f[0] in subids:
                    f[1], f[2] = str(subids[f[0]]["start"]), str(subids[f[0]]["count"])
            out[name].append(":".join(f))
    return out


def _or(value, default):
    return default if value is None else value


def filesystems(mountinfo="/proc/self/mountinfo"):
    """[(device, path)] the local filesystems to walk, one path each: the mount of its root
    (a bind mount of a directory in it shows the same files again)."""
    by_device = {}
    for fields, after in path_placement.rows(path_placement.mount_text(mountinfo)):
        if after[0] not in LOCAL_FSTYPES:
            continue
        device, root, path = fields[2], fields[3], unescape_mount(fields[4])
        best = by_device.get(device)
        if best is None or len(root) < len(best[0]):
            by_device[device] = (root, path)
    return sorted((device, path) for device, (root, path) in by_device.items())


def acl_renumbered(value, uid, gid):
    """VALUE (an ACL extended attribute, version 2) with its named users and groups moved,
    or None when none moves."""
    if len(value) < 4 or (len(value) - 4) % 8:
        return None
    out, changed = bytearray(value[:4]), False
    for at in range(4, len(value), 8):
        tag, perm, number = struct.unpack_from("<HHI", value, at)
        to = uid(number) if tag == ACL_USER else gid(number) if tag == ACL_GROUP else None
        if to is not None:
            number, changed = to, True
        out += struct.pack("<HHI", tag, perm, number)
    return bytes(out) if changed else None


class Walk:
    """One filesystem's files given their new owners: WORKERS threads take directories
    from a queue. counts: seen, changed, errors (the first 20 kept)."""

    def __init__(self, device, path, uid, gid, workers=WORKERS):
        self.path, self.uid, self.gid, self.workers = path, uid, gid, workers
        self.device = os.lstat(path).st_dev
        self.shares = shares.below(path)  # /home on another host: even its lstat would wait for it
        self.todo = queue.Queue()
        self.links, self.lock = set(), threading.Lock()
        self.counts = {
            "device": device,
            "path": path,
            "seen": 0,
            "changed": 0,
            "errors": 0,
            "first_errors": [],
        }

    def run(self):
        self.counts["seen"] += 1
        self.counts["changed"] += self.fix(self.path, os.lstat(self.path))
        self.todo.put(self.path)
        threads = [threading.Thread(target=self.worker, daemon=True) for _ in range(self.workers)]
        for t in threads:
            t.start()
        self.todo.join()
        for _ in threads:
            self.todo.put(None)
        for t in threads:
            t.join()
        return self.counts

    def worker(self):
        while True:
            directory = self.todo.get()
            if directory is None:
                self.todo.task_done()
                return
            try:
                self.directory(directory)
            except Exception as e:  # noqa: BLE001  a worker that died would leave the queue unfinished
                self.error(directory, e)
            finally:
                self.todo.task_done()

    def directory(self, directory):
        seen = changed = 0
        try:  # read without moving the directory's access time
            fd = cleanup.open_dir(directory)
        except OSError as e:
            return self.error(directory, e)
        try:
            for name in cleanup.names(".", dir_fd=fd):
                path = os.path.join(directory, name)
                if path in self.shares:
                    continue
                try:
                    st = os.stat(name, dir_fd=fd, follow_symlinks=False)
                except OSError as e:
                    self.error(path, e)
                    continue
                if st.st_dev != self.device:  # another filesystem's mount point: its own walk
                    continue
                seen += 1
                try:
                    changed += self.fix(name, st, fd)
                except OSError as e:
                    self.error(path, e)
                if stat.S_ISDIR(st.st_mode):
                    self.todo.put(path)
        except OSError as e:
            self.error(directory, e)
        finally:
            os.close(fd)
        with self.lock:
            self.counts["seen"] += seen
            self.counts["changed"] += changed

    def moves(self, path, st, held=False):
        """What of PATH moves, as ST (its stat) and its ACLs say: (UID, GID, [(ACL, value)]).
        PATH is never followed, but where it is an entry HELD open: its name in /proc is a
        link to the entry, and of that link itself there is no ACL to read."""
        acls = [] if stat.S_ISLNK(st.st_mode) else self.acls(path, stat.S_ISDIR(st.st_mode), held)
        return self.uid(st.st_uid), self.gid(st.st_gid), acls

    def fix(self, name, st, dir_fd=None):
        """1 when NAME (relative to DIR_FD, when given), whose stat is ST, got a new owner,
        group or ACL. Most files keep theirs and are looked at by name; one that does not is
        held open and looked at again, and what is changed is what is held: whoever writes
        in its directory can put another file in its place at any time."""
        if not stat.S_ISDIR(st.st_mode) and st.st_nlink > 1:
            with self.lock:
                if st.st_ino in self.links:  # one filesystem: the inode number is the file
                    return 0
                self.links.add(st.st_ino)
        if self.moves(name if dir_fd is None else f"/proc/self/fd/{dir_fd}/{name}", st) == (None, None, []):
            return 0
        fd = os.open(name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
        try:
            return self.fix_held(fd, os.fstat(fd))
        finally:
            os.close(fd)

    def fix_held(self, fd, st):
        """fix() of the entry open as FD (O_PATH), whose stat is ST."""
        path = f"/proc/self/fd/{fd}"  # the entry itself, whatever has its name by now
        uid, gid, acls = self.moves(path, st, held=True)
        if uid is None and gid is None and not acls:
            return 0
        if uid is not None or gid is not None:
            caps = self.capabilities(path) if stat.S_ISREG(st.st_mode) else None
            files.give(fd, -1 if uid is None else uid, -1 if gid is None else gid)
            # chown clears the set-ID bits and the file's capabilities (chown(2),
            # capabilities(7)): both are put back as they were.
            if not stat.S_ISLNK(st.st_mode) and st.st_mode & (stat.S_ISUID | stat.S_ISGID):
                os.chmod(path, stat.S_IMODE(st.st_mode))
            if caps is not None:
                os.setxattr(path, CAPABILITY, caps)
        for name, value in acls:
            os.setxattr(path, name, value)
        return 1

    @staticmethod
    def capabilities(path):
        try:
            return os.getxattr(path, CAPABILITY)
        except OSError as e:
            if e.errno in (errno.ENODATA, errno.ENOTSUP):
                return None
            raise

    def acls(self, path, directory, follow=False):
        out = []
        for name in (ACL_ACCESS, ACL_DEFAULT) if directory else (ACL_ACCESS,):
            try:
                value = os.getxattr(path, name, follow_symlinks=follow)
            except OSError as e:
                if e.errno in (errno.ENODATA, errno.ENOTSUP):
                    continue
                raise
            new = acl_renumbered(value, self.uid, self.gid)
            if new is not None:
                out.append((name, new))
        return out

    def error(self, path, e):
        if getattr(e, "errno", None) == errno.ENOENT:  # gone meanwhile (a root service's file)
            return
        with self.lock:
            self.counts["errors"] += 1
            if len(self.counts["first_errors"]) < 20:
                why = getattr(e, "strerror", None) or repr(e)
                self.counts["first_errors"].append(f"{path}: {why}")


def ancestors(pid, proc_root="/proc"):
    """PID and every process above it."""
    out = set()
    while pid > 1 and pid not in out:
        out.add(pid)
        try:
            pid = int((procfs.read(f"{proc_root}/{pid}/stat") or "").rsplit(")", 1)[1].split()[1])
        except (ValueError, IndexError):  # gone
            break
    return out


def processes_of(uids, spared, proc_root="/proc"):
    """PIDs whose real, effective, saved or filesystem UID UIDS(uid) says moves, but SPARED."""
    pids = [int(name) for name in os.listdir(proc_root) if name.isdigit()]
    return [pid for pid in pids if pid not in spared and _moves(uids, pid, proc_root)]


def _moves(uids, pid, proc_root="/proc"):
    said = procfs.fields(procfs.read(f"{proc_root}/{pid}/status")).get("Uid", "")
    return any(uids(int(u)) is not None for u in said.split())


def end_processes(uids, spared, wait=10):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid in processes_of(uids, spared):
            procfs.signal_held(pid, sig, lambda pid=pid: _moves(uids, pid))
        deadline = time.monotonic() + wait
        while processes_of(uids, spared) and time.monotonic() < deadline:
            time.sleep(0.5)
    left = processes_of(uids, spared)
    if left:
        raise CannotRun(f"processes of the old UIDs still run after KILL: {left[:20]}")


def _libc():
    return ctypes.CDLL(None, use_errno=True)


@contextmanager
def databases_locked():
    """The account files kept from every other tool that changes them (lckpwdf(3)). Taken
    before anything changes: one that cannot be had refuses the whole, never half of it."""
    libc = _libc()
    if libc.lckpwdf() != 0:
        raise CannotRun(f"lckpwdf: {os.strerror(ctypes.get_errno())}")
    try:
        yield
    finally:
        libc.ulckpwdf()


def write_databases(new, etc=ETC):
    """The four files as NEW says, each replaced whole (its mode kept)."""
    for name in DATABASES:
        path = os.path.join(etc, name)
        if not os.path.exists(path):
            continue
        mode = stat.S_IMODE(os.stat(path).st_mode)
        write_atomic(path, "".join(f"{line}\n" for line in new[name]), mode)


def _state(record):
    try:
        with open(os.path.join(record, "state.json")) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def _save(record, state):
    write_atomic(
        os.path.join(record, "state.json"), json.dumps(state, indent=1, sort_keys=True) + "\n", 0o600
    )


def show(moves, out):
    print(
        json.dumps(
            {k: v for k, v in moves.items() if k in ("accounts", "groups", "subuids", "subgids", "refused")},
            sort_keys=True,
        ),
        file=out,
    )


def _nologin():
    """What NOLOGIN says, None when there is none."""
    try:
        with open(NOLOGIN, errors="replace") as f:
            return f.read()
    except FileNotFoundError:
        return None


@contextmanager
def logins_closed():
    """Nobody but root logs in meanwhile (pam_nologin(8)). A file somebody else closed them
    with stays as it is, afterwards too: theirs says why, and when they open again."""
    try:
        if _nologin() is None:
            write_atomic(NOLOGIN, CLOSED)
        yield
    finally:
        if _nologin() == CLOSED:
            os.unlink(NOLOGIN)


def apply(cfg, spare=None, out=sys.stdout, etc=ETC, walk=None):
    with databases_locked():
        return _apply(cfg, spare, out, etc, walk)


def _apply(cfg, spare, out, etc, walk):
    record = cfg["record"]
    os.makedirs(record, mode=0o700, exist_ok=True)
    earlier = _state(record)
    if earlier.get("state") == "walking":
        raise CannotRun(
            f"an earlier apply stopped while it walked the files (started {earlier.get('started')}): "
            f"they are partly renumbered; see {record}/state.json before anything else"
        )
    lines = read_lines(etc)
    moves = plan(cfg, lines)
    moves["refused"] += places_taken(cfg.get("uid_dirs", []), moves["uids"])
    show(moves, out)
    if moves["refused"]:
        raise CannotRun("; ".join(moves["refused"]))
    if not (moves["accounts"] or moves["groups"] or moves["subuids"] or moves["subgids"]):
        return {"changed": False}
    uid = mapper(moves["uids"], moves["subuids"])
    gid = mapper(moves["gids"], moves["subgids"])
    state = {"state": "walking", "started": _now(), "plan": _json_plan(moves)}
    with logins_closed():
        end_processes(uid, ancestors(spare or os.getpid()) | ancestors(os.getpid()))
        for name in DATABASES:
            src = os.path.join(etc, name)
            if os.path.exists(src):
                shutil.copy2(src, os.path.join(record, f"{name}.before"))
        _save(record, state)
        counts = (walk or walk_all)(uid, gid, cfg.get("workers", WORKERS), out)
        state["uid_dirs"] = move_uid_dirs(cfg.get("uid_dirs", []), moves["uids"])
        write_databases(rewritten(lines, moves, cfg["subids"]), etc)
        state.update(state="done", ended=_now(), counts=counts)
        _save(record, state)
    print(json.dumps({"changed": True, "counts": counts}, sort_keys=True), file=out)
    return {"changed": True, "counts": counts}


def places_taken(templates, uids):
    """Why move_uid_dirs could not rename: [each name it would give away that is there]. Asked
    before anything changes, since it renames when the files are renumbered already."""
    refused = []
    shares.require(*map(os.path.dirname, templates))
    for template in templates:
        for old, new in sorted(uids.items()):
            path, target = template.format(uid=old), template.format(uid=new)
            if not os.path.lexists(path):
                continue
            wanted = [path + ASIDE]
            if new not in uids and os.path.lexists(target):
                wanted.append(target + KEPT)
            refused += [f"{p} is there, from an earlier time" for p in wanted if os.path.lexists(p)]
    return refused


def move_uid_dirs(templates, uids, out=None):
    """Each person's directory named by their UID (TEMPLATES, "{uid}" in the name: enroot's
    and Podman's per-person directories) renamed with their files to the new UID's name,
    UIDS {old: new}. Every old one is set aside first, so names that swap move once; a
    directory already at a new name that is nobody's old one (made ahead for the roster's
    UID) is kept beside it, ".before-renumber" added. [[from, to], ...] as done."""
    done, aside = [], []
    for template in templates:
        for old, new in sorted(uids.items()):
            path = template.format(uid=old)
            if os.path.lexists(path):
                os.rename(path, path + ASIDE)
                aside.append((path, template.format(uid=new)))
    for path, target in aside:
        if os.path.lexists(target):
            os.rename(target, target + KEPT)
            done.append([target, target + KEPT])
        os.rename(path + ASIDE, target)
        done.append([path, target])
    return done


def _now():
    """This moment for the record (ISO 8601, with its offset)."""
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _json_plan(moves):
    return {k: ({str(a): b for a, b in v.items()} if isinstance(v, dict) else v) for k, v in moves.items()}


def walk_all(uid, gid, workers, out):
    """Every local filesystem at once (each its own threads); counts per filesystem. A
    line on OUT every minute while they run."""
    walks = [Walk(device, path, uid, gid, workers) for device, path in filesystems()]
    results, threads = {}, []
    for w in walks:
        t = threading.Thread(target=lambda w=w: results.__setitem__(w.path, w.run()), daemon=True)
        t.start()
        threads.append(t)
    while any(t.is_alive() for t in threads):
        for t in threads:
            t.join(timeout=60 / len(threads))
        print(
            json.dumps({w.path: [w.counts["seen"], w.counts["changed"]] for w in walks}), file=out, flush=True
        )
    return [results[w.path] for w in walks]


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="people-renumber", description="This host's accounts onto the roster's numbers."
    )
    ap.add_argument("action", choices=("plan", "apply"))
    ap.add_argument("--config", default=PATH)
    ap.add_argument("--spare", type=int, help="a process (with its ancestors) apply leaves running")
    args = ap.parse_args(sys.argv[1:] if argv is None else argv)

    def body():
        cfg = load_config(args.config)
        if args.action == "plan":
            moves = plan(cfg, read_lines())
            moves["refused"] += places_taken(cfg.get("uid_dirs", []), moves["uids"])
            show(moves, sys.stdout)
        else:
            apply(cfg, args.spare)

    return run_main("people-renumber", body)


if __name__ == "__main__":
    sys.exit(main())
