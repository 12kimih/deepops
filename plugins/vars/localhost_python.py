"""localhost_python: a host named localhost in an inventory runs its modules with the
Python running Ansible, as Ansible's implicit localhost does.

Ansible gives the implicit localhost (one no inventory names) ansible_python_interpreter
set to the Python running Ansible (lib/ansible/inventory/data.py,
_create_implicit_localhost); a localhost an inventory names (`-i localhost,`, the tests'
plays) gets interpreter discovery instead. Discovery probes the names of
INTERPRETER_PYTHON_FALLBACK (python3.15, python3.14, ...) with `command -v`, which for a
local connection searches the controller's PATH, where `uv run` puts a checkout's
.venv/bin first (lib/ansible/executor/interpreter_discovery.py). The result is a fact
(discovered_interpreter_python, lib/ansible/plugins/action/__init__.py), so the fact
cache (ansible.cfg: jsonfile, 24 hours) keeps it, and a later run uses the cached path
without discovering again (lib/ansible/executor/module_common.py, _get_shebang). Once
that checkout was removed, every localhost play failed with "The module interpreter ...
was not found" for a day. Set as a variable, the interpreter is never discovered, so
never cached; an inventory, host_vars or -e value still wins (this plugin is listed
before host_group_vars).
"""

import sys

from ansible import constants as C
from ansible.inventory.host import Host
from ansible.plugins.vars import BaseVarsPlugin

DOCUMENTATION = """
name: localhost_python
short_description: a localhost an inventory names uses the Python running Ansible
description:
  - Sets ansible_python_interpreter of a host named localhost, 127.0.0.1 or ::1 to the
    Python running Ansible, as Ansible does for its implicit localhost, so no interpreter
    is discovered for it and none outlives its file in the fact cache.
extends_documentation_fragment:
  - vars_plugin_staging
"""


class VarsModule(BaseVarsPlugin):
    REQUIRES_ENABLED = True
    is_stateless = True

    def get_vars(self, loader, path, entities, cache=True):
        entities = entities if isinstance(entities, list) else [entities]
        if any(isinstance(e, Host) and e.name in C.LOCALHOST for e in entities):
            return {"ansible_python_interpreter": sys.executable}
        return {}
