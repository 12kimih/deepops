"""private_dirs: each login's own /tmp and /var/tmp turned on at a moment nobody is logged
in (roles/login_private_dirs with login_private_dirs_activation: window; a maintenance
window's private_dirs work, cluster_tools.maintenance_window).

    activate(conf_file, conf_text)   pam_namespace's settings written: the next login of
                                     each person gets their instance
    deactivate(conf_file)            and taken back, when a login is then seen not to
    migrate(paths, excluded, nested) each person's own top-level entries of the shared
                                     directories moved into their instance, and their
                                     entries of each directory of NESTED
    give_back(paths, logins)         the way back, for logins that keep the shared
                                     directories from now on

The PAM profile (pam_namespace in the interactive session stack) is on from the deploy
and does nothing while no directory is named in namespace.d, so the window writes one
settings file and never touches the PAM stack: a mistake here cannot refuse a login.

migrate() keeps every path a person uses: /var/tmp/work, theirs, becomes
/var/tmp-inst/<login>/work, which their next login shows as /var/tmp/work again. Without
it a first login after the switch finds an empty /tmp and /var/tmp, the files out of
sight in the shared ones. An instance is made as pam_namespace makes it (the shared
directory's owner and mode; instance name: the login, method user), and one it made
already is used as it is. What stays in the shared directory: entries of root and the
system's accounts (below UID_MIN, above UID_MAX, deepops' services, or without a login shell: their
processes keep the shared directory), of the excluded accounts, of a UID no account has,
and one whose name the instance holds already (listed). Within one filesystem a move is
a rename; into another (a /tmp in memory, Ubuntu 26.04's, whose instances stand on the
disk) the entry is copied by its owner's own account, so root never follows what a person
put there, and then removed (_carry); a socket stays, and a directory with one in it.
On the way back too nothing takes the place of what somebody made in the shared
directory meanwhile (files.rename_new). Each entry stands for itself: one gone by its turn (a process that
ended took its socket along) is nothing to move, and one that cannot be read or renamed
(a dead FUSE mount, a mount point) stays and is listed while the rest move. Each move
is checked once made (files.rename_seen): an entry whose name another took in the
meantime is put back and listed as failed.

NESTED names directories directly in a shared directory that hold one entry per person,
made by the system so nobody can take another's name first (roles/enroot's
/tmp/enroot-data/user-<uid>, each person's containers): such a directory is never moved
whole, whoever owns it; each entry in it moves into the same name in its owner's
instance (/tmp-inst/<login>/enroot-data/user-<uid>), the directory there made as the
shared one is (its owner and mode). The rename is done through the two directories
opened without following links, and the instance's one must be that owner's, so an
entry can only land where it was meant to.

give_back() moves what is in a login's instance into the shared directories. Each open
login that looks at the instance then has it taken off the directory, so it sees the
shared one, with the same files under the same paths, and goes on; what it wrote
meanwhile follows, and the emptied instance goes. A directory both have of one owner is
merged; any other name the shared directory has already keeps it, the instance's goes
beside it as NAME.private. As a command, run by PID 1 (systemd-run): in a login the
shared directories are covered. CONFIG ("-": standard input) is {"paths": [...],
"logins": [...]}; both print JSON, plan the logins that have an instance.

    login-private-dirs plan|apply CONFIG

Python 3.9 or newer, standard library only.
"""

import errno
import json
import os
import pwd
import secrets
import stat
import sys
from functools import partial

from . import config, proc
from .cleanup import unescape_mount
from .cli import run_main
from .exits import CANNOT_RUN, CannotRun
from .files import held_open, rename_new, rename_seen, write_atomic
from .accounts import service_uids, uid_max, uid_min

INSTANCE_SUFFIX = "-inst"
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
# Why an entry stays that another took the name of between the look and the move
# (files.rename_seen): it is put back, never moved into the wrong person's instance.
CHANGED = "it changed hands while it was moved"
# Why a socket stays where a move would copy: a copy is not the one its process listens on.
SOCKET = "a socket cannot move to another filesystem"
CARRY_TIMEOUT = 3600
# The interactive session stack a login passes (Debian's pam-auth-update writes it).
SESSION_STACK = "/etc/pam.d/common-session"


class Error(CannotRun):
    """A directory the switch refuses, said plainly."""


def instance_parent(path):
    """Where PATH's instances live (roles/login_private_dirs' namespace.conf)."""
    return path.rstrip("/") + INSTANCE_SUFFIX


def in_login_stack(stack=SESSION_STACK):
    """Whether a login passes pam_namespace: without it the settings change nothing."""
    try:
        with open(stack) as f:
            return any("pam_namespace.so" in line.split("#", 1)[0] for line in f)
    except OSError:
        return False


def active(conf_file):
    """Whether the settings that give each login its own directories are written."""
    return os.path.isfile(conf_file)


def activate(conf_file, conf_text):
    """Write CONF_TEXT as CONF_FILE; whether anything changed."""
    try:
        with open(conf_file) as f:
            if f.read() == conf_text:
                return False
    except FileNotFoundError:
        pass
    write_atomic(conf_file, conf_text, 0o644)
    return True


def deactivate(conf_file):
    """Take the settings back: the next login gets the shared directories again."""
    try:
        os.unlink(conf_file)
    except FileNotFoundError:
        pass


def instance(path, login):
    """LOGIN's instance of PATH (namespace.conf's method user)."""
    return os.path.join(instance_parent(path), login)


def check_parents(paths, owned=None):
    """Error when a directory of PATHS has no instance parent pam_namespace takes: a
    directory of root's with mode 0000 (OWNED: PARENT; a test's stand-in is its own)."""
    for path in paths:
        parent = instance_parent(path)
        try:
            os.lstat(path)
            have = os.lstat(parent)
        except OSError as e:
            raise Error(f"{e.filename}: {e.strerror}") from None
        if not stat.S_ISDIR(have.st_mode) or (have.st_uid, stat.S_IMODE(have.st_mode)) != tuple(
            owned or PARENT
        ):
            raise Error(
                f"{parent} must be a directory of root's with mode 0000 (pam_namespace refuses another)"
            )


# The shells of an account nobody logs in with: it never gets an instance of its own.
NO_LOGIN = frozenset({"/usr/sbin/nologin", "/sbin/nologin", "/bin/false", "/usr/bin/false"})


def _login(uid, first, excluded, last=None, services=None):
    """The login whose instance takes an entry of UID, or None when it stays: an account
    below FIRST or above LAST (the system's, nobody), a deepops service's
    (SERVICES, default cluster_tools.accounts') or one without a login shell (a service's: it keeps the
    shared directory, as its processes do), one EXCLUDED, a UID with no account."""
    services = service_uids() if services is None else services
    if uid < first or (last is not None and uid > last) or uid in services:
        return None
    try:
        account = pwd.getpwuid(uid)
    except KeyError:
        return None
    if account.pw_shell in NO_LOGIN or account.pw_name in excluded:
        return None
    return account.pw_name


# An instance parent as pam_namespace requires it: its owner's UID and its mode.
PARENT = (0, 0)


def check_nested(paths, nested):
    """Error when a directory of NESTED is not an absolute path directly in one of PATHS."""
    for holder in nested:
        if not os.path.isabs(holder) or os.path.dirname(holder.rstrip("/")) not in [
            p.rstrip("/") for p in paths
        ]:
            raise Error(f"{holder} is not a directory directly in one of {', '.join(paths)}")


def _made_like(path, like):
    """PATH made as a directory with the owner and mode of LIKE (an lstat)."""
    os.mkdir(path, 0o700)
    os.chown(path, like.st_uid, like.st_gid)
    os.chmod(path, stat.S_IMODE(like.st_mode))


def _as_owner(seen, argv, fds):
    """What ARGV writes, run as the account that owns SEEN with the open directories FDS;
    OSError with what it said when it fails. Only root changes account (a test runs as itself).
    A number without an account any more has its entry's group and no other."""
    if os.geteuid() == 0 and seen.st_uid != 0:
        try:
            group, others = pwd.getpwuid(seen.st_uid).pw_gid, "--init-groups"
        except KeyError:
            group, others = seen.st_gid, "--clear-groups"
        argv = ["setpriv", f"--reuid={seen.st_uid}", f"--regid={group}", others, "--", *argv]
    try:
        done = proc.run(
            argv, timeout=CARRY_TIMEOUT, check=False, capture_output=True, text=True, pass_fds=fds, cwd="/"
        )
    except proc.TimeoutExpired:
        raise OSError(errno.ETIMEDOUT, os.strerror(errno.ETIMEDOUT)) from None
    if done.returncode != 0:
        said = done.stderr.strip().splitlines()
        raise OSError(errno.EXDEV, said[-1] if said else f"{argv[0]} exited {done.returncode}")
    return done.stdout


def _empty(seen, fd):
    """Remove what is in the directory FD, as its owner."""
    _as_owner(seen, ["find", f"/proc/self/fd/{fd}/", "-mindepth", "1", "-delete"], (fd,))


def _same(st, seen):
    return (st.st_dev, st.st_ino, st.st_uid) == (seen.st_dev, seen.st_ino, seen.st_uid)


def _own_directory(name, seen, target):
    """A new directory NAME in the directory TARGET, of the account that owns SEEN: open."""
    os.mkdir(name, 0o700, dir_fd=target)
    fd = os.open(name, _DIR, dir_fd=target)
    try:
        os.fchown(fd, seen.st_uid, seen.st_gid)
    except OSError:
        os.close(fd)
        raise
    return fd


def _carry(name, to, seen, source, target):
    """NAME of the directory SOURCE, the entry SEEN, copied to TO in TARGET (open
    directories on two filesystems) and removed; whether it was SEEN. The copy is made by
    its owner's account through the directories root opened: it reads only what the owner
    may, whatever links are in it. OSError, and nothing left at TO, when it cannot be;
    FileExistsError when somebody has TO. A socket stays, and so does a directory with one
    in it (an ssh agent's, a tmux server's): its process listens on the one there is."""
    if stat.S_ISSOCK(seen.st_mode):
        raise OSError(errno.EXDEV, SOCKET)
    if not stat.S_ISDIR(seen.st_mode):
        return _carry_file(name, to, seen, source, target)
    old = os.open(name, _DIR, dir_fd=source)
    try:
        if not _same(os.fstat(old), seen):
            return False
        here = f"/proc/self/fd/{old}/"
        if _as_owner(seen, ["find", here, "-type", "s", "-print", "-quit"], (old,)):
            raise OSError(errno.EXDEV, SOCKET)
        new = _own_directory(to, seen, target)
        try:
            try:
                _as_owner(seen, ["cp", "-a", "--", f"{here}.", f"/proc/self/fd/{new}/"], (old, new))
            except OSError:
                _empty(seen, new)
                os.rmdir(to, dir_fd=target)
                raise
        finally:
            os.close(new)
        _empty(seen, old)
    finally:
        os.close(old)
    os.rmdir(name, dir_fd=source)
    return True


def _carry_file(name, to, seen, source, target):
    """_carry for what is no directory: copied into a directory of the owner's own beside TO
    and renamed from there, so that nobody's file or link at TO is written through and a
    copy that fails leaves no part of itself."""
    aside = f".{secrets.token_hex(8)}.moving"
    new = _own_directory(aside, seen, target)
    try:
        here, there = f"/proc/self/fd/{source}/{name}", f"/proc/self/fd/{new}/entry"
        _as_owner(seen, ["cp", "-a", "-T", "--", here, there], (source, new))
        if not _same(os.lstat(name, dir_fd=source), seen):
            return False
        rename_new("entry", to, new, target)
        os.unlink(name, dir_fd=source)
        return True
    finally:
        try:
            _empty(seen, new)
        finally:
            os.close(new)
            os.rmdir(aside, dir_fd=target)


def _move(name, to, seen, source, target):
    """NAME of the directory SOURCE, the entry SEEN, as TO in TARGET (open directories):
    renamed (files.rename_seen), or carried over where a rename cannot reach. Whether it
    was SEEN that moved."""
    try:
        return rename_seen(name, to, seen, src_dir_fd=source, dst_dir_fd=target)
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
    return _carry(name, to, seen, source, target)


def _instance_of(path, login, shared):
    """LOGIN's instance of PATH, made as pam_namespace makes it when missing."""
    theirs = instance(path, login)
    if not os.path.isdir(theirs):
        _made_like(theirs, shared)
    return theirs


def _each(entry, out, look, move):
    """MOVE(its stat) for one ENTRY, held open by LOOK (files.held_open). What it finds gone is
    nothing to move; any other error keeps ENTRY where it is, listed in OUT's failed with
    why, and the next one goes on."""
    try:
        with look() as st:
            move(st)
    except OSError as e:
        try:
            with look():
                pass
        except FileNotFoundError:  # gone since the listing
            return
        except OSError:
            pass
        out["failed"].append([entry, e.strerror])


def _migrate_nested(holder, path, shared, who, out):
    """Each entry of HOLDER (a directory of NESTED in PATH) into the same name under its
    owner's instance (WHO: uid -> login or None)."""
    try:
        made = os.lstat(holder)
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(made.st_mode):
        out["blocked"].append(holder)
        return
    src = os.open(holder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)

    def move(name, entry, st):
        login = who(st.st_uid)
        if login is None:
            return
        there = os.path.join(_instance_of(path, login, shared), os.path.basename(holder))
        if not os.path.lexists(there):
            _made_like(there, made)
        try:
            dst = os.open(there, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:  # a link or no directory: not where it was meant to go
            out["blocked"].append(entry)
            return
        try:
            if os.fstat(dst).st_uid != made.st_uid:
                out["blocked"].append(entry)
                return
            try:
                os.lstat(name, dir_fd=dst)
                out["blocked"].append(entry)
                return
            except FileNotFoundError:
                pass
            if not _move(name, name, st, src, dst):
                out["failed"].append([entry, CHANGED])
                return
            out["moved"].append([entry, os.path.join(there, name)])
        finally:
            os.close(dst)

    try:
        for name in sorted(os.listdir(src)):
            entry = os.path.join(holder, name)
            _each(entry, out, partial(held_open, name, dir_fd=src), partial(move, name, entry))
    finally:
        os.close(src)


def migrate(paths, excluded, first_uid=None, owned=PARENT, last_uid=None, nested=()):
    """{"moved": [[from, to]], "blocked": [path], "failed": [[path, why]]}: see the module. Error before any move
    when a directory has no instance parent as check_parents() asks, a directory of
    NESTED is not directly in one of PATHS, or the site facts do not say who is a service."""
    first_uid = uid_min() if first_uid is None else first_uid
    last_uid = uid_max() if last_uid is None else last_uid
    check_parents(paths, owned)
    check_nested(paths, nested)
    services = service_uids()
    holders = {h.rstrip("/") for h in nested}

    def who(uid):
        return _login(uid, first_uid, excluded, last_uid, services)

    out = {"moved": [], "blocked": [], "failed": []}

    def move(path, shared, name, entry, st):
        login = who(st.st_uid)
        if login is None:
            return
        theirs = _instance_of(path, login, shared)
        to = os.path.join(theirs, name)
        if os.path.lexists(to):
            out["blocked"].append(entry)
            return
        source, target = os.open(path, _DIR), os.open(theirs, _DIR)
        try:
            if not _move(name, name, st, source, target):
                out["failed"].append([entry, CHANGED])
                return
        finally:
            os.close(source)
            os.close(target)
        out["moved"].append([entry, to])

    for path in paths:
        shared = os.lstat(path)
        for name in sorted(os.listdir(path)):
            entry = os.path.join(path, name)
            if entry in holders:  # never moved whole: its entries are, below
                continue
            _each(entry, out, partial(held_open, entry), partial(move, path, shared, name, entry))
        for holder in sorted(h for h in holders if os.path.dirname(h) == path.rstrip("/")):
            _migrate_nested(holder, path, shared, who, out)
    return out


def _lstat(name, fd):
    """The lstat of NAME in the directory FD, None when there is none."""
    try:
        return os.lstat(name, dir_fd=fd)
    except FileNotFoundError:
        return None


def _place(name, to, seen, source, target):
    """NAME of the directory SOURCE, the entry SEEN, as TO in TARGET (open directories), where
    everyone may write: whether TO was free. A name somebody makes between the look and the
    move is taken like any other: nothing of theirs is replaced (files.rename_new)."""
    if _lstat(to, target):
        return False
    try:
        rename_new(name, to, source, target)
    except FileExistsError:
        return False
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
        try:
            if not _carry(name, to, seen, source, target):
                raise OSError(errno.ESTALE, CHANGED) from None
        except FileExistsError:
            return False
    return True


def _merge(source, target, src, dst, out, skip=()):
    """Each entry of the directory SOURCE into TARGET (open directories, SRC and DST their
    paths), but the names of SKIP. A directory both have of one owner is merged; another
    name TARGET has already keeps it, and ours goes beside it as NAME.private."""

    def move(name, entry, st):
        there, to = _lstat(name, target), name
        if there and stat.S_ISDIR(st.st_mode) and stat.S_ISDIR(there.st_mode) and st.st_uid == there.st_uid:
            inner = os.open(name, _DIR, dir_fd=source)
            try:
                into = os.open(name, _DIR, dir_fd=target)
                try:
                    _merge(inner, into, entry, os.path.join(dst, name), out)
                finally:
                    os.close(into)
            finally:
                os.close(inner)
            os.rmdir(name, dir_fd=source)
            return
        n = 1
        while not _place(name, to, st, source, target):
            to = f"{name}.private" + (f".{n}" if n > 1 else "")
            n += 1
        out["moved"].append([entry, os.path.join(dst, to)])

    for name in sorted(set(os.listdir(source)) - set(skip)):
        entry = os.path.join(src, name)
        _each(entry, out, partial(held_open, name, dir_fd=source), partial(move, name, entry))


def covers(line, theirs, path):
    """Whether the mountinfo LINE is the instance THEIRS mounted on PATH. proc(5): field 5
    is the mount point, field 4 the mounted directory within its own filesystem, so where
    the instances' parent is on a filesystem of its own (a separate /var) the instance
    /var/tmp-inst/alice is /tmp-inst/alice there: the end of THEIRS, never all of it."""
    fields = line.split()
    if len(fields) < 5 or unescape_mount(fields[4]) != path:
        return False
    root = unescape_mount(fields[3])
    return root != "/" and (theirs == root or theirs.endswith(root))


def lookers(theirs, path, proc_root="/proc"):
    """One process of each mount namespace in which the instance THEIRS covers PATH."""
    out = {}
    for pid in (p for p in os.listdir(proc_root) if p.isdigit()):
        try:
            space = os.readlink(f"{proc_root}/{pid}/ns/mnt")
            if space in out:
                continue
            with open(f"{proc_root}/{pid}/mountinfo", encoding="utf-8", errors="surrogateescape") as f:
                if any(covers(line, theirs, path) for line in f):
                    out[space] = pid
        except OSError:  # gone meanwhile
            continue
    return sorted(out.values(), key=int)


def uncover(pid, path):
    """Take the instance off PATH in the mount namespace of PID; why not, or ""."""
    rc, _, err = proc.outcome(
        ["nsenter", f"--mount=/proc/{pid}/ns/mnt", "umount", "--lazy", path], timeout=60
    )
    return "" if rc == 0 else err.strip() or f"exit {rc}"


def give_back(paths, logins, owned=PARENT, looking=lookers, take_off=uncover):
    """What LOGINS have in their instances of PATHS back in the shared directories:
    {"moved": [[from, to]], "failed": [[what, why]], "uncovered": how many open logins see
    the shared directory again}."""
    check_parents(paths, owned)
    out = {"moved": [], "failed": [], "uncovered": 0}
    for path in (p.rstrip("/") for p in paths):
        for login in logins:
            theirs = instance(path, login)
            if not os.path.isdir(theirs) or os.path.islink(theirs):
                continue
            source, target = os.open(theirs, _DIR), os.open(path, _DIR)
            try:
                _merge(source, target, theirs, path, {"moved": out["moved"], "failed": []})
                for pid in looking(theirs, path):
                    why = take_off(pid, path)
                    if why:
                        out["failed"].append([f"{path} of process {pid}", why])
                    else:
                        out["uncovered"] += 1
                # what an open login wrote until then; what cannot move is named here
                _merge(source, target, theirs, path, out)
            finally:
                os.close(source)
                os.close(target)
            try:
                os.rmdir(theirs)
            except OSError:  # what stays is listed
                pass
    return out


CONFIG_KEYS = {"paths": list, "logins": list}


def plan(cfg):
    """The logins that have an instance to give back."""
    return {"logins": [u for u in cfg["logins"] if any(os.path.isdir(instance(p, u)) for p in cfg["paths"])]}


def apply(cfg):
    return give_back(cfg["paths"], cfg["logins"])


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    commands = {"plan": plan, "apply": apply}
    if len(argv) != 2 or argv[0] not in commands:
        print("usage: login-private-dirs plan|apply CONFIG", file=sys.stderr)
        return CANNOT_RUN

    def run():
        print(
            json.dumps(
                commands[argv[0]](config.require(argv[1], CONFIG_KEYS)),
                indent=1,
                sort_keys=True,
            )
        )
        return 0

    return run_main("login-private-dirs", run)
