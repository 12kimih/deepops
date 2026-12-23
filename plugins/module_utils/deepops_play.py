"""The play as its playbook wrote it, for an action plugin (controller side only)."""

from __future__ import annotations


def own_roles(task):
    """The names of the roles in the `roles:` of TASK's play, in its order.

    `ansible_play_role_names` is no such list: ansible-core appends every role a task
    includes or imports to the play's roles as it runs (playbook/role_include.py,
    get_block_list: "add role to play"), one included in part (tasks_from) too. A play
    that used one part of host_baseline then recorded all of it as deployed, and no
    deploy brought its next fix (2026-12-23)."""
    names = (r.get_name(include_role_fqcn=False) for r in task.get_play().roles if not r.from_include)
    return list(dict.fromkeys(names))
