"""cluster_tools.live: a view redrawn in the window adds nothing to the scrollback, is cut
to the window, moves with the keys and gives the terminal back."""

import io
import os
import pty
import select
import signal
import struct
import subprocess
import sys
import time
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"
sys.path.insert(0, str(TOOLS))

from cluster_tools import live  # noqa: E402

VIEW = """
import sys
sys.path.insert(0, sys.argv[1])
from cluster_tools.live import Live
text = "\\n".join(f"line {n}" for n in range(1, 101))
with Live() as view:
    while view.show(text, "every 0.2s", 0.2):
        pass
print("after")
"""


class Keys(unittest.TestCase):
    def test_each_key_of_a_burst_counts_and_others_do_not(self):
        self.assertEqual(live.keys_in(b"\033[B\033[Bx\033[6~q"), ["down", "down", "page down", "quit"])

    def test_the_view_stays_within_its_lines(self):
        self.assertEqual(live.moved("up", 0, 10, 30), 0)
        self.assertEqual(live.moved("page down", 15, 10, 30), 20)
        self.assertEqual(live.moved("bottom", 0, 10, 30), 20)
        self.assertEqual(live.moved(None, 20, 10, 12), 2, "a view that shrank")
        self.assertEqual(live.moved("down", 0, 10, 5), 0, "a view the window holds")


class NotATerminal(unittest.TestCase):
    def test_each_frame_follows_the_one_before(self):
        out = io.StringIO()
        with live.Live(out=out) as view:
            self.assertTrue(view.show("one\n", "now", 0))
            self.assertTrue(view.show("two\n", "now", 0))
        self.assertNotIn("\033", out.getvalue())
        self.assertLess(out.getvalue().index("one"), out.getvalue().index("two"))


class Window(unittest.TestCase):
    """A real terminal (a pty) of 10 rows over a view of 100 lines."""

    def setUp(self):
        import fcntl
        import termios

        self.master, self.slave = pty.openpty()
        fcntl.ioctl(self.slave, termios.TIOCSWINSZ, struct.pack("HHHH", 10, 40, 0, 0))
        self.before = termios.tcgetattr(self.slave)
        env = {k: v for k, v in os.environ.items() if k not in ("LINES", "COLUMNS")}
        self.run = subprocess.Popen(
            [sys.executable, "-c", VIEW, str(TOOLS)], stdin=self.slave, stdout=self.slave, env=env
        )
        self.addCleanup(self.close)
        self.seen = b""

    def close(self):
        if self.run.poll() is None:
            self.run.kill()
        self.run.wait()
        os.close(self.master)
        os.close(self.slave)

    def until(self, wanted):
        end = time.monotonic() + 60
        while wanted not in self.seen:
            self.assertLess(time.monotonic(), end, f"{wanted!r} never came: {self.seen[-300:]!r}")
            if select.select([self.master], [], [], 1)[0]:
                self.seen += os.read(self.master, 65536)
        return self.seen

    def given_back(self):
        import termios

        self.assertEqual(termios.tcgetattr(self.slave), self.before, "the terminal's settings")
        self.assertEqual(self.seen.count(b"\033[?1049l"), self.seen.count(b"\033[?1049h"))

    def test_frames_stay_on_their_own_screen_cut_to_the_window(self):
        self.until(b"q to stop\033[K\033[J\033[Hline 1")  # two frames
        self.assertTrue(self.seen.startswith(b"\033[?1049h"))
        self.assertIn(b"1-9 of 100 lines", self.seen)
        self.assertNotIn(b"line 10\033", self.seen)
        self.assertNotIn(b"\033[2J", self.seen, "terminals keep a cleared screen in the scrollback")
        for frame in self.seen.split(b"\033[H")[1:-1]:
            self.assertEqual(frame.count(b"\n"), 9, "nine lines and the status: nothing scrolls")
        os.write(self.master, b"q")
        self.until(b"after")
        self.assertEqual(self.run.wait(60), 0)
        self.given_back()

    def test_keys_move_through_the_view(self):
        self.until(b"1-9 of 100")
        os.write(self.master, b"\033[6~")
        self.until(b"10-18 of 100")
        os.write(self.master, b"G")
        self.until(b"92-100 of 100")

    def test_a_stop_from_outside_gives_the_terminal_back(self):
        self.until(b"1-9 of 100")
        self.run.send_signal(signal.SIGTERM)
        self.until(b"\033[?1049l")
        self.assertEqual(self.run.wait(60), 128 + signal.SIGTERM)
        self.given_back()


if __name__ == "__main__":
    unittest.main()
