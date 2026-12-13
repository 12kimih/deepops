"""docker_containers: the containers a host's dockerd holds that deepops did not start,
whose each is, and stopping a person's (cluster_tools.host_evidence, every minute).

roles/container_service labels every container deepops starts (the config's label);
any other runs outside Slurm, its limits and its cleanup. Docker keeps no record of who
made a container (everyone in its group speaks to one root daemon), so its owner is the
one person whose home directory holds its bind mounts (owner()), "" when they name
nobody or several people. A stopped container stays, with what it holds, until
docker-prune.timer (roles/docker) removes what is stopped and old.

    listed(socket)              every container (GET /containers/json?all=1), None
                                without a dockerd there
    stop(socket, id)            as `docker stop` does (POST /containers/{id}/stop)
    stop_outside(...)           a person's running ones made before a moment, on the
                                rule's mode (cluster_tools.forbidden)
    counted(...)                {(state, past, user): n}, the unowned zeros always there
    homes(first, last)          {home directory: login} of the people's accounts

Python 3.9 or newer, standard library only.
"""

import http.client
import json
import os
import pwd
import socket

from . import forbidden

RULE = "container-outside-slurm"
# How long Docker gives a container to stop before it kills it (its own default).
STOP_GRACE = 10
# How long an answer may take: a list is the daemon's own memory, a stop its grace and
# the kill after it. Both fit the per-minute unit's start timeout (host-evidence.service,
# TimeoutStartSec) with the rest of its run, so a hung dockerd costs this part alone.
LIST_TIMEOUT = 5
STOP_TIMEOUT = STOP_GRACE + 5


class _UnixHTTPConnection(http.client.HTTPConnection):
    """HTTP over a unix socket: the Docker Engine API on dockerd's own socket."""

    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._path)
        self.sock = sock


def call(path, method, url, timeout):
    """(status, body) of the dockerd's answer at socket PATH to METHOD URL, within TIMEOUT
    seconds; OSError when there is none."""
    conn = _UnixHTTPConnection(path, timeout)
    try:
        conn.request(method, url)
        response = conn.getresponse()
        return response.status, response.read()
    except http.client.HTTPException as e:  # an answer that is no HTTP: as a failed read
        raise OSError(f"{path}: {e!r}") from e
    finally:
        conn.close()


def listed(path):
    """Every container the dockerd at socket PATH holds, or None when no dockerd is there."""
    if not os.path.exists(path):
        return None
    status, body = call(path, "GET", "/containers/json?all=1", LIST_TIMEOUT)
    if status != 200:
        raise OSError(f"{path}: the Docker API answered {status}")
    return json.loads(body)


def stop(path, container):
    """Stop CONTAINER (its id) at the dockerd of PATH: whether it is stopped (204), was
    already (304) or is gone (404)."""
    status, _ = call(path, "POST", f"/containers/{container}/stop?t={STOP_GRACE}", STOP_TIMEOUT)
    if status not in (204, 304, 404):
        raise OSError(f"{path}: the Docker API answered {status}")
    return True


def homes(first, last):
    """{home directory: login} of the people's accounts (uids FIRST to LAST)."""
    return {
        os.path.normpath(p.pw_dir): p.pw_name
        for p in pwd.getpwall()
        if first <= p.pw_uid <= last and p.pw_dir.startswith("/") and os.path.normpath(p.pw_dir) != "/"
    }


def owner(container, homes):
    """CONTAINER's owner: the one login of HOMES ({home directory: login}) whose home
    holds its bind mounts, "" when none of them is under a home or they are under the
    homes of several people: what it was given to work on names them."""
    found = set()
    for mount in container.get("Mounts") or []:
        if mount.get("Type") != "bind":
            continue
        source = os.path.normpath(mount.get("Source") or "")
        for home, login in homes.items():
            if source == home or source.startswith(home + "/"):
                found.add(login)
    return found.pop() if len(found) == 1 else ""


def outside(container, label):
    """Whether CONTAINER is one deepops did not start (it lacks LABEL)."""
    return label not in (container.get("Labels") or {})


def stop_outside(mode, path, label, containers, made_before, homes, exempt, log):
    """Stop, on MODE, the containers of CONTAINERS the rule forbids: running, without
    LABEL, made before MADE_BEFORE and a person's (owner(), but the logins of EXEMPT).
    The containers, the stopped ones' State now "exited", and the labels of those
    stopped (user, process: its name)."""
    found = []
    for container in containers:
        if container.get("State") != "running" or container.get("Created", 0) >= made_before:
            continue
        user = owner(container, homes) if outside(container, label) else ""
        if user and user not in exempt:
            name = (container.get("Names") or [container["Id"][:12]])[0].lstrip("/")
            found.append({"id": container["Id"], "user": user, "process": name, "what": f"container {name}"})
    stopped, _ = forbidden.act(mode, RULE, found, lambda item: stop(path, item["id"]), log)
    gone = {i["id"] for i in stopped}
    return (
        [dict(c, State="exited") if c.get("Id") in gone else c for c in containers],
        [{"user": i["user"], "process": i["process"]} for i in stopped],
    )


def counted(containers, label, made_before, homes):
    """{(state, past, user): n} of CONTAINERS without LABEL: running or stopped, past
    whether made before MADE_BEFORE (each is counted in both: all, and those past),
    by owner. The counts without an owner are always there, so their alert has a zero to
    return to."""
    counts = {(state, past, ""): 0 for state in ("running", "stopped") for past in (False, True)}
    for container in containers:
        if not outside(container, label):
            continue
        state = "running" if container.get("State") == "running" else "stopped"
        user = owner(container, homes)
        for past in (False, True) if container.get("Created", 0) < made_before else (False,):
            counts[(state, past, user)] = counts.get((state, past, user), 0) + 1
    return counts
