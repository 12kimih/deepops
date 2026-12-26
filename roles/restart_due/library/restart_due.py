#!/usr/bin/python
"""Whether a running unit is older than the configuration it should have read."""

DOCUMENTATION = r"""
module: restart_due
short_description: Report changed when a unit runs with an older configuration than its files hold
description:
  - Compares each file with what it held when this last looked (C(record)). The unit's
    restart is due when one differs and was changed after the unit started. A difference
    the unit started after is what it runs with, and is only noted.
  - It is due as well when a package replaced the program the unit runs and restarted
    nothing (module_utils/deepops_unit_age.py), at the first look too.
  - The first look since boot has nothing to compare with and asks for nothing, so a host
    is not restarted for being looked at. A file newer than the running unit is then only
    warned about.
  - A unit that does not run has read nothing; what starts it reads the files as they are.
    It is noted as having read none, so files written before a restart that never came
    count (a package starts its service before the role configures it).
  - With C(reloads), a reload that succeeded counts as a start: it leaves the unit's start
    time as it was, so a file read by a reload would be asked for again in every run.
  - Writes only its record. Supports check mode.
options:
  unit:
    type: str
    required: true
  paths:
    type: list
    elements: path
    required: true
    description: Files, or directories standing for the files in them.
  reloads:
    type: bool
    default: false
    description: Whether a reload of the unit reads the files again.
  record:
    type: path
    required: true
    description: >-
      A .json file. The file of the same name ending in .asked counts as one of the
      paths: a role writes it to ask for a restart no file tells of.
"""

import hashlib
import json
import os
import time

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils import deepops_command, deepops_diff, deepops_unit_age


def held(paths):
    """{file: [sha256 of its content, when it changed]} of PATHS. A missing one has no
    content and changed when its directory last did."""
    out = {}
    for path in paths:
        files = [path]
        if os.path.isdir(path):
            # Python writes __pycache__ itself, after it started.
            files = [
                os.path.join(top, name)
                for top, _, names in os.walk(path)
                for name in names
                if os.path.basename(top) != "__pycache__"
            ]
        for name in files:
            try:
                with open(name, "rb") as f:
                    out[name] = [hashlib.sha256(f.read()).hexdigest(), os.fstat(f.fileno()).st_mtime]
            except (FileNotFoundError, NotADirectoryError):
                out[name] = ["", directory_changed(name)]
    return out


def directory_changed(path):
    try:
        return os.stat(os.path.dirname(path)).st_mtime
    except OSError:
        return 0


def started(text, now, monotonic, reloads=False):
    """When the unit became active, from `systemctl show`, or with RELOADS last reloaded;
    None when it does not run."""
    said = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
    if said.get("ActiveState") not in ("active", "reloading"):
        return None
    # Counted from boot: the wall clock's own line is in the host's time zone and locale.
    at = int(said.get("ActiveEnterTimestampMonotonic") or 0)
    # A reload ends with the unit active again: its last change of state. One still under way
    # or failed read nothing that counts.
    if reloads and said["ActiveState"] == "active" and said.get("ReloadResult") == "success":
        at = max(at, int(said.get("StateChangeTimestampMonotonic") or 0))
    return now - (monotonic - at / 1e6)


def due(before, files, start):
    """The files that differ from BEFORE ({file: sha256}) and changed after START."""
    names = sorted(set(before) | set(files))
    return [
        name
        for name in names
        if before.get(name, "") != files.get(name, [""])[0]
        and (files[name][1] if name in files else directory_changed(name)) > start
    ]


def main():
    module = AnsibleModule(
        argument_spec={
            "unit": {"type": "str", "required": True},
            "paths": {"type": "list", "elements": "path", "required": True},
            "record": {"type": "path", "required": True},
            "reloads": {"type": "bool", "default": False},
        },
        supports_check_mode=True,
    )
    unit, record = module.params["unit"], module.params["record"]
    shown = "ActiveState,ActiveEnterTimestampMonotonic,StateChangeTimestampMonotonic,ReloadResult"
    rc, out, err = deepops_command.run(module, ["systemctl", "show", "-p", shown, "--", unit])
    if rc != 0:
        # No systemd (a container, a first bootstrap): nothing runs under it.
        module.exit_json(changed=False, due=[], msg=f"systemctl show {unit}: {err.strip()}")
    start = started(out, time.time(), time.clock_gettime(time.CLOCK_MONOTONIC), module.params["reloads"])
    asked = os.path.splitext(record)[0] + ".asked"
    files = held([*module.params["paths"], asked])
    try:
        with open(record, encoding="utf-8") as f:
            before = json.load(f)
    except (OSError, ValueError):
        before = None
    waiting = [] if start is None else due(before or {}, files, start)
    if before is None and waiting:
        module.warn(
            f"{', '.join(waiting)} changed after {unit} started, before this host was looked at: not"
            f" restarted for it. If {unit} should have read it, restart it."
        )
        waiting = []
    program = []
    if start is not None:
        argv = ["sh", "-c", deepops_unit_age.PROGRAM, "sh", deepops_unit_age.unit_name(unit)]
        program = deepops_unit_age.judged(deepops_command.run(module, argv)[1])[1]
    # What is due stays as it was noted until the unit has started after it.
    if not waiting and not module.check_mode:
        os.makedirs(os.path.dirname(record), mode=0o700, exist_ok=True)
        note = {} if start is None else {name: state[0] for name, state in files.items()}
        with open(f"{record}.new", "w", encoding="utf-8") as f:
            json.dump(note, f)
        os.replace(f"{record}.new", record)
    whys = [f"{path} changed after it started" for path in waiting] + program
    diff = deepops_diff.actions(f"restart {unit}: {why}" for why in whys)
    module.exit_json(changed=bool(whys), due=waiting + program, diff=diff if whys else {})


if __name__ == "__main__":
    main()
