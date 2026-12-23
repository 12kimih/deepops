"""play_roles: the roles the running play itself applies (deepops_play.own_roles), which
`ansible_play_role_names` is not: it also names every role a task included in part.

    - play_roles:
      register: applied   # applied.names
"""

from __future__ import annotations

import sys
from pathlib import Path

from ansible.plugins.action import ActionBase

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "module_utils"))
from deepops_play import own_roles  # noqa: E402


class ActionModule(ActionBase):
    _requires_connection = False

    def run(self, tmp=None, task_vars=None):
        del tmp
        result = super().run(task_vars=task_vars)
        return {**result, "changed": False, "names": own_roles(self._task)}
