#!/usr/bin/python
"""Hold a change that runs other people's scripts (a removal, an upgrade, a reboot) to the
units the host keeps up."""

DOCUMENTATION = r"""
module: unit_guard
short_description: Read the running units before a change and refuse one left down after it
description:
  - With C(state=snapshot), returns C(units), the service, socket, timer, path and mount
    units that run now (module_utils/unit_guard.py says which), and C(boot_id). Read-only.
  - With C(state=verify), reads them again. One still on the host that no longer runs (and
    does not start again on demand) or failed is started, one no longer enabled is enabled
    again, and the task FAILS naming them and I(change), so a run never ends with a unit
    silently down. One restarted meanwhile, or stopped and started again on demand, is
    said as a warning, but not by a preview. A failed unit whose unit file went with its package is cleared from
    systemd's list. After a reboot only the units the boot pulls in are expected. Under
    check mode nothing is started; a preview changes nothing, so nothing differs.
  - The tasks of roles/host_baseline units_before.yml and units_after.yml are the one way
    a role uses it (a removal, a purge, an upgrade, a reboot).
options:
  state: {description: snapshot or verify., type: str, required: true, choices: [snapshot, verify]}
  packages: {description: "Packages the change removes or purges (snapshot): their units are the change's own.", type: list, elements: str, default: []}
  units: {description: "Units of the role that makes the change (snapshot), its own to start again: the change's own too.", type: list, elements: str, default: []}
  before: {description: "C(units) of the snapshot (verify).", type: dict, default: {}}
  boot_id: {description: "C(boot_id) of the snapshot (verify); another one means the host rebooted.", type: str, default: ""}
  change: {description: "What was done in between, for the message: C(removing a, b), C(the upgrade) (verify).", type: str, default: the change}
  settle: {description: Seconds to wait for a unit that is still changing state (verify)., type: int, default: 60}
"""

import os
import shutil
import time

from ansible.module_utils import deepops_command, deepops_diff, unit_guard
from ansible.module_utils.basic import AnsibleModule

BOOT_ID = "/proc/sys/kernel/random/boot_id"


def boot_id():
    with open(BOOT_ID) as f:
        return f.read().strip()


def reader(module):
    """systemctl as unit_guard calls it: the arguments in, the output out; a failure fails."""

    def systemctl(*args):
        rc, out, err = deepops_command.run(module, ["systemctl", "--no-pager", *args])
        if rc != 0:
            module.fail_json(msg=f"systemctl {args[0]} failed ({rc}): {err.strip()}")
        return out

    return systemctl


def runner(module):
    """A command line as unit_guard runs one: (its exit status, its output)."""
    return lambda *argv: deepops_command.run(module, list(argv))[:2]


def own_units(module, packages):
    """The units PACKAGES ship, by their file lists (dpkg's, or rpm's on the RHEL family);
    one not on the host ships none."""
    if not packages:
        return []
    lister = ["dpkg-query", "-L"] if shutil.which("dpkg-query") else ["rpm", "-ql"]
    rc, out, err = deepops_command.run(module, [*lister, *packages], environ_update={"LC_ALL": "C"})
    if rc not in (0, 1):
        module.fail_json(msg=f"{' '.join(lister)} failed ({rc}): {err.strip()}")
    return unit_guard.package_units(out)


def snapshot(module):
    # No systemd running the host (a container's build, a chroot): nothing is kept up.
    if not os.path.isdir("/run/systemd/system"):
        module.exit_json(changed=False, units={}, boot_id="")
    taken = unit_guard.snapshot(
        reader(module), boot_id(), own_units(module, module.params["packages"]) + module.params["units"]
    )
    module.exit_json(changed=False, **taken)


def verify(module):
    before, what = module.params["before"], module.params["change"]
    rebooted = bool(module.params["boot_id"]) and module.params["boot_id"] != boot_id()
    systemctl, buses = reader(module), unit_guard.activatable()
    names = sorted(unit_guard.expected(before, rebooted))
    deadline = time.monotonic() + module.params["settle"]
    now = unit_guard.read(systemctl, names)
    while unit_guard.moving(before, now, rebooted) and time.monotonic() < deadline:
        time.sleep(2)
        now = unit_guard.read(systemctl, names)
    undue = unit_guard.not_due(runner(module), before, now) if rebooted else []
    found = unit_guard.judge(before, now, rebooted, buses, undue)
    stopped, disabled = found["stopped"], found["disabled"]
    noted = []
    if found["restarted"]:
        noted.append(f"restarted meanwhile: {', '.join(found['restarted'])}")
    if found["on_demand"]:
        noted.append(f"stopped, started again when asked for: {', '.join(found['on_demand'])}")
    # A preview changed nothing: what restarted meanwhile did so by itself.
    for note in noted if not module.check_mode else []:
        module.warn(f"After {what}, {note}.")
    forgotten = unit_guard.gone(systemctl)
    if forgotten and not module.check_mode:
        systemctl("reset-failed", "--", *forgotten)
    if not stopped and not disabled:
        module.exit_json(changed=False, stopped={}, disabled=[], restarted=found["restarted"],
                         on_demand=found["on_demand"])  # fmt: skip
    if module.check_mode:
        module.fail_json(msg=f"After {what}: not running {sorted(stopped)}, not enabled {disabled}.",
                         stopped=stopped, disabled=disabled)  # fmt: skip
    said, steps = [], []
    for name in disabled:
        rc, _out, err = deepops_command.run(module, ["systemctl", "--no-pager", "enable", name])
        steps.append(f"systemctl enable {name}")
        said.append(
            f"{name} was no longer enabled: "
            + ("enabled again" if rc == 0 else f"enable failed ({err.strip()})")
        )
    for name, state in stopped.items():
        if state == "masked":
            said.append(f"{name} was running and is masked now: left as it is")
            continue
        rc, _out, err = deepops_command.run(module, ["systemctl", "--no-pager", "start", name])
        steps.append(f"systemctl start {name}")
        said.append(
            f"{name} was running and was {state}: "
            + ("started again" if rc == 0 else f"start failed ({err.strip()})")
        )
    module.fail_json(
        msg=(
            f"After {what}, units still on the host were left down: "
            f"{'; '.join(said)}. Something in it touched what is not its own: read "
            "`journalctl -b -u UNIT` for each, and run again once they are as they should be."
        ),
        changed=bool(steps),
        diff=deepops_diff.actions(steps),
        stopped=stopped,
        disabled=disabled,
        restarted=found["restarted"],
        on_demand=found["on_demand"],
    )


def main():
    module = AnsibleModule(
        argument_spec={
            "state": {"type": "str", "required": True, "choices": ["snapshot", "verify"]},
            "packages": {"type": "list", "elements": "str", "default": []},
            "units": {"type": "list", "elements": "str", "default": []},
            "before": {"type": "dict", "default": {}},
            "boot_id": {"type": "str", "default": ""},
            "change": {"type": "str", "default": "the change"},
            "settle": {"type": "int", "default": 60},
        },
        supports_check_mode=True,
    )
    (snapshot if module.params["state"] == "snapshot" else verify)(module)


if __name__ == "__main__":
    main()
