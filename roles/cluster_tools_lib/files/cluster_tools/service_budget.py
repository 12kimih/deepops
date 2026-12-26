"""The budget of deepops' own services: the one slice every one of them runs in
(deepops_services_slice, roles/deepops_paths) gets the CPUs the host keeps for its system
and at most the memory it keeps, so no deepops service, leaking or in a loop, takes from
jobs or people what the host gave them, and none is held below its need by a number of
its own. The figures are the reserve the site declares for the host, never this
module's (docs/deepops/service-budget.md):

- a Slurm compute node: what Slurm keeps for the system there (CoreSpecCount or
  CpuSpecList, MemSpecLimit), read where slurmd applies it to itself: the cpuset.cpus and
  memory.max of slurmd's own cgroup. slurm.conf(5): with CoreSpecCount "slurmd may either
  be confined to these resources (the default) or prevented from using these resources"
  (TaskPluginParam=SlurmdOffSpec); with MemSpecLimit and ConstrainRAMSpace "the slurmd
  will be allocated the specified memory limit". slurmd writes them there before it
  tells systemd it is ready (src/slurmd/slurmd/slurmd.c, _resource_spec_init within
  _slurmd_init, then READY=1); with --off-spec (TaskPluginParam=SlurmdOffSpec) its CPUs
  are every other online CPU, so the reserve's are the ones it leaves out;
- a host people log in to: what cluster_tools.login_reserve keeps (it calls apply());
- elsewhere none, and the slice bounds nothing.

    service-budget SLICE --slurmd [--off-spec]  the reserve Slurm keeps on this node
                                                (--off-spec: TaskPluginParam=SlurmdOffSpec)
    service-budget SLICE --release              bound nothing
    service-budget ... --dry-run                print it, change nothing

Set for this boot alone (systemctl set-property --runtime), as the login reserve is: run
at every start of slurmd (service-budget.service, roles/cluster_tools), the figures are
what slurmd applied at that start. A slice no unit has started yet takes them as well
(systemctl(1), set-property). No slurmd running: nothing changes.
https://www.freedesktop.org/software/systemd/man/latest/systemd.resource-control.html
"""

import sys
from pathlib import Path

from . import proc
from .cli import run_main
from .exits import CANNOT_RUN, OK

CGROUP = "/sys/fs/cgroup"
ONLINE = "/sys/devices/system/cpu/online"
SLURMD = "slurmd.service"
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


def settings(cpus, memory):
    """The slice's properties: CPUS a kernel CPU list ("" every CPU, None as they are),
    MEMORY in bytes (0 or "" no bound)."""
    return [*([] if cpus is None else [f"AllowedCPUs={cpus}"]), f"MemoryMax={memory or 'infinity'}"]


def apply(slice_name, cpus, memory):
    """Bound SLICE to CPUS and MEMORY (settings()) for this boot."""
    proc.run(["systemctl", "set-property", "--runtime", slice_name, *settings(cpus, memory)], timeout=TIMEOUT)


def slurmd_cgroup(root=None):
    """The directory of slurmd's own cgroup (cgroup v2), from its main process; None
    while slurmd does not run."""
    pid = proc.run(
        ["systemctl", "show", "--property=MainPID", "--value", SLURMD],
        timeout=TIMEOUT,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if not pid.isdigit() or pid == "0":
        return None
    for line in Path(f"/proc/{pid}/cgroup").read_text().splitlines():
        if line.startswith("0::"):
            return Path(root or CGROUP) / line[3:].lstrip("/")
    return None


def slurmd_reserve(cgroup, off_spec=False, online=None):
    """(the reserve's CPUs, its memory in bytes) as slurmd keeps itself to them in CGROUP:
    "" and 0 where it keeps itself to none. OFF_SPEC: slurmd runs on the CPUs the reserve
    leaves, so the reserve is the online CPUs (ONLINE) it does not run on."""
    cpus = (cgroup / "cpuset.cpus").read_text().strip()
    memory = (cgroup / "memory.max").read_text().strip()
    if off_spec and cpus:
        every = parse_list(Path(online or ONLINE).read_text())
        cpus = cpu_list(every - parse_list(cpus))
    return cpus, (int(memory) if memory.isdigit() else 0)


def main(argv=None):
    args = (sys.argv if argv is None else argv)[1:]
    flags = {a for a in args if a.startswith("--")}
    words = [a for a in args if not a.startswith("--")]
    dry = "--dry-run" in flags
    mode = flags & {"--slurmd", "--release"}
    known = {"--slurmd", "--release", "--off-spec", "--dry-run"}
    if len(words) != 1 or not words[0].endswith(".slice") or len(mode) != 1 or flags - known:
        print("usage: service-budget SLICE --slurmd [--off-spec] | --release [--dry-run]", file=sys.stderr)
        return CANNOT_RUN
    slice_name = words[0]

    def body():
        if "--release" in mode:
            cpus, memory = "", 0
        else:
            cgroup = slurmd_cgroup()
            if cgroup is None:
                print(f"service-budget: {SLURMD} is not running; {slice_name} left as it is")
                return OK
            cpus, memory = slurmd_reserve(cgroup, "--off-spec" in flags)
        print(f"service-budget: {slice_name} " + " ".join(settings(cpus, memory)))
        if not dry:
            apply(slice_name, cpus, memory)
        return OK

    return run_main("service-budget", body)
