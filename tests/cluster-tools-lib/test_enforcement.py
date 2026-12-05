"""cluster_tools.enforcement: one switch for every rule that takes something of a
person's: enforce acts, report says and takes nothing, and the taking function refuses
but on enforce."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import enforcement  # noqa: E402
from cluster_tools.config import ConfigError  # noqa: E402


class Modes(unittest.TestCase):
    def test_a_setting_is_checked_and_booleans_keep_their_meaning(self):
        self.assertEqual(enforcement.mode("report"), "report")
        self.assertEqual(enforcement.mode(True), "enforce", "true before the modes: on")
        self.assertEqual(enforcement.mode(False, allowed=enforcement.SETTINGS), "off")
        with self.assertRaises(ConfigError):
            enforcement.mode(False)  # off never reaches a tool
        with self.assertRaisesRegex(ConfigError, "c.json: io_cancel_jobs is one of enforce, report"):
            enforcement.mode("dry-run", "io_cancel_jobs", "c.json")

    def test_only_enforce_takes(self):
        self.assertTrue(enforcement.acts("enforce"))
        self.assertFalse(enforcement.acts("report"))
        enforcement.require("enforce", "remove x")
        with self.assertRaisesRegex(enforcement.NotEnforced, "remove x: the rule is on report"):
            enforcement.require("report", "remove x")


if __name__ == "__main__":
    unittest.main()
