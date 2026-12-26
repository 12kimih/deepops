"""scripts/deepops/guest_tests.py: the tests of a filesystem that answers nothing are run for
real somewhere, and are not green for being skipped there too."""

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts" / "deepops"), str(ROOT / "tests" / "lib")]
import guest_tests  # noqa: E402

SUITE = """
import unittest, dead_mount
class Made(unittest.TestCase):
    def test_on_it(self):
        dead_mount.only_in_a_vm()
        dead_mount.run(lambda directory, fds: None)
    def test_beside_it(self):
        self.fail("no matter here")
"""


class Guest(unittest.TestCase):
    def outcome(self, run):
        """What becomes of SUITE where dead_mount.run does as RUN."""
        before = list(sys.path)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(guest_tests, "ROOT", Path(tmp)), \
                mock.patch.object(guest_tests.dead_mount, "run", run), \
                mock.patch.object(guest_tests.dead_mount, "in_a_vm", return_value=True), \
                contextlib.redirect_stderr(io.StringIO()):  # fmt: skip
            Path(tmp, "test_made_for_guest_tests.py").write_text(SUITE)
            ran, bad = guest_tests.outcome("test_made_for_guest_tests.py")
        sys.modules.pop("test_made_for_guest_tests", None)
        sys.path[:] = before
        return len(ran), [why.split(":")[0] for why in bad.values()]

    def test_one_that_is_skipped_or_fails_is_told_the_others_are_not_its_business(self):
        def skipped(call):
            raise unittest.SkipTest("no FUSE")

        def failed(call):
            raise AssertionError("hung")

        self.assertEqual(self.outcome(lambda call: None), (1, []))
        self.assertEqual(self.outcome(skipped), (1, ["skipped"]))
        self.assertEqual(self.outcome(failed), (1, ["failed"]))

    def test_every_suite_that_uses_the_mount_is_found(self):
        self.assertIn("tests/cluster-tools-lib/test_shares.py", guest_tests.suites())
        self.assertGreater(len(guest_tests.suites()), 4)

    def test_it_runs_nothing_but_in_a_virtual_machine(self):
        with mock.patch.object(guest_tests.dead_mount, "in_a_vm", return_value=False), \
                mock.patch.object(guest_tests, "outcome", side_effect=AssertionError("ran")), \
                contextlib.redirect_stderr(io.StringIO()):  # fmt: skip
            self.assertEqual(guest_tests.main(["tests/lmod/test_dead_tree.py"]), 2)

    def test_whether_this_is_one_does_not_hang_on_the_path(self):
        said = []
        for code in (0, 1):
            with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, PATH=tmp):
                command = Path(tmp, "systemd-detect-virt")
                command.write_text(f"#!/bin/sh\nexit {code}\n")
                command.chmod(0o755)
                said.append(guest_tests.dead_mount.in_a_vm())
        self.assertEqual(said[0], said[1])


if __name__ == "__main__":
    unittest.main()
