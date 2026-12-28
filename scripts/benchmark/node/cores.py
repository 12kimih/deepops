"""The CPUs this process may use, by core."""

import os


def by_core():
    """[[cpu, its sibling thread...], ...] of the CPUs allowed."""
    cores = {}
    for cpu in sorted(os.sched_getaffinity(0)):
        with open(f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list") as f:
            cores.setdefault(f.read(), []).append(cpu)
    return list(cores.values())
