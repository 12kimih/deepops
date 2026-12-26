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


def judged_by(task, names_itself):
    """The roles TASK's role is the check of (roles/platforms): every role in the `roles:` of
    its play, and every one those depend on, that depends on it without NAMES_ITSELF, the
    variable by which a role asks for a check of its own."""
    check, found, seen = task._role.get_role_path(), [], set()
    todo = [r for r in reversed(task.get_play().roles) if not r.from_include]
    while todo:
        role = todo.pop()
        if id(role) in seen:
            continue
        seen.add(id(role))
        needs = role.get_direct_dependencies()
        if any(n.get_role_path() == check and names_itself not in n.vars for n in needs):
            found.append(role.get_name(include_role_fqcn=False))
        todo += reversed(needs)
    return list(dict.fromkeys(found))
