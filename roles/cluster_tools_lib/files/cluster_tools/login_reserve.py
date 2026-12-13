"""Keep CPUs and memory of a login node for its system, as Slurm keeps cores and memory
of a compute node from jobs (CoreSpecCount, MemSpecLimit). CPUs: whole cores, the last
core of each socket in turn, on which no person's processes run (user.slice's
AllowedCPUs); the system's own services may still use every CPU. Memory: what the
system's services keep when memory runs short (system.slice's MemoryMin), never a cap
on people. Neither more than half the host's (SHARE): the figures are sized for the
cluster's login nodes, and a smaller host stays mostly people's. Run at every boot
(roles/cluster_tools, login-reserve.service): a host's CPUs and memory are known only
on the host itself, and a login node's image is built elsewhere.

    login-reserve CPUS MEMORY             keep at least CPUS logical CPUs in whole cores,
                                          and MEMORY (systemd's size: 32G; 0 none)
    login-reserve CPUS MEMORY --dry-run   print what it would keep, change nothing

Both are set for this boot alone (systemctl set-property --runtime), each run setting
both, so a figure turned to 0 gives its share back. The CPUs come from sysfs (each
online CPU's socket and its core's siblings), as the facts' topology does (roles/facts
topology.fact): lscpu's labels change with its version; the memory from /proc/meminfo.
https://www.freedesktop.org/software/systemd/man/latest/systemd.resource-control.html
"""

import os
import re
import sys
from pathlib import Path

from . import proc
from .cli import run_main
from .exits import CANNOT_RUN, OK

SYSFS = "/sys/devices/system/cpu"
MEMINFO = "/proc/meminfo"
# The most a host keeps of either: one part in SHARE (roles/cluster_tools, cluster_tools_system_reserve).
SHARE = 2
# systemd's size suffixes, powers of 1024 (systemd.resource-control(5), MemoryMin=).
UNITS = {"": 1, "K": 1 << 10, "M": 1 << 20, "G": 1 << 30, "T": 1 << 40}
TIMEOUT = 60


def parse_list(text):
    """The CPUs of a kernel CPU list ("0-3,8"), as a set."""
    out = set()
    for part in text.strip().split(","):
        if not part:
            continue
        first, _, last = part.partition("-")
        out.update(range(int(first), int(last or first) + 1))
    return out


def cpu_list(cpus):
    """CPUS as a kernel CPU list, in ranges: {0, 1, 2, 8} -> "0-2,8"."""
    out, run = [], []
    for cpu in sorted(cpus):
        if run and cpu != run[-1] + 1:
            out.append(run)
            run = []
        run.append(cpu)
    if run:
        out.append(run)
    return ",".join(str(r[0]) if len(r) == 1 else f"{r[0]}-{r[-1]}" for r in out)


def cores(root=None):
    """{socket: [core, ...]}, each core the frozenset of its online CPUs, in order of
    their numbers. A CPU without topology (offline, or gone) counts in none."""
    root = Path(root or os.environ.get("SYSFS_CPU", SYSFS))
    online = None
    if (root / "online").is_file():
        online = parse_list((root / "online").read_text())
    by_socket = {}
    for cpu_dir in root.glob("cpu[0-9]*"):
        cpu = int(cpu_dir.name[3:])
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
    return {s: sorted(c, key=min) for s, c in sorted(by_socket.items())}


def plan(by_socket, want):
    """(kept, left): the CPUs kept for the system, whole cores taken from the end of each
    socket in turn until at least WANT, never more than one in SHARE of the host's, and
    the CPUs left to people."""
    every = {cpu for socket in by_socket.values() for core in socket for cpu in core}
    most = len(every) // SHARE
    queues = [list(socket) for socket in by_socket.values()]
    kept = set()
    while len(kept) < want and any(q and len(kept) + len(q[-1]) <= most for q in queues):
        for queue in queues:
            if queue and len(kept) < want and len(kept) + len(queue[-1]) <= most:
                kept |= queue.pop()
    return kept, every - kept


def size(text):
    """Bytes of a systemd size ("32G", "512M", "0"); ValueError otherwise."""
    m = re.fullmatch(r"(\d+)([KMGT]?)", text.strip().upper())
    if not m:
        raise ValueError(f"not a size: {text!r}")
    return int(m.group(1)) * UNITS[m.group(2)]


def mem_total(path=None):
    """The host's memory in bytes (MemTotal of /proc/meminfo, in kB)."""
    for line in Path(path or os.environ.get("MEMINFO", MEMINFO)).read_text().splitlines():
        if line.startswith("MemTotal:"):
            return int(line.split()[1]) * 1024
    raise ValueError("no MemTotal in /proc/meminfo")


def main(argv=None):
    args = (sys.argv if argv is None else argv)[1:]
    dry = "--dry-run" in args
    args = [a for a in args if a != "--dry-run"]
    try:
        if len(args) != 2 or not args[0].isdigit():
            raise ValueError("two figures")
        want_cpus, want_memory = int(args[0]), size(args[1])
    except ValueError:
        print("usage: login-reserve CPUS MEMORY [--dry-run]", file=sys.stderr)
        return CANNOT_RUN

    def body():
        kept, left = plan(cores(), want_cpus) if want_cpus else (set(), set())
        memory = min(want_memory, mem_total() // SHARE)
        cpus = (
            f"kept for the system {cpu_list(kept)}; people's slices run on {cpu_list(left)}"
            if kept
            else "no CPU kept"
        )
        print(f"login-reserve: {cpus}; memory kept for the system's services {memory} bytes")
        if not dry:
            # --runtime: what this boot found, never a stale figure in /etc for the next.
            for unit, setting in (("user.slice", f"AllowedCPUs={cpu_list(left) if kept else ''}"),
                                  ("system.slice", f"MemoryMin={memory or ''}")):  # fmt: skip
                proc.run(["systemctl", "set-property", "--runtime", unit, setting], timeout=TIMEOUT)
        return OK

    return run_main("login-reserve", body)
