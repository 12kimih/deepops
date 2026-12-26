"""check_platform: stop the play where a role is not ported to the host's platform, or the
site gives a setting deepops no longer reads.

    - check_platform:
        from_controller: false    # true: the role acts from the machine running Ansible
      register: platforms_judged  # .pending: the roles pending on the host's platform, or all

It reads deepops_platforms (roles/platforms) and retired_settings ({name: what replaces it}).

Every managed role depends on roles/platforms first, and Ansible runs a role once a play
where nothing tells two of its uses apart. So one check, before the play's first role,
judges every role of the play (deepops_play.judged_by). As one for each role, each naming
itself, a deploy made five hundred of them, a second and more each over 31 hosts
(2026-12-27). A role gives its name (platforms_role), and has a check of its own, where that
one cannot see it: a task includes it, or it stands under a condition, and it is still
pending somewhere (tests/platforms finds them from the tree). A role that a task includes
and that is ported everywhere has nothing left to be asked.

Neither a host's system nor what the site gives changes in a run, so a host is judged once:
the roles pending on its platform stay registered, and what is none of them is answered from
that alone. Reading the host's facts for it each time, every package and unit a run has
gathered among them, took five minutes of a node image's build (2026-12-26). A pending role
is judged each time: whether the component map gives it anything to do (deepops_components)
reads the whole component registry. The retired settings are looked up here as well: as a
role of their own fifty roles depended on, the same question was 363 tasks of a run that adds
a person.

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
from deepops_play import judged_by  # noqa: E402
from deepops_task_vars import task_var  # noqa: E402

# The variable by which a role asks for a check of its own.
NAME = "platforms_role"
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
        from_controller = boolean(self._task.args.get("from_controller", False))
        named = NAME in task_vars
        roles = [task_var(self._templar, task_vars, NAME)] if named else judged_by(self._task, NAME)
        result["changed"] = False
        found = task_var(self._templar, task_vars, "platforms_judged", {}).get("pending")
        if found is not None and found != "all" and not from_controller and not set(roles) & set(found):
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
                    return {**result, "msg": f"{', '.join(roles)}: not judged, the host does not answer: {e}"}
                if read.get("failed") or "ansible_facts" not in read:
                    return {**result, **read, "failed": True}
                facts = result["ansible_facts"] = read["ansible_facts"]
        # A host of no platform is refused whatever the play brings it.
        refused = [platforms.platform_refusal(table, facts, "", acts=False)]
        if not refused[0]:
            refused = [self._refusal(table, facts, role, task_vars) for role in roles]
        if any(refused):
            return {**result, "failed": True, "msg": " ".join(filter(None, refused))}
        # From the controller, another machine was judged: what the host's own was stays.
        pending = found if from_controller else platforms.platform_pending_roles(table, facts)
        return result if pending is None else {**result, "pending": pending}

    def _refusal(self, table, facts, role, task_vars):
        """Why ROLE may not run on the host of FACTS, or ""."""
        refusal = platforms.platform_refusal(table, facts, role)
        if refusal and "deepops_components" in task_vars and "deepops_component_registry" in task_vars:
            refusal = platforms.platform_refusal(table, facts, role, self._acts(role, task_vars))
        return refusal

    def _acts(self, role, task_vars):
        """Whether the component map gives ROLE anything to do here (component_role_acts)."""
        components, registry = (
            task_var(self._templar, task_vars, name)
            for name in ("deepops_components", "deepops_component_registry")
        )
        return _filter("components").component_role_acts(components, registry, role)
