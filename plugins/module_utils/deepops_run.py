"""Which ansible-playbook run this is, for plugins that carry a note from one task of a
run to a later one of the same run through a host fact.

A fact an action plugin returns is the host's: the fact cache keeps it, so the next run
reads the last run's note as if it were its own. A note that names its run is told
apart: run_id() is the same in every task of one ansible-playbook process (all its
playbooks) and in none of another's. Tasks run in worker processes the playbook's own
process forks, so it is that process's ID and start time (the start time where /proc
tells it: an ID alone comes round again).
"""

import multiprocessing
import os


def _started(pid):
    """PID's start time in clock ticks since boot (Linux), else nothing."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return ""


def run_id():
    """This run's name: the playbook process's ID and start time."""
    parent = multiprocessing.parent_process()
    pid = parent.pid if parent is not None else os.getpid()
    return f"{pid}.{_started(pid)}"
