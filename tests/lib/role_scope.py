"""Ansible's own reading of the roles, in this process: what a name or an argument means at
a task, with the role's defaults, vars and dependencies in scope as Ansible puts them.

    ansible = Ansible()
    play, include = ansible.entry(role, tasks_from, public)
    for task in ansible.children(play, include): ansible.value(play, task, raw)
"""

import atexit
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

sys.path.insert(0, str(ROOT / "tests" / "lib"))
import local_scratch  # noqa: E402
from repo_scan import tracked  # noqa: E402

# Ansible's own defaults, not the repository's ansible.cfg (whose settings and
# fact cache would hide what a role does elsewhere): only the paths it adds are kept.
# Ansible reads them as it is imported and its plugin loader starts; the process's own
# environment is then given back, or every ansible-playbook a later test of the same
# run starts would take this empty ansible.cfg over the repository's (ANSIBLE_CONFIG
# comes before the working directory's) and miss its module_utils.
_ENVIRONMENT = dict(os.environ)
os.environ["ANSIBLE_CONFIG"] = str(ROOT / "tests" / "include-scope" / "ansible.cfg")
os.environ.update(unrecorded.env({}))  # no callbacks, no site vault password
os.environ["ANSIBLE_ROLES_PATH"] = str(ROOT / "roles")
os.environ["ANSIBLE_FILTER_PLUGINS"] = str(ROOT / "plugins" / "filter")
os.environ["ANSIBLE_ACTION_PLUGINS"] = str(ROOT / "plugins" / "action")
os.environ["ANSIBLE_COLLECTIONS_PATH"] = str(ROOT / "collections")
# Ansible's own default is ~/.ansible/tmp, on a login node the shared home.
_LOCAL_TEMP = local_scratch.directory("ansible-tmp")
atexit.register(local_scratch.remove, _LOCAL_TEMP)
os.environ["ANSIBLE_LOCAL_TEMP"] = str(_LOCAL_TEMP)

from ansible.inventory.manager import InventoryManager  # noqa: E402
from ansible.parsing.dataloader import DataLoader  # noqa: E402
from ansible.playbook.block import Block  # noqa: E402
from ansible.playbook.play import Play  # noqa: E402
from ansible.playbook.role_include import IncludeRole  # noqa: E402
from ansible.plugins.loader import init_plugin_loader  # noqa: E402
from ansible.template import Templar, trust_as_template  # noqa: E402
from ansible.vars.manager import VariableManager  # noqa: E402

init_plugin_loader()
os.environ.clear()
os.environ.update(_ENVIRONMENT)

UNDEFINED = "<undefined>"


def task_files(role):
    base = ROOT / "roles" / role / "tasks"
    return [p.relative_to(base).as_posix() for p in tracked(f"roles/{role}/tasks/*.y*ml")]


def leaves(blocks):
    for item in blocks:
        if isinstance(item, Block):
            for part in (item.block, item.rescue, item.always):
                yield from leaves(part)
        else:
            yield item


class Ansible:
    def __init__(self):
        self.loader = DataLoader()
        self.loader.set_basedir(str(ROOT / "playbooks"))
        inventory = InventoryManager(loader=self.loader, sources=["localhost,"])
        self.vm = VariableManager(loader=self.loader, inventory=inventory)
        self.host = inventory.get_host("localhost")

    def entry(self, role, tasks_from, public):
        args = {"name": role, "tasks_from": tasks_from, "public": public}
        play = Play.load(
            {"hosts": "localhost", "gather_facts": False, "tasks": [{"ansible.builtin.include_role": args}]},
            variable_manager=self.vm,
            loader=self.loader,
        )
        return play, next(t for t in leaves(play.tasks) if isinstance(t, IncludeRole))

    def children(self, play, include):
        if include.public is None:
            include.public = False  # what post_validate makes of it at run time
        blocks, _ = include.get_block_list(play=play, variable_manager=self.vm, loader=self.loader)
        return list(leaves(blocks))

    def value(self, play, task, raw):
        variables = self.vm.get_vars(play=play, host=self.host, task=task)
        try:
            text = trust_as_template(raw) if isinstance(raw, str) else raw
            return repr(Templar(loader=self.loader, variables=variables).template(text))
        except Exception as e:  # undefined, or a lookup that found nothing to read
            return UNDEFINED if "undefined" in str(e) else f"<{type(e).__name__}>"
