"""A variable as the task sees it, for an action plugin (controller side only).

An action plugin's task_vars hold each variable as it was written: one given as a
template (`ansible_facts: "{{ ... }}"` in a play's vars, a site's list built with a
filter) is still that string there, and reading it raw takes the template's text for its
value. Every read of a variable in plugins/action goes through task_var.
"""

from __future__ import annotations

MISSING = object()


def task_var(templar, task_vars, name, default=MISSING):
    """NAME's value from TASK_VARS, templated with them; DEFAULT when it is not set (a
    KeyError without one)."""
    if name not in task_vars:
        if default is MISSING:
            raise KeyError(name)
        return default
    return templar.copy_with_new_env(available_variables=task_vars).template(task_vars[name])
