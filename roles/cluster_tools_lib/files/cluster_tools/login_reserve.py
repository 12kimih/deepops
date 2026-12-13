"""Keep CPUs of a login node for its system, as Slurm keeps cores of a compute node from
jobs (CoreSpecCount): whole cores, the last core of each socket in turn, on which no
person's processes run (user.slice's AllowedCPUs). The system's own services may still
use every CPU. Run at every boot (roles/cluster_tools, login-reserve.service): the
CPUs are known only on the host itself, and a node's image is built elsewhere.

    login-reserve CPUS             keep at least CPUS logical CPUs, in whole cores
    login-reserve CPUS --dry-run   print the CPUs it would keep and leave, change nothing

The CPUs come from sysfs (each online CPU's socket and its core's siblings), as the
facts' topology does (roles/facts topology.fact): lscpu's labels change with its version.
https://www.freedesktop.org/software/systemd/man/latest/systemd.resource-control.html
"""

import os
import sys
from pathlib import Path

from . import proc
from .cli import run_main
from .exits import CANNOT_RUN, OK

SYSFS = "/sys/devices/system/cpu"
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
    socket in turn until at least WANT, and the CPUs left to people. Nothing is kept
    when that would leave people no CPU."""
    every = {cpu for socket in by_socket.values() for core in socket for cpu in core}
    queues = [list(socket) for socket in by_socket.values()]
    kept = set()
    while len(kept) < want and any(queues):
        for queue in queues:
            if queue and len(kept) < want:
                kept |= queue.pop()
    if not every - kept:
        return set(), every
    return kept, every - kept


def main(argv=None):
    args = (sys.argv if argv is None else argv)[1:]
    dry = "--dry-run" in args
    args = [a for a in args if a != "--dry-run"]
    if len(args) != 1 or not args[0].isdigit():
        print("usage: login-reserve CPUS [--dry-run]", file=sys.stderr)
        return CANNOT_RUN

    def body():
        kept, left = plan(cores(), int(args[0]))
        if not kept:
            print("login-reserve: no CPU kept for the system: the host has too few", file=sys.stderr)
            return OK
        print(f"login-reserve: kept for the system {cpu_list(kept)}; people's slices run on {cpu_list(left)}")
        if not dry:
            # --runtime: what this boot found, never a stale list in /etc for the next.
            proc.run(
                ["systemctl", "set-property", "--runtime", "user.slice", f"AllowedCPUs={cpu_list(left)}"],
                timeout=TIMEOUT,
            )
        return OK

    return run_main("login-reserve", body)
