"""Keep CPUs and memory of a host people log in to for its system, as Slurm keeps cores
and memory of a compute node from jobs (CoreSpecCount, MemSpecLimit) and the kubelet
keeps its system-reserved from pods. CPUs: whole cores, the last core of each socket in
turn, on which no person's processes run (user.slice's AllowedCPUs); the system's own
services may still use every CPU. Memory: what the system's services keep when memory
runs short (system.slice's MemoryMin, which each service in it claims of its own:
SERVICES), and the host's memory less it as the most
everyone's processes hold together (user.slice's MemoryMax): one person's runaway
process is killed by the kernel inside user.slice, the largest first, and the system
goes on. With --no-swap people's processes never swap (user.slice's MemorySwapMax=0, as
Slurm's jobs get none: AllowedSwapSpace=0): one at the limit is killed at once rather
than slowing the host on its swap. The figures are kept as given, as Slurm and the
kubelet keep theirs (the same on every cluster); a host on which they
would leave people less than half of its CPUs or memory (host_reserve) is refused and keeps
nothing, so a site sets a figure of its own for it (cluster_tools_system_reserve) rather
than one quietly changed here. Run at every boot (roles/cluster_tools,
login-reserve.service): a host's CPUs and memory are known only on the host itself, and
a login node's image is built elsewhere. With --budget SLICE deepops' own services (that
slice, cluster_tools.service_budget) run on the CPUs kept and hold at most the memory
kept: what the host keeps for its system is theirs to share, and no more. Where the CPUs
cannot be read the memory is kept all the same, whose CPUs are whose stays as it is, and
the run fails with why.

    login-reserve CPUS MEMORY [--no-swap] [--budget SLICE]
                                           keep at least CPUS logical CPUs in whole
                                           cores, and MEMORY (systemd's size: 32G; 0 none)
    login-reserve CPUS MEMORY --dry-run    print what it would keep, change nothing

All are set for this boot alone (systemctl set-property --runtime), each run setting
all, so a figure turned to 0, or a host refused, gives its share back; --no-swap holds
on a refused host too, as it needs no figure. The CPUs come from sysfs (each
online CPU's socket and its core's siblings), as the facts' topology does (roles/facts
topology.fact): lscpu's labels change with its version; the memory from /proc/meminfo.
https://www.freedesktop.org/software/systemd/man/latest/systemd.resource-control.html
"""

import os
import sys
from pathlib import Path

from . import proc, service_budget, sizes
from .host_reserve import cores, mem_total, plan, too_much
from .service_budget import cpu_list
from .cli import run_main
from .exits import CANNOT_RUN, OK, CannotRun
from .files import write_atomic

# Each service's own claim to the memory kept, a drop-in of every service (systemd.unit(5),
# "service.d"), for this boot. A slice's MemoryMin protects what its children claim of it;
# what none claims goes to them by what they use, and only where cgroup2 is mounted with
# memory_recursiveprot (kernel cgroup-v2.rst): on a host that also runs Slurm's jobs, theirs
# is a scope of system.slice too, so the jobs had nearly all of it, sshd and slurmd next to
# none (2026-12-26). A service claims up to the whole of it, all of them together no more.
SERVICES = "/run/systemd/system/service.d/50-system-reserve.conf"
# systemd's size suffixes, powers of 1024 (systemd.resource-control(5), MemoryMin=).
TIMEOUT = 60


def size(text):
    """Bytes of a systemd size ("32G", "512M", "0"); ValueError otherwise."""
    return sizes.parse(text, "systemd")


def main(argv=None):
    args = (sys.argv if argv is None else argv)[1:]
    dry, no_swap = "--dry-run" in args, "--no-swap" in args
    args = [a for a in args if a not in ("--dry-run", "--no-swap")]
    budget = None
    if "--budget" in args:
        at = args.index("--budget")
        budget = args[at + 1] if at + 1 < len(args) else ""
        del args[at : at + 2]
    try:
        if len(args) != 2 or not args[0].isdigit() or (budget is not None and not budget.endswith(".slice")):
            raise ValueError("two figures")
        want_cpus, want_memory = int(args[0]), size(args[1])
    except ValueError:
        print("usage: login-reserve CPUS MEMORY [--no-swap] [--budget SLICE] [--dry-run]", file=sys.stderr)
        return CANNOT_RUN

    def body():
        kept, left, unread = set(), set(), ""
        if want_cpus:
            try:
                kept, left = plan(cores(), want_cpus)
            except OSError as e:
                unread = f"{e.filename}: {e.strerror}"
        total = mem_total()
        if too_much(kept, left, want_memory, total):
            if not dry:
                set_slices("", "", "", no_swap, budget)
            raise CannotRun(
                f"{len(kept)} CPUs and {want_memory} bytes of memory would leave people less than half of this "
                f"host's {len(kept) + len(left)} CPUs or {total} bytes: nothing kept; set "
                "cluster_tools_system_reserve for this host"
            )
        memory = want_memory
        cpus = (
            f"kept for the system {cpu_list(kept)}; people's slices run on {cpu_list(left)}"
            if kept
            else "the CPUs left as they are"
            if unread
            else "no CPU kept"
        )
        budget_cpus = None if unread else cpu_list(kept)
        people = total - memory
        print(
            f"login-reserve: {cpus}; memory kept for the system's services {memory} bytes"
            + (f", everyone's processes together at most {people} bytes" if memory else "")
            + (", which never swap" if no_swap else "")
            + (
                f"; deepops' services ({budget}) " + " ".join(service_budget.settings(budget_cpus, memory))
                if budget
                else ""
            )
        )
        if not dry:
            set_slices(
                None if unread else cpu_list(left) if kept else "",
                memory or "",
                people if memory else "",
                no_swap,
                budget,
                budget_cpus,
            )
        if unread:
            raise CannotRun(f"{unread}: no CPU could be kept for the system")
        return OK

    return run_main("login-reserve", body)


def set_slices(cpus, memory, people, no_swap, budget=None, kept=""):
    """People's CPUs, the system's memory, everyone's memory together and whether people
    swap, for this boot (--runtime: what this boot found, never a stale figure in /etc for
    the next); empty is systemd's default (no limit), CPUs of None stay as they are. BUDGET,
    deepops' services' slice, gets the CPUs KEPT and the system's memory as its bound."""
    if budget:
        service_budget.apply(budget, kept, memory)
        proc.run(["systemctl", "set-property", "--runtime", budget, f"MemoryMin={memory}"], timeout=TIMEOUT)
    for unit, setting in (
        *([] if cpus is None else [("user.slice", f"AllowedCPUs={cpus}")]),
        ("system.slice", f"MemoryMin={memory}"),
        ("user.slice", f"MemoryMax={people or 'infinity'}"),
        ("user.slice", f"MemorySwapMax={0 if no_swap else 'infinity'}"),
    ):
        proc.run(["systemctl", "set-property", "--runtime", unit, setting], timeout=TIMEOUT)
    claim(memory)


def claim(memory):
    """Every service's own claim to the MEMORY kept (SERVICES; empty: none), read again by
    systemd where it changed."""
    path = Path(os.environ.get("SERVICES", SERVICES))
    text = (
        f"# login-reserve: this service's claim to the memory kept\n[Service]\nMemoryMin={memory}\n"
        if memory
        else ""
    )
    if (path.read_text() if path.is_file() else "") == text:
        return
    if text:
        path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(path, text)
    else:
        path.unlink()
    proc.run(["systemctl", "daemon-reload"], timeout=TIMEOUT)
