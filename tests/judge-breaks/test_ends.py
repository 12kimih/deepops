"""How the judge ends a case it sends a signal (rust/judge/judge.py): 2026-12-31 one judgement of
sq beside others in a shell (&) waited for a program that ignored Ctrl-C, for as long as its job
lasted."""

import signal
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "rust" / "judge"), str(ROOT / "tests" / "lib")]
import host_guard  # noqa: E402
import judge  # noqa: E402

ENV = {"PATH": host_guard.path("/usr/bin:/bin")}
LEAVES = "import time\nprint('up', flush=True)\ntry: time.sleep(30)\nexcept KeyboardInterrupt: sys.exit(130)"
DEAF = "import signal, time\nsignal.signal(2, signal.SIG_IGN)\nprint('up', flush=True)\ntime.sleep(30)"


class Ends(unittest.TestCase):
    def setUp(self):  # these tests too may run beside others of a shell
        self.hears(signal.default_int_handler, signal.SIG_DFL)

    def hears(self, *handlers):
        for number, handler in zip((signal.SIGINT, signal.SIGQUIT), handlers):
            self.addCleanup(signal.signal, number, signal.signal(number, handler))

    def both(self, code):
        """How it ends without a terminal and on one."""
        argv, asked = [sys.executable, "-c", "import sys\n" + code], ("up", signal.SIGINT)
        plain = types.SimpleNamespace(unread=False, signal=asked)
        drawn = types.SimpleNamespace(tty=(80, 24), keys=[asked])
        return [judge.plainly(argv, ENV, "/", plain)[2], judge.on_terminal(argv, ENV, "/", drawn)[2]]

    def test_a_program_that_leaves_and_one_that_does_not(self):
        self.assertEqual(self.both(LEAVES), [130, 130])
        with mock.patch.object(judge, "LIMIT", 1):
            self.assertEqual(self.both(DEAF), ["hung", "hung"])

    def test_beside_other_commands_of_a_shell_it_hears_ctrl_c(self):
        self.hears(signal.SIG_IGN, signal.SIG_IGN)
        with mock.patch.object(judge, "reference", return_value=None), mock.patch("sys.stderr"):
            self.assertEqual(judge.main(["self"]), 2)
        self.assertEqual(self.both(LEAVES), [130, 130])


if __name__ == "__main__":
    unittest.main()
