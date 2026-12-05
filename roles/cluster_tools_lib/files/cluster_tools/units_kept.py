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

The units are the ones Ansible's own guard holds a removal to (plugins/module_utils
unit_guard, shipped in this package: one reading for both): the services, sockets,
timers and paths among default.target's dependencies that run. A unit whose file the
upgrade removed is the upgrade's own and is not counted. One the boot has not reached
(systemd has a start job queued for it, as for everything ordered after slurmd when the
health check first runs) is not judged yet: the snapshot stays for the next run. One
that is neither running nor about to is the fault.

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


def shown(names, command="systemctl"):
    if not names:
        return {}
    listed = systemctl("show", f"--property={','.join(unit_guard.PROPERTIES)}", "--", *names, command=command)
    return unit_guard.parse(listed)


def snapshot(path, command="systemctl", boot=BOOT_ID, now=None):
    """Write the running units the boot target keeps up, with the boot they ran in."""
    wanted = unit_guard.wanted(
        systemctl("list-dependencies", "--plain", "--all", "default.target", command=command)
    )
    record = {
        "boot_id": boot_id(boot),
        "taken": int(time.time() if now is None else now),
        "units": unit_guard.watched(shown(wanted, command)),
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
    now = shown(sorted(before), command)
    stopped, disabled = unit_guard.lost(before, now)
    if stopped or disabled:
        taken = time.strftime("%Y-%m-%d %H:%M", time.localtime(record["taken"]))
        said = [f"{name} {state}" for name, state in stopped.items()] + [
            f"{name} disabled" for name in disabled
        ]
        return False, f"ran before the upgrade of {taken} and not now: {', '.join(said)}"
    # The boot has not reached them yet (a start job is queued): judged at the next run.
    waiting = unit_guard.moving(before, now)
    if waiting:
        return True, f"{len(waiting)} units still starting: not judged yet"
    os.replace(path, f"{path}.verified")
    return True, f"{len(before)} units run as before the upgrade"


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
