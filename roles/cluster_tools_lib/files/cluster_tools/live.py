"""A text view kept up to date in the terminal window, as watch(1) and top(1) keep theirs.

It is drawn on the terminal's alternate screen, as many rows as the window has and each
in its place, so the scrollback keeps what stood there before and nothing is added to it
however long the view runs. A view longer than the window is moved through with the keys
less(1) and top(1) use. Where the output is not a terminal (a pipe, a file) each frame is
printed after the one before.

    with Live() as live:
        while live.show(text, "every 5s", seconds=5):
            text = ...
"""

import os
import select
import shutil
import signal
import sys
import time

try:
    import termios
    import tty
except ImportError:  # no terminal control here: frames without keys
    termios = tty = None

# xterm's control sequences (ctlseqs, "DEC Private Mode Set"), which every terminal
# people use here knows: the alternate screen, the cursor hidden, no wrapping at the
# right edge (a line too wide never takes a second row).
ENTER = "\033[?1049h\033[?25l\033[?7l"
LEAVE = "\033[?7h\033[?25h\033[?1049l"
HOME, END_LINE, END_SCREEN = "\033[H", "\033[K", "\033[J"
RESIZE_CHECK = 0.5  # seconds between two looks at the window's size

# A key, as the terminal sends it (normal and application cursor keys) -> what it does.
KEYS = {
    b"\033[A": "up", b"\033OA": "up", b"k": "up",
    b"\033[B": "down", b"\033OB": "down", b"j": "down", b"\r": "down",
    b"\033[5~": "page up", b"b": "page up",
    b"\033[6~": "page down", b" ": "page down", b"f": "page down",
    b"\033[H": "top", b"\033OH": "top", b"\033[1~": "top", b"g": "top",
    b"\033[F": "bottom", b"\033OF": "bottom", b"\033[4~": "bottom", b"G": "bottom",
    b"q": "quit",
}  # fmt: skip


def keys_in(data):
    """The actions DATA, bytes read from the terminal, asks for, in order."""
    actions, longest = [], max(map(len, KEYS))
    while data:
        for n in range(min(longest, len(data)), 0, -1):
            if data[:n] in KEYS:
                actions.append(KEYS[data[:n]])
                break
        else:
            n = 1
        data = data[n:]
    return actions


def moved(action, top, rows, total):
    """The first line shown after ACTION, of TOTAL lines in a window of ROWS."""
    last = max(0, total - rows)
    step = {"up": -1, "down": 1, "page up": -rows, "page down": rows, "top": -total, "bottom": total}
    return min(last, max(0, top + step.get(action, 0)))


class Live:
    def __init__(self, out=None, keys=None):
        self.out, self.keys = out or sys.stdout, keys or sys.stdin
        self.screen = self.out.isatty()
        self.top = 0
        self._kept = None  # the terminal's own settings, while keys are read one by one
        self._signals = {}

    # --- The terminal, taken and given back -------------------------------------------

    def __enter__(self):
        if self.screen:
            # A stop from outside ends as Ctrl-C does, with the terminal given back.
            for number in (signal.SIGTERM, signal.SIGHUP):
                self._signals[number] = signal.signal(number, self._stopped)
            self._signals[signal.SIGTSTP] = signal.signal(signal.SIGTSTP, self._suspended)
            self._take()
        return self

    def __exit__(self, *exc):
        if self.screen:
            self._give_back()
            for number, handler in self._signals.items():
                signal.signal(number, handler)

    def _take(self):
        if termios and self.keys.isatty():
            self._kept = termios.tcgetattr(self.keys)
            tty.setcbreak(self.keys)  # Ctrl-C and Ctrl-Z stay signals
        self._write(ENTER)

    def _give_back(self):
        self._write(LEAVE)
        if self._kept:
            termios.tcsetattr(self.keys, termios.TCSADRAIN, self._kept)
            self._kept = None

    def _stopped(self, number, _frame):
        sys.exit(128 + number)

    def _suspended(self, number, _frame):
        """Ctrl-Z: the shell gets its terminal, and the view takes it again on fg."""
        self._give_back()
        signal.signal(number, signal.SIG_DFL)
        os.kill(os.getpid(), number)
        signal.signal(number, self._suspended)
        self._take()

    def _write(self, text):
        self.out.write(text)
        self.out.flush()

    # --- The view ---------------------------------------------------------------------

    def show(self, text, status, seconds):
        """Show TEXT for SECONDS, with STATUS on the row under it. False once the reader quits."""
        if not self.screen:
            self._write(f"{text}\n  {status}, Ctrl-C to stop\n")
            time.sleep(seconds)
            return True
        until = time.monotonic() + seconds
        lines, drawn = text.rstrip("\n").split("\n"), None
        while True:
            size = shutil.get_terminal_size()
            rows = max(1, size.lines - 1)
            self.top = moved(None, self.top, rows, len(lines))
            if drawn != (size, self.top):
                self._draw(lines, status, rows)
                drawn = (size, self.top)
            left = until - time.monotonic()
            if left <= 0:
                return True
            for action in self._asked(min(left, RESIZE_CHECK)):
                if action == "quit":
                    return False
                self.top = moved(action, self.top, rows, len(lines))

    def _draw(self, lines, status, rows):
        seen = lines[self.top : self.top + rows]
        if len(lines) > rows:
            status = (
                f"{self.top + 1}-{self.top + len(seen)} of {len(lines)} lines (arrows, PgUp, PgDn), {status}"
            )
        seen += [""] * (rows - len(seen))
        body = "".join(f"{line}{END_LINE}\r\n" for line in seen)
        self._write(f"{HOME}{body}  {status}, q to stop{END_LINE}{END_SCREEN}")

    def _asked(self, seconds):
        """The actions of the keys pressed within SECONDS, as soon as there are any."""
        if not self._kept:
            time.sleep(seconds)
            return []
        if not select.select([self.keys], [], [], seconds)[0]:
            return []
        data = os.read(self.keys.fileno(), 256)
        return keys_in(data) if data else ["quit"]  # the terminal is gone
