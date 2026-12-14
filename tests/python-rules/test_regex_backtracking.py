"""No regular expression repeats a group whose words are joined by an optional separator
(`(?:\\w+ ?)+`, `(\\d+,?)*`): with the separator optional, a run of N word characters is
one word or any split of it, 2**(N-1) ways, and every one is tried again when what
follows fails. 2026-12-15: `export ((?:\\w+ ?)+)$` met `export
COPILOT_CUSTOM_INSTRUCTIONS_DIRS=`, and validate_user_paths ran until its timeout. Make the
separator required between the words (`\\w+(?: +\\w+)*`)."""

import ast
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import tracked  # noqa: E402

# A repeated group made of one repeated character class and an optional separator.
WORD = r"(?:\\[wdsSDW]|\[[^\]]+\]|\.)"
SEPARATOR = r"(?:\\.|\[[^\]]+\]|[^\\()\[\]?*+{}|])"
AMBIGUOUS = re.compile(rf"\((?:\?:)?{WORD}[+*]{SEPARATOR}[?*]\)[+*{{]")


def literals(path):
    """(line, text) of each string constant in the Python file PATH."""
    try:
        tree = ast.parse(path.read_text(), str(path))
    except SyntaxError:
        return []
    return [
        (node.lineno, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


class Backtracking(unittest.TestCase):
    def test_the_pattern_finds_the_cases(self):
        for bad in (r"export ((?:\w+ ?)+)$", r"(\d+,?)*x", r"(?:[a-z]+-?)+$"):
            self.assertRegex(bad, AMBIGUOUS)
        for good in (r"export (\w+(?: +\w+)*) *$", r"[\w.-]+(?:/[\w.-]+)+", r"(\d+)(?:\.\d+)*"):
            self.assertNotRegex(good, AMBIGUOUS)

    def test_no_regular_expression_splits_a_word_every_way(self):
        found = [
            f"{path.relative_to(ROOT)}:{line}: {text}"
            for path in tracked("*.py")
            if path.resolve() != Path(__file__).resolve()
            for line, text in literals(path)
            if AMBIGUOUS.search(text)
        ]
        self.assertEqual(found, [], "join the words by a required separator: \\w+(?: +\\w+)*")


if __name__ == "__main__":
    unittest.main()
