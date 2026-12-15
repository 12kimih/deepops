"""A module's result never uses a key Ansible reads as its own.

Ansible gives some result keys a meaning of its own: `skipped` and `unreachable` say
what happened to the task, `results` holds a loop's, `invocation` the arguments, and
`item` the loop's value. A module that returned the people it passed over as
`skipped` (roles/home_leftovers) had that key taken from its registered result, so the
task reading it failed, and a non-empty one would have made `is skipped` true.
Ansible's own `warnings` (plugins/action/warn.py), `changed`, `failed`, `msg`, `rc`,
`diff` and `ansible_facts` are used as Ansible means them and stay allowed.
"""

import ast
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import tracked  # noqa: E402

RESERVED = {"skipped", "unreachable", "results", "invocation", "item"}


def reserved_keys(source, rel):
    """file:line: key for each reserved key a dict, a subscript or exit_json sets."""
    found = []
    for node in ast.walk(ast.parse(source, rel)):
        keys = []
        if isinstance(node, ast.Dict):
            keys = [k.value for k in node.keys if isinstance(k, ast.Constant)]
        elif isinstance(node, ast.Assign):
            keys = [
                t.slice.value
                for t in node.targets
                if isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant)
            ]
        elif isinstance(node, ast.Call) and getattr(node.func, "attr", "") in ("exit_json", "fail_json"):
            keys = [k.arg for k in node.keywords if k.arg]
        found += [f"{rel}:{node.lineno}: {key}" for key in keys if key in RESERVED]
    return found


class ModuleResults(unittest.TestCase):
    def test_no_module_returns_a_key_ansible_reserves(self):
        offenders = [
            found
            for path in tracked(
                "roles/*/library/*.py", "library/*.py", "plugins/modules/*.py", "plugins/action/*.py"
            )
            for found in reserved_keys((ROOT / path).read_text(), str(path))
        ]
        self.assertEqual(offenders, [], "name the result's key for what it holds")

    def test_the_rule_tells_the_cases_apart(self):
        self.assertEqual(
            reserved_keys('r = {"skipped": {}, "changed": False}\n', "a.py"), ["a.py:1: skipped"]
        )
        self.assertEqual(reserved_keys('r["results"] = []\n', "b.py"), ["b.py:1: results"])
        self.assertEqual(reserved_keys("m.exit_json(item=1, changed=True)\n", "c.py"), ["c.py:1: item"])
        self.assertEqual(reserved_keys('r = {"unread": {}, "msg": "x", "warnings": []}\n', "d.py"), [])


if __name__ == "__main__":
    unittest.main()
