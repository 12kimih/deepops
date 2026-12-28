"""gather_facts: Ansible's own, for facts read whole (plugins/module_utils/deepops_facts.py).

A play gathers by the short name (`gather_facts: true`, or smart gathering), which Ansible looks
up here first (ansible.cfg, action_plugins). A task that wants a host's facts again says
`gather_facts:` too. ansible.builtin.setup takes a torn read for a whole one: it is left to a part
that is one collector's (tests/facts/test_whole_facts.py).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import ansible.plugins.action

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "module_utils"))
from deepops_facts import WholeFacts  # noqa: E402


def _ansibles():
    """Ansible's own plugin, from its file: by its name Python would find this one."""
    path = Path(ansible.plugins.action.__file__).with_name("gather_facts.py")
    spec = importlib.util.spec_from_file_location("deepops_ansible_gather_facts", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.ActionModule


class ActionModule(WholeFacts, _ansibles()):
    def run(self, tmp=None, task_vars=None):
        return self.whole(lambda: super(ActionModule, self).run(tmp, task_vars))
