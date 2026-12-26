#!/usr/bin/python
"""Who listens on a TCP port: the service's own container, a person's process (stopped),
or something else."""

DOCUMENTATION = r"""
module: port_holders
short_description: The processes listening on a TCP port; a person's are stopped
description:
  - Reads the listening sockets of I(port) (IPv4 and IPv6, any address) from /proc, the
    processes that hold them, and each one's control group. A process in the control
    group of I(container) (Docker's scope of its id) is the container's; every other is
    returned in C(foreign), with its unit (the last part of its control group), user and
    command.
  - A service on the host network whose port another holds cannot bind it, and its health
    check is answered by the other (a member's own Grafana on 127.0.0.1:3000): the caller
    refuses before it starts and after its check.
  - Given I(people) (the first and last UID of a person's account; none of I(services),
    deepops' service accounts, whose numbers may lie in it), a person's holder is
    stopped, as deepops' service ports are never a person's (roles/service_ports_defaults),
    wherever it runs (a login, a user unit, a Slurm job): its user unit disabled and
    stopped (systemctl --user -M USER@ disable --now), else the process terminated
    (SIGTERM, SIGKILL after I(grace) seconds). Under --check it only says which it would
    stop. Every other holder (a system service's) stays in C(foreign).
options:
  port:
    type: int
    required: true
  container:
    description: The container's name; its id is read from Docker. Absent, none is ours.
    type: str
    default: ""
  people:
    description: The first and last UID of a person's account; empty stops nobody.
    type: list
    elements: int
    default: []
  services:
    description: The UIDs of deepops' service accounts, never a person's.
    type: list
    elements: int
    default: []
  grace:
    description: Seconds a stopped holder has to go before it is killed.
    type: float
    default: 10
  proc:
    description: The proc file system (tests).
    type: path
    default: /proc
"""

RETURN = r"""
holders:
  description: Every process listening on the port, {pid, uid, unit, command, ours, label}.
  type: list
foreign:
  description: The holders not in the container, but those stopped.
  type: list
stopped:
  description: The people's holders stopped (under --check, to stop), each with C(how).
  type: list
"""

import os
import pwd
import signal
import time

from ansible.module_utils import deepops_command, deepops_diff
from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.port_listeners import (
    SCOPE,
    cgroup,
    describe,
    holders_of,
    listening_inodes,
    name_socket_units,
    stat,
)


def user_name(uid):
    try:
        return pwd.getpwuid(int(uid)).pw_name
    except (KeyError, TypeError, ValueError):
        return str(uid)


def people_of(holders, people, services=()):
    """The HOLDERS that are a person's: not the container's, run by a UID of PEOPLE
    (first, last) that none of SERVICES (deepops' service accounts) has."""
    first, last = people if len(people) == 2 else (1, 0)
    return [
        h
        for h in holders
        if not h["ours"] and h["uid"] is not None and first <= h["uid"] <= last and h["uid"] not in services
    ]


def how(holder):
    """What stopping HOLDER does, in words."""
    if holder["user_unit"]:
        return f"disable --now user unit {holder['user_unit']['name']} of {user_name(holder['user_unit']['uid'])}"
    return f"terminate pid {holder['pid']} ({holder['command']}) of {user_name(holder['uid'])}"


def alive(proc, holder):
    """Whether HOLDER's process is still there: its pid, started when it was, and no
    zombie (which holds no socket)."""
    fields = stat(proc, holder["pid"])
    return bool(fields) and fields[0] != "Z" and fields[19] == holder["started"] != ""


def wait_gone(proc, holder, grace):
    deadline = time.monotonic() + grace
    while alive(proc, holder) and time.monotonic() < deadline:
        time.sleep(0.1)
    return not alive(proc, holder)


def signal_holder(proc, holder, sig):
    if alive(proc, holder):
        try:
            os.kill(holder["pid"], sig)
        except ProcessLookupError:
            pass


def stop(module, proc, holder, grace):
    """Stop HOLDER: its user unit through the user's manager (disabled, so it does not
    come back; stopped only, where it has no unit file to disable), then the process
    itself if it is still there."""
    unit = holder["user_unit"]
    if unit:
        manager = ["systemctl", "--user", "-M", f"{user_name(unit['uid'])}@"]
        rc, _out, _err = deepops_command.run(
            module, manager + ["disable", "--now", unit["name"]], timeout=120
        )
        if rc != 0:  # transient or generated: nothing to disable
            deepops_command.run(module, manager + ["stop", unit["name"]], timeout=120)
        if wait_gone(proc, holder, grace):
            return
    signal_holder(proc, holder, signal.SIGTERM)
    if not wait_gone(proc, holder, grace):
        signal_holder(proc, holder, signal.SIGKILL)
        wait_gone(proc, holder, grace)


def container_id(module, name, holders):
    """NAME's id, asked of Docker only when a holder runs in a container at all."""
    if not name or not any(SCOPE.search(path) for _pid, path in holders):
        return ""
    rc, out, _err = deepops_command.run(
        module, ["docker", "inspect", "--format", "{{.Id}}", name], timeout=60
    )
    return out.strip() if rc == 0 else ""


def scan(module, p):
    found = [
        (pid, cgroup(p["proc"], pid)) for pid in holders_of(p["proc"], listening_inodes(p["proc"], p["port"]))
    ]
    cid = container_id(module, p["container"], found)
    holders = [describe(p["proc"], pid, path, cid) for pid, path in found]
    return name_socket_units(holders, p["port"], lambda argv: deepops_command.run(module, argv, timeout=60))


def main():
    module = AnsibleModule(
        argument_spec={
            "port": {"type": "int", "required": True},
            "container": {"type": "str", "default": ""},
            "people": {"type": "list", "elements": "int", "default": []},
            "services": {"type": "list", "elements": "int", "default": []},
            "grace": {"type": "float", "default": 10},
            "proc": {"type": "path", "default": "/proc"},
        },
        supports_check_mode=True,
    )
    p = module.params
    holders = scan(module, p)
    people = people_of(holders, p["people"], set(p["services"]))
    stopped = [dict(h, how=how(h)) for h in people]
    handled = people  # under --check: to be stopped, so no conflict
    if people and not module.check_mode:
        for holder in people:
            stop(module, p["proc"], holder, p["grace"])
        holders, handled = scan(module, p), []  # one that is still there is foreign
    module.exit_json(
        changed=bool(stopped),
        holders=holders,
        foreign=[h for h in holders if not h["ours"] and h not in handled],
        stopped=stopped,
        diff=deepops_diff.actions([f"port {p['port']}: {h['how']}" for h in stopped]),
    )


if __name__ == "__main__":
    main()
