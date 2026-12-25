"""The stateful databases a maintenance upgrade changes, and what to do around it
(roles/maintenance stateful_before.yml; maintenance_stateful_packages says why).

    {{ maintenance_stateful_packages | maintenance_stateful_changed(simulation) }}
        -> [{"glob", "packages", "units", "backups"}] for each glob of which the
           simulation (apt-get -s output, or the dnf module's results of a check-mode run)
           upgrades or removes an installed package
    {{ changed | maintenance_stateful_plan(states) }}
        -> {"backups": the backup units the host has, in order,
            "stop": the database units that run, in order (users first),
            "unbacked": the globs with none of their backup units on the host}

STATES maps each unit to [LoadState, ActiveState] as `systemctl show` gives them
("loaded"/"not-found", "active"/"inactive"...).
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "module_utils"))
import apt_simulation  # noqa: E402
import dnf_transaction  # noqa: E402

RUNNING = ("active", "activating", "reloading")


def maintenance_stateful_changed(packages, simulation):
    reader = dnf_transaction if isinstance(simulation, list) else apt_simulation
    out = []
    for glob, spec in (packages or {}).items():
        changed = reader.held_changes(simulation, [glob])
        if changed:
            spec = spec or {}
            out.append({"glob": glob, "packages": changed, "units": list(spec.get("units") or []),
                        "backups": list(spec.get("backups") or [])})  # fmt: skip
    return out


def maintenance_stateful_plan(changed, states):
    states = states or {}

    def loaded(unit):
        return (states.get(unit) or ["not-found"])[0] == "loaded"

    def running(unit):
        state = states.get(unit) or ["not-found", "inactive"]
        return state[0] == "loaded" and len(state) > 1 and state[1] in RUNNING

    plan = {"backups": [], "stop": [], "unbacked": []}
    for group in changed or []:
        have = [b for b in group["backups"] if loaded(b)]
        if not have:
            plan["unbacked"].append(group["glob"])
        plan["backups"] += [b for b in have if b not in plan["backups"]]
        plan["stop"] += [u for u in group["units"] if running(u) and u not in plan["stop"]]
    return plan


class FilterModule:
    def filters(self):
        return {
            "maintenance_stateful_changed": maintenance_stateful_changed,
            "maintenance_stateful_plan": maintenance_stateful_plan,
        }
