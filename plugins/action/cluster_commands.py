"""cluster_commands: installs the commands that run a module of cluster_tools_lib's package,
a list at a time (roles/cluster_tools_lib tasks/command.yml, what a role includes).

    - cluster_commands:
        commands:                      # each: dest, module, and optionally args and when
          - {dest: /usr/local/bin/sq, module: cluster_tools.sq}
        template: command.j2           # the launcher, a template of the role
        record: "{{ deepops_component_record }}"
        owner: root
        group: root

  args  strings the command passes before its caller's own arguments
  when  false: this host does not get it (a list says so for each of its commands)

An action, as only the controller has the templates; its module of the same name
(roles/cluster_tools_lib/library) then writes what differs and claims every command in the
component record in one call. As five tasks for each command (its check, its directory, the
file, the record's include and the record) one command took ten seconds over 31 hosts, and a
deploy installs some sixty (2026-12-27).
"""

from __future__ import annotations

from ansible.errors import AnsibleActionFail
from ansible.module_utils.parsing.convert_bool import boolean
from ansible.plugins.action import ActionBase

KEYS = {"dest", "module", "args", "when"}


def check(command):
    """Why COMMAND is none, or ""."""
    if not isinstance(command, dict) or not {"dest", "module"} <= set(command) or set(command) - KEYS:
        return f"a cluster command is dest and module, args and when at most, not {command!r}"
    args = command.get("args", [])
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        return f"cluster_tools_lib_command.args of {command['dest']} must be a list of strings, not {args!r}."
    return ""


class ActionModule(ActionBase):
    _supports_check_mode = True
    _supports_diff = True

    def _rendered(self, template, command, task_vars):
        """The launcher's text for COMMAND, as the template module writes it."""
        variables = {**task_vars, "cluster_tools_lib_command": command}
        lookup = self._shared_loader_obj.lookup_loader.get(
            "ansible.builtin.template",
            loader=self._loader,
            templar=self._templar.copy_with_new_env(available_variables=variables),
        )
        return lookup.run([template], variables)[0]

    def run(self, tmp=None, task_vars=None):
        del tmp
        result = super().run(task_vars=task_vars)
        args = dict(self._task.args)
        commands, template = args.pop("commands"), args.pop("template")
        for command in commands:
            if refused := check(command):
                raise AnsibleActionFail(refused)
        here = [c for c in commands if boolean(c.get("when", True))]
        if not here:
            result.update(changed=False, skipped=True, skip_reason="no command of the list is this host's")
            return result
        args["commands"] = [
            {"dest": c["dest"], "content": self._rendered(template, c, task_vars)} for c in here
        ]
        result.update(self._execute_module("cluster_commands", module_args=args, task_vars=task_vars))
        return result
