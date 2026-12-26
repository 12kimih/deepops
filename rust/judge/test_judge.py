#!/usr/bin/env python3
"""What the judge refuses to count as equal: a run that shows nothing of the program, which both
programs do alike (judge.py, Case.abrupt)."""

import sys
import unittest

import judge
from judge import ENDED, NOTHING, Case


class ShowsNothing(unittest.TestCase):
    """Little programs beside themselves, each a text of Python in place of a program."""

    @classmethod
    def setUpClass(cls):
        cls.runner = judge.Runner(sys.executable)
        cls.addClassCleanup(cls.runner.holder.cleanup)

    def judged(self, text, second=None, **case):
        case = {"fakes": "", **case}
        argv = [[sys.executable, "-c", said] for said in (text, text if second is None else second)]
        self.quiet = []
        return judge.judge(self.runner, Case("x", "x", **case), self.runner.top / "one", *argv, self.quiet)

    def calls(self, script):
        """A program that starts a stand-in of SCRIPT, and goes on whatever it does."""
        return (
            "import subprocess\n"
            f"open('own', 'w').write({'#!/bin/bash' + chr(10) + script!r})\n"
            "done = subprocess.run(['bash', './own'], capture_output=True)\n"
            "print('went on')\n"
        )

    def test_a_program_that_did_its_work_is_compared(self):
        self.assertEqual(self.judged("print(1)"), [])
        self.assertEqual(self.judged("print(1)", "print(2)")[0][0], "stdout")

    def test_one_that_does_not_start_or_is_killed_is_not(self):
        for text in (
            "import nothing_of_this_name",
            "import os; os.abort()",
            "import os; os.kill(os.getpid(), 9)",
            "raise SystemExit(127)",
        ):
            with self.subTest(text):
                self.assertEqual(self.judged(text)[0][0], NOTHING)

    def test_unless_the_case_is_about_it(self):
        self.assertEqual(self.judged("raise SystemExit(226)", abrupt="its child's own status"), [])
        self.assertEqual(self.judged("import nothing", abrupt="any reason")[0][0], NOTHING)

    def test_a_stand_in_that_fails_of_itself_is_not(self):
        for script in ("touch_nothing x\n", "cat gone.json\n", "exec cat gone.json\n", '. "./gone"\n'):
            with self.subTest(script):
                self.assertEqual(self.judged(self.calls(script))[0][0], NOTHING)

    def test_one_that_plays_a_failure_is_compared(self):
        for script in (
            "echo no >&2; exit 3\n",
            "n=$(cat turns 2>/dev/null || echo 0); echo $n\n",
            "[ -e gone ] && . ./gone\nfalse\n",
            "echo false > part; . ./part\n",
        ):
            with self.subTest(script):
                self.assertEqual(self.judged(self.calls(script)), [])

    def test_a_reply_without_a_field_is_not(self):
        text = "print('nodes: no bug; cluster_tools.slurm.FIELDS needs\\n  updating for this release')"
        self.assertEqual(self.judged(text)[0][0], NOTHING)
        self.assertEqual(self.judged(text, abrupt="a node without its fields"), [])

    def test_a_traceback_is_told_from_a_difference(self):
        self.assertEqual(self.judged("print(1)", "print(1); {}['x']")[0][0], ENDED)

    def test_one_where_nothing_happens_is_named(self):
        self.assertEqual(self.judged("pass"), [])
        self.assertEqual(len(self.quiet), 1)
        self.judged("open('new', 'w')")
        self.assertEqual(len(self.quiet), 0)


if __name__ == "__main__":
    unittest.main()
