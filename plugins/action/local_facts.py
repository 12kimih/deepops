"""local_facts: set or drop entries of a host's ansible_local, as setup would show them.

    - local_facts:
        facts: {gpus: {count: 8, device_ids: ["0x2330"]}, bmc: {present: true}}
        absent: [memory, topology]

For a host whose /etc/ansible/facts.d scripts cannot answer for it: a node image, built
in a chroot on its server, where a script reading /sys reads the server's hardware
(roles/facts sets the image's from its nodes'; roles/deploy_record its record, which
setup would read again together with those scripts). Each entry of FACTS replaces the
one of that name; each of ABSENT goes; the rest stay as they were.
"""

from __future__ import annotations

from ansible.plugins.action import ActionBase


class ActionModule(ActionBase):
    _requires_connection = False
    _supports_check_mode = True

    def run(self, tmp=None, task_vars=None):
        del tmp
        result = super().run(task_vars=task_vars)
        facts = self._task.args.get("facts") or {}
        absent = self._task.args.get("absent") or []
        if not isinstance(facts, dict) or not isinstance(absent, list):
            return {
                **result,
                "failed": True,
                "msg": "local_facts needs facts: a dict, and absent: a list of names",
            }
        local = dict(((task_vars or {}).get("ansible_facts") or {}).get("ansible_local") or {})
        for name in absent:
            local.pop(str(name), None)
        local.update({str(name): value for name, value in facts.items()})
        return {**result, "changed": False, "ansible_facts": {"ansible_local": local}}
