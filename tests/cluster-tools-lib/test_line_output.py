"""Our programs' lines reach the journal as they are written (cli.line_output): a line
printed by a program that keeps running is readable at once, as the journal reads it
(a pipe, not a terminal), and a stop does not lose it. Tested through the two ways a
program of ours starts: the cluster command launcher (templates/command.j2) and the
cluster_bot package (its service and its admin command)."""

import os
import resource
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/lib"))
from command_launcher import install  # noqa: E402

LIB = ROOT / "roles/cluster_tools_lib/files"
BOT = ROOT / "roles/cluster_bot/files"
LINE = "dm welcome user1 D0123ABCD 1.2"
SPEAKER = f"import time\n\n\ndef main():\n    print({LINE!r})\n    time.sleep(120)\n"


def first_line(argv, env=None):
    """The first line ARGV writes to a pipe while it is still running (SPEAKER runs longer
    than this waits, so a line held back until the end never comes), or ""; a loaded host
    took over 5 s to start one. The program is stopped as systemd stops it (SIGTERM)."""
    p = subprocess.Popen(argv, stdout=subprocess.PIPE, env=env, text=True)
    try:
        ready = select.select([p.stdout], [], [], 90)[0]
        return p.stdout.readline().strip() if ready else ""
    finally:
        p.send_signal(signal.SIGTERM)
        p.communicate(timeout=90)


class LineOutput(unittest.TestCase):
    def test_a_cluster_command_writes_each_line_at_once(self):
        with tempfile.TemporaryDirectory() as d:
            lib = Path(d)
            (lib / "cluster_tools").symlink_to(LIB / "cluster_tools")
            (lib / "speaker.py").write_text(SPEAKER)
            command = install(lib / "command", {"module": "speaker"}, lib)
            self.assertEqual(first_line([str(command)]), LINE)

    def test_every_bot_program_writes_each_line_at_once(self):
        env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": f"{BOT}:{LIB}"}
        code = f"import cluster_bot, time; print({LINE!r}); time.sleep(120)"
        started = time.monotonic()
        self.assertEqual(first_line([sys.executable, "-c", code], env), LINE)
        self.assertLess(time.monotonic() - started, 100)

    def test_a_crash_of_any_program_stores_no_core(self):
        """What a program read is in its core: a token, a password. The unit's or the shell's
        limit may allow one; the program's own does not, and leaves the hard limit."""
        asked = "import resource; print(resource.getrlimit(resource.RLIMIT_CORE))"
        hard = resource.getrlimit(resource.RLIMIT_CORE)[1]
        self.assertNotEqual(hard, 0, "the test needs a limit to lower")

        def allowed():
            resource.setrlimit(resource.RLIMIT_CORE, (hard, hard))

        with tempfile.TemporaryDirectory() as d:
            lib = Path(d)
            (lib / "cluster_tools").symlink_to(LIB / "cluster_tools")
            (lib / "speaker.py").write_text(f"def main():\n    {asked}\n")
            command = install(lib / "command", {"module": "speaker"}, lib)
            env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": f"{BOT}:{LIB}"}
            for argv in ([str(command)], [sys.executable, "-c", f"import cluster_bot; {asked}"]):
                done = subprocess.run(argv, env=env, preexec_fn=allowed, capture_output=True, text=True)
                self.assertEqual(done.stdout.strip(), str((0, hard)), done.stderr)


if __name__ == "__main__":
    unittest.main()
