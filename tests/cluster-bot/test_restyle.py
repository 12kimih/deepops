"""cluster_bot.restyle: the owner's restyle of the bot's earlier messages, by a rule made up
here (the code's own list is empty but while a change of the look is under way): every message
of the bot's in every channel and thread takes it once, in place, its mark kept, and nobody
else's is touched."""

import contextlib
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "roles/cluster_tools_lib/files"), str(ROOT / "roles/cluster_bot/files"),
                str(ROOT / "tests/lib")]  # fmt: skip
from cluster_bot import restyle  # noqa: E402
from cluster_tools import alert_notices, cards, rich, slack  # noqa: E402
from fake_slack import FakeChannel, stored  # noqa: E402

RULE = restyle.Rule(
    "GPU jobs in English",
    "2026-12-24",
    lambda m: restyle.reworded(m, lambda text: re.sub(r"GPU 잡 (\d+)개", r"\1 GPU jobs", text)),
)
OLD = "**현황**\n- `a` GPU 잡 3개"


class Rules(unittest.TestCase):
    def test_no_rule_is_left_after_its_run(self):
        self.assertEqual(restyle.RULES, ())

    def test_a_rule_of_words_reaches_every_place_a_message_speaks(self):
        """The header, the fallback, rich text whatever its styles, a note, a fact and an
        alert's attachment."""
        note = {"type": "context", "elements": [{"type": "mrkdwn", "text": "GPU 잡 4개"}]}
        old = {
            "text": "GPU 잡 1개", "attachments": [{"title": "GPU 잡 6개", "color": "GPU 잡 7개"}],
            "blocks": [rich.header("GPU 잡 2개"), *rich.blocks(OLD), note, cards.facts([("jobs", "GPU 잡 5개", "")])],
        }  # fmt: skip
        new, applied = restyle.restyled(old, (RULE,))
        self.assertEqual(applied, [RULE.name])
        self.assertEqual((new["text"], new["blocks"][0]["text"]["text"]), ("1 GPU jobs", "2 GPU jobs"))
        self.assertEqual(new["blocks"][1:2], rich.blocks("**현황**\n- `a` 3 GPU jobs"))
        self.assertEqual(new["blocks"][2]["elements"][0]["text"], "4 GPU jobs")
        self.assertEqual(new["blocks"][3], cards.facts([("jobs", "5 GPU jobs", "")]))
        self.assertEqual(new["attachments"], [{"title": "6 GPU jobs", "color": "GPU 잡 7개"}])
        self.assertEqual(restyle.restyled(new, (RULE,))[1], [], "once")

    def test_todays_look_as_slack_holds_it_takes_no_rule(self):
        """Slack stores a block with ids of its own and splits rich text its own way: what a
        rule leaves alone is not edited for that."""
        kept = {"text": "x", "blocks": stored(rich.blocks("**현황**\n- `a` 3 GPU jobs"), "s")}
        self.assertEqual(restyle.restyled(kept, (RULE,))[1], [])

    def test_the_pinned_list_of_open_alerts_is_its_services(self):
        pinned = {"text": "GPU 잡 1개", "metadata": slack.marked(alert_notices.OPEN_KEY)}
        self.assertEqual(restyle.restyled(pinned, (RULE,))[1], [])


class Markdown(unittest.TestCase):
    def test_every_card_the_code_writes_reads_back_as_itself(self):
        """A rule changes words in the Markdown a message was written in: rich.markdown must be
        rich.blocks' exact inverse."""
        for text in (OLD, "**12:00** GPU 1/8\n- `1_2` a*b_c 2:30 [d](https://d/)",
                     "```\nUSER  GPU\na     1\n```\n> 인용\n  - 하위"):  # fmt: skip
            for b in rich.blocks(text):
                self.assertEqual(rich.blocks(rich.markdown(b)), [b], text)


class Run(unittest.TestCase):
    def setUp(self):
        self.ch, self.said = FakeChannel(), []
        self.ch.places = {"CSTATUS": "status"}
        self.enterContext(mock.patch.object(restyle, "RULES", (RULE,)))

    def run_restyle(self, dry_run):
        return restyle.restyle(self.ch, {"status": "#status", "again": "#status"}, self.said.append,
                               dry_run=dry_run, pause=lambda s: None)  # fmt: skip

    def old(self, ts):
        return "GPU 잡" in rich.read(self.ch.at(ts)["blocks"])

    def test_every_message_of_the_bots_in_every_thread_takes_todays_look(self):
        """A record too, its mark kept, under a deleted message as well; an integration's
        message is counted, never tried."""
        blocks = rich.blocks(OLD)
        card = self.ch.add("x", "#status", blocks=blocks, metadata=slack.marked("gpu-day 2026-11-28"))
        page = self.ch.add("p", "#status", thread_ts=card, blocks=blocks,
                           metadata=slack.marked("gpu-day 2026-11-28", 1))  # fmt: skip
        mark = {"event_type": slack.RECORD, "event_payload": {"key": "gpu-day 2026-11-28 12:00", "part": 0}}
        record = self.ch.add("r", "#status", thread_ts=card, blocks=blocks, metadata=mark)
        gone = self.ch.add("g", "#status", blocks=blocks)
        orphan = self.ch.add("o", "#status", thread_ts=gone, blocks=blocks, metadata=mark)
        self.ch.messages = [m for m in self.ch.messages if m["ts"] != gone]  # deleted, its thread stands
        webhook = self.ch.add("w", "#status", bot=("B9", "A9"), blocks=blocks)
        self.assertEqual(self.run_restyle(dry_run=True), 4)
        self.assertEqual(self.ch.did("update", "post", "chat.delete"), [], "a dry run changes nothing")
        self.assertEqual(self.run_restyle(dry_run=False), 4)
        for ts in (card, page, record, orphan):
            self.assertFalse(self.old(ts), ts)
        self.assertEqual(self.ch.at(card)["metadata"]["event_type"], slack.KEPT, "its mark kept")
        self.assertEqual(self.ch.at(record)["metadata"], mark, "a record stays a record")
        self.assertTrue(self.old(webhook))
        self.assertTrue(any("1 in an earlier look posted by" in line for line in self.said), self.said)
        self.assertEqual(self.run_restyle(dry_run=False), 0, "nothing left the second time")
        self.assertEqual(self.ch.did("post", "chat.delete"), [])

    def test_a_channel_that_cannot_be_read_is_said(self):
        self.ch.add("x", "#status")
        self.ch.no_history = True
        self.assertEqual(self.run_restyle(dry_run=False), 0)
        self.assertIn("not readable", self.said[0])

    def command(self, *args):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "token").write_text("xoxb-1")
            cfg = {"bot_token_file": f"{d}/token", "tidy": {"channels": {"status": "#status"}}}
            Path(d, "config.json").write_text(json.dumps(cfg))
            out = io.StringIO()
            with (
                mock.patch.object(restyle, "Slack", lambda *a, **k: self.ch),
                contextlib.redirect_stdout(out),
            ):
                self.assertEqual(restyle.main([f"{d}/config.json", *args]), 0)
        return out.getvalue()

    def test_the_command_shows_a_message_as_slack_holds_it(self):
        card = self.ch.add("x", "#status", blocks=rich.blocks(OLD))
        reply = self.ch.add("r", "#status", thread_ts=card)
        shown = [json.loads(line) for line in self.command("--show", card).splitlines()]
        self.assertEqual([(m["ts"], m["parent"]) for m in shown], [(card, None), (reply, card)])
        self.assertTrue(self.old(card), "shown, not changed")

    def test_the_command_says_what_it_would_change_and_when_there_is_nothing_to(self):
        self.ch.add("x", "#status", blocks=rich.blocks(OLD))
        self.assertIn("restyle: would change 1 messages; nothing changed", self.command("--dry-run"))
        self.assertIn("restyle: changed 1 messages", self.command())
        with mock.patch.object(restyle, "RULES", ()):
            self.assertIn("nothing to do", self.command())


if __name__ == "__main__":
    unittest.main()
