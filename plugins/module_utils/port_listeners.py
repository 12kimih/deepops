"""Who listens on a TCP port, read from /proc: the sockets, the processes that hold them and
each one's control group. For port_holders (roles/container_service), which frees or refuses
a service's port as it starts, and for a deploy's first play, which names a port another holds
before any host changes (roles/preflight).
"""

import os
import re

LISTEN = "0A"
# A unit of a user manager: user@UID.service/<slices>/<unit>.service.
USER_UNIT = re.compile(r"/user@(\d+)\.service/(?:[^/]+\.slice/)*([^/]+\.service)$")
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


def stat(proc, pid):
    """PID's stat fields from its state on (field 3 of proc(5)); [] when it is gone."""
    text = read(os.path.join(proc, str(pid), "stat"))
    fields = text.rsplit(")", 1)[-1].split() if ")" in text else []
    return fields if len(fields) > 19 else []


def started(proc, pid):
    """PID's start time (field 22), so a pid reused meanwhile is never signalled."""
    fields = stat(proc, pid)
    return fields[19] if fields else ""


def label(holder):
    return f"{holder['command']} (pid {holder['pid']}, uid {holder['uid']}, {holder['unit'] or 'no unit'})"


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
        "started": started(proc, pid),
    }
    holder["label"] = label(holder)
    unit = USER_UNIT.search(path)
    # The user manager's unit, which restarts it; a scope (a login, tmux) has none.
    holder["user_unit"] = {"uid": int(unit.group(1)), "name": unit.group(2)} if unit else None
    return holder


def socket_unit(text, port):
    """The socket unit listening on TCP PORT, from `systemctl show --property=Id,Listen *.socket`
    (a block a unit, a Listen= line a socket: "Listen=[::]:9090 (Stream)"); "" for none."""
    for block in text.split("\n\n"):
        lines = block.splitlines()
        if any(re.fullmatch(rf"Listen=(?:.*:)?{port} \(Stream\)", line) for line in lines):
            return next((line[3:] for line in lines if line.startswith("Id=")), "")
    return ""


def name_socket_units(holders, port, run):
    """HOLDERS of PORT with systemd's own named by the socket unit it listens for: its control
    group is init.scope, which names nothing an administrator could look for. RUN(argv) gives
    (rc, out, err)."""
    for holder in holders:
        if holder["pid"] == 1:
            rc, out, _err = run(["systemctl", "show", "--property=Id,Listen", "*.socket"])
            unit = socket_unit(out, port) if rc == 0 else ""
            if unit:
                holder["unit"] = unit
                holder["label"] = label(holder)
    return holders
