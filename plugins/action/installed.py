"""installed: the packages and services asked for that a host has, as a result to read.

    - installed:
        packages: [enroot-hardened+caps, "linux-image-*"]    # names or shell patterns
        services: [ufw.service]
      register: here    # here.packages {name: [{version, ...}]}, here.services {unit: {state, status}}

ansible.builtin.package_facts and service_facts answer with every package and unit of the
host, as facts: 140 KB that Ansible then copies for each later task on the host, to the
end of the run. A light task over 31 hosts took half as long again (2026-12-26). These
are the same modules' answers, entry for entry, of what was asked alone, and a fact of
nobody's. A name the host does not have is not in the result.
"""

from __future__ import annotations

from fnmatch import fnmatchcase

from ansible.plugins.action import ActionBase

READ = {"packages": "package_facts", "services": "service_facts"}


class ActionModule(ActionBase):
    _supports_check_mode = True

    def run(self, tmp=None, task_vars=None):
        del tmp
        result = {**super().run(task_vars=task_vars), "changed": False}
        asked = self._task.args
        if not asked or set(asked) - set(READ) or not all(isinstance(v, list) for v in asked.values()):
            return {**result, "failed": True, "msg": f"installed takes lists of names: {', '.join(READ)}"}
        for kind, patterns in asked.items():
            read = self._execute_module(
                module_name=f"ansible.legacy.{READ[kind]}", module_args={}, task_vars=task_vars
            )
            facts = read.pop("ansible_facts", None) or {}
            if read.get("failed") or read.get("skipped") or read.get("unreachable") or kind not in facts:
                return {**result, "failed": True, "msg": f"{READ[kind]} gave no {kind}", **read}
            result[kind] = {
                name: entry
                for name, entry in facts[kind].items()
                if any(fnmatchcase(name, str(p)) for p in patterns)
            }
        return result
