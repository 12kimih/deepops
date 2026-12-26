"""What a host people log in to may keep for its system: the whole cores and the memory, and
whether that leaves people enough. One rule with two readers: login-reserve, which sets it at
every boot (cluster_tools.login_reserve ships this file), and a deploy's first play, which
says before any host changes that the figures do not fit one (roles/preflight).
"""

import errno
import os
import re
from pathlib import Path

SYSFS = "/sys/devices/system/cpu"
MEMINFO = "/proc/meminfo"
# What people keep of either at least: one part in SHARE of the host's.
SHARE = 2


def parse_list(text):
    """The CPUs of a kernel CPU list ("0-3,8"), as a set."""
    out = set()
    for part in text.strip().split(","):
        if not part:
            continue
        first, _, last = part.partition("-")
        out.update(range(int(first), int(last or first) + 1))
    return out


def cores(root=None):
    """{socket: [core, ...]}, each core the frozenset of its online CPUs, in order of
    their numbers. A CPU without topology (offline, or gone) counts in none; a host has one
    that counts, so none at all, or a directory that cannot be read, is an OSError."""
    root = Path(root or os.environ.get("SYSFS_CPU", SYSFS))
    online = None
    if (root / "online").is_file():
        online = parse_list((root / "online").read_text())
    by_socket = {}
    for name in os.listdir(root):  # Path.glob takes one that cannot be read for empty
        if not re.fullmatch(r"cpu[0-9]+", name):
            continue
        cpu, cpu_dir = int(name[3:]), root / name
        if online is not None and cpu not in online:
            continue
        topology = cpu_dir / "topology"
        siblings = topology / "core_cpus_list"
        if not siblings.is_file():
            siblings = topology / "thread_siblings_list"
        try:
            socket = int((topology / "physical_package_id").read_text())
            core = frozenset(parse_list(siblings.read_text()))
        except (OSError, ValueError):
            continue
        if online is not None:
            core = frozenset(core & online)
        by_socket.setdefault(socket, set()).add(core)
    if not by_socket:
        raise OSError(errno.ENODATA, "no CPU's socket and core can be read", str(root))
    return {s: sorted(c, key=min) for s, c in sorted(by_socket.items())}


def plan(by_socket, want):
    """(kept, left): the CPUs kept for the system, whole cores taken from the end of each
    socket in turn until at least WANT (or every core), and the CPUs left to people."""
    every = {cpu for socket in by_socket.values() for core in socket for cpu in core}
    queues = [list(socket) for socket in by_socket.values()]
    kept = set()
    while len(kept) < want and any(queues):
        for queue in queues:
            if queue and len(kept) < want:
                kept |= queue.pop()
    return kept, every - kept


def mem_total(path=None):
    """The host's memory in bytes (MemTotal of /proc/meminfo, in kB)."""
    for line in Path(path or os.environ.get("MEMINFO", MEMINFO)).read_text().splitlines():
        if line.startswith("MemTotal:"):
            return int(line.split()[1]) * 1024
    raise ValueError("no MemTotal in /proc/meminfo")


def too_much(kept, left, memory, total):
    """Whether keeping the CPUs KEPT and MEMORY bytes of TOTAL leaves people less than their
    share, LEFT being the CPUs they would run on."""
    return SHARE * len(left) < len(kept) + len(left) or SHARE * (total - memory) < total
