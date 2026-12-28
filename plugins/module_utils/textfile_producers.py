"""Run textfile producers (oneshot services) now and check what each left: the one way the
modules that refresh Prometheus' view of a host do it (roles/textfile_keep tasks_from
refresh, and the end of a play that wrote the component record).

A producer is {name, textfile, empty, playbook, on}, as the filter textfile_keep_producer
gives it. One task for all of it: as eight, each on every host and at every play's end, it
took longer than most plays did (2026-12-17).

A producer that asks the network says so in its unit, as systemd.special(7) has it for one
that needs the network: Wants=network-online.target. It is started and not waited for: how
long it takes is the line's to say and not this host's (`dnf check-update` on a node whose
cache was empty took more than six minutes, and the deploy failed there with nothing wrong,
2026-12-28). A run that fails or never ends shows as every timer's run does, by its
textfile's age (roles/prometheus rules/textfiles.yml).
"""

import os

from ansible.module_utils import deepops_command

JOURNAL_LINES = 15
PROPERTIES = ("LoadState", "Type", "RemainAfterExit", "Wants")
NETWORK = "network-online.target"


def states(module, name):
    """{property: value} of unit NAME; a unit not installed is LoadState not-found."""
    argv = ["systemctl", "show", *(f"--property={p}" for p in PROPERTIES), name]
    rc, out, err = deepops_command.run(module, argv)
    if rc:
        module.fail_json(msg=f"systemctl show {name}: {(err or out).strip()}")
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)


def refresh(module, producers, directory, host):
    """Run each of PRODUCERS that is on, waiting for it, and have it leave its file in
    DIRECTORY; the names of those run. One whose unit asks the network is started alone, its
    end and its file not waited for. A failed one fails the module with its journal. One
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
        ready.append((p, NETWORK in state.get("Wants", "").split()))
    if module.check_mode:
        return []
    for p, network in ready:
        # a start of one already starting waits for that run to end; one that began before
        # what this deploy wrote may not have read it, so it is run once more
        busy = deepops_command.run(module, ["systemctl", "show", "-P", "ActiveState", p["name"]])[1].strip()
        for _ in range(2 if busy == "activating" and not network else 1):
            # A start limit counts every start, these too: one deploy runs a producer once
            # per role that feeds it, past the limit a retrying unit has (deepops_calendar_retry).
            # reset-failed flushes the count, as systemd.unit(5) says for a start by hand.
            deepops_command.run(module, ["systemctl", "reset-failed", p["name"]])
            start = ["systemctl", "start", *(["--no-block"] if network else []), p["name"]]
            rc, out, err = deepops_command.run(module, start)
            if rc:
                argv = ["journalctl", "-u", p["name"], "-n", str(JOURNAL_LINES), "--no-pager", "-o", "cat"]
                journal = deepops_command.run(module, argv)[1].strip()
                module.fail_json(msg=f"{p['name']} failed: {(err or out).strip()}\n{journal}")
        if network:
            continue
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
    return [p["name"] for p, _ in ready]
