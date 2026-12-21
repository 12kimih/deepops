"""Run textfile producers (oneshot services) now and check what each left: the one way the
modules that refresh Prometheus' view of a host do it (roles/textfile_keep tasks_from
refresh, and the end of a play that wrote the component record).

A producer is {name, textfile, empty, playbook, on}, as the filter textfile_keep_producer
gives it. One task for all of it: as eight, each on every host and at every play's end, it
took longer than most plays did (2026-12-17).
"""

import os

from ansible.module_utils import deepops_command

JOURNAL_LINES = 15
PROPERTIES = ("LoadState", "Type", "RemainAfterExit")


def states(module, name):
    """{property: value} of unit NAME; a unit not installed is LoadState not-found."""
    argv = ["systemctl", "show", *(f"--property={p}" for p in PROPERTIES), name]
    rc, out, err = deepops_command.run(module, argv)
    if rc:
        module.fail_json(msg=f"systemctl show {name}: {(err or out).strip()}")
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)


def refresh(module, producers, directory, host):
    """Run each of PRODUCERS that is on, waiting for it, and have it leave its file in
    DIRECTORY; the names of those run. A failed one fails the module with its journal. One
    another playbook installs and that is not on HOST yet is a warning naming it. Under
    --check nothing runs, and a producer the run only previewed installing may be missing."""
    ready = []
    for p in producers:
        if not p["on"]:
            continue
        state = states(module, p["name"])
        if state.get("LoadState") != "loaded":
            if p["playbook"]:
                module.warn(
                    f"{p['name']} is not on {host} yet: what this deploy changed shows in "
                    f"Prometheus only once it runs; run {p['playbook']}."
                )
            elif not module.check_mode:
                module.fail_json(
                    msg=f"{p['name']} is not on this host, though the role that runs this installs it."
                )
            continue
        # One that keeps running (or stays active after its run) would not run again on a
        # start: a timer's service is a oneshot that ends.
        if state.get("Type") != "oneshot" or state.get("RemainAfterExit", "no") != "no":
            module.fail_json(
                msg=f"{p['name']} is not a oneshot that ends (Type={state.get('Type', '')}); "
                "a start would not run it again."
            )
        ready.append(p)
    if module.check_mode:
        return []
    for p in ready:
        # a start of one already starting waits for that run to end; one that began before
        # what this deploy wrote may not have read it, so it is run once more
        busy = deepops_command.run(module, ["systemctl", "show", "-P", "ActiveState", p["name"]])[1].strip()
        for _ in range(2 if busy == "activating" else 1):
            # A start limit counts every start, these too: one deploy runs a producer once
            # per role that feeds it, past the limit a retrying unit has (deepops_calendar_retry).
            # reset-failed flushes the count, as systemd.unit(5) says for a start by hand.
            deepops_command.run(module, ["systemctl", "reset-failed", p["name"]])
            rc, out, err = deepops_command.run(module, ["systemctl", "start", p["name"]])
            if rc:
                argv = ["journalctl", "-u", p["name"], "-n", str(JOURNAL_LINES), "--no-pager", "-o", "cat"]
                journal = deepops_command.run(module, argv)[1].strip()
                module.fail_json(msg=f"{p['name']} failed: {(err or out).strip()}\n{journal}")
        path = os.path.join(directory, p["textfile"])
        try:
            size = os.stat(path).st_size
        except FileNotFoundError:
            size = None
        if size is None or (size == 0 and not p["empty"]):
            module.fail_json(
                msg=f"{p['name']} ended without an error, but {path} is "
                f"{'missing' if size is None else 'empty'}: Prometheus gets nothing from it."
            )
    return [p["name"] for p in ready]
