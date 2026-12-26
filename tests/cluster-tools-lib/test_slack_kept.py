"""cluster_tools.slack.keep: a message the bot keeps up to date stands once in its channel,
whatever happened to the record of it (lost, from before a restart, from before the
mark), and its thread holds every page of the full text, edited in place, the extra
pages deleted. A record appended under it (append()) is never edited or deleted.
pages() splits blocks within Slack's limits and cuts nothing."""

import sys
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "tests/lib"))
from cluster_tools import rich, slack  # noqa: E402
from fake_slack import FakeChannel  # noqa: E402


def card(n):
    return f"{n} items", rich.blocks(f"**{n} items**")


def thread(lines):
    return slack.pages("all items", rich.blocks("\n".join(lines)))


class Keep(unittest.TestCase):
    def setUp(self):
        self.slack, self.said = FakeChannel(), []

    def keep(self, n, lines=(), record=None, **kw):
        return slack.keep(self.slack, "#admin", "items", card(n), thread(lines) if lines else [], record,
                          log=self.said.append, **kw)  # fmt: skip

    def test_posted_once_then_edited_and_left_when_unchanged(self):
        record = self.keep(1, pin=True)
        record = self.keep(2, record=record)
        record = self.keep(2, record=record)
        self.assertEqual([m["text"] for m in self.slack.posts()], ["2 items"])
        self.assertEqual(self.slack.did("update"), [("update", "2 items")], "no edit that changes nothing")
        self.assertEqual(self.slack.pins, {record["ts"]})
        self.assertEqual(self.slack.at(record["ts"])["metadata"]["event_type"], slack.KEPT)

    def test_the_message_itself_says_what_it_lacks(self):
        """Any host that posts next finds it (usage_report.complete), and none once it is whole."""
        record = self.keep(1, about={"lacks": ["srv2"], "at": 7})
        cid = record["channel"]
        self.assertEqual(slack.lacking(self.slack, cid, 0), [("items", ["srv2"], float(record["ts"]))])
        self.assertEqual(slack.kept_about(self.slack.at(record["ts"])), {"lacks": ["srv2"], "at": 7})
        self.keep(2, record=record, about={"lacks": [], "at": 8})
        self.assertEqual(slack.lacking(self.slack, cid, 0), [])

    def test_a_lost_record_finds_the_message_and_posts_no_second(self):
        """2026-11-26: two copies of the ban list in the admin channel."""
        first = self.keep(1, pin=True)
        self.slack.__dict__.pop("_kept_scanned")  # a restart
        again = self.keep(2, record=None, pin=True)
        self.assertEqual(len(self.slack.posts()), 1)
        self.assertEqual(again["ts"], first["ts"])
        self.assertEqual(self.slack.posts()[0]["text"], "2 items")

    def test_second_copies_are_deleted_with_their_replies(self):
        mark = slack.marked("items")
        old = self.slack.add("1 items", metadata=mark)
        self.slack.add("page", thread_ts=old, metadata=slack.marked("items", 1))
        newer = self.slack.add("1 items", metadata=mark)
        other = self.slack.add("1 items", metadata=mark, bot=("B9", "A9"))  # another app's: left
        person = self.slack.add("hello", bot=("", ""))
        record = self.keep(3)
        self.assertEqual(record["ts"], newer, "the newest is kept when none is recorded")
        self.assertEqual([m["ts"] for m in self.slack.posts()], [newer, other, person])
        self.assertEqual(self.slack.thread(old), [], "its page went with it")
        self.assertIn("deleted a second copy", " ".join(self.said))

    def test_the_recorded_copy_is_the_one_kept(self):
        mark = slack.marked("items")
        recorded = self.slack.add("1 items", metadata=mark)
        self.slack.add("1 items", metadata=mark)
        record = self.keep(1, record={"channel": "CADMIN", "ts": recorded})
        self.assertEqual(record["ts"], recorded)
        self.assertEqual([m["ts"] for m in self.slack.posts()], [recorded])

    def test_an_unmarked_copy_from_before_is_taken_over(self):
        old = self.slack.add("1 items")
        record = self.keep(1, legacy=lambda m: m["text"].endswith("items"), pin=True)
        self.assertEqual(record["ts"], old)
        self.assertEqual(self.slack.at(old)["metadata"], slack.marked("items"), "marked from now on")
        self.assertEqual(self.slack.pins, {old})

    def test_the_thread_holds_every_line_and_follows_the_text(self):
        many = [f"line {i:04d} " + "x" * 60 for i in range(600)]
        record = self.keep(600, many)
        replies = self.slack.thread(record["ts"])
        self.assertGreater(len(replies), 1, "a long list takes several replies")
        shown = "\n".join(rich.read(r["blocks"]) for r in replies)
        self.assertTrue(all(line in shown for line in many), "every line, nothing cut")
        for r in replies:
            self.assertLessEqual(len(r["blocks"]), slack.MAX_BLOCKS)
            self.assertLessEqual(len(rich.read(r["blocks"])), slack.MAX_PAGE)
        record = self.keep(2, many[:2], record=record)
        replies2 = self.slack.thread(record["ts"])
        self.assertEqual([r["ts"] for r in replies2], [replies[0]["ts"]], "edited in place, the rest deleted")
        self.assertEqual(rich.read(replies2[0]["blocks"]), "\n".join(many[:2]))
        self.keep(2, many[:2], record=record)
        self.assertEqual(len(self.slack.did("update")), 2, "an unchanged page is not edited")

    def test_a_message_deleted_by_hand_is_posted_again(self):
        record = self.keep(1)
        self.slack.messages.clear()
        record2 = self.keep(1, record=record)
        self.assertEqual(len(self.slack.posts()), 1)
        self.assertNotEqual(record2["ts"], record["ts"])

    def test_without_the_history_scopes_the_record_alone_keeps_it(self):
        self.slack.no_history = True
        record = self.keep(1, ["a", "b"])
        record = self.keep(2, ["a", "b", "c"], record=record)
        self.assertEqual(len(self.slack.posts()), 1)
        self.assertEqual(len(self.slack.thread(record["ts"])), 1)
        self.assertIn("Import the app manifest", self.said[0])

    def test_records_are_never_edited_or_deleted_whatever_happens_to_the_message(self):
        """An edit never takes a record away. keep() edits and deletes its
        own pages only: a record appended under the message (append()) or a day log's entry
        stays when the pages shrink, when a second copy goes, and when the message must be
        posted again."""
        record = self.keep(1, ["a", "b"])
        [stamped] = slack.append(
            self.slack, record["channel"], record["ts"], [("at 01:00", [])], "items 01:00"
        )
        self.assertEqual(self.slack.at(stamped)["metadata"],
                         {"event_type": slack.RECORD, "event_payload": {"key": "items 01:00", "part": 0}})  # fmt: skip
        logged = self.slack.add("an entry", thread_ts=record["ts"], metadata={"event_type": "x_logged"})
        record = self.keep(2, record=record)  # its pages gone: the records stay
        self.assertEqual([m["ts"] for m in self.slack.thread(record["ts"])], [stamped, logged])
        self.assertEqual(self.slack.at(stamped)["text"], "at 01:00", "never edited")
        # A second copy goes, its records stay under the deleted parent.
        mark = slack.marked("items")
        copy = self.slack.add("2 items", metadata=mark)
        kept_record = self.slack.add("at 02:00", thread_ts=copy, metadata={"event_type": slack.RECORD})
        page = self.slack.add("page", thread_ts=copy, metadata=slack.marked("items", 1))
        del self.slack._kept_scanned  # a new process reads the channel again
        slack.keep(self.slack, "#admin", "items", card(2), None, {"channel": "CADMIN", "ts": record["ts"]},
                   log=self.said.append)  # fmt: skip
        self.assertNotIn(copy, [m["ts"] for m in self.slack.posts()])
        self.assertIn(kept_record, [m["ts"] for m in self.slack.messages])
        self.assertNotIn(page, [m["ts"] for m in self.slack.messages])

    def test_none_leaves_the_replies_alone(self):
        record = self.keep(1, ["a"])
        [page] = [m["ts"] for m in self.slack.thread(record["ts"])]
        slack.keep(self.slack, "#admin", "items", card(2), None, record, log=self.said.append)
        self.assertEqual([m["ts"] for m in self.slack.thread(record["ts"])], [page])
        self.assertEqual(self.slack.at(record["ts"])["text"], "2 items")


class Revise(unittest.TestCase):
    def test_the_body_is_the_latest_and_the_thread_every_earlier_version(self):
        """A message edited in place keeps what it said in its thread."""
        ch = FakeChannel()
        ts = ch.add("first", blocks=rich.blocks("**first**"))
        slack.revise(ch, "CADMIN", ts, "second", rich.blocks("second"), key="n1")
        slack.revise(ch, "CADMIN", ts, "third", rich.blocks("third"), key="n1")
        self.assertEqual(ch.at(ts)["text"], "third")
        shown = [rich.read(r["blocks"]) for r in ch.thread(ts)]
        labels, bodies = shown[0::2], shown[1::2]
        self.assertEqual(bodies, ["first", "second"], "oldest first, each whole, a reply of its own")
        self.assertTrue(
            all(label.startswith("Earlier version, until ") for label in labels), "the admin channel: English"
        )
        self.assertTrue(all(slack.recorded(r).startswith("n1 ") for r in ch.thread(ts)))

    def test_an_edit_tried_again_records_its_earlier_version_once(self):
        ch = FakeChannel()
        ts = ch.add("first")
        with mock.patch.object(
            ch, "update", side_effect=slack.Error("Slack chat.update failed: ratelimited")
        ):
            with self.assertRaises(slack.Error):
                slack.revise(ch, "CADMIN", ts, "second", key="n1")
        slack.revise(ch, "CADMIN", ts, "second", key="n1")
        self.assertEqual(len(ch.thread(ts)), 2, "the same version, recorded once (its label and its copy)")
        self.assertEqual(ch.at(ts)["text"], "second")


class PinNewest(unittest.TestCase):
    KINDS = {"gpu-day": True, "gpu-week": True, "gpu-month": True}

    def setUp(self):
        self.ch, self.said = FakeChannel(), []

    def post(self, key, pinned=False, **more):
        ts = self.ch.add(key, metadata=slack.marked(key), **more)
        self.ch.pins |= {ts} if pinned else set()
        return ts

    def pin(self, kinds=KINDS, titles=None):
        slack.pin_newest(self.ch, "CADMIN", kinds, 0, titles, self.said.append)

    def test_the_newest_of_each_kind_is_pinned_and_no_other_of_it(self):
        self.post("gpu-day 2026-11-28", pinned=True)
        self.post("gpu-week 2026-11-23")
        foreign = self.post("gpu-day 2026-11-28", pinned=True, bot=("B9", "A9"))
        other = self.post("disk-day 2026-11-29", pinned=True)
        week = self.post("gpu-week 2026-11-30")
        day = self.post("gpu-day 2026-11-30")
        self.pin()
        self.assertEqual(
            self.ch.pins, {day, week, foreign, other}, "no monthly one yet, and none is no fault"
        )
        self.assertEqual([ts for _, ts in self.ch.did("pins.add")], [week, day], "the day's on top")
        done = len(self.ch.log)
        self.pin()
        self.assertEqual(len(self.ch.log), done, "again: nothing changes")

    def test_a_day_drawn_again_later_takes_no_pin(self):
        today = self.post("gpu-day 2026-11-30", pinned=True)
        self.post("gpu-day 2026-11-20")
        self.pin()
        self.assertEqual(self.ch.pins, {today})

    def test_a_report_posted_before_its_kind_was_kept_is_taken_for_it_once(self):
        """Last Monday's weekly report had no key: its pin would have waited a week."""
        head = [
            {"type": "header", "text": {"type": "plain_text", "text": ":bar_chart: Weekly use  2026-11-23"}}
        ]
        self.ch.add("older", blocks=head)
        week = self.ch.add("Weekly use", blocks=[*head, *rich.blocks("figures")])
        titles = {"gpu-week": ("Weekly GPU use", "Weekly use"), "gpu-month": ("Monthly use",)}
        self.pin()
        self.assertEqual(self.ch.pins, set(), "no title, nothing taken")
        self.pin(titles=titles)
        self.assertEqual(self.ch.pins, {week})
        held = self.ch.at(week)
        self.assertEqual(slack.family(slack.key_of(held)), "gpu-week")
        self.assertEqual((held["text"], rich.read(held["blocks"])),
                         ("Weekly use", ":bar_chart: Weekly use  2026-11-23\nfigures"))  # fmt: skip
        done = len(self.ch.log)
        self.pin(titles=titles)
        self.assertEqual(len(self.ch.log), done, "known by its key from then on")

    def test_a_channel_that_cannot_be_read_fails_no_report(self):
        self.ch.no_history = True
        self.pin()
        self.assertIn("missing_scope", self.said[0])

    def test_a_pin_taken_off_comes_back_and_a_kind_that_is_off_has_none(self):
        day, week = self.post("gpu-day 2026-11-30"), self.post("gpu-week 2026-11-30", pinned=True)
        self.pin()
        self.ch.pins.discard(day)
        self.pin({**self.KINDS, "gpu-week": False})
        self.assertEqual(self.ch.pins, {day})
        self.assertNotIn(week, self.ch.pins)

    def test_a_persons_pin_stays_and_a_failed_one_stops_no_other(self):
        theirs = self.post("gpu-day 2026-11-29", pinned=True, pinned_info={"pinned_by": "UALICE"})
        ours = self.post("gpu-day 2026-11-28", pinned=True, pinned_info={"pinned_by": self.ch.USER})
        day, month = self.post("gpu-day 2026-11-30"), self.post("gpu-month 2026-11")
        call = self.ch.call

        def failing(method, **p):
            if p.get("timestamp") == month:
                raise slack.Error("Slack pins.add failed: ratelimited")
            return call(method, **p)

        with mock.patch.object(self.ch, "call", failing):
            self.pin()
        self.assertEqual(self.ch.pins, {theirs, day})
        self.assertNotIn(ours, self.ch.pins)
        self.assertEqual(self.said, ["gpu-month: its pin was not moved: Slack pins.add failed: ratelimited"])


class PinOnly(unittest.TestCase):
    def test_todays_report_pinned_the_earlier_ones_of_its_family_not(self):
        """The status channel's pins show today's GPU and disk reports."""
        ch = FakeChannel()
        old = ch.add("disk", metadata=slack.marked("disk-day 2026-11-29"))
        gpu = ch.add("gpu", metadata=slack.marked("gpu-day 2026-11-29"))
        foreign = ch.add("disk", bot=("B9", "A9"), metadata=slack.marked("disk-day 2026-11-28"))
        ch.pins |= {old, gpu, foreign}
        new = ch.add("disk", metadata=slack.marked("disk-day 2026-11-30"))
        slack.pin_only(ch, "CADMIN", new, "disk-day", 0)
        self.assertEqual(ch.pins, {new, gpu, foreign}, "only the bot's earlier disk report unpinned")
        slack.pin_only(ch, "CADMIN", new, "disk-day", 0)
        self.assertEqual(ch.pins, {new, gpu, foreign}, "again: nothing changes")


class Pages(unittest.TestCase):
    def test_nothing_is_cut_and_each_page_fits(self):
        blocks = rich.blocks("\n".join("y" * 100 for _ in range(1000)))
        out = slack.pages("title", blocks)
        self.assertEqual(sum(len(p[1]) for p in out), len(blocks))
        self.assertEqual(out[0][0], f"title (1/{len(out)})")
        self.assertEqual(slack.pages("title", blocks[:1]), [("title", blocks[:1])])


if __name__ == "__main__":
    unittest.main()
