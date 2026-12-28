"""units_kept: what a host kept up before an upgrade that reboots it must be up after it.

    units-kept snapshot FILE    before the upgrade: write the units that run now
    units-kept verify FILE      exit 0 when they run (or there is nothing to judge);
                                exit 1 with one line naming those that do not

A full upgrade may remove packages and runs their scripts, and the reboot after it
starts every unit anew: a unit that ran before and does not after is a fault of the
upgrade, and the node must not take jobs until someone has looked. The rolling update
(roles/rolling_updates) upgrades a node inside Slurm's RebootProgram (roles/os_updates
deepops-reboot), where no play watches: that program takes the snapshot before the
upgrade, and the node's health check (roles/nhc check_units_kept) verifies it on the new
boot, so Slurm drains the node, with the units as the reason, instead of resuming it,
and the round stops there.

The snapshot is the one Ansible's own guard holds a removal to (plugins/module_utils
unit_guard, shipped in this package: one reading for both); across the reboot only the
units default.target pulls in are expected back. A unit whose file the upgrade removed
is the upgrade's own and is not counted, nor is one of systemd's that runs only at a boot after
an update of /usr or at a machine's first (unit_guard.not_due). One the boot has not reached (systemd has a
start job queued for it, as for everything ordered after slurmd when the health check
first runs) is not judged yet: the snapshot stays for the next run. One that is neither
running, nor about to, nor started again on demand is the fault.

verify judges only once the host has booted again since the snapshot (the kernel's
boot id differs); until then, and with no snapshot, there is nothing to judge. When
every unit runs the snapshot is retired (renamed FILE.verified), so a unit an
administrator stops later is not held against an upgrade long past. It changes nothing
else and starts nothing: an administrator decides what a stopped unit means.
Python 3.9 or newer, standard library only.
"""

import json
import os
import sys
import time

from . import proc, unit_guard
from .exits import CANNOT_RUN
from .files import write_atomic

BOOT_ID = "/proc/sys/kernel/random/boot_id"
TIMEOUT = 30


def boot_id(path=BOOT_ID):
    with open(path) as f:
        return f.read().strip()


def systemctl(*args, command="systemctl"):
    return proc.run([command, "--no-pager", *args], timeout=TIMEOUT, capture_output=True, text=True).stdout


def reader(command):
    """systemctl as unit_guard calls it."""
    return lambda *args: systemctl(*args, command=command)


def runner(*argv):
    """A command line as unit_guard runs one: (its exit status, its output); 127 where the
    program is not there, as a shell says it."""
    try:
        done = proc.run(argv, timeout=TIMEOUT, check=False, capture_output=True, text=True)
    except FileNotFoundError:
        return 127, ""
    return done.returncode, done.stdout


def snapshot(path, command="systemctl", boot=BOOT_ID, now=None):
    """Write the units that run (unit_guard.snapshot), with the boot they ran in."""
    record = {
        **unit_guard.snapshot(reader(command), boot_id(boot)),
        "taken": int(time.time() if now is None else now),
    }
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    write_atomic(path, json.dumps(record, indent=1, sort_keys=True) + "\n")
    return record


def verify(path, command="systemctl", boot=BOOT_ID):
    """(ok, message): whether the snapshot's units run on this boot."""
    try:
        with open(path) as f:
            record = json.load(f)
    except FileNotFoundError:
        return True, "no snapshot: nothing to judge"
    if record["boot_id"] == boot_id(boot):
        return True, "not rebooted since the snapshot: nothing to judge yet"
    before = record["units"]
    now = unit_guard.read(reader(command), sorted(unit_guard.expected(before, rebooted=True)))
    undue = unit_guard.not_due(runner, before, now)
    found = unit_guard.judge(before, now, rebooted=True, buses=unit_guard.activatable(), undue=undue)
    stopped, disabled = found["stopped"], found["disabled"]
    if stopped or disabled:
        taken = time.strftime("%Y-%m-%d %H:%M", time.localtime(record["taken"]))
        said = [f"{name} {state}" for name, state in stopped.items()] + [
            f"{name} disabled" for name in disabled
        ]
        return False, f"ran before the upgrade of {taken} and not now: {', '.join(said)}"
    # The boot has not reached them yet (a start job is queued): judged at the next run.
    waiting = unit_guard.moving(before, now, rebooted=True)
    if waiting:
        return True, f"{len(waiting)} units still starting: not judged yet"
    os.replace(path, f"{path}.verified")
    run = len(unit_guard.expected(before, rebooted=True)) - len(undue)
    said = f"{run} units run as before the upgrade"
    return True, said + (f", {len(undue)} not due at this boot" if undue else "")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2 or argv[0] not in ("snapshot", "verify"):
        print("usage: units-kept snapshot|verify FILE", file=sys.stderr)
        return CANNOT_RUN
    try:
        if argv[0] == "snapshot":
            print(f"{len(snapshot(argv[1])['units'])} units run")
            return 0
        ok, message = verify(argv[1])
    except (OSError, ValueError, KeyError, proc.CalledProcessError, proc.TimeoutExpired) as e:
        # Not known to be as before: the caller treats it as a failure.
        print(f"units-kept: {e}", file=sys.stderr)
        return CANNOT_RUN
    print(message)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
