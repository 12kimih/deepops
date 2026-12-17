"""An action plugin reads a variable only through task_var (plugins/module_utils/
deepops_task_vars.py). task_vars hold each variable as written, so a template given for one
is a string there: check_platform read a play's `ansible_facts: "{{ ... }}"` as text,
gathered the facts again, and the run failed combining a string with a mapping
(2026-12-17). Passing task_vars on whole (task_vars=task_vars) and asking whether a name
is set (`name in task_vars`) are not reads."""

import ast
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import tracked  # noqa: E402


def raw_reads(source):
    """(line, text) of each raw read of task_vars in SOURCE: task_vars[...], task_vars.get(...)."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Name)
            and node.value.id == "task_vars"
        ):
            found.append((node.lineno, ast.unparse(node)))
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "task_vars"
            and node.func.attr in ("get", "setdefault", "pop", "items", "values")
        ):
            found.append((node.lineno, ast.unparse(node)))
    return found


class ActionTaskVars(unittest.TestCase):
    def test_every_action_plugin_reads_through_task_var(self):
        plugins = [
            p for p in tracked("*.py") if "action" in Path(p).parts[:-1] or "action_plugins" in Path(p).parts
        ]
        self.assertTrue(plugins)
        bad = [f"{p}:{line}: {text}" for p in plugins for line, text in raw_reads((ROOT / p).read_text())]
        self.assertEqual(bad, [], "read these through task_var (plugins/module_utils/deepops_task_vars.py)")

    def test_the_rule_tells_the_cases_apart(self):
        self.assertEqual(len(raw_reads("task_vars['a']\ntask_vars.get('b')\n")), 2)
        self.assertEqual(
            raw_reads("x(task_vars=task_vars)\n'a' in task_vars\ntask_var(t, task_vars, 'a')\n"), []
        )


if __name__ == "__main__":
    unittest.main()
