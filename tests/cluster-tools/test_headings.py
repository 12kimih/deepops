"""One look of every heading the commands print: a sentence's, its first word with a capital
("Usage of kim", "Jobs", "Your folders by size"), never a line of lower case or of capitals.
Names and commands keep their own spelling; columns' headers stay in capitals.
"""

import ast
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import tracked  # noqa: E402

PACKAGE = "roles/cluster_tools_lib/files/cluster_tools/*.py"
# The calls that print a heading and which of their arguments it is.
HEADINGS = {"section": 0, "banner": 0, "_heading": 1, "table": 2}
# A heading of a table is Grid.render's, told from the other render()s by its receiver.
GRIDS = ("grid", "g")


def opening(node, names):
    """The text a heading's expression starts with, or None where it starts with a value."""
    if isinstance(node, ast.Name):
        node = names.get(node.id)
    if isinstance(node, ast.JoinedStr):
        node = node.values[0]
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def headings(tree):
    """[(line, its first text)] of the headings TREE prints as literals."""
    names = {t.id: n.value for n in ast.walk(tree) if isinstance(n, ast.Assign)
             for t in n.targets if isinstance(t, ast.Name)}  # fmt: skip
    out = []
    for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
        name = getattr(call.func, "attr", getattr(call.func, "id", ""))
        at = HEADINGS.get(name)
        if name == "render" and isinstance(call.func, ast.Attribute):
            on = call.func.value
            on = getattr(getattr(on, "func", on), "id", "")
            at = 0 if on in GRIDS else None
        if at is None or len(call.args) <= at:
            continue
        text = opening(call.args[at], names)
        if text is not None:
            out.append((call.lineno, text))
    return out


class Headings(unittest.TestCase):
    def test_each_starts_with_a_capital_and_is_no_line_of_capitals(self):
        seen, odd = 0, []
        for path in tracked(PACKAGE):
            text = path.read_text()
            if (
                "render import" not in text
                and "import dates, render" not in text
                and "import table" not in text
            ):
                continue
            for line, said in headings(ast.parse(text)):
                seen += 1
                word = said.split()[0] if said.split() else ""
                if not word[:1].isupper() or (len(word) > 3 and word.isupper()):
                    odd.append(f"{path.name}:{line}: {said}")
        self.assertGreater(seen, 15, "the headings are read")
        self.assertEqual(odd, [])


if __name__ == "__main__":
    unittest.main()
