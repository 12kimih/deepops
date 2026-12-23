"""cluster_tools.notices: who is told this run. A key not in the record is told; one
still current is marked seen, and one gone for CLEAR seconds is forgotten, so a state
is told again only after it cleared (nothing is told again while it
lasts)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import notices  # noqa: E402

CLEARED = notices.CLEARED


class NoticeTests(unittest.TestCase):
    def test_told_once_while_it_lasts_and_again_after_it_cleared(self):
        told = {}
        self.assertEqual(notices.due(["a", "b"], told, 0), ["a", "b"])
        told.update(a=0, b=0)
        for minute in range(5, 300, 5):
            self.assertEqual(notices.due(["a", "b"], told, minute * 60), [], "never again while it lasts")
        at = 295 * 60
        self.assertEqual(notices.due(["b"], told, at + CLEARED - 1), [])
        self.assertIn("a", told, "a gone less than CLEARED: kept")
        self.assertEqual(notices.due(["a", "b"], told, at + CLEARED), [], "back within it: not told again")
        self.assertEqual(notices.due(["b"], told, at + 2 * CLEARED), [])
        self.assertNotIn("a", told, "gone CLEARED since it was last seen: cleared")
        self.assertEqual(notices.due(["a", "b"], told, at + 2 * CLEARED + 300), ["a"], "a new start")

    def test_a_flapping_state_is_told_once(self):
        """2026-12-03: an I/O share hovering at the level went under for one run, and the
        person was told again 50 minutes later; a state under for less than CLEARED has
        not cleared."""
        told, sent = {}, []
        for minute in range(0, 360, 5):
            current = ["io user1 /home"] if minute % 15 else []  # every third run under
            for key in notices.due(current, told, minute * 60):
                told[key] = minute * 60
                sent.append(minute)
        self.assertEqual(sent, [5])

    def test_clear_zero_forgets_a_key_as_soon_as_it_is_gone(self):
        """A key read from an alert: the alert fires keep_firing_for (CLEARED) past its
        condition, so its absence is the clearing."""
        told = {"x": 0}
        notices.due([], told, 1, clear=0)
        self.assertEqual(told, {})

    def test_without_seen_a_record_keeps_the_notices_time(self):
        told = {"once": 0}
        self.assertEqual(notices.due(["once"], told, 50, clear=100, seen=False), [])
        self.assertEqual(told, {"once": 0})
        self.assertEqual(notices.due([], told, 99, clear=100, seen=False), [])
        self.assertEqual(told, {"once": 0})
        notices.due([], told, 100, clear=100, seen=False)
        self.assertEqual(told, {})

    def test_a_damaged_entry_is_told(self):
        told = {"a": "yesterday", "b": True, "c": 5}
        self.assertEqual(notices.due(["a", "b", "c"], told, 6), ["a", "b"])
        self.assertIsNone(notices.told_at(told, "a"))

    def test_an_event_is_told_once_and_kept(self):
        told = {}
        self.assertEqual(notices.due(["e"], told, 0, clear=None, seen=False), ["e"])
        told["e"] = 0
        self.assertEqual(notices.due(["e"], told, 10**9, clear=None, seen=False), [])
        notices.due([], told, 10**9, clear=None, seen=False)
        self.assertEqual(told, {"e": 0}, "an event gone is kept for ever")


class AttemptTests(unittest.TestCase):
    """notices.attempt is the one place a notice counts as tried: a measure that follows
    it never waits on one that could not go."""

    def test_no_token_is_tried_and_missed_off(self):
        told, missed = {}, {}
        error = notices.attempt([(told, "k", missed)], 100, self.fail, token="")
        self.assertEqual((error.code, told, missed), ("off", {"k": 100}, {"k": "off"}))

    def test_any_failure_is_missed_never_raised_and_the_first_time_stays(self):
        told, missed = {"k": 50}, {}
        for error in (ValueError("bad answer"), KeyError("member"), RuntimeError("Slack away")):
            with self.subTest(error=error):

                def send(error=error):
                    raise error

                self.assertIs(notices.attempt([(told, "k", missed)], 100, send), error)
                self.assertEqual((told, missed), ({"k": 50}, {"k": str(error)}))
        self.assertIsNone(notices.attempt([(told, "k", missed)], 200, lambda: None))
        self.assertEqual((told, missed), ({"k": 50}, {}), "delivered: no longer missed")

    def test_a_dry_run_records_nothing(self):
        def send():
            raise notices.NotDelivered("printed", code="dry_run")

        told, missed = {}, {}
        self.assertEqual(notices.attempt([(told, "k", missed)], 100, send).code, "dry_run")
        self.assertEqual((told, missed), ({}, {}))


class KindTests(unittest.TestCase):
    """One DM per action, one per a state's start; no repeat while it
    lasts, so the site's repeat table is retired."""

    def test_each_kind_is_an_action_a_state_or_an_event(self):
        self.assertEqual(
            {k: v for k, v in notices.KINDS.items()},
            {"ssh-block": "state", "outbound-connections": "state", "disk-hard": "state", "tunnel": "action",
             "gpu-outside-job": "action", "process-outside-job": "action", "login-leftovers": "action", "login-load": "action", "container-outside-slurm": "action",
             "gpu-per-node": "action", "unrunnable-job": "action", "login-limits": "action", "scratch-purge": "event", "maintenance-cancel": "event", "maintenance-cancelled": "action",
             "maintenance-move": "event"},
        )  # fmt: skip

    def test_cleared_is_every_alerts_keep_firing_for(self):
        self.assertEqual(CLEARED, 15 * 60)


if __name__ == "__main__":
    unittest.main()
