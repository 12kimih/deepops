"""cluster_bot.alerts: each alert group's first notice, which Alertmanager edits away,
copied into its thread once, as it showed, mentioning no one (owner 2026-11-29)."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "roles/cluster_tools_lib/files"), str(ROOT / "roles/cluster_bot/files"),
                str(ROOT / "tests/lib")]  # fmt: skip
from cluster_bot import alerts  # noqa: E402
from cluster_tools import slack  # noqa: E402
from fake_slack import FakeChannel, poster  # noqa: E402

NOW = 1_800_000_000.0


def notice(title, text, **extra):
    """An attachment as Alertmanager's notice carries it (roles/alertmanager)."""
    return [{"id": 1, "color": "danger", "title": title, "text": text, "footer": alerts.FOOTER,
             "fallback": title, "mrkdwn_in": ["text"], **extra}]  # fmt: skip


class Round(unittest.TestCase):
    def setUp(self):
        self.ch, self.said, self.done = FakeChannel(), [], set()
        self.slack = poster(self.ch)

    def round(self):
        alerts.round_(self.slack, "#admin", NOW, self.done, self.said.append)

    def test_the_first_notice_goes_in_its_thread_once_as_it_showed(self):
        ts = self.ch.add("", attachments=notice(":small_red_triangle: Critical: HostDown on n1",
                                                "<!subteam^S1> *n1 is down* (since ...)"))  # fmt: skip
        self.round()
        self.round()
        [copy] = self.ch.thread(ts)
        self.assertEqual(slack.recorded(copy), f"{alerts.KEY} {ts}")
        [shown] = copy["attachments"]
        self.assertEqual(
            (shown["color"], shown["title"]), ("danger", ":small_red_triangle: Critical: HostDown on n1")
        )
        self.assertEqual(
            shown["text"], "*n1 is down* (since ...)", "its mention left out: no one notified twice"
        )
        self.assertNotIn("id", shown)
        # A new process (a restart) finds it kept: no second copy.
        self.done.clear()
        self.round()
        self.assertEqual(len(self.ch.thread(ts)), 1)

    def test_a_notice_edited_first_is_said_and_others_are_left(self):
        edited = self.ch.add("", attachments=notice("Resolved: X", "~x~"), edited={"ts": "1"})
        mine = self.ch.add("Banned addresses: 1")  # the bot's own message
        webhook = self.ch.add("", bot=("B9", "A9"), attachments=notice("Warning: Y", "*y*"))
        self.round()
        self.round()
        for ts in (edited, mine, webhook):
            self.assertEqual(self.ch.thread(ts), [])
        self.assertEqual(len(self.said), 1, "said once")
        self.assertIn(edited, self.said[0])


if __name__ == "__main__":
    unittest.main()
