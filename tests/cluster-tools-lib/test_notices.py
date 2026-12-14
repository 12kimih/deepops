"""cluster_tools.notices: who is told this run. Never told, told REPEAT ago (a little
early with LEEWAY), or urgent; someone no longer current is forgotten once REPEAT (or
FORGET) has passed, so a state flapping at its level is not told again sooner."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import notices  # noqa: E402


class NoticeTests(unittest.TestCase):
    def test_first_then_every_repeat_and_forgotten_when_gone(self):
        told = {}
        self.assertEqual(notices.due(["a", "b"], told, 0, 100), ["a", "b"])
        told.update(a=0, b=0)
        self.assertEqual(notices.due(["a", "b"], told, 50, 100), [])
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

    def test_an_event_is_told_once(self):
        told = {}
        self.assertEqual(notices.due(["e"], told, 0, None), ["e"])
        told["e"] = 0
        self.assertEqual(notices.due(["e"], told, 10**9, None), [])
        notices.due([], told, 10**9, None)
        self.assertEqual(told, {"e": 0}, "an event gone is kept unless FORGET says otherwise")

    def test_a_record_of_several_kinds_repeats_each_by_its_own(self):
        """One record, one call, two kinds: one repeats daily, the other weekly."""
        told = {"week": 0, "day": 0}
        repeat = {"week": 7 * 86400, "day": 86400}.get
        self.assertEqual(notices.due(["week", "day"], told, 86400, repeat), ["day"])
        self.assertEqual(notices.due(["day"], told, 2 * 86400, repeat), ["day"])
        self.assertIn("week", told, "gone, kept for its own week")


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


class TierTests(unittest.TestCase):
    """Owner 2026-12-03: every DM repeats by one of its tiers, each kind in one; owner
    2026-12-14: no DM at a warning level, so its tier is retired."""

    def test_each_kind_is_in_a_tier_with_the_default_hours(self):
        self.assertEqual(set(notices.KINDS.values()), set(notices.TIERS))
        hours = {
            k: (s if s is None else s / 3600) for k in notices.KINDS for s in [notices.repeat_seconds(k)]
        }
        self.assertEqual(hours, {"gpu-idle": 1, "ssh-warn": 1, "ssh-block": 1, "tunnel": 1,
                                 "gpu-outside-job": 1, "process-outside-job": 1, "outbound-ssh": 1, "gpu-per-node": None,
                                 "container-outside-slurm": 1, "disk-hard": 24, "scratch-purge": None,
                                 "maintenance-cancel": None, "maintenance-move": None})  # fmt: skip

    def test_the_sites_table_sets_a_tiers_hours(self):
        self.assertEqual(notices.repeat_seconds("gpu-idle", {"resource": 2}), 7200)
        self.assertEqual(
            notices.repeat_seconds("disk-hard", {"resource": 2}), 24 * 3600, "the others default"
        )

    def test_a_table_names_only_known_tiers_each_with_hours(self):
        self.assertEqual(notices.check_table({"resource": 1, "limit": 24.0}), "")
        self.assertIn("unknown tiers ['event']", notices.check_table({"event": 1}))
        self.assertIn("['limit', 'resource']", notices.check_table({"resource": 0, "limit": True}))

    def test_a_retired_tier_is_accepted_and_read_by_nothing(self):
        """Every config the role wrote before 2026-12-14 holds the role's default table,
        warning: 168 included: the tool takes it and drops the tier, as it does a
        CONFIG_RETIRED key (cluster_tools.config)."""
        table = {"resource": 1, "limit": 24, "warning": 168}
        self.assertEqual(notices.check_table(table), "")
        self.assertEqual(table, {"resource": 1, "limit": 24})
        self.assertNotIn("warning", notices.TIERS)
        self.assertNotIn("warning", notices.KINDS.values())

    def test_the_roles_default_is_the_tools_default(self):
        """The role's table (the site's setting) and the tool's own default for a config
        written before it are the same hours."""
        import yaml

        path = Path(__file__).resolve().parents[2] / "roles/slurm_usage_report_defaults/defaults/main.yml"
        self.assertEqual(yaml.safe_load(path.read_text())["slurm_usage_report_notice_repeat_hours"],
                         notices.DEFAULT_HOURS)  # fmt: skip


if __name__ == "__main__":
    unittest.main()
