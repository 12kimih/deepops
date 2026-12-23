"""A node that keeps going down without a shutdown is drained; one the mains or an
administrator took down is not."""

import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
from nhc_checks import argv  # noqa: E402

NOW = datetime.now().astimezone()


def records(*events):
    """last -x's lines, newest first, of EVENTS (kind, hours ago)."""
    out = ""
    for kind, ago in events:
        at = (NOW - timedelta(hours=ago)).isoformat(timespec="seconds")
        what = "system boot " if kind == "reboot" else "system down "
        out += f"{kind.ljust(8)} {what} 6.8.0-1-generic  {at}   still running\n"
    return out + "\nwtmp begins 2026-12-01T00:00:00+09:00\n"


def run(listed, status=0):
    with tempfile.TemporaryDirectory() as tmp:
        last = Path(tmp, "last")
        last.write_text(f"#!/bin/sh\ncat <<'END'\n{listed}END\nexit {status}\n")
        last.chmod(0o755)
        env = {**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}"}
        proc = subprocess.run(
            argv("check_unclean_boots 3 24"), capture_output=True, text=True, env=env, timeout=bounds.CHILD
        )
    return proc.returncode, proc.stdout + proc.stderr


class UncleanBoots(unittest.TestCase):
    def test_three_crashes_in_a_day_drain(self):
        status, said = run(records(("reboot", 1), ("reboot", 2), ("reboot", 3), ("reboot", 200)))
        self.assertNotEqual(status, 0)
        self.assertIn("went down 3 times without a shutdown in 24 hours", said)

    def test_the_mains_failing_twice_does_not(self):
        self.assertEqual(run(records(("reboot", 1), ("reboot", 5), ("reboot", 200)))[0], 0)

    def test_reboots_that_shut_down_first_do_not(self):
        clean = [e for h in (1, 3, 5, 7) for e in (("reboot", h), ("shutdown", h + 1))]
        self.assertEqual(run(records(*clean, ("reboot", 200)))[0], 0)

    def test_old_crashes_do_not(self):
        self.assertEqual(run(records(("reboot", 1), ("reboot", 30), ("reboot", 40), ("reboot", 50)))[0], 0)

    def test_no_records_judge_nothing(self):
        self.assertEqual(run("", status=1)[0], 0)


if __name__ == "__main__":
    unittest.main()
