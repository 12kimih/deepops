#!/usr/bin/env python3
"""What the judge refuses to count as equal: a run that shows nothing of the program, which both
programs do alike (judge.py, Case.abrupt)."""

import contextlib
import io
import json
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import judge
import world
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

    def test_in_another_zone_a_case_is_compared_and_asked_no_more(self):
        """Fourteen cases whose moment did not come there were told as differences at each far run."""
        with mock.patch.object(self.runner, "zone", "America/New_York"):
            for asked in ({"uncaught": "x"}, {"says": "never said"}):
                with self.subTest(asked):
                    self.assertEqual(self.judged("print(1)", **asked), [])
                    found = self.judged("print(1)", "print(2)", **asked)
                    self.assertEqual([kind for kind, _ in found], ["stdout"])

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

    def test_a_case_about_a_sentence_that_is_not_said_is_not(self):
        both = "import sys; print('x.json: cannot be read', file=sys.stderr); sys.exit(1)"
        self.assertEqual(self.judged(both), [])
        found = self.judged(both, says="no answer within 20 s")
        self.assertEqual(found[0][0], NOTHING)
        self.assertIn("cannot be read", found[0][1])
        self.assertEqual(self.judged(both, says="cannot be read"), [])
        self.assertEqual(self.judged("open('left', 'w').write('no answer')", says="no answer"), [])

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


class Said(unittest.TestCase):
    def test_each_difference_is_named_with_its_program_and_some_of_each_are_shown(self):
        many = [(Case(f"a {n:02}", "one", fakes=""), [("stdout", "it")]) for n in range(30)]
        results = [
            *many,
            (Case("z", "two", fakes=""), [("stderr", "the other")]),
            (Case("y", "two", fakes=""), []),
        ]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(judge.said(results, {}, []), 1)
        lines = out.getvalue().splitlines()
        self.assertEqual(sum(line.startswith("DIFFERS one: ") for line in lines), 30)
        self.assertEqual(lines.count("  -- stdout"), judge.IN_FULL)
        self.assertEqual((lines.count("DIFFERS two: z"), lines.count("  -- stderr")), (1, 1))
        self.assertIn("summary: 32 cases, 31 differ, 0 of them compared nothing", lines)


class Fitting(unittest.TestCase):
    def test_cases_that_do_not_load_or_fit_are_left_out_and_the_others_go_on(self):
        def programs(names):
            if names == ["moved"]:
                raise AttributeError("module 'cluster_tools.vocab' has no attribute 'X'")
            return {name: types.SimpleNamespace(BREAKS=[(name, "old", "new")]) for name in names}

        def broken_place(part, old):
            if part == "unfit":
                sys.exit("judge: unfit.py has it 0 times")

        said = io.StringIO()
        with (
            mock.patch.object(judge, "programs", programs),
            mock.patch.object(judge, "broken_place", broken_place),
        ):
            with contextlib.redirect_stderr(said):
                self.assertEqual(judge.fitting(["good", "moved", "unfit", "fine"]), (["good", "fine"], ["moved", "unfit"]))  # fmt: skip
        self.assertIn("cases/moved.py does not load beside this Python", said.getvalue())
        self.assertIn("moved is left out", said.getvalue())


class DeadFilesystems(unittest.TestCase):
    """A cancelled run left 13 processes at filesystems that answered nothing, and the node was
    drained for them (2026-12-27): only a guest runs such a case."""

    def judged(self, *argv, guest=False):
        cases = {"x": [Case("alive", "x"), Case("gone", "x", files=world.files({"dead": ["/net"]}))]}
        module = types.SimpleNamespace(cases=lambda: cases["x"], BREAKS=())
        ran = []

        def in_parts(runner, load, jobs, ours, theirs):
            mine, home = load(0, 1)
            ran.extend(case.name for case in mine)
            return [(case, []) for case in mine], [], {}, home

        out = io.StringIO()
        with (
            mock.patch.object(judge, "fitting", lambda names: (["x"], [])),
            mock.patch.object(judge, "programs", lambda names: {"x": module}),
            mock.patch.object(judge, "in_parts", in_parts),
            mock.patch.object(judge.dead_mounts(), "in_a_vm", lambda: guest),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(out),
        ):
            return judge.main(["self", *argv]), ran, out.getvalue()

    def test_a_run_leaves_them_out_and_names_them(self):
        status, ran, said = self.judged()
        self.assertEqual((status, ran), (0, ["alive"]), said)
        self.assertIn("1 cases with a filesystem that answers nothing are left out", said)
        self.assertIn("x: gone", said)

    def test_the_counts_of_a_run_say_how_many_were_left_out(self):
        with tempfile.TemporaryDirectory() as top:
            self.judged("--told", f"{top}/cases.json")
            self.assertEqual(json.loads(Path(top, "cases.json").read_text()), {"x": [1, 0, 0, 1]})

    def test_a_guest_runs_them_alone_and_a_node_none(self):
        self.assertEqual(self.judged("--dead", guest=True)[:2], (0, ["gone"]))
        self.assertEqual(self.judged("--dead")[:2], (2, []))
        self.assertEqual(self.judged("--dead", "--told", "x", guest=True)[:2], (2, []), "it keeps no record")

    def test_the_world_makes_none_outside_a_guest(self):
        with tempfile.TemporaryDirectory() as top, mock.patch.dict(os.environ):
            os.environ.pop("LD_PRELOAD", None)  # with one the world begins as a program of its own
            path = Path(top, "world.json")
            path.write_text('{"dead": ["/net"]}')
            said = io.StringIO()
            with (
                contextlib.redirect_stderr(said),
                mock.patch.object(world.dead_mounts(), "in_a_vm", lambda: False),
                mock.patch.object(world, "map_one") as made,
            ):
                self.assertEqual(world.outside([str(path), "true"]), 2)
            made.assert_not_called()
            self.assertIn(world.REFUSED, said.getvalue())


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
