"""What runs on the nodes calls the standard library as Python 3.9 has it, the oldest of
the platforms' (Rocky Linux 9). ruff's target-version py39 judges syntax alone: the
cluster bot's error handler passed traceback.print_exception the exception by itself,
which 3.10 brought, so on Rocky Linux 9 the handler raised in turn, the failure was never
counted and its traceback never printed (found by running the tests on 3.9, 2026-12-26).
"""

import ast
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import tracked  # noqa: E402

# Of traceback: (exc, value, tb) until 3.10 made value and tb optional.
THREE = {"print_exception": 3, "format_exception": 3, "format_exception_only": 2}
# Built-ins that took a keyword later: zip's strict (3.10).
KEYWORDS = {"zip": {"strict"}}


def newer(source):
    """(line, text) of each call in SOURCE Python 3.9 refuses."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "traceback":
            short = len(node.args) < THREE.get(f.attr, 0) and not any(
                isinstance(a, ast.Starred) for a in node.args
            )
        else:
            short = isinstance(f, ast.Name) and bool(
                KEYWORDS.get(f.id, set()) & {k.arg for k in node.keywords}
            )
        if short:
            found.append((node.lineno, ast.unparse(node)))
    return found


class Python39(unittest.TestCase):
    def test_what_runs_on_the_nodes_calls_what_3_9_has(self):
        files = tracked("roles/*.py", "plugins/module_utils/*.py", "scripts/validation/*.py", ":!**/tests/**")
        self.assertGreater(len(files), 100)
        bad = [f"{p}:{n}: {text}" for p in files for n, text in newer((ROOT / p).read_text())]
        self.assertEqual(bad, [])

    def test_the_rule_tells_the_cases_apart(self):
        self.assertEqual(len(newer("traceback.print_exception(e)\nzip(a, b, strict=True)\n")), 2)
        self.assertEqual(newer("traceback.print_exception(type(e), e, e.__traceback__)\n"), [])
        self.assertEqual(newer("traceback.print_exception(*sys.exc_info())\nzip(a, b)\n"), [])


if __name__ == "__main__":
    unittest.main()
