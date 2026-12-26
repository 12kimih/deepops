"""A node that keeps going down without a shutdown is drained; one the mains or an
administrator took down is not; and one that cannot be judged says so."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
from nhc_checks import argv  # noqa: E402


def run(script):
    """(status, what it said) of the check with SCRIPT for the program that counts."""
    with tempfile.TemporaryDirectory() as tmp:
        program = Path(tmp, "boots")
        program.write_text(f"#!/bin/sh\n{script}\n")
        program.chmod(0o755)
        proc = subprocess.run(argv(f"check_unclean_boots {program} 3 24"), capture_output=True, text=True,
                              timeout=bounds.CHILD)  # fmt: skip
    return proc.returncode, proc.stdout + proc.stderr


class UncleanBoots(unittest.TestCase):
    def test_three_crashes_in_a_day_drain(self):
        for count in (3, 7):
            status, said = run(f'[ "$*" = "unclean --hours 24" ] && echo {count}')
            self.assertNotEqual(status, 0)
            self.assertIn(f"went down {count} times without a shutdown in 24 hours", said)

    def test_fewer_do_not(self):
        for count in (0, 2):
            self.assertEqual(run(f"echo {count}"), (0, ""))

    def test_a_message_beside_the_count_is_said_and_not_counted(self):
        """The first run after its record was damaged: a node of five crashes passed it."""
        message = "boots: /var/lib/deepops/boots.json: not JSON, only the journal's boots are known"
        for count, drained in ((0, False), (5, True)):
            status, said = run(f'echo "{message}" >&2; echo {count}')
            self.assertEqual(status != 0, drained, said)
            self.assertIn(message, said)

    def test_what_cannot_be_judged_drains_nobody_and_is_said(self):
        """Ubuntu 26.04 has no `last`, which this read: it passed there without a word."""
        for script, why in (
            (
                "echo 'boots: the journal is not kept on disk' >&2; exit 3",
                "boots: the journal is not kept on disk",
            ),
            ("exit 1", "failed"),
            ("exit 0", "gave no count"),
            ("echo 5 boots", "gave no count"),
        ):
            status, said = run(script)
            self.assertEqual(status, 0)
            self.assertIn("WARNING: check_unclean_boots: not judged: ", said)
            self.assertIn(why, said)


if __name__ == "__main__":
    unittest.main()
