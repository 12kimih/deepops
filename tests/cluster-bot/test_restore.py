"""cluster_bot.restore: a deleted bot message is posted back from the delete log, whole,
with its metadata and its replies; what the log cannot give back whole is refused and
said (owner 2026-12-01: three days' disk reports were taken by a tidy rule, and their
log copies said neither where they were nor what replied to what)."""

import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_bot/files"))
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "tests/lib"))
from cluster_bot import remove, restore  # noqa: E402
from cluster_tools import rich, slack  # noqa: E402
from fake_slack import FakeChannel  # noqa: E402

TODAY = time.strftime("%Y-%m-%d")


def report(s, text="스토리지 사용 현황 2026-11-30", meta=None):
    """A bot message with a reply, as the status channel holds one."""
    ts = s.add(text, "#status", blocks=rich.blocks(f"**{text}**"), metadata=meta)
    reply = s.add("people", "#status", thread_ts=ts, blocks=rich.blocks("- alice: 1T"))
    return ts, reply


def deleted(s, ts):
    """TS deleted as the shortcut and the tidy delete: logged whole first."""
    remove.delete_logged(s, "CSTATUS", s.at(ts), FakeChannel.BOT, "admin", remove.log("CADMIN"))


def run(s, dry_run, only=None):
    lines = []
    n = restore.restore(s, "CADMIN", [TODAY], lines.append, remove.log("CADMIN"), only, dry_run)
    return n, lines


class Restore(unittest.TestCase):
    def test_a_deleted_message_comes_back_whole_with_its_replies_once(self):
        s = FakeChannel()
        meta = {"event_type": "cluster_example", "event_payload": {"key": "x"}}
        ts, _ = report(s, meta=meta)
        deleted(s, ts)
        self.assertEqual([m["ts"] for m in s.posts("CSTATUS")], [])
        n, lines = run(s, dry_run=True)
        self.assertEqual(n, 2)
        self.assertEqual([m["ts"] for m in s.posts("CSTATUS")], [], "a dry run posts nothing")
        n, lines = run(s, dry_run=False)
        [back] = s.posts("CSTATUS")
        self.assertEqual((back["text"], back["metadata"]), ("스토리지 사용 현황 2026-11-30", meta))
        # As Slack holds it (fake_slack.stored): what it shows, not its JSON.
        self.assertTrue(slack.shows_alike(back["blocks"], rich.blocks("**스토리지 사용 현황 2026-11-30**")))
        [reply] = s.thread(back["ts"])
        self.assertTrue(slack.shows_alike(reply["blocks"], rich.blocks("- alice: 1T")))
        n, lines = run(s, dry_run=False)
        self.assertEqual(n, 0)
        self.assertTrue([line for line in lines if "restored already" in line], lines)
        self.assertEqual(len(s.posts("CSTATUS")), 1, "never twice")

    def test_only_the_named_message(self):
        s = FakeChannel()
        a, _ = report(s, "스토리지 사용 현황 2026-11-29")
        b, _ = report(s, "스토리지 사용 현황 2026-11-30")
        deleted(s, a)
        deleted(s, b)
        run(s, dry_run=False, only={b})
        self.assertEqual([m["text"] for m in s.posts("CSTATUS")], ["스토리지 사용 현황 2026-11-30"])

    def test_a_kept_key_kept_again_is_refused(self):
        """A day's card deleted, and its feature drew the day again: two would stand."""
        s = FakeChannel()
        ts, _ = report(s, meta=slack.marked("disk-day 2026-11-30"))
        deleted(s, ts)
        report(s, meta=slack.marked("disk-day 2026-11-30"))
        n, lines = run(s, dry_run=False)
        self.assertEqual(n, 0)
        self.assertTrue([line for line in lines if "its key is kept again" in line], lines)

    def test_a_copy_not_whole_and_a_copy_without_its_origin_are_refused(self):
        s = FakeChannel()
        ts = s.add("ask <!subteam^S1>", "#status", blocks=rich.blocks("ask"))
        deleted(s, ts)
        # A copy as the log held them before 2026-12-01: no origin in its payload.
        log = remove.log("CADMIN")
        log.record(
            s, [(t, b) for t, b, _ in remove.log_entry("admin", "CSTATUS", [(s.at(report(s)[0]), [])])]
        )
        n, lines = run(s, dry_run=False)
        self.assertTrue([line for line in lines if "not whole" in line], lines)
        self.assertTrue([line for line in lines if restore.NO_ORIGIN in line], lines)

    def test_every_copy_says_where_its_message_was(self):
        s = FakeChannel()
        ts, reply = report(s, meta=slack.marked("disk-day 2026-11-30"))
        entry = remove.log_entry("admin", "CSTATUS", [(s.at(ts), [s.at(reply)])])
        self.assertEqual(entry[0][2], {}, "the line naming who carries nothing")
        top, under = entry[1][2]["origin"], entry[2][2]["origin"]
        self.assertEqual((top["from_channel"], top["from_ts"], top["from_thread"], top["whole"]),
                         ("CSTATUS", ts, "", True))  # fmt: skip
        self.assertEqual(under["from_thread"], ts)
        self.assertIn("disk-day 2026-11-30", top["from_meta"])


if __name__ == "__main__":
    unittest.main()
