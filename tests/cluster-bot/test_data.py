"""cluster_bot.data: a shared data request is checked (form, existing entries, the budget
with what is still downloading), always an administrator's to approve, applied through
the home server's service; each round tells whose download ended once, and an entry
nobody used (its files' last use, the service's "used") gets a notice, then goes after
the grace period unless it is used meanwhile; a failed removal is told once per reason."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_bot/files"))
sys.path.insert(
    0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files")
)  # cluster_tools, which the bot imports
from cluster_bot import data  # noqa: E402
from cluster_bot.requests import Failed, Refused  # noqa: E402

DAY = data.DAY
G = 1 << 30


class Service:
    """The home server's service as the bot sees it."""

    def __init__(self, entries=None, used=0, budget=100 * G):
        self.entries, self.used, self.budget, self.calls, self.broken = entries or {}, used, budget, [], set()
        self.more = {"cleanup": "enforce", "clock_known": True}

    def __call__(self, *words):
        self.calls.append(words)
        if words[0] in self.broken:
            raise Failed("no answer")
        if words[0] == "list":
            return {
                "entries": self.entries,
                "used": self.used,
                "budget": self.budget,
                "kinds": {},
                **self.more,
            }
        if words[0] == "remove":
            self.entries.pop(f"{words[1]}/{words[2]}")
        return {}


def req(**more):
    return {"kind": "data", "user": "alice", "category": "datasets", "name": "coco",
            "url": "https://data.example/coco.tar", "size": 10 * G, "sha256": "", "purpose": "detection", **more}  # fmt: skip


class Feature(unittest.TestCase):
    def test_sizes_are_read_as_people_write_them(self):
        self.assertEqual([data.size_of(t) for t in ("120G", "1.5T", " 800 MiB", "12", "lots")],
                         [120 * G, int(1.5 * (1 << 40)), 800 << 20, 12, None])  # fmt: skip

    def test_a_request_is_checked_and_always_held_for_an_administrator(self):
        service = Service()
        feature = data.DataFeature(service, ["datasets", "models"], "/home/shared")
        self.assertEqual(feature.decide(req())[0], "admin")
        for bad in (req(category="secrets"), req(name="../x"), req(url="http://data.example/a"), req(size=None),
                    req(sha256="abc")):  # fmt: skip
            with self.subTest(bad=bad), self.assertRaises(Refused):
                feature.decide(bad)
        text, info = feature.apply(req())
        self.assertEqual(info["path"], "/home/shared/datasets/coco")
        self.assertEqual(service.calls[-1], ("fetch", "datasets", "coco", "https://data.example/coco.tar", "-",
                                             int(10 * G * data.SLACK), "alice"))  # fmt: skip

    def test_an_existing_entry_or_an_overrun_budget_is_refused(self):
        coming = {"datasets/big": {"state": "fetching", "max_bytes": 60 * G, "requester": "bob"}}
        feature = data.DataFeature(Service(coming, used=30 * G), ["datasets"], "/home/shared")
        with self.assertRaises(Refused) as e:
            feature.decide(req(size=10 * G))  # 30 used + 60 coming + 11 > 100
        self.assertIn("공유 데이터 용량이 부족합니다", str(e.exception))
        feature = data.DataFeature(Service({"datasets/coco": {"state": "done", "requester": "bob"}}),
                                   ["datasets"], "/home/shared")  # fmt: skip
        with self.assertRaises(Refused):
            feature.decide(req())
        failed = data.DataFeature(
            Service({"datasets/coco": {"state": "failed"}}), ["datasets"], "/home/shared"
        )
        self.assertEqual(failed.decide(req())[0], "admin")


class Watch(unittest.TestCase):
    def setUp(self):
        self.said = []
        self.service = Service({"datasets/coco": {"kind": "datasets", "name": "coco", "requester": "alice",
                                                  "state": "fetching", "asked": 0}})  # fmt: skip
        self.feature = data.DataFeature(self.service, ["datasets"], "/home/shared")
        self.seen = {}

    def round(self, now):
        data.watch(
            self.feature,
            self.seen,
            now,
            60,
            14,
            lambda event, key, entry, **more: self.said.append((event, key)),
        )
        out, self.said = self.said, []
        return out

    def test_with_the_switch_false_where_nobody_is_told_the_entry_goes_its_grace_after(self):
        """cluster_removal_requires_notice false on a cluster that tells nobody: no notice
        is sent, none retried, and the removal comes grace_days after the entry was first
        due, said as untold."""
        said, logged = [], []

        def run(now):
            data.watch(self.feature, self.seen, now, 60, 14,
                       lambda event, key, entry, **more: said.append((event, key, more)),
                       log=logged.append, tells=False, requires_notice=False)  # fmt: skip

        run(0)
        self.service.entries["datasets/coco"].update(state="done", ended=DAY, used=DAY)
        run(DAY)
        said.clear()
        run(61 * DAY)
        self.assertEqual(said, [], "no notice")
        self.assertEqual((self.seen["notices"], self.seen["missed"]),
                         ({"datasets/coco": 61 * DAY}, {"datasets/coco": "off"}))  # fmt: skip
        run(62 * DAY)
        self.assertEqual((said, logged), ([], []), "nothing tried again, nothing logged")
        run(75 * DAY)
        self.assertEqual(said, [("removed", "datasets/coco", {"untold": True})])
        self.assertNotIn("datasets/coco", self.service.entries)

    def test_where_nobody_is_told_a_removal_that_waits_never_comes(self):
        """The switch true on a cluster that tells nobody (the deploy refuses it on enforce):
        no notice can reach the requester, so the entry stays, and past its grace the
        administrators hear once that it is kept."""
        said = []

        def run(now):
            data.watch(self.feature, self.seen, now, 60, 14,
                       lambda event, key, entry, **more: said.append((event, key)),
                       log=lambda line: None, tells=False)  # fmt: skip

        run(0)
        self.service.entries["datasets/coco"].update(state="done", ended=DAY, used=DAY)
        run(DAY)
        said.clear()
        run(61 * DAY)
        self.assertEqual(said, [], "no notice")
        run(75 * DAY)
        self.assertEqual(said, [("kept_untold", "datasets/coco")])
        run(200 * DAY)
        self.assertEqual(said, [("kept_untold", "datasets/coco")], "said once")
        self.assertIn("datasets/coco", self.service.entries)

    def test_with_the_switch_false_a_notice_is_tried_once_and_the_removal_comes_anyway(self):
        """cluster_removal_requires_notice false where people are told: the notice is
        tried once, when the entry is first due, and the entry goes grace_days later
        whatever it came to, said as untold when it reached no one."""
        said, tried = [], []

        def say(event, key, entry, **more):
            if event == "notice":
                tried.append(key)
                raise RuntimeError("not linked")
            said.append((event, key, more))

        def run(now):
            data.watch(self.feature, self.seen, now, 60, 14, say, log=lambda line: None,
                       requires_notice=False)  # fmt: skip

        run(0)
        self.service.entries["datasets/coco"].update(state="done", ended=DAY, used=DAY)
        run(DAY)
        said.clear()
        run(61 * DAY)
        run(62 * DAY)
        self.assertEqual(tried, ["datasets/coco"], "tried once")
        run(74 * DAY)
        self.assertIn("datasets/coco", self.service.entries)
        run(75 * DAY)
        self.assertEqual(said, [("removed", "datasets/coco", {"untold": True})])
        self.assertNotIn("datasets/coco", self.service.entries)

    def test_a_removal_waits_for_a_notice_that_reached_its_requester(self):
        """A notice nobody got is tried each round and removes nothing;
        past its grace the administrators hear once that it is kept, and the grace counts
        from the round it reached them."""
        said, reach = [], [False]

        def say(event, key, entry, **more):
            if event == "notice" and not reach[0]:
                raise RuntimeError("not linked")
            said.append((event, key))

        def run(now):
            data.watch(self.feature, self.seen, now, 60, 14, say, log=lambda line: None)

        run(0)
        self.service.entries["datasets/coco"].update(state="done", ended=DAY, used=DAY)
        run(DAY)
        said.clear()
        run(61 * DAY)
        self.assertIn("datasets/coco", self.seen["missed"])
        self.assertNotIn("datasets/coco", self.seen["delivered"])
        run(75 * DAY)
        self.assertEqual(said, [("kept_untold", "datasets/coco")], "past its grace: kept, said once")
        run(76 * DAY)
        self.assertEqual(said, [("kept_untold", "datasets/coco")])
        self.assertIn("datasets/coco", self.service.entries)
        reach[0] = True
        run(80 * DAY)
        self.assertEqual(said[-1], ("notice", "datasets/coco"))
        self.assertEqual(self.seen["delivered"], {"datasets/coco": 80 * DAY})
        run(93 * DAY)
        self.assertIn("datasets/coco", self.service.entries, "its grace counts from the delivery")
        run(94 * DAY)
        self.assertEqual(said[-1], ("removed", "datasets/coco"))
        self.assertNotIn("datasets/coco", self.service.entries)

    def test_an_ended_download_is_told_once_and_the_first_round_only_learns(self):
        done = {
            "kind": "datasets",
            "name": "old",
            "requester": "bob",
            "state": "done",
            "ended": 5 * DAY,
        }
        self.service.entries["datasets/old"] = done
        self.assertEqual(self.round(6 * DAY), [])
        self.service.entries["datasets/coco"].update(state="done", ended=7 * DAY)
        self.assertEqual(self.round(7 * DAY), [("done", "datasets/coco")])
        self.assertEqual(self.round(8 * DAY), [])

    def test_unused_entries_get_a_notice_then_go_unless_used_meanwhile(self):
        self.round(0)
        self.service.entries["datasets/coco"].update(state="done", ended=DAY, used=DAY)
        self.round(DAY)
        self.assertEqual(self.round(60 * DAY), [], "not 60 days since its last use")
        self.assertEqual(self.round(61 * DAY), [("notice", "datasets/coco")])
        self.assertEqual(self.round(62 * DAY), [], "one notice")
        # Someone reads it: its access time ends the notice.
        self.service.entries["datasets/coco"]["used"] = 65 * DAY
        self.assertEqual(self.round(70 * DAY), [])
        self.assertEqual(self.seen["notices"], {})
        self.assertEqual(self.round(125 * DAY), [("notice", "datasets/coco")])
        self.service.broken.add("remove")
        self.assertEqual(self.round(139 * DAY), [("failed_removal", "datasets/coco")])
        self.assertEqual(self.round(139 * DAY + 600), [], "the same reason is told once, the round retries")
        self.assertIn(("remove", "datasets", "coco"), self.service.calls[-1:])
        self.service.broken.clear()
        self.assertEqual(self.round(140 * DAY), [("removed", "datasets/coco")])
        self.assertNotIn("datasets/coco", self.service.entries)
        self.assertEqual(self.round(141 * DAY), [])
        self.assertEqual((self.seen["told"], self.seen["notices"], self.seen["failed"]), ({}, {}, {}))

    def test_an_entry_without_a_reading_counts_from_its_arrival(self):
        self.round(0)
        self.service.entries["datasets/coco"].update(state="done", ended=10 * DAY)
        self.assertEqual(self.round(69 * DAY), [("done", "datasets/coco")])
        self.assertEqual(self.round(71 * DAY), [("notice", "datasets/coco")])

    def test_on_report_nobody_is_told_and_nothing_is_removed(self):
        """cluster_tools.enforcement: the service's listing says the mode; on report the
        requester is told nothing (a DM only of what is done), the
        administrators are told once grace_days after the entry was first due, and no
        removal is asked for; on enforce the entry gets a notice of a removal first."""
        self.service.more = {"cleanup": "report", "clock_known": True}
        self.round(0)
        self.service.entries["datasets/coco"].update(state="done", ended=DAY, used=DAY)
        self.round(DAY)
        self.assertEqual(self.round(61 * DAY), [], "no notice on report")
        self.assertEqual(self.round(75 * DAY), [("would_remove", "datasets/coco")])
        self.assertEqual(self.round(76 * DAY), [], "told once")
        self.assertNotIn(("remove", "datasets", "coco"), self.service.calls)
        self.assertIn("datasets/coco", self.service.entries)
        self.service.more = {"cleanup": "enforce", "clock_known": True}
        self.assertEqual(self.round(77 * DAY), [("notice", "datasets/coco")], "a notice of a removal first")
        self.assertEqual(self.round(90 * DAY), [])
        self.assertEqual(self.round(91 * DAY), [("removed", "datasets/coco")])

    def test_an_unknown_clock_sends_no_notice_and_removes_nothing(self):
        self.service.more = {"cleanup": "enforce", "clock_known": False}
        self.round(0)
        self.service.entries["datasets/coco"].update(state="done", ended=DAY, used=DAY)
        self.round(DAY)
        self.assertEqual(self.round(61 * DAY), [])
        self.assertEqual(self.round(200 * DAY), [])
        self.assertIn("datasets/coco", self.service.entries)

    def test_a_cleanup_paused_tells_again_before_it_removes(self):
        """A notice stands only while every round since judged on enforce: off, report
        or the clock unknown in between, the cleanup turned back on sends a fresh notice
        and removes only its grace after that one."""
        for pause in ({"cleanup": "off"}, {"cleanup": "report"}, {"clock_known": False}):
            with self.subTest(pause=pause):
                self.setUp()
                self.round(0)
                self.service.entries["datasets/coco"].update(state="done", ended=DAY, used=DAY)
                self.round(DAY)
                self.assertEqual(self.round(61 * DAY), [("notice", "datasets/coco")])
                self.service.more = {"cleanup": "enforce", "clock_known": True, **pause}
                for day in range(62, 120):
                    self.round(day * DAY)
                self.service.more = {"cleanup": "enforce", "clock_known": True}
                self.assertEqual(self.round(120 * DAY), [("notice", "datasets/coco")], "told again first")
                self.assertEqual(self.round(133 * DAY), [], "its grace counts from the new notice")
                self.assertIn("datasets/coco", self.service.entries)
                self.assertEqual(self.round(134 * DAY), [("removed", "datasets/coco")])

    def test_a_notice_that_fails_in_any_way_never_stops_a_removal(self):
        """A message that cannot even be built is a notice tried and missed, like one Slack
        refused: the round goes on to the removals that are due."""
        self.service.entries.update({
            name: {"kind": "datasets", "name": name[9:], "requester": "x", "state": "done", "ended": 1, "used": 1}
            for name in ("datasets/a", "datasets/b")
        })  # fmt: skip
        self.seen = {"told": {"datasets/a": 1, "datasets/b": 1}, "notices": {"datasets/b": 61 * DAY},
                     "delivered": {"datasets/b": 61 * DAY}}  # fmt: skip

        def say(event, key, entry, **more):
            if event == "notice":
                raise KeyError("blocks")
            self.said.append((event, key))

        logged = []
        data.watch(self.feature, self.seen, 75 * DAY, 60, 14, say, log=logged.append)
        self.assertEqual(self.said, [("removed", "datasets/b")])
        self.assertNotIn("datasets/b", self.service.entries)
        self.assertIn("datasets/a", self.seen["missed"], "a's notice tried, to be tried again")
        self.assertEqual(len(logged), 1)

    def test_an_unreadable_service_changes_nothing(self):
        self.service.broken.add("list")
        with self.assertRaises(Failed):
            self.round(0)
        self.assertEqual(self.seen, {})


if __name__ == "__main__":
    unittest.main()
