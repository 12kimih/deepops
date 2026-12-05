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
destination exists (blocked). The data becomes each person's own, where their disk
quota counted it already: quotas follow a file's owner, not its directory.
Python 3.9 or newer, standard library only.
"""

import json
import os
import pwd
import re
import sys

from . import config
from .cli import run_main
from .exits import CANNOT_RUN, CannotRun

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
        if not str(uid).isdigit() or not isinstance(login, str) or not _NAME.fullmatch(login):
            raise Error(f"{where}: logins maps a UID to a login, not {uid!r}: {login!r}")
    return cfg


def load_config(path):
    return check(config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL), path)


def plan(cfg):
    """{"move": [{path, uid, login, to}], "kept": [path], "blocked": [path]} of CFG's source
    as it is now, in name order. Error when the source is no directory on the homes'
    filesystem; a source already gone is nothing to move."""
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
        uid = os.lstat(path).st_uid
        login = cfg["logins"].get(str(uid))
        if login is None:
            out["kept"].append(path)
            continue
        to = os.path.join(home_root, login, cfg["subdir"], name)
        if os.path.lexists(to):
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


def apply(cfg):
    """plan(CFG) carried out: {"moved": [...], "kept", "blocked", "removed": source or
    ""}. Each owner's subdirectory is theirs, with home_mode."""
    todo = plan(cfg)
    for move in todo["move"]:
        parent = os.path.dirname(move["to"])
        if not os.path.isdir(parent):
            os.mkdir(parent, int(cfg["home_mode"], 8))
            os.chown(parent, move["uid"], _group(move["uid"]))
            os.chmod(parent, int(cfg["home_mode"], 8))  # mkdir's mode passes the umask
        os.rename(move["path"], move["to"])
    removed = ""
    source = cfg["source"]
    if cfg.get("remove_source") and os.path.isdir(source) and not os.path.islink(source):
        if not os.listdir(source):
            os.rmdir(source)
            removed = source
    return {"moved": todo["move"], "kept": todo["kept"], "blocked": todo["blocked"], "removed": removed}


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
