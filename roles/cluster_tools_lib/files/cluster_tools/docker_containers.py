"""docker_containers: the containers a host's dockerd holds that deepops did not start,
whose each is, and removing a person's (cluster_tools.host_evidence, every minute).

roles/container_service labels every container deepops starts (the config's label);
any other runs outside Slurm, its limits and its cleanup. Docker keeps no record of who
made a container (everyone in its group speaks to one root daemon), so its owner is the
one person whose home directory holds its bind mounts (owner()), "" when they name
nobody or several people. A person's container the rule ends is stopped and removed,
as `docker stop` then `docker rm` without -v: its volumes stay, named or not, and what
its bind mounts wrote stays where it is. Any other stopped container
stays until docker-prune.timer (roles/docker) removes what is stopped and old.

    listed(socket)              every container (GET /containers/json?all=1), None
                                without a dockerd there
    stop(socket, id)            as `docker stop` does (POST /containers/{id}/stop)
    remove(socket, id)          as `docker rm` does, without -v (DELETE /containers/{id})
    remove_outside(...)         a person's running ones made before a moment, stopped and
                                removed on the rule's mode (cluster_tools.forbidden)
    holding(text)               the id of the container a process is in, by its cgroup file
    counted(...)                {(state, past, user): n}, the unowned zeros always there
    homes(containers, ...)      {home directory: login}: the people whose homes they mount

Python 3.9 or newer, standard library only.
"""

import json
import os
import re

from . import accounts, forbidden, unix_http

RULE = "container-outside-slurm"
# A container's cgroup: docker-<id>.scope by the systemd driver, docker/<id> by cgroupfs.
CGROUP = re.compile(r"/docker[-/]([0-9a-f]{64})(?:\.scope)?(?:/|$)", re.M)
# How long Docker gives a container to stop before it kills it (its own default).
STOP_GRACE = 10
# How long an answer may take: a list is the daemon's own memory, a stop its grace and
# the kill after it, a removal its writable layer's files. They fit the per-minute unit's start timeout (host-evidence.service,
# TimeoutStartSec) with the rest of its run, so a hung dockerd costs this part alone.
LIST_TIMEOUT = 5
STOP_TIMEOUT = STOP_GRACE + 5
REMOVE_TIMEOUT = 15


def listed(path):
    """Every container the dockerd at socket PATH holds, or None when no dockerd is there."""
    if not os.path.exists(path):
        return None
    status, body = unix_http.call(path, "GET", "/containers/json?all=1", LIST_TIMEOUT)
    if status != 200:
        raise OSError(f"{path}: the Docker API answered {status}")
    return json.loads(body)


def stop(path, container):
    """Stop CONTAINER (its id) at the dockerd of PATH: whether it is stopped (204), was
    already (304) or is gone (404)."""
    status, _ = unix_http.call(path, "POST", f"/containers/{container}/stop?t={STOP_GRACE}", STOP_TIMEOUT)
    if status not in (204, 304, 404):
        raise OSError(f"{path}: the Docker API answered {status}")
    return True


def remove(path, container):
    """Remove the stopped CONTAINER (its id) at the dockerd of PATH as `docker rm` does
    without -v: its volumes stay (the Engine API's v is false unless asked). Whether it is
    removed (204) or was gone (404)."""
    status, _ = unix_http.call(path, "DELETE", f"/containers/{container}", REMOVE_TIMEOUT)
    if status not in (204, 404):
        raise OSError(f"{path}: the Docker API answered {status}")
    return True


def holding(text):
    """The id of the container a process is in, from the TEXT of its /proc/<pid>/cgroup,
    None in none of dockerd's."""
    found = CGROUP.search(text or "")
    return found[1] if found else None


def bind_mounts(container):
    """The host paths CONTAINER has bind-mounted."""
    return [
        os.path.normpath(m.get("Source") or "")
        for m in container.get("Mounts") or []
        if m.get("Type") == "bind"
    ]


def homes(containers, first, last, services=frozenset()):
    """{home directory: login} of the people (uids FIRST to LAST, none of deepops'
    SERVICES: cluster_tools.accounts, the directory's people too) whose homes hold a bind
    mount of CONTAINERS."""
    above = set()
    for source in (s for c in containers for s in bind_mounts(c)):
        while source not in above and source != os.path.dirname(source):
            above.add(source)
            source = os.path.dirname(source)
    found = {path: accounts.home_owner(path, first, last, services) for path in above}
    return {path: entry.pw_name for path, entry in found.items() if entry}


def owner(container, homes):
    """CONTAINER's owner: the one login of HOMES ({home directory: login}) whose home
    holds its bind mounts, "" when none of them is under a home or they are under the
    homes of several people: what it was given to work on names them."""
    found = set()
    for source in bind_mounts(container):
        for home, login in homes.items():
            if source == home or source.startswith(home + "/"):
                found.add(login)
    return found.pop() if len(found) == 1 else ""


def outside(container, label):
    """Whether CONTAINER is one deepops did not start (it lacks LABEL)."""
    return label not in (container.get("Labels") or {})


def remove_outside(mode, path, label, containers, made_before, homes, log, rule=RULE):
    """Stop and remove, on MODE, the containers of CONTAINERS that RULE forbids: running,
    without LABEL, made before MADE_BEFORE and a person's (owner(); nobody is exempt). The
    containers left, and the labels of those removed (user, process: its name)."""
    found = []
    for container in containers:
        if container.get("State") != "running" or container.get("Created", 0) >= made_before:
            continue
        user = owner(container, homes) if outside(container, label) else ""
        if user:
            name = (container.get("Names") or [container["Id"][:12]])[0].lstrip("/")
            found.append({"id": container["Id"], "user": user, "process": name, "what": f"container {name}"})
    removed, _ = forbidden.act(
        mode, rule, found, lambda item: stop(path, item["id"]) and remove(path, item["id"]), log
    )
    gone = {i["id"] for i in removed}
    return (
        [c for c in containers if c.get("Id") not in gone],
        [{"user": i["user"], "process": i["process"]} for i in removed],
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
