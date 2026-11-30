"""cluster_bot.restyle: the bot's earlier messages take on a later look that changed only
their form, each edit keeping the earlier look in the thread; records and integrations'
messages are never touched (owner 2026-11-30)."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "roles/cluster_tools_lib/files"), str(ROOT / "roles/cluster_bot/files"),
                str(ROOT / "tests/lib")]  # fmt: skip
from cluster_bot import restyle  # noqa: E402
from cluster_tools import cards, rich, slack  # noqa: E402
from fake_slack import FakeChannel  # noqa: E402

# A disk card part as cards.part wrote it before 2026-11-30: the mark before the name.
OLD = ":small_red_triangle: **master:/home**\n`bar` 21T\n- :small_red_triangle: alice: 21T, 한도를 넘었습니다"


class Rules(unittest.TestCase):
    def test_the_mark_before_a_sections_name_goes_a_rows_stays(self):
        text, blocks, applied = restyle.restyled(
            {"text": rich.message(OLD)["text"], "blocks": rich.blocks(OLD)}
        )
        self.assertEqual(applied, ["no mark before a section's name"])
        self.assertEqual(blocks, rich.blocks(OLD.replace(":small_red_triangle: **", "**", 1)))
        self.assertTrue(text.startswith("master:/home"), text)
        self.assertIn(":small_red_triangle: alice", rich.read(blocks), "a row keeps its mark")

    def test_the_disk_card_loses_every_state_mark_other_messages_keep_theirs(self):
        """Owner 2026-11-30: no state mark on the disk report at all."""
        from cluster_tools import disk_report

        card = [cards.title(disk_report.TITLE, "2026-11-29", report=True), *rich.blocks(OLD)]
        text, blocks, applied = restyle.restyled({"text": rich.message(OLD)["text"], "blocks": card})
        self.assertIn("no state mark on the disk card", applied)
        self.assertNotIn("small_red_triangle", str(blocks) + text)
        self.assertIn("- alice: 21T", rich.read(blocks), "the row's text left whole")
        other = [cards.title("GPU 사용 현황", "2026-11-29", report=True), *rich.blocks(OLD)]
        self.assertIn("small_red_triangle", str(restyle.restyled({"text": "x", "blocks": other})[1]))

    def test_todays_look_is_left(self):
        part = cards.part("master:/home", "`bar` 21T")
        self.assertEqual(restyle.restyled({"text": "x", "blocks": part})[2], [])


class Run(unittest.TestCase):
    def setUp(self):
        self.ch, self.said = FakeChannel(), []
        self.ch.places = {"CSTATUS": "status"}

    def run_restyle(self, dry_run):
        return restyle.restyle(self.ch, {"status": "#status"}, self.said.append, dry_run=dry_run)

    def test_the_bots_messages_and_pages_change_records_and_others_stay(self):
        card = self.ch.add(
            "x", "#status", blocks=rich.blocks(OLD), metadata=slack.marked("gpu-day 2026-11-28")
        )
        page = self.ch.add("p", "#status", thread_ts=card, blocks=rich.blocks(OLD),
                           metadata=slack.marked("gpu-day 2026-11-28", 1))  # fmt: skip
        record = self.ch.add("r", "#status", thread_ts=card, blocks=rich.blocks(OLD),
                             metadata={"event_type": slack.RECORD, "event_payload": {"key": "k", "part": 0}})  # fmt: skip
        webhook = self.ch.add("w", "#status", bot=("B9", "A9"), blocks=rich.blocks(OLD))
        self.assertEqual(self.run_restyle(dry_run=True), 2)
        self.assertEqual(self.ch.did("update", "post"), [], "a dry run changes nothing")
        self.assertEqual(self.run_restyle(dry_run=False), 2)
        for ts in (card, page):
            self.assertFalse(rich.read(self.ch.at(ts)["blocks"]).startswith(":small_red_triangle:"))
            self.assertEqual(self.ch.at(ts)["metadata"]["event_type"], slack.KEPT, "its mark kept")
        for ts in (record, webhook):
            self.assertTrue(rich.read(self.ch.at(ts)["blocks"]).startswith(":small_red_triangle:"))
        earlier = [
            m for m in self.ch.thread(card) if slack.recorded(m) and slack.recorded(m).startswith("restyle ")
        ]
        self.assertEqual(len(earlier), 2, "the card's and the page's earlier look, in the thread")
        self.assertIn(
            "까지의 이전 내용", rich.read(earlier[0]["blocks"]).splitlines()[0], "the status channel: Korean"
        )
        self.assertEqual(self.run_restyle(dry_run=False), 0, "nothing left the second time")


if __name__ == "__main__":
    unittest.main()
