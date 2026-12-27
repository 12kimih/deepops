"""cluster_tools.quota_increase: who gets a temporary larger limit, when it starts and ends."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import config, quota_increase as di  # noqa: E402
from cluster_tools import disk_quota as dq  # noqa: E402

T = 1024**4
DAY = 86400
NOW = 1_800_000_000
RULE = {"factor": 1.5, "places": 2, "guaranteed_days": 30, "max_days": 90, "notice_days": 3, "fill": 0.8}


def disk(used, people=None, size=100, limit=10):
    """A filesystem of SIZE TiB, USED of it in use; PEOPLE {user: TiB used}."""
    people = people or {}
    names = {*people, "ann", "bob", "cho", "dan"}
    return {
        "size": size * T, "used": used * T, "people": {u: int(v * T) for u, v in people.items()},
        "limits": {u: limit * T for u in names},
    }  # fmt: skip


class Rounds(unittest.TestCase):
    def setUp(self):
        self.doc = di.empty()

    def ask(self, user, day=0):
        di.ask(self.doc, user, "a dataset", NOW + day * DAY, disk(0, {user: 0}))

    def round(self, day, d):
        """The kinds of the events of a round on DAY: [(kind, user)]."""
        before = len(self.doc["events"])
        di.advance(self.doc, NOW + day * DAY, RULE, d)
        return [(e["kind"], e["user"]) for e in self.doc["events"][before:]]

    def held(self, day):
        return sorted(di.held(self.doc, NOW + day * DAY))

    def test_a_request_with_room_starts_at_once_and_ends_after_its_days(self):
        self.ask("ann")
        self.assertEqual(self.round(0, disk(20)), [(di.STARTED, "ann")])
        self.assertEqual(di.held(self.doc, NOW), {"ann": {"bytes": 5 * T, "ends": 0}})
        self.assertEqual(self.round(86, disk(20)), [])
        self.assertEqual(self.round(87, disk(20)), [(di.ENDING, "ann")])
        self.assertEqual(self.held(89), ["ann"])
        self.assertEqual(self.round(90, disk(20)), [(di.ENDED, "ann")])
        self.assertEqual(self.held(90), [])

    def test_it_is_a_share_of_the_persons_own_limit_when_it_starts(self):
        self.ask("ann")
        self.round(0, disk(20, limit=16))
        self.assertEqual(di.held(self.doc, NOW), {"ann": {"bytes": 8 * T, "ends": 0}})
        self.round(1, disk(20))
        self.assertEqual(di.held(self.doc, NOW + DAY)["ann"]["bytes"], 8 * T, "what was given stays")

    def test_someone_without_a_limit_has_none_to_raise(self):
        for none in ({}, {"ann": 0}):
            with self.subTest(limits=none), self.assertRaisesRegex(di.Refused, di.NO_LIMIT):
                di.ask(self.doc, "ann", "a dataset", NOW, {**disk(20), "limits": none})
        self.ask("ann")
        self.round(0, disk(20))
        self.round(1, disk(20, limit=0))
        self.assertEqual(self.held(1), [], "the limit was lifted while it was raised")

    def test_a_limit_changed_meanwhile_is_the_one_it_returns_to(self):
        """The increase holds what it adds, never the limit it was added to."""
        self.ask("ann")
        self.round(0, disk(20))
        self.assertEqual(di.listing(self.doc, NOW, RULE, disk(20, limit=12))["running"][0]["limit"], 12 * T)
        self.assertNotIn("limit", self.doc["increases"][0])

    def test_one_a_person_and_a_reason(self):
        self.ask("ann")
        with self.assertRaises(di.Refused):
            self.ask("ann")
        with self.assertRaises(di.Refused):
            di.ask(self.doc, "bob", "  ", NOW, disk(0))

    def test_it_starts_only_while_all_that_may_be_written_fits(self):
        # 63 used and 15 allowed of which 12.7 used: 2.3 more, and ann's own 15.
        self.ask("ann")
        self.assertEqual(self.round(0, disk(63, {"ann": 12.7})), [(di.STARTED, "ann")])
        self.ask("bob")
        self.assertEqual(self.round(0, disk(63, {"ann": 12.7})), [(di.WAITING, "bob")])
        self.assertEqual(self.round(1, disk(63, {"ann": 12.7})), [], "told once that it waits")
        self.assertEqual(self.round(2, disk(63, {"ann": 14.5})), [(di.STARTED, "bob")])

    def test_nobody_passes_the_first_who_waits(self):
        self.ask("ann", 0)
        self.ask("bob", 1)
        d = disk(74, {"bob": 14.9})  # bob's little would fit, ann's 15 does not
        self.assertEqual(self.round(1, d), [(di.WAITING, "ann")])

    def test_the_fewest_days_of_the_last_year_go_first(self):
        self.ask("ann")
        self.round(0, disk(20))
        di.give_back(self.doc, "ann", NOW + 10 * DAY)
        self.ask("ann", 20)
        self.ask("bob", 21)
        self.assertEqual([r["user"] for r in di.waiting(self.doc, NOW + 22 * DAY)], ["bob", "ann"])

    def test_places_full_the_lowest_past_its_days_hands_over(self):
        self.ask("ann", 0)
        self.round(0, disk(20))
        self.ask("bob", 5)
        self.round(5, disk(20))
        self.ask("cho", 10)
        self.assertEqual(self.round(10, disk(20)), [(di.WAITING, "cho")], "nobody is past the days yet")
        self.assertEqual(self.round(29, disk(20)), [])
        self.assertEqual(self.round(30, disk(20)), [(di.ENDING, "ann")])
        self.assertEqual(self.round(31, disk(20)), [], "one gives way for one who waits")
        self.assertEqual(self.held(32), ["ann", "bob"])
        self.assertEqual(self.round(33, disk(20)), [(di.ENDED, "ann"), (di.STARTED, "cho")])

    def test_a_handover_that_would_not_help_is_not_asked(self):
        self.ask("ann", 0)
        self.ask("bob", 0)
        self.round(0, disk(20))
        self.ask("cho", 31)
        self.assertEqual(self.round(31, disk(70)), [(di.WAITING, "cho")])

    def test_a_full_filesystem_takes_back_only_what_brings_it_under(self):
        self.ask("ann", 0)
        self.round(0, disk(20))
        self.ask("bob", 2)
        self.round(2, disk(20))
        full = disk(81, {"ann": 14, "bob": 15})
        self.assertEqual(self.round(20, full), [], "both are guaranteed their days")
        self.assertEqual(self.round(40, full), [(di.ENDING, "ann")])
        self.assertEqual(self.round(41.1, full), [], "ann's 4 are on their way")

    def test_who_is_within_their_own_limit_frees_nothing(self):
        self.ask("ann", 0)
        self.ask("bob", 0)
        self.round(0, disk(20))
        self.assertEqual(self.round(40, disk(81, {"ann": 9, "bob": 12})), [(di.ENDING, "bob")])

    def test_events_stay_until_told(self):
        self.ask("ann")
        self.round(0, disk(20))
        ids = [e["id"] for e in self.doc["events"]]
        di.told(self.doc, ids)
        self.assertEqual(self.doc["events"], [])

    def test_who_left_the_roster_gives_the_place_back(self):
        self.ask("eve")
        d = {**disk(20), "limits": {**disk(20)["limits"], "eve": 10 * T}}
        self.assertEqual(self.round(0, d), [(di.STARTED, "eve")])
        self.assertEqual(self.round(1, disk(20)), [])
        self.assertEqual((self.held(1), di.running(self.doc)), ([], []))

    def test_a_withdrawn_request_is_gone(self):
        self.ask("ann")
        di.give_back(self.doc, "ann", NOW)
        self.assertEqual(self.doc["increases"], [])
        with self.assertRaises(di.Refused):
            di.give_back(self.doc, "ann", NOW)


class Quota(unittest.TestCase):
    """The quota tool's part: the limits it sets and the bot's requests."""

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.settings = {
            "filesystem": "/home",
            "state": os.path.join(scratch.name, "increases.json"),
            "rule": RULE,
        }
        self.cfg = {
            "filesystems": {"/home": {"ann": {"block_hard": "10T"}, "bob": {"block_hard": "10T"}}},
            "warn_fraction": 0.9, "inodes_per_tib": 1000, "increase": self.settings,
        }  # fmt: skip

    def test_the_limit_grows_by_the_increase_and_the_files_with_it(self):
        di.serve(self.settings, "ask ann 'a dataset'", NOW, lambda: disk(20))
        cfg = dq.with_increases(self.cfg, NOW)
        want = dq.wanted(cfg["filesystems"]["/home"], cfg, NOW)
        self.assertEqual(want["ann"][1::2], (15 * 1024**3, 15000))
        self.assertEqual(want["bob"][1::2], (10 * 1024**3, 10000))
        self.assertNotIn("increase", self.cfg["filesystems"]["/home"]["ann"], "the config is left as read")

    def test_the_bot_asks_lists_and_gives_back(self):
        said = di.serve(self.settings, "ask ann 'a big dataset'", NOW, lambda: disk(20))
        self.assertEqual([(r["user"], r["reason"]) for r in said["running"]], [("ann", "a big dataset")])
        self.assertEqual([e["kind"] for e in said["events"]], [di.STARTED])
        said = di.serve(self.settings, f"told {said['events'][0]['id']}", NOW, lambda: disk(20))
        self.assertEqual(said["events"], [])
        self.assertEqual(di.serve(self.settings, "back ann", NOW + 9, lambda: disk(20))["running"], [])
        self.assertEqual(
            len(json.loads(Path(self.settings["state"]).read_text())["increases"]), 1, "it counts"
        )

    def test_a_rule_no_round_can_follow_is_refused(self):
        def refused(**changed):
            with self.assertRaises(config.ConfigError):
                di.check(
                    {**self.settings, "rule": {**RULE, **changed}}, dq.INCREASE_KEYS, {"/home": {}}, "c.json"
                )

        di.check(self.settings, dq.INCREASE_KEYS, {"/home": {}}, "c.json")
        refused(fill=80)
        refused(max_days=20)
        refused(places=0)
        refused(extra=1)
        with self.assertRaises(config.ConfigError):
            di.check(self.settings, dq.INCREASE_KEYS, {"/": {}}, "c.json")


if __name__ == "__main__":
    unittest.main()
