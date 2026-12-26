"""Nobody is left waiting at a dead filesystem of the judge's, however its run ends.

Who waits at one ends by no signal while its device is open, and a world served it from a thread
of its own: the process that waited there held the device itself. A cancelled run left 13, Slurm
could not end its step, and the node was taken out of service (2026-12-27).
"""

import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import dead_mount  # noqa: E402

CONNECTIONS = Path("/sys/fs/fuse/connections")
SOON = 15  # seconds in which all of a run is gone, on a busy machine
# A world as the judge starts it; with "world" its first process looks into the dead share, too.
START = """
import os, sys
sys.path.insert(0, sys.argv[1])
import world
if sys.argv[2] == "world":
    world.World.left = lambda self: str(os.listdir("/dead"))
sys.exit(world.outside(sys.argv[3:]))
"""


def connections():
    """{number: how many wait there} of this account's."""
    found = {}
    for one in CONNECTIONS.iterdir():
        with contextlib.suppress(OSError):  # it went meanwhile
            if one.stat().st_uid == os.getuid():
                found[one.name] = int((one / "waiting").read_text())
    return found


def until(what):
    end = time.monotonic() + SOON
    while time.monotonic() < end:
        if found := what():
            return found
        time.sleep(0.05)
    return what()


class DeadWorld(unittest.TestCase):
    def start(self, who):
        """A run in which WHO waits: (its first process, the number of its connection)."""
        top = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, top, ignore_errors=True)
        spec = Path(top, "one", "run", "world.json")
        spec.parent.mkdir(parents=True)
        spec.write_text(json.dumps({"root": True, "dead": ["/dead"]}))
        program = {
            "world": ["true"],
            "program": ["stat", "-f", "/dead"],
            "one it left": ["sh", "-c", "stat -f /dead & sleep 1"],
        }[who]
        env = {k: v for k, v in os.environ.items() if k != "LD_PRELOAD"}
        before = set(connections())
        run = subprocess.Popen(
            [sys.executable, "-B", "-c", START, str(ROOT / "rust/judge"), who, str(spec), *program],
            env=env, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
        )  # fmt: skip
        self.addCleanup(run.stderr.close)
        self.addCleanup(run.wait)
        waits = until(lambda: [n for n, waiting in connections().items() if n not in before and waiting])
        if not waits:
            os.killpg(run.pid, signal.SIGKILL)
            self.fail(f"nobody ever waited: {run.stderr.read()}")
        self.addCleanup(self.abort, waits[0])
        return run, waits[0]

    def abort(self, number):
        with contextlib.suppress(OSError):
            (CONNECTIONS / number / "abort").write_text("1")

    def all_gone(self, run, number):
        run.poll()
        try:
            os.killpg(run.pid, 0)
        except ProcessLookupError:
            return number not in connections()
        return False

    def test_a_run_that_is_cut_leaves_nobody(self):
        dead_mount.only_in_a_vm()
        ends = {
            "SIGKILL of all": lambda run: os.killpg(run.pid, signal.SIGKILL),
            "SIGTERM of all": lambda run: os.killpg(run.pid, signal.SIGTERM),
            "SIGKILL of its first process": lambda run: os.kill(run.pid, signal.SIGKILL),
        }
        for who in ("program", "world"):
            for how, end in ends.items():
                with self.subTest(waits=who, end=how):
                    run, number = self.start(who)
                    end(run)
                    self.assertTrue(
                        until(lambda run=run, n=number: self.all_gone(run, n)), "somebody is left"
                    )

    def test_a_run_that_ends_takes_whom_it_left_waiting(self):
        dead_mount.only_in_a_vm()
        run, number = self.start("one it left")
        self.assertTrue(until(lambda: self.all_gone(run, number)), "somebody is left")
        self.assertEqual(run.returncode, 0)


if __name__ == "__main__":
    unittest.main()
