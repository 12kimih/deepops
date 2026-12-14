#!/usr/bin/python
"""Who listens on a TCP port: the service's own container, or something else."""

DOCUMENTATION = r"""
module: port_holders
short_description: The processes listening on a TCP port, and which are not a container's
description:
  - Reads the listening sockets of I(port) (IPv4 and IPv6, any address) from /proc, the
    processes that hold them, and each one's control group. A process in the control
    group of I(container) (Docker's scope of its id) is the container's; every other is
    returned in C(foreign), with its unit (the last part of its control group), user and
    command.
  - A service on the host network whose port another holds cannot bind it, and its health
    check is answered by the other (a member's own Grafana on 127.0.0.1:3000): the caller
    refuses before it starts and after its check.
  - Reads only: the caller runs it under --check too (check_mode false).
options:
  port:
    type: int
    required: true
  container:
    description: The container's name; its id is read from Docker. Absent, none is ours.
    type: str
    default: ""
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
  description: The holders not in the container.
  type: list
"""

import os
import re

from ansible.module_utils import deepops_command
from ansible.module_utils.basic import AnsibleModule

LISTEN = "0A"
# A container's control group: Docker's systemd scope, or its cgroupfs directory.
SCOPE = re.compile(r"/docker-[0-9a-f]{64}\.scope$|/docker/[0-9a-f]{64}$")


def listening_inodes(proc, port):
    """The socket inodes listening on PORT, from /proc/net/tcp and tcp6."""
    inodes = set()
    for name in ("tcp", "tcp6"):
        try:
            with open(os.path.join(proc, "net", name)) as f:
                lines = f.read().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            fields = line.split()
            if len(fields) > 9 and fields[3] == LISTEN and int(fields[1].rsplit(":", 1)[1], 16) == port:
                inodes.add(fields[9])
    return inodes


def holders_of(proc, inodes):
    """The pids of the processes with a descriptor on one of INODES."""
    wanted = {f"socket:[{i}]" for i in inodes}
    found = []
    for pid in sorted((p for p in os.listdir(proc) if p.isdigit()), key=int):
        fds = os.path.join(proc, pid, "fd")
        try:
            names = os.listdir(fds)
        except OSError:  # gone, or not ours to read
            continue
        for fd in names:
            try:
                if os.readlink(os.path.join(fds, fd)) in wanted:
                    found.append(pid)
                    break
            except OSError:
                continue
    return found


def read(path, default=""):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return default


def cgroup(proc, pid):
    """PID's control group: cgroup v2's one line (0::PATH), else v1's systemd hierarchy."""
    lines = read(os.path.join(proc, pid, "cgroup")).splitlines()
    return next((line.split(":", 2)[2] for line in lines if line.startswith("0::")), "") or next(
        (line.split(":", 2)[2] for line in lines if ":name=systemd:" in line), ""
    )


def describe(proc, pid, path, container_id):
    uid = next(
        (
            line.split()[1]
            for line in read(os.path.join(proc, pid, "status")).splitlines()
            if line.startswith("Uid:")
        ),
        "",
    )
    holder = {
        "pid": int(pid),
        "uid": int(uid) if uid.isdigit() else None,
        "unit": path.rstrip("/").rsplit("/", 1)[-1],
        "command": read(os.path.join(proc, pid, "comm")).strip(),
        "ours": bool(container_id) and container_id in path,
    }
    holder["label"] = f"{holder['command']} (pid {pid}, uid {holder['uid']}, {holder['unit'] or 'no unit'})"
    return holder


def container_id(module, name, holders):
    """NAME's id, asked of Docker only when a holder runs in a container at all."""
    if not name or not any(SCOPE.search(path) for _pid, path in holders):
        return ""
    rc, out, _err = deepops_command.run(
        module, ["docker", "inspect", "--format", "{{.Id}}", name], timeout=60
    )
    return out.strip() if rc == 0 else ""


def main():
    module = AnsibleModule(
        argument_spec={
            "port": {"type": "int", "required": True},
            "container": {"type": "str", "default": ""},
            "proc": {"type": "path", "default": "/proc"},
        },
    )
    p = module.params
    found = [
        (pid, cgroup(p["proc"], pid)) for pid in holders_of(p["proc"], listening_inodes(p["proc"], p["port"]))
    ]
    cid = container_id(module, p["container"], found)
    holders = [describe(p["proc"], pid, path, cid) for pid, path in found]
    module.exit_json(changed=False, holders=holders, foreign=[h for h in holders if not h["ours"]])


if __name__ == "__main__":
    main()
