"""move_to_owners: each top-level entry of a directory everyone wrote into, moved into
its owner's home (playbooks/utilities/move-to-owners.yml, and a maintenance window's
move_to_owners work: cluster_tools.maintenance_window).

    move-to-owners plan CONFIG     the moves as JSON; nothing is moved
    move-to-owners apply CONFIG    make them; the JSON says what moved

CONFIG (JSON; "-" reads standard input): source, home_root, subdir (a plain name: an
entry goes to <home_root>/<login>/<subdir>/<its name>), logins {UID: login of an active
person}, home_mode (the subdirectory's, as text: "0750"), and remove_source (true: the
source goes once it is empty).

Within one filesystem a move is a rename, at once whatever the size; a source on
another filesystem than the homes is refused, since it would copy. An entry whose owner
is not in logins (root, a person who left) stays and is listed (kept), as is one whose
destination exists, or whose owner's home or subdirectory there is not a directory of
the owner's own (blocked). The data becomes each person's own, where their disk
quota counted it already: quotas follow a file's owner, not its directory.
Python 3.9 or newer, standard library only.
"""

import json
import os
import pwd
import re
import stat
import sys

from . import config, logins
from .cli import run_main
from .exits import CANNOT_RUN, CannotRun
from .files import held_open, rename_seen

CONFIG_KEYS = {"source": str, "home_root": str, "subdir": str, "logins": dict, "home_mode": str}
CONFIG_OPTIONAL = {"remove_source": bool}
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


class Error(CannotRun):
    """A source or a destination the move refuses, said plainly."""


def check(cfg, where="config"):
    """CFG, or Error naming what it cannot be moved with."""
    if not re.fullmatch(r"/.*[^/]", cfg["source"]):
        raise Error(f"{where}: source is an absolute directory, not {cfg['source']!r}")
    if not _NAME.fullmatch(cfg["subdir"]):
        raise Error(f"{where}: subdir is a plain name, not {cfg['subdir']!r}")
    if not re.fullmatch(r"0[0-7]{3}", cfg["home_mode"]):
        raise Error(f"{where}: home_mode is a mode such as 0750, not {cfg['home_mode']!r}")
    for uid, login in cfg["logins"].items():
        if not str(uid).isdigit() or not logins.valid(login):
            raise Error(f"{where}: logins maps a UID to a login, not {uid!r}: {login!r}")
    return cfg


def load_config(path):
    return check(config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL), path)


# A directory opened as itself: never through a link, so a path a person can write in
# is never followed to where they point it.
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def _own_dir(path, uid):
    """Whether PATH is a directory itself (no link) that UID owns, or None when nothing
    is there."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    return stat.S_ISDIR(st.st_mode) and st.st_uid == uid


def plan(cfg):
    """{"move": [{path, uid, login, to}], "kept": [path], "blocked": [path]} of CFG's source
    as it is now, in name order. Error when the source is no directory on the homes'
    filesystem; a source already gone is nothing to move. An entry is blocked when its
    destination exists, or when its owner's home or the subdirectory in it is not a
    directory of the owner's own (a link, another person's): the move runs as root in a
    place its owner writes in, and goes nowhere that owner could point it."""
    source, home_root = cfg["source"], cfg["home_root"]
    out = {"move": [], "kept": [], "blocked": []}
    if not os.path.lexists(source):
        return out
    if os.path.islink(source) or not os.path.isdir(source):
        raise Error(f"{source} is not a directory")
    if os.stat(source).st_dev != os.stat(home_root).st_dev:
        raise Error(
            f"{source} is on another filesystem than {home_root}: a move there is a rename,"
            " across filesystems it would copy"
        )
    for name in sorted(os.listdir(source)):
        path = os.path.join(source, name)
        try:
            uid = os.lstat(path).st_uid
        except FileNotFoundError:  # gone since the listing
            continue
        except OSError:  # a dead mount: whose it is cannot be read
            out["blocked"].append(path)
            continue
        login = cfg["logins"].get(str(uid))
        if login is None:
            out["kept"].append(path)
            continue
        home = os.path.join(home_root, login)
        sub = os.path.join(home, cfg["subdir"])
        to = os.path.join(sub, name)
        if not _own_dir(home, uid) or _own_dir(sub, uid) is False or os.path.lexists(to):
            out["blocked"].append(path)
        else:
            out["move"].append({"path": path, "uid": uid, "login": login, "to": to})
    return out


def _group(uid):
    """UID's own group, as its home has it."""
    try:
        return pwd.getpwuid(uid).pw_gid
    except KeyError:
        return -1  # leave the group


def _there(name, fd):
    """Whether the directory FD has an entry NAME."""
    try:
        os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _move(source_fd, name, move, cfg):
    """Rename the entry NAME of the open source into its owner's subdirectory; whether it
    moved. Every step is by descriptor of a directory opened as itself and seen to be the
    owner's, so nothing a person does to a path meanwhile (a link put in its place) takes
    the rename, the new directory's owner or its mode anywhere else."""
    mode, uid = int(cfg["home_mode"], 8), move["uid"]
    fds = []
    try:
        try:
            home = os.open(os.path.join(cfg["home_root"], move["login"]), _DIR)
        except OSError:
            return False
        fds.append(home)
        if os.fstat(home).st_uid != uid:
            return False
        try:
            os.mkdir(cfg["subdir"], mode, dir_fd=home)
            made = True
        except FileExistsError:
            made = False
        try:
            sub = os.open(cfg["subdir"], _DIR, dir_fd=home)
        except OSError:  # a link or a file has the name
            return False
        fds.append(sub)
        if made:
            os.fchown(sub, uid, _group(uid))
            os.fchmod(sub, mode)  # mkdir's mode passes the umask
        elif os.fstat(sub).st_uid != uid:
            return False
        try:
            with held_open(name, dir_fd=source_fd) as seen:
                if seen.st_uid != uid or _there(name, sub):
                    return False  # another's, or the destination has the name, by now
                # Only the entry looked at: another may have taken its name since.
                return rename_seen(name, name, seen, src_dir_fd=source_fd, dst_dir_fd=sub)
        except FileNotFoundError:
            return False
    finally:
        for fd in fds:
            os.close(fd)


def apply(cfg):
    """plan(CFG) carried out: {"moved": [...], "kept", "blocked", "removed": source or
    ""}. Each owner's subdirectory is theirs, with home_mode; an entry whose place
    changed since the plan (its home or subdirectory no longer the owner's own
    directory, its destination taken) or that cannot be renamed (a mount point) is blocked
    instead, and one gone meanwhile is nothing to move; the rest go on either way."""
    todo = plan(cfg)
    moved, blocked = [], list(todo["blocked"])
    if todo["move"]:
        source_fd = os.open(cfg["source"], _DIR)
        try:
            for move in todo["move"]:
                try:
                    done = _move(source_fd, os.path.basename(move["path"]), move, cfg)
                except OSError:
                    done = False
                if done:
                    moved.append(move)
                elif os.path.lexists(move["path"]):
                    blocked.append(move["path"])
        finally:
            os.close(source_fd)
    removed = ""
    source = cfg["source"]
    if cfg.get("remove_source") and os.path.isdir(source) and not os.path.islink(source):
        try:
            os.rmdir(source)
            removed = source
        except OSError:  # something stayed in it, or came: it is not removed
            pass
    return {"moved": moved, "kept": todo["kept"], "blocked": sorted(blocked), "removed": removed}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    commands = {"plan": plan, "apply": apply}
    if len(argv) != 2 or argv[0] not in commands:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return CANNOT_RUN

    def run():
        print(json.dumps(commands[argv[0]](load_config(argv[1])), indent=1, sort_keys=True))
        return 0

    return run_main("move-to-owners", run)


if __name__ == "__main__":
    sys.exit(main())
