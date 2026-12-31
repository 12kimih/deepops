"""bot_serve: the one forced command of the cluster bot's SSH key on a host. The
request's first word names a service, the rest is that service's own request.

    cluster-bot-serve DIR [SERVICE ...]
                    (as root, through its sudo rule; the request in SSH_ORIGINAL_COMMAND)

DIR holds a file per service a role offers the bot on this host, <service>.json:
{"argv": [command, ...]}. The command runs with SSH_ORIGINAL_COMMAND set to the rest of
the request, so each service parses and limits its own (cluster-bans serve, for one);
nothing is run through a shell. A service file must be root's and writable by
nobody else, or the request is refused: the files decide what root runs.

The one request that names no service, `offers`, answers the names of the services this
host offers ({"offers": [name, ...]}) and runs nothing: the deploy's proof that the bot
reaches each host it uses for what it uses it for (roles/cluster_bot, reach.yml).

With SERVICEs named, the forced command of a key that may use those alone (another
client of the bot's way in, roles/cluster_bot_access cluster_bot_access_clients), a
request for any other is refused and `offers` names only those.

A service reads its request with request(), the one way to split it: as a shell
would split words (a quoted reason stays one), never run by one, and only operations
with the number of arguments the service allows. A client builds its ssh command with
client_argv(), the bot's (cluster_bot.remote) and every other's alike; record() runs one
whose answer is a JSON object.

Roles offer and withdraw services through roles/cluster_bot_access, which owns this
command, its sudo rule and the bot's authorized key. Python 3.9 or newer, standard
library only.
"""

import json
import os
import re
import shlex
import stat
import sys

from . import proc
from .exits import CannotRun

NAME = re.compile(r"[a-z][a-z0-9-]{0,31}")
# The dispatcher's own request; no service takes the name (roles/cluster_bot_access).
OFFERS = "offers"
# The environment a service starts with: nothing of the caller's but the request.
PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


class Error(CannotRun):
    """A request this host does not serve, said plainly."""


def _words(original):
    """The words of a request as a shell would split them, or an Error."""
    try:
        return shlex.split(original or "")
    except ValueError as e:  # a quote left open
        raise Error(f"not a request: {original!r}: {e}") from None


def request(original, arity):
    """A service's request (SSH_ORIGINAL_COMMAND) as words, or an Error. ARITY maps
    each operation the bot may ask for to the argument counts it takes."""
    words = _words(original)
    if not words or len(words) - 1 not in arity.get(words[0], ()):
        raise Error(f"not a request this key may make: {original!r}")
    return words


def resolve(directory, original, owner=0):
    """(argv, the service's request) for a request over SSH, or an Error. OWNER is the
    only user the directory and the service file may belong to (root)."""
    words = _words(original)
    if not words or not NAME.fullmatch(words[0]):
        raise Error(f"not a request: {original!r}")
    path = os.path.join(directory, words[0] + ".json")
    for each, kind in ((directory, stat.S_ISDIR), (path, stat.S_ISREG)):
        try:
            st = os.lstat(each)
        except FileNotFoundError:
            raise Error(f"this host offers no {words[0]!r}") from None
        if st.st_uid != owner or st.st_mode & (stat.S_IWGRP | stat.S_IWOTH) or not kind(st.st_mode):
            raise Error(f"{each} must be root's, writable by root alone, and not a link")
    with open(path) as f:
        record = json.load(f)
    argv = record.get("argv") if isinstance(record, dict) else None
    # A text is no list of words: taken as one, it was a list of its letters.
    if (
        not argv
        or not isinstance(argv, list)
        or not all(isinstance(a, str) for a in argv)
        or not os.path.isabs(argv[0])
    ):
        raise Error(f"{path}: argv must be a list of words starting with an absolute path")
    return argv, shlex.join(words[1:])


def client_argv(host, key, user, known_hosts, request):
    """The whole ssh command of a client asking HOST's dispatcher REQUEST: no config file,
    only KEY, only public-key authentication, only the host keys the deploy pinned."""
    options = {
        "BatchMode": "yes", "ConnectTimeout": "10", "IdentitiesOnly": "yes",
        "PreferredAuthentications": "publickey", "StrictHostKeyChecking": "yes",
        "UserKnownHostsFile": known_hosts, "GlobalKnownHostsFile": "none",
        "ControlMaster": "no", "ControlPath": "none", "LogLevel": "ERROR",
    }  # fmt: skip
    return ["ssh", "-F", "none", "-T", "-i", key,
            *(w for k, v in options.items() for w in ("-o", f"{k}={v}")),
            f"{user}@{host}", request]  # fmt: skip


def record(argv, host, timeout, env=None):
    """The JSON object ARGV (client_argv(), or a service's own command on this host) answers
    for HOST; OSError or ValueError with why there is none."""
    try:
        done = proc.run(argv, capture_output=True, text=True, timeout=timeout, check=False, env=env)
    except proc.TimeoutExpired:
        raise OSError(f"{host} did not answer within {timeout} s") from None
    if done.returncode != 0:
        said = [line.strip() for line in done.stderr.splitlines() if line.strip()]
        raise OSError(f"{host}: {(said or [f'exit {done.returncode}'])[-1][:200]}")
    answer = json.loads(done.stdout)
    if not isinstance(answer, dict):
        raise ValueError(f"{host} answered no record: {done.stdout.strip()[:80]!r}")
    return answer


def offers(directory, owner=0):
    """The services DIRECTORY offers: each file resolve() would run, by name."""
    try:
        names = sorted(n[: -len(".json")] for n in os.listdir(directory) if n.endswith(".json"))
    except FileNotFoundError:
        return []
    found = []
    for name in names:
        try:
            if NAME.fullmatch(name) and resolve(directory, name, owner):
                found.append(name)
        except (Error, OSError, ValueError):
            pass
    return found


def main(argv=None):
    args = (sys.argv if argv is None else argv)[1:]
    if not args or not all(NAME.fullmatch(a) and a != OFFERS for a in args[1:]):
        print(
            "usage: cluster-bot-serve DIR [SERVICE ...]  (the request in SSH_ORIGINAL_COMMAND)",
            file=sys.stderr,
        )
        return 2
    only = set(args[1:])
    original = os.environ.get("SSH_ORIGINAL_COMMAND") or ""
    if original.strip() == OFFERS:
        print(json.dumps({OFFERS: [n for n in offers(args[0]) if not only or n in only]}))
        return 0
    try:
        if only and (_words(original) or [""])[0] not in only:
            raise Error(f"not a request this key may make: {original!r}")
        command, request = resolve(args[0], original)
    except (Error, OSError, ValueError) as e:
        print(f"cluster-bot-serve: {e}", file=sys.stderr)
        return 2
    proc.become(command, {"PATH": PATH, "LANG": "C.UTF-8", "SSH_ORIGINAL_COMMAND": request})


if __name__ == "__main__":
    sys.exit(main())
