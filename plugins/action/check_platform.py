"""check_platform: stop the play where a role is not ported to the host's platform, or the
site gives a setting deepops no longer reads.

    - check_platform:
        role: sshd
        from_controller: false    # true: the role acts from the machine running Ansible
      register: platforms_judged  # .pending: the roles pending on the host's platform, or all

It reads deepops_platforms (roles/platforms) and retired_settings ({name: what replaces it}).

roles/platforms runs it as the first task of every managed role, some 250 times in a whole
deploy on every host, and neither a host's system nor what the site gives changes in a run.
So a host is judged once: the roles pending on its platform stay registered, and a role
that is none of them is answered from that alone. Reading the host's facts for it each time,
every package and unit a run has gathered among them, took five minutes of a node image's
build (2026-12-26). A pending role is judged each time: whether the component map gives it
anything to do (deepops_components) reads the whole component registry, for each host half
of what the check cost as three tasks (2026-12-17). The retired settings are looked up here
as well: as a role of their own fifty roles depended on, the same question was 363 tasks of
a run that adds a person.

A host that does not answer is not judged: nothing can change it, and its first task on the
host stops it there as unreachable.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from ansible.errors import AnsibleConnectionFailure
from ansible.module_utils.facts.system.distribution import Distribution
from ansible.module_utils.parsing.convert_bool import boolean
from ansible.plugins.action import ActionBase

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "module_utils"))
from deepops_task_vars import task_var  # noqa: E402

FILTERS = Path(__file__).resolve().parents[1] / "filter"


def _filter(name):
    spec = importlib.util.spec_from_file_location(f"check_platform_{name}", FILTERS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


platforms = _filter("platforms")


class ActionModule(ActionBase):
    _supports_check_mode = True

    def run(self, tmp=None, task_vars=None):
        del tmp
        result = super().run(task_vars=task_vars)
        args = self._task.args
        role, from_controller = args["role"], boolean(args.get("from_controller", False))
        result["changed"] = False
        found = task_var(self._templar, task_vars, "platforms_judged", {}).get("pending")
        if found is not None and found != "all" and role not in found and not from_controller:
            return {**result, "pending": found}
        table, retired = (
            task_var(self._templar, task_vars, name) for name in ("deepops_platforms", "retired_settings")
        )
        given = sorted(name for name in retired if name in task_vars)
        if given:
            said = " ".join(f"{name} is retired: set {retired[name]} instead." for name in given)
            return {**result, "failed": True, "msg": said}
        if from_controller:
            facts = Distribution(module=None).get_distribution_facts()  # this process runs there
        else:
            facts = task_var(self._templar, task_vars, "ansible_facts", None) or {}
            if "distribution" not in facts and "ansible_distribution" not in facts:
                try:
                    read = self._execute_module(
                        module_name="ansible.legacy.setup",
                        module_args={"gather_subset": ["!all", "!min", "distribution"]},
                        task_vars=task_vars,
                    )
                except AnsibleConnectionFailure as e:
                    return {**result, "msg": f"{role}: not judged, the host does not answer: {e}"}
                if read.get("failed") or "ansible_facts" not in read:
                    return {**result, **read, "failed": True}
                facts = result["ansible_facts"] = read["ansible_facts"]
        refusal = platforms.platform_refusal(table, facts, role)
        if refusal and "deepops_components" in task_vars and "deepops_component_registry" in task_vars:
            refusal = platforms.platform_refusal(table, facts, role, self._acts(role, task_vars))
        if refusal:
            return {**result, "failed": True, "msg": refusal}
        # From the controller, another machine was judged: what the host's own was stays.
        pending = found if from_controller else platforms.platform_pending_roles(table, facts)
        return result if pending is None else {**result, "pending": pending}

    def _acts(self, role, task_vars):
        """Whether the component map gives ROLE anything to do here (component_role_acts)."""
        components, registry = (
            task_var(self._templar, task_vars, name)
            for name in ("deepops_components", "deepops_component_registry")
        )
        return _filter("components").component_role_acts(components, registry, role)
