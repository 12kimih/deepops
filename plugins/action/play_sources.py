"""play_sources: what the running play records at its end (roles/component_record,
tasks_from sources): the roles it applied whole, and the source digests they give each of
its hosts (scripts/deepops/component_source.py of_play).

    - play_sources:
        also: []            # the roles its tasks include whole, beside its own
        config: "{{ inventory_dir }}"
        hosts: "{{ ansible_play_hosts_all }}"
        images: {}          # {image: [its nodes]} of the node images among them
        digests: true       # false: the roles alone (a run that records no digest)
      register: applied     # applied.names, .hosts, .managed, .hardware; .why without digests
      run_once: true

An action, not a command: at the end of each of a deploy's two hundred plays a Python of
its own read again how the roles depend on one another, a second each time (2026-12-26).
A digest that cannot be worked out fails nothing: the ones recorded before are kept.
"""

from __future__ import annotations

import sys
from pathlib import Path

from ansible.module_utils.parsing.convert_bool import boolean
from ansible.plugins.action import ActionBase

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1] / "module_utils"))
from deepops_play import own_roles  # noqa: E402


class ActionModule(ActionBase):
    _requires_connection = False
    _supports_check_mode = True

    def run(self, tmp=None, task_vars=None):
        del tmp
        result = super().run(task_vars=task_vars)
        args = self._task.args
        names = list(dict.fromkeys([*own_roles(self._task), *args["also"]]))
        result.update(changed=False, names=names, hosts={}, managed=[], hardware={}, why="")
        if not boolean(args["digests"]):
            return result
        # In this task's process alone: the main one loads the class, never these modules.
        sys.path.insert(0, str(HERE.parents[2] / "scripts" / "deepops"))
        try:
            import component_source

            result.update(component_source.of_play(args["config"], args["hosts"], args["images"], names))
        except Exception as e:
            result["why"] = f"{type(e).__name__}: {e}"
        return result
