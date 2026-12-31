"""`set -x` writes every line a script runs to its output. Three parts of the epilog did, one
of them over every process of the node: nearly all of what the hosts sent to the log server
was that trace, and the server's disk filled with it (2026-12). A script says what it did in
words (part_log, echo); a trace is for the hand that looks for a fault, never deployed."""

import re
import sys
import unittest

ROOT = __import__("pathlib").Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import shell_scripts  # noqa: E402

TRACE = re.compile(r"^\s*set\s+-(?:[a-wyzA-Z]*x|o\s+xtrace)|^#!.*\b(?:ba|da)?sh\s+-[a-wyz]*x", re.M)


class Trace(unittest.TestCase):
    def test_what_the_pattern_takes(self):
        for text in (
            "set -ex\n",
            "  set -x\n",
            "set -euxo pipefail\n",
            "set -o xtrace\n",
            "#!/bin/bash -x\n",
        ):
            self.assertTrue(TRACE.search(text), text)
        for text in ("set -eu\n", "set -o pipefail\n", "# set -x\n", "#!/usr/bin/env bash\n", "set +x\n"):
            self.assertFalse(TRACE.search(text), text)

    def test_no_script_traces_itself(self):
        offenders, scanned = [], 0
        for path, text in shell_scripts():
            scanned += 1
            if TRACE.search(text):
                offenders.append(str(path.relative_to(ROOT)))
        self.assertGreater(scanned, 5, "the scan found the repository's scripts")
        self.assertEqual(offenders, [], "say what the script did instead (part_log, echo)")


if __name__ == "__main__":
    unittest.main()
