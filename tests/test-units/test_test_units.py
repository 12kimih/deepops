"""scripts/deepops/test_units.py: the methods scripts/check.sh runs side by side, and
the whole file whenever a class's tests could not be named."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402
from repo_scan import tracked  # noqa: E402

units = in_tree.load("scripts/deepops/test_units.py").units


class Units(unittest.TestCase):
    def test_methods_of_testcases_direct_and_through_a_local_base(self):
        src = (
            "import unittest\n"
            "class Base(unittest.TestCase):\n    def helper(self): pass\n"
            "class A(Base):\n    def test_one(self): pass\n    def test_two(self): pass\n"
            "class Mixin:\n    def test_not_a_case(self): pass\n"
        )
        self.assertEqual(units(src), ["A.test_one", "A.test_two"])

    def test_an_unseen_base_runs_the_whole_file(self):
        src = "import helpers\nclass A(helpers.Case):\n    def test_one(self): pass\n"
        self.assertEqual(units(src), [])

    def test_every_name_unittest_runs_is_listed(self):
        # Inherited from a base of the same file, and assigned: unittest runs both under
        # the subclass, and a split run that lists only own defs skipped them.
        src = (
            "import unittest\n"
            "class Base(unittest.TestCase):\n    def test_shared(self): pass\n"
            "class Sub(Base):\n    def test_own(self): pass\n    test_alias = test_own\n"
            "class Plain:\n    def test_mixed(self): pass\n"
            "class Mixed(Plain, unittest.TestCase):\n    pass\n"
        )
        module = {}
        exec(compile(src, "<src>", "exec"), module)  # noqa: S102
        loader = unittest.TestLoader()
        want = sorted(
            f"{c}.{m}" for c in ("Base", "Sub", "Mixed") for m in loader.getTestCaseNames(module[c])
        )
        self.assertEqual(sorted(units(src)), want)

    def test_an_imported_mixin_runs_the_whole_file(self):
        src = "import unittest, helpers\nclass A(helpers.Mixin, unittest.TestCase):\n    def test_one(self): pass\n"
        self.assertEqual(units(src), [])

    def test_the_repositorys_slow_suites_split(self):
        slow = {p.parent for p in tracked("tests/*/.slow")}
        for test_file in tracked("tests/*/test_*.py"):
            if test_file.parent in slow:
                with self.subTest(test_file.name):
                    names = units(test_file.read_text())
                    # every test method of the file is named, or none (whole file)
                    count = len(re.findall(r"(?m)^    (?:def test|test_\w+ = )", test_file.read_text()))
                    self.assertIn(len(names), (0, count))


if __name__ == "__main__":
    unittest.main()
