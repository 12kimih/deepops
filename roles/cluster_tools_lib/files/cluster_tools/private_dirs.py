"""private_dirs: each login's own /tmp and /var/tmp turned on at a moment nobody is logged
in (roles/login_private_dirs with login_private_dirs_activation: window; a maintenance
window's private_dirs work, cluster_tools.maintenance_window).

    activate(conf_file, conf_text)   pam_namespace's settings written: the next login of
                                     each person gets their instance
    deactivate(conf_file)            and taken back, when a login is then seen not to
    migrate(paths, excluded)         each person's own top-level entries of the shared
                                     directories moved into their instance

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
move is a rename. Python 3.9 or newer, standard library only.
"""

import os
import pwd
import stat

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


def migrate(paths, excluded, first_uid=None, owned=PARENT, last_uid=None):
    """{"moved": [[from, to]], "blocked": [path]}: see the module. Error before any move
    when a directory has no instance parent as check_parents() asks."""
    first_uid = uid_min() if first_uid is None else first_uid
    last_uid = uid_max() if last_uid is None else last_uid
    check_parents(paths, owned)
    out = {"moved": [], "blocked": []}
    for path in paths:
        shared = os.lstat(path)
        for name in sorted(os.listdir(path)):
            entry = os.path.join(path, name)
            try:
                login = _login(os.lstat(entry).st_uid, first_uid, excluded, last_uid)
            except FileNotFoundError:  # gone since the listing
                continue
            if login is None:
                continue
            theirs = instance(path, login)
            if not os.path.isdir(theirs):
                os.mkdir(theirs, 0o700)
                os.chown(theirs, shared.st_uid, shared.st_gid)
                os.chmod(theirs, stat.S_IMODE(shared.st_mode))
            to = os.path.join(theirs, name)
            if os.path.lexists(to):
                out["blocked"].append(entry)
                continue
            os.rename(entry, to)
            out["moved"].append([entry, to])
    return out
