"""private_dirs: each login's own /tmp and /var/tmp turned on at a moment nobody is logged
in (roles/login_private_dirs with login_private_dirs_activation: window; a maintenance
window's private_dirs work, cluster_tools.maintenance_window).

    activate(conf_file, conf_text)   pam_namespace's settings written: the next login of
                                     each person gets their instance
    deactivate(conf_file)            and taken back, when a login is then seen not to
    migrate(paths, excluded, nested) each person's own top-level entries of the shared
                                     directories moved into their instance, and their
                                     entries of each directory of NESTED

The PAM profile (pam_namespace in the interactive session stack) is on from the deploy
and does nothing while no directory is named in namespace.d, so the window writes one
settings file and never touches the PAM stack: a mistake here cannot refuse a login.

migrate() keeps every path a person uses: /var/tmp/work, theirs, becomes
/var/tmp-inst/<login>/work, which their next login shows as /var/tmp/work again. Without
it a first login after the switch finds an empty /tmp and /var/tmp, the files out of
sight in the shared ones. An instance is made as pam_namespace makes it (the shared
directory's owner and mode; instance name: the login, method user), and one it made
already is used as it is. What stays in the shared directory: entries of root and the
system's accounts (below UID_MIN, above UID_MAX, or without a login shell: their
processes keep the shared directory), of the excluded accounts, of a UID no account has,
and one whose name the instance holds already (listed). Within one filesystem, so each
move is a rename. Each entry stands for itself: one gone by its turn (a process that
ended took its socket along) is nothing to move, and one that cannot be read or renamed
(a dead FUSE mount, a mount point) stays and is listed while the rest move.

NESTED names directories directly in a shared directory that hold one entry per person,
made by the system so nobody can take another's name first (roles/enroot's
/tmp/enroot-data/user-<uid>, each person's containers): such a directory is never moved
whole, whoever owns it; each entry in it moves into the same name in its owner's
instance (/tmp-inst/<login>/enroot-data/user-<uid>), the directory there made as the
shared one is (its owner and mode). The rename is done through the two directories
opened without following links, and the instance's one must be that owner's, so an
entry can only land where it was meant to. Python 3.9 or newer, standard library only.
"""

import os
import pwd
import stat
from functools import partial

from .exits import CannotRun
from .files import write_atomic
from .ssh_rate import uid_max, uid_min

INSTANCE_SUFFIX = "-inst"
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
    directory of root's with mode 0000 (OWNED: PARENT; a test's stand-in is its own) on
    the directory's own filesystem, so each move is a rename."""
    for path in paths:
        parent = instance_parent(path)
        try:
            have, shared = os.lstat(parent), os.lstat(path)
        except OSError as e:
            raise Error(f"{e.filename}: {e.strerror}") from None
        if not stat.S_ISDIR(have.st_mode) or (have.st_uid, stat.S_IMODE(have.st_mode)) != tuple(
            owned or PARENT
        ):
            raise Error(
                f"{parent} must be a directory of root's with mode 0000 (pam_namespace refuses another)"
            )
        if have.st_dev != shared.st_dev:
            raise Error(f"{parent} is on another filesystem than {path}: a move would copy")


# The shells of an account nobody logs in with: it never gets an instance of its own.
NO_LOGIN = frozenset({"/usr/sbin/nologin", "/sbin/nologin", "/bin/false", "/usr/bin/false"})


def _login(uid, first, excluded, last=None):
    """The login whose instance takes an entry of UID, or None when it stays: an account
    below FIRST or above LAST (the system's, nobody), one without a login shell (a
    service's: it keeps the shared directory, as its processes do), one EXCLUDED, a UID
    with no account."""
    if uid < first or (last is not None and uid > last):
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


def _instance_of(path, login, shared):
    """LOGIN's instance of PATH, made as pam_namespace makes it when missing."""
    theirs = instance(path, login)
    if not os.path.isdir(theirs):
        _made_like(theirs, shared)
    return theirs


def _each(entry, out, lstat, move):
    """MOVE(its lstat) for one ENTRY. What it finds gone is nothing to move; any other error
    keeps ENTRY where it is, listed in OUT's failed with why, and the next one goes on."""
    try:
        st = lstat()
    except FileNotFoundError:  # gone since the listing
        return
    except OSError as e:
        out["failed"].append([entry, e.strerror])
        return
    try:
        move(st)
    except OSError as e:
        try:
            lstat()
        except FileNotFoundError:  # gone since it was looked at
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
            os.rename(name, name, src_dir_fd=src, dst_dir_fd=dst)
            out["moved"].append([entry, os.path.join(there, name)])
        finally:
            os.close(dst)

    try:
        for name in sorted(os.listdir(src)):
            entry = os.path.join(holder, name)
            _each(entry, out, partial(os.lstat, name, dir_fd=src), partial(move, name, entry))
    finally:
        os.close(src)


def migrate(paths, excluded, first_uid=None, owned=PARENT, last_uid=None, nested=()):
    """{"moved": [[from, to]], "blocked": [path], "failed": [[path, why]]}: see the module. Error before any move
    when a directory has no instance parent as check_parents() asks, or a directory of
    NESTED is not directly in one of PATHS."""
    first_uid = uid_min() if first_uid is None else first_uid
    last_uid = uid_max() if last_uid is None else last_uid
    check_parents(paths, owned)
    check_nested(paths, nested)
    holders = {h.rstrip("/") for h in nested}

    def who(uid):
        return _login(uid, first_uid, excluded, last_uid)

    out = {"moved": [], "blocked": [], "failed": []}

    def move(path, shared, name, entry, st):
        login = who(st.st_uid)
        if login is None:
            return
        to = os.path.join(_instance_of(path, login, shared), name)
        if os.path.lexists(to):
            out["blocked"].append(entry)
            return
        os.rename(entry, to)
        out["moved"].append([entry, to])

    for path in paths:
        shared = os.lstat(path)
        for name in sorted(os.listdir(path)):
            entry = os.path.join(path, name)
            if entry in holders:  # never moved whole: its entries are, below
                continue
            _each(entry, out, partial(os.lstat, entry), partial(move, path, shared, name, entry))
        for holder in sorted(h for h in holders if os.path.dirname(h) == path.rstrip("/")):
            _migrate_nested(holder, path, shared, who, out)
    return out
