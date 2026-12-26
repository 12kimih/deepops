"""scripts/check.sh ends a step past its limit and says what it waited on: three checks
held their slots for half an hour on a `go vet` whose reads never came (2026-12-07). The
watcher and the step runner are check.sh's own, run on stand-in steps."""

import importlib.util
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402

spec = importlib.util.spec_from_file_location("check_times", ROOT / "scripts/deepops/check_times.py")
check_times = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_times)
CHECK = (ROOT / "scripts/check.sh").read_text()
FUNCTIONS = "\n".join(
    re.search(rf"^{name}\(\) \{{\n.*?^\}}$", CHECK, re.S | re.M).group(0)
    for name in ("end_marked", "session_cpu", "watch_steps", "run_one")
)


class Limits(unittest.TestCase):
    def run_step(self, command, limit, stall=1, hard=3600):
        """(status, log, whether a time was kept) of COMMAND run as a step, ended past
        LIMIT once its CPU time stands still for STALL seconds, or at HARD."""
        with tempfile.TemporaryDirectory() as logs:
            # run_one returns once the step's own shell ends, which can be at the first TERM
            # of a round, while the watcher still ends the rest of what it listed: it is
            # given end_marked's own bound (75 rounds of 0.2 s) to finish before it stops,
            # as check.sh's watcher runs on; what outlives that is left, and fails.
            script = f"""set -euo pipefail; logs={logs}; names=(step); commands=("$1"); limits=({limit})
STALL_SECONDS={stall} STEP_HARD_LIMIT={hard}
{FUNCTIONS}
watch_steps 0.2 & watcher=$!; disown "$watcher"; run_one 0 & wait
for _ in $(seq 75); do
    grep -qzxF -- "DEEPOPS_HOST_GUARD_LOG=$logs/0.host" /proc/[0-9]*/environ 2>/dev/null || break
    sleep 0.2
done
kill "$watcher"
"""
            subprocess.run(
                ["bash", "-c", script, "_", command], check=True, capture_output=True, timeout=bounds.CHILD
            )
            d = Path(logs)
            mark = f"DEEPOPS_HOST_GUARD_LOG={logs}/0.host".encode()
            self.left = []  # what the step started and still runs
            for environ in Path("/proc").glob("[0-9]*/environ"):
                try:
                    if mark in environ.read_bytes().split(b"\0"):
                        self.left.append(environ)
                except OSError:  # another account's, or ended
                    continue
            return (d / "0.status").read_text().strip(), (d / "0").read_text(), (d / "0.time").exists()

    def test_a_step_past_its_limit_ends_and_says_what_it_waited_on(self):
        # The second ignores TERM; the third's work is in a session of its own, as an
        # Ansible worker's is, and goes too.
        ignores = "trap : TERM; while :; do sleep 60; done"
        for command in ("sleep 60; true", ignores, "setsid sleep 60 & sleep 60; wait"):
            status, log, timed = self.run_step(command, 1)
            self.assertEqual((status, timed), ("FAILED", False), command)
            self.assertEqual(self.left, [], command)
            self.assertRegex(log, r"ended after \d+s, past its limit of 1s, its CPU time still for \d+s")
            self.assertRegex(log, r"WCHAN[\s\S]*sleep 60")

    def test_a_step_within_its_limit_or_with_none_is_left_alone(self):
        for limit in (30, 0):
            self.assertEqual(self.run_step("echo fine; sleep 1.5", limit), ("ok", "fine\n", True))

    def test_a_step_past_its_limit_that_still_works_is_left_to_finish(self):
        # A loaded host makes a working step slow, not stuck: it uses CPU all along. One that
        # used none would be ended before its end (1 s and the stall); a stall of 2 s was
        # taken for one on a node where the step got no CPU for so long.
        busy = "end=$((SECONDS + 9)); while [ $SECONDS -lt $end ]; do :; done; echo done"
        self.assertEqual(self.run_step(busy, 1, stall=6), ("ok", "done\n", True))

    def test_a_step_that_works_forever_ends_at_the_hard_limit(self):
        status, log, timed = self.run_step("while :; do :; done", 1, stall=60, hard=3)
        self.assertEqual((status, timed), ("FAILED", False))
        self.assertEqual(self.left, [])
        self.assertRegex(log, r"ended after \d+s, past its limit of 1s")

    def test_the_limit_comes_from_the_steps_last_time(self):
        times = {"quick": 2, "lint": 130, "stuck once": 2107}
        got = {name: check_times.limit(name, times) for name in [*times, "never run"]}
        self.assertEqual(got, {"quick": 300, "lint": 650, "stuck once": 1200, "never run": 1200})


if __name__ == "__main__":
    unittest.main()
