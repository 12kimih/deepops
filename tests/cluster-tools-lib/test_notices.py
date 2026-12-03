"""cluster_tools.notices: who is told this run. Never told, told REPEAT ago (a little
early with LEEWAY), or urgent; someone no longer current is forgotten once REPEAT (or
FORGET) has passed, so a state flapping at its level is not told again sooner."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import notices  # noqa: E402


class NoticeTests(unittest.TestCase):
    def test_first_then_every_repeat_urgent_always_and_forgotten_when_gone(self):
        told = {}
        self.assertEqual(notices.due(["a", "b"], told, 0, 100), ["a", "b"])
        told.update(a=0, b=0)
        self.assertEqual(notices.due(["a", "b"], told, 50, 100), [])
        self.assertEqual(notices.due(["a", "b"], told, 50, 100, urgent={"b"}), ["b"])
        self.assertEqual(notices.due(["a", "b"], told, 95, 100, leeway=10), ["a", "b"], "a little early")
        self.assertEqual(notices.due(["b"], told, 96, 100), [])
        self.assertEqual(told, {"a": 0, "b": 0}, "a dipped out within its repeat: kept")
        self.assertEqual(notices.due(["b"], told, 100, 100), ["b"])
        self.assertEqual(told, {"b": 0}, "a gone a whole repeat: forgotten")
        self.assertEqual(notices.due(["a", "b"], told, 101, 100), ["a", "b"])

    def test_a_flapping_state_is_told_once_per_repeat(self):
        """2026-12-03: an I/O share hovering at the level went under for one run, and the
        person was told again 50 minutes later; every 5-minute run now keeps the notice."""
        told, sent = {}, []
        for minute in range(0, 360, 5):
            current = ["io user1 /home"] if minute % 15 else []  # every third run under
            for key in notices.due(current, told, minute * 60, 6 * 3600, leeway=300):
                told[key] = minute * 60
                sent.append(minute)
        self.assertEqual(sent, [5])

    def test_forget_overrides_how_long_an_absent_key_is_kept(self):
        told = {"once": 0}
        self.assertEqual(notices.due([], told, 50, 10**9, forget=100), [])
        self.assertEqual(told, {"once": 0})
        notices.due([], told, 100, 10**9, forget=100)
        self.assertEqual(told, {})

    def test_a_damaged_entry_is_never_told(self):
        told = {"a": "yesterday", "b": True, "c": 5}
        self.assertEqual(notices.due(["a", "b", "c"], told, 6, 100), ["a", "b"])
        self.assertIsNone(notices.told_at(told, "a"))


if __name__ == "__main__":
    unittest.main()
