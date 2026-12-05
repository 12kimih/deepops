#!/usr/bin/python
"""Hold a change that runs other people's scripts (a removal, an upgrade, a reboot) to the
units the host keeps up."""

DOCUMENTATION = r"""
module: unit_guard
short_description: Read the running units before a change and refuse one left down after it
description:
  - With C(state=snapshot), returns C(units), the service, socket, timer and path units
    the boot target pulls in that run now, each with whether it is enabled. Read-only.
  - With C(state=verify), reads the same units again. One that is still on the host and no
    longer runs is started, one no longer enabled is enabled again, and the task FAILS
    naming them and I(change), so a run never ends with a unit silently down. A unit
    whose file went with its package is the change's own and is not counted. Under
    check mode nothing is started; a preview changes nothing, so nothing differs.
  - The tasks of roles/host_baseline units_before.yml and units_after.yml are the one way
    a role uses it (a removal, a purge, an upgrade, a reboot).
options:
  state: {description: snapshot or verify., type: str, required: true, choices: [snapshot, verify]}
  before: {description: "C(units) of the snapshot (verify).", type: dict, default: {}}
  change: {description: "What was done in between, for the message: C(removing a, b), C(the upgrade) (verify).", type: str, default: the change}
  target: {description: The unit whose dependencies are the units kept up., type: str, default: default.target}
  settle: {description: Seconds to wait for a unit that is still changing state (verify)., type: int, default: 60}
"""

import os
import time

from ansible.module_utils import deepops_command, deepops_diff, unit_guard
from ansible.module_utils.basic import AnsibleModule


def systemctl(module, *args):
    rc, out, err = deepops_command.run(module, ["systemctl", "--no-pager", *args])
    return rc, out, err.strip()


def shown(module, names):
    """`systemctl show` of NAMES, parsed. It prints a block for a unit it does not know
    too (LoadState not-found), so every name is answered."""
    if not names:
        return {}
    rc, out, err = systemctl(module, "show", f"--property={','.join(unit_guard.PROPERTIES)}", "--", *names)
    if rc != 0:
        module.fail_json(msg=f"systemctl show failed ({rc}): {err}")
    return unit_guard.parse(out)


def snapshot(module):
    # No systemd running the host (a container's build, a chroot): nothing is kept up.
    if not os.path.isdir("/run/systemd/system"):
        module.exit_json(changed=False, units={})
    rc, out, err = systemctl(module, "list-dependencies", "--plain", "--all", module.params["target"])
    if rc != 0:
        module.fail_json(msg=f"systemctl list-dependencies {module.params['target']} failed ({rc}): {err}")
    module.exit_json(changed=False, units=unit_guard.watched(shown(module, unit_guard.wanted(out))))


def verify(module):
    before, what = module.params["before"], module.params["change"]
    names = sorted(before)
    deadline = time.monotonic() + module.params["settle"]
    now = shown(module, names)
    while unit_guard.moving(before, now) and time.monotonic() < deadline:
        time.sleep(2)
        now = shown(module, names)
    stopped, disabled = unit_guard.lost(before, now)
    if not stopped and not disabled:
        module.exit_json(changed=False, stopped={}, disabled=[])
    if module.check_mode:
        module.fail_json(msg=f"After {what}: not running {sorted(stopped)}, not enabled {disabled}.",
                         stopped=stopped, disabled=disabled)  # fmt: skip
    said, steps = [], []
    for name in disabled:
        rc, _out, err = systemctl(module, "enable", name)
        steps.append(f"systemctl enable {name}")
        said.append(
            f"{name} was no longer enabled: " + ("enabled again" if rc == 0 else f"enable failed ({err})")
        )
    for name, state in stopped.items():
        if state == "masked":
            said.append(f"{name} was running and is masked now: left as it is")
            continue
        rc, _out, err = systemctl(module, "start", name)
        steps.append(f"systemctl start {name}")
        said.append(
            f"{name} was running and was {state}: "
            + ("started again" if rc == 0 else f"start failed ({err})")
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
    )


def main():
    module = AnsibleModule(
        argument_spec={
            "state": {"type": "str", "required": True, "choices": ["snapshot", "verify"]},
            "before": {"type": "dict", "default": {}},
            "change": {"type": "str", "default": "the change"},
            "target": {"type": "str", "default": "default.target"},
            "settle": {"type": "int", "default": 60},
        },
        supports_check_mode=True,
    )
    (snapshot if module.params["state"] == "snapshot" else verify)(module)


if __name__ == "__main__":
    main()
