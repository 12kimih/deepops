"""site_roles: which of some roles a site playbook applies to this host, known before its plays run.

    - site_roles:
        playbook: /srv/deepops/playbooks/slurm-cluster.yml
        roles: [netplan, home_links]     # `all`: every role
      register: found                    # found.names, sorted

It reads the playbook and those it imports as text on the controller, in no time beside
loading them: each play whose hosts name this one, its roles and the roles its tasks include,
under the conditions around them, each read with the defaults of the role it is on, as the
play reads it (nvidia_ecc_mode decides whether its play runs nvidia_ecc: left out as not known,
the role stopped a deploy two hours in, 2026-12-27). What only the run itself can say is left
out, not guessed: a group a play makes on the way, a condition on something not set yet, a file
of tasks. A
component's role counts only where the component map gives it something to do here
(deepops_components), as the check before each role reads it (check_platform).
"""

from __future__ import annotations

import importlib.util
import os
import re
import sys
from pathlib import Path

from ansible.errors import AnsibleError
from ansible.plugins.action import ActionBase

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "module_utils"))
from deepops_task_vars import task_var  # noqa: E402

IMPORTS = ("import_playbook", "ansible.builtin.import_playbook")
INCLUDES = ("include_role", "import_role", "ansible.builtin.include_role", "ansible.builtin.import_role")


def _filter(name):
    spec = importlib.util.spec_from_file_location(f"site_roles_{name}", HERE / "filter" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def whens(entry):
    when = entry.get("when", [])
    return when if isinstance(when, list) else [when]


def plays(load, path, conditions=()):
    """Each play of PATH and of what it imports, with the conditions around it."""
    for entry in load(path) or []:
        found = next((entry[k] for k in IMPORTS if k in entry), None)
        around = [*conditions, *whens(entry)]
        if found is None:
            yield entry, around
        elif "{{" not in found:
            yield from plays(load, os.path.normpath(os.path.join(os.path.dirname(path), found)), around)


def roles_of(play, conditions):
    """(role, the conditions on it) of PLAY: its roles and those its tasks include."""
    for entry in play.get("roles") or []:
        entry = entry if isinstance(entry, dict) else {"role": entry}
        yield entry.get("role") or entry.get("name"), [*conditions, *whens(entry)]

    def tasks(items, around):
        for task in items or []:
            here = [*around, *whens(task)]
            for key in ("block", "rescue", "always"):
                yield from tasks(task.get(key), here)
            for key in INCLUDES:
                if isinstance(task.get(key), dict):
                    yield task[key].get("name"), here

    for key in ("pre_tasks", "tasks", "post_tasks"):
        yield from tasks(play.get(key), conditions)


class ActionModule(ActionBase):
    _requires_connection = False
    _supports_check_mode = True

    def run(self, tmp=None, task_vars=None):
        del tmp
        result = {**super().run(task_vars=task_vars), "changed": False, "names": []}
        wanted = self._task.args.get("roles")
        if not wanted:
            return result
        host = task_var(self._templar, task_vars, "inventory_hostname")
        inventory = self._task.get_variable_manager()._inventory
        templar = self._templar.copy_with_new_env(available_variables=task_vars)

        defaults = {}

        def reader(role):
            """The templar that also has ROLE's own defaults and vars, under what the host has."""
            if role not in defaults:
                own = {}
                for part in ("defaults", "vars"):
                    path = HERE.parent / "roles" / role / part / "main.yml"
                    own.update((load(str(path)) or {}) if path.is_file() else {})
                defaults[role] = self._templar.copy_with_new_env(available_variables={**own, **task_vars})
            return defaults[role]

        def holds(condition, role):
            try:
                return reader(role).evaluate_conditional(condition)
            except AnsibleError:
                return False  # not known beforehand

        def here(pattern):
            try:
                pattern = templar.template(pattern)
            except AnsibleError:
                return False
            if re.fullmatch(r"[\w.-]+", pattern) and pattern not in inventory.groups and pattern != host:
                return False  # a group a play makes on the way; asking for it would warn
            return host in {h.name for h in inventory.get_hosts(pattern)}

        def load(path):
            return self._loader.load_from_file(path, trusted_as_template=True)

        acts = _filter("components").component_role_acts
        found = set()
        for play, conditions in plays(load, self._task.args["playbook"]):
            named = [
                (role, whole)
                for role, whole in roles_of(play, conditions)
                if role and (wanted == "all" or role in wanted) and role not in found
            ]
            if named and here(play.get("hosts") or ""):
                found |= {role for role, whole in named if all(holds(c, role) for c in whole)}
        if found:
            components, registry = (
                task_var(self._templar, task_vars, name)
                for name in ("deepops_components", "deepops_component_registry")
            )
            found = {role for role in found if acts(components, registry, role)}
        return {**result, "names": sorted(found)}
