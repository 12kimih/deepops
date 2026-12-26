#!/usr/bin/env python3
"""What the judge refuses to count as equal: a run that shows nothing of the program, which both
programs do alike (judge.py, Case.abrupt)."""

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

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

    def test_a_case_of_a_traceback_that_has_none_tells_both(self):
        """In another zone nothing was due, so no traceback came, and what the two said was not looked at."""
        self.assertEqual([kind for kind, _ in self.judged("print(1)", uncaught="x")], ["status"])
        found = self.judged("print(1)", "print(2)", uncaught="x")
        self.assertEqual([kind for kind, _ in found], ["status", "stdout"])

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

    def test_a_pace_shortens_every_wait_and_changes_no_order(self):
        text = (
            "import subprocess, time\n"
            "began = time.monotonic()\n"
            "for wait in (10, 60):\n"
            "    try:\n"
            "        subprocess.run(['sleep', str(wait)], capture_output=True, timeout=30)\n"
            "        print('ended', round(time.monotonic() - began, -1))\n"
            "    except subprocess.TimeoutExpired:\n"
            "        print('cut', round(time.monotonic() - began, -1))\n"
            "time.sleep(20)\n"
            "print('slept', round(time.monotonic() - began, -1))\n"
        )
        began = time.monotonic()
        case = Case("x", "x", fakes="", env={"JUDGE_PACE": "10"})
        said = self.runner.run(case, [sys.executable, "-c", text], self.runner.top / "paced")
        self.assertEqual(said.stdout, b"ended 10.0\ncut 40.0\nslept 60.0\n")
        self.assertLess(time.monotonic() - began, 20)

    def test_a_traceback_is_told_from_a_difference(self):
        self.assertEqual(self.judged("print(1)", "print(1); {}['x']")[0][0], ENDED)

    def test_one_where_nothing_happens_is_named(self):
        self.assertEqual(self.judged("pass"), [])
        self.assertEqual(len(self.quiet), 1)
        self.judged("open('new', 'w')")
        self.assertEqual(len(self.quiet), 0)


class Parts(unittest.TestCase):
    """A run shared out to processes is the run whole."""

    @classmethod
    def setUpClass(cls):
        cls.runner = judge.Runner(sys.executable)
        cls.addClassCleanup(cls.runner.holder.cleanup)

    def run_in(self, jobs, load):
        def says(word):
            return lambda case: [
                sys.executable, "-c", f"print({case.name!r}, {word if case.name == '3' else ''!r})"
            ]  # fmt: skip

        return judge.in_parts(self.runner, load, jobs, says("a"), says("b"))

    def test_each_case_is_run_once_whoever_runs_it(self):
        home = {f"x: {n}": "x" for n in range(7)}

        def load(part, of):
            return [Case(str(n), "x", fakes="", prepare=lambda place: None) for n in range(part, 7, of)], home

        for jobs in (1, 3 * judge.EACH):
            with self.subTest(jobs):
                self.runner.top = Path(tempfile.mkdtemp(dir=self.runner.holder.name))
                results, quiet, _, told = self.run_in(jobs, load)
                self.assertEqual(told, home)
                self.assertEqual(sorted(case.name for case, _ in results), list("0123456"))
                self.assertEqual([case.name for case, found in results if found], ["3"])
                self.assertEqual(quiet, [])

    def test_a_part_that_dies_or_refuses_is_no_run(self):
        for ends, why in (
            (lambda *_: os._exit(7), "died with 7"),
            (lambda *_: sys.exit("no cases"), "no cases"),
            (lambda part, of: ([], {f"x: {n}": "x" for n in range(7)}), "0 cases run of .7, 7."),
        ):
            with self.subTest(why), self.assertRaisesRegex(SystemExit, why):
                self.runner.top = Path(tempfile.mkdtemp(dir=self.runner.holder.name))
                self.run_in(2 * judge.EACH, ends)


if __name__ == "__main__":
    unittest.main()
