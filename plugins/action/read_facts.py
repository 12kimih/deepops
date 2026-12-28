"""read_facts: a host's facts as a result to read, never as anyone's facts.

    - read_facts:
        gather_subset: [network]
      delegate_to: "{{ item }}"
      loop: "{{ peers }}"
      register: got                # got.results[n].facts

ansible.builtin.setup returns ansible_facts, which Ansible writes into the host the task
runs FOR, not the one it is delegated to: in a run_once loop over the peers every host of
the play took the last peer's names, network cards and record, for the rest of the run
and in the fact cache. delegate_facts would write them into the peer's and mark it as
gathered with only this subset. Here nothing is written, and a read that lost a part fails
(plugins/module_utils/deepops_facts.py).
"""

from __future__ import annotations

import sys
from pathlib import Path

from ansible.plugins.action import ActionBase

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "module_utils"))
from deepops_facts import WholeFacts  # noqa: E402


class ActionModule(WholeFacts, ActionBase):
    _supports_check_mode = True

    def run(self, tmp=None, task_vars=None):
        del tmp
        super().run(task_vars=task_vars)
        result = self.whole(
            lambda: self._execute_module(
                module_name="ansible.legacy.setup", module_args=dict(self._task.args), task_vars=task_vars
            )
        )
        facts = result.pop("ansible_facts", None)
        return {**result, "changed": False, **({"facts": facts} if facts else {})}
