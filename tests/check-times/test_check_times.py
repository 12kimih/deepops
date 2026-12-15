"""scripts/deepops/check_times.py: scripts/check.sh starts its steps longest first, from
each step's time in the last run, and a step never met before first of all; a test file
that took SPLIT_SECONDS or more, whole or split, runs as its methods."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402

ct = in_tree.load("scripts/deepops/check_times.py")
SCRIPT = ROOT / "scripts/deepops/check_times.py"


def run(action, path, stdin):
    return subprocess.run([sys.executable, str(SCRIPT), action, str(path)], input=stdin,
                          capture_output=True, text=True, check=True).stdout  # fmt: skip


class Order(unittest.TestCase):
    def test_longest_first_unknown_before_all_ties_as_declared(self):
        names = ["lint", "alert rules", "new step", "style", "docs"]
        times = {"lint": 360, "alert rules": 540, "style": 10, "docs": 10}
        self.assertEqual(ct.order(names, times), [2, 1, 0, 3, 4])

    def test_without_times_the_declared_order(self):
        self.assertEqual(ct.order(["a", "b", "c"], {}), [0, 1, 2])


class Split(unittest.TestCase):
    NAME = "unit tests (tests/component-state/test_component_record)"

    def test_a_slow_file_splits_and_stays_split_while_its_methods_are_slow(self):
        slow = ct.SPLIT_SECONDS
        self.assertTrue(ct.slow(self.NAME, {self.NAME: slow}))
        self.assertFalse(ct.slow(self.NAME, {self.NAME: slow - 1}))
        self.assertFalse(ct.slow(self.NAME, {}), "never run: whole, the order puts it first")
        methods = {f"{self.NAME[:-1]}.Run.test_{i})": 20 for i in range(3)}
        self.assertTrue(ct.slow(self.NAME, methods), "split last time, 60s together")
        self.assertFalse(ct.slow(self.NAME, {k: 1 for k in methods}), "fast again: whole")
        other = {"unit tests (tests/component-state/test_component_record_more)": 600}
        self.assertFalse(ct.slow(self.NAME, other), "another file's name is not its methods'")

    def test_one_call_answers_for_every_file_slow_ones_as_their_methods(self):
        with tempfile.TemporaryDirectory() as tmp:
            for suite in ("slow", "quick", "marked"):
                (Path(tmp) / "tests" / suite).mkdir(parents=True)
                (Path(tmp) / "tests" / suite / "test_x.py").write_text(
                    "import unittest\nclass A(unittest.TestCase):\n    def test_a(self): pass\n    def test_b(self): pass\n"
                )
            (Path(tmp) / "tests/marked/.slow").touch()
            times = Path(tmp) / "times"
            times.write_text(f"{ct.SPLIT_SECONDS}\tunit tests (tests/slow/test_x)\n")
            out = subprocess.run([sys.executable, str(SCRIPT), "units", str(times)], cwd=tmp, check=True, text=True,
                                 capture_output=True, input="tests/slow/test_x.py\ntests/quick/test_x.py\ntests/marked/test_x.py\n")  # fmt: skip
            self.assertEqual(out.stdout, "tests/slow/test_x.py\tA.test_a\ntests/slow/test_x.py\tA.test_b\n"
                             "tests/quick/test_x.py\t\n"
                             "tests/marked/test_x.py\tA.test_a\ntests/marked/test_x.py\tA.test_b\n")  # fmt: skip

    def test_check_sh_splits_by_it(self):
        text = (ROOT / "scripts/check.sh").read_text()
        self.assertIn('scripts/deepops/check_times.py units "${times}"', text)


class Record(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "cache" / "check-times"

    def test_this_runs_times_over_the_others_and_back_in_order(self):
        run("record", self.path, "540\talert rules\n10\tstyle\n")
        run("record", self.path, "12\tstyle\n361\tlint\n")
        self.assertEqual(ct.load(self.path), {"alert rules": 540, "style": 12, "lint": 361})
        self.assertEqual(run("order", self.path, "style\nlint\nalert rules\n"), "2\n1\n0\n")
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["check-times"], "no temporary left")

    def test_a_missing_or_garbled_cache_is_no_times(self):
        self.assertEqual(run("order", self.path, "a\nb\n"), "0\n1\n")
        self.path.parent.mkdir(parents=True)
        self.path.write_text("x\tbroken\nno tab here\n7\tok\n")
        self.assertEqual(ct.load(self.path), {"ok": 7})

    def test_check_sh_starts_steps_in_this_order_and_records_them(self):
        text = (ROOT / "scripts/check.sh").read_text()
        self.assertIn('check_times.py order "${times}"', text)
        self.assertIn('for i in "${order[@]}"; do', text)
        self.assertIn('check_times.py record "${times}"', text)
        self.assertNotIn('for i in "${!names[@]}"; do\n    while', text, "launched in declared order")


if __name__ == "__main__":
    unittest.main()
