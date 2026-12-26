#!/usr/bin/env python3
"""The Python's side of what the judge asks of this crate's library (rust/judge/judge.py, Case.driver).

    driver.py LIBRARY login_procs     calls on standard input, answers on standard output

A call is a line of JSON, `["name", argument, ...]`, its answer a line. The functions and their
arguments are those src/bin/ct-hosts-driver.rs has under the same names. Standard library only.
"""

import json
import sys

sys.path.insert(0, sys.argv[1])
from cluster_tools import login_procs  # noqa: E402


def sample(uid, mount):
    """The login processes; with MOUNT, whether each holds a file on its filesystem."""
    return login_procs.sample(uid, device=login_procs.device_of(mount) if mount else None)


def devices(mount, sys_root):
    found = login_procs.devices(mount, sys_root)
    return [found[0] == login_procs.device_of(mount), found[1]] if found else None


def end(key, uid):
    try:
        return login_procs.end(key, uid)
    except OSError as e:
        return str(e)


CALLS = {
    "describe": lambda pid: login_procs.describe("/proc", pid),
    "sample": sample,
    "named": login_procs.named,
    "remember": login_procs.remember,
    "slice_bytes": lambda uid, disk: login_procs.slice_bytes(uid, disk=disk),
    "devices": devices,
    "end": end,
}

for line in sys.stdin:
    name, *arguments = json.loads(line)
    print(json.dumps(CALLS[name](*arguments), sort_keys=True), flush=True)
