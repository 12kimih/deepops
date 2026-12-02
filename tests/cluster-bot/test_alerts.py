"""cluster_bot.alerts: each alert group's first notice, which Alertmanager edits away,
copied into its thread once, as it showed, mentioning no one (owner 2026-11-29); and the
copies that only repeated the one before them, sooner than the reminder interval (owner
2026-12-02: once a day, not every hour), told apart for `cluster-bot tidy`."""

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
        ts = self.ch.add("", attachments=notice(":red_circle: Critical: HostDown on n1",
                                                "<!subteam^S1> *n1 is down* (since ...)"))  # fmt: skip
        self.round()
        self.round()
        [copy] = self.ch.thread(ts)
        self.assertEqual(slack.recorded(copy), f"{alerts.KEY} {ts}")
        [shown] = copy["attachments"]
        self.assertEqual(
            (shown["color"], shown["title"]), ("danger", ":red_circle: Critical: HostDown on n1")
        )
        self.assertEqual(
            shown["text"], "*n1 is down* (since ...)", "its mention left out: no one notified twice"
        )
        # Slack gives each stored attachment an id of its own (fake_slack.stored_attachments):
        # what the copy shows, Slack's ids left out (alerts.shown), is the notice as it showed.
        self.assertEqual(alerts.shown(copy), [{k: v for k, v in shown.items() if k not in alerts.ASSIGNED}])
        self.assertEqual(shown["id"], 1, "Slack's id, not one the bot sent")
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


HOUR, DAY = 3600, 86400
DOWN = ":red_circle: Critical: HostDown (2)"
TWO = "<!subteam^S1> n1 is unreachable\nn2 is unreachable"


def reply(ts, title=DOWN, text=TWO, bot=FakeChannel.BOT, key=None, **extra):
    """A reply in an alert group's thread as Slack returns it (conversations.replies)."""
    meta = {"metadata": {"event_type": slack.RECORD, "event_payload": {"key": key}}} if key else {}
    return {"ts": f"{NOW + ts:.6f}", "thread_ts": f"{NOW:.6f}", "bot_id": bot[0], "app_id": bot[1],
            "text": "", "attachments": notice(title, text, **extra), **meta}  # fmt: skip


class Repeats(unittest.TestCase):
    def repeats(self, thread, repeat=DAY):
        return [r["ts"] for r in alerts.repeats(thread, FakeChannel.BOT, repeat)]

    def test_an_hourly_repeat_goes_the_first_notice_and_each_change_stay(self):
        """2026-12-01: HostDown said again with @sysadmin every 65 minutes all night. The
        record of the first notice (its mention left out) is what the first repeat repeats;
        a change (a host recovered, all resolved) is kept, and what repeats it after."""
        first = reply(60, text="n1 is unreachable\nn2 is unreachable", key=f"{alerts.KEY} {NOW:.6f}")
        hourly = [reply(65 * 60 * i) for i in (1, 2, 3)]
        fewer = reply(
            4 * HOUR, title=":red_circle: Critical: HostDown (1)", text="<!subteam^S1> n1 is unreachable"
        )
        again = reply(
            5 * HOUR, title=":red_circle: Critical: HostDown (1)", text="<!subteam^S1> n1 is unreachable"
        )
        done = reply(6 * HOUR, title=":white_check_mark: Resolved: HostDown (2)", color="good")
        thread = [first, *hourly, fewer, again, done]
        self.assertEqual(self.repeats(thread), [r["ts"] for r in (*hourly, again)])

    def test_a_reminder_at_the_interval_is_kept(self):
        """Today's interval: what Alertmanager sends once a day stays (the next tick past it)."""
        thread = [reply(0), reply(DAY + 300), reply(2 * DAY + 600)]
        self.assertEqual(self.repeats(thread), [])
        self.assertEqual(
            self.repeats(thread, repeat=2 * DAY), [thread[1]["ts"]], "measured from the one kept"
        )

    def test_only_alertmanagers_copies_through_the_bot(self):
        """A person's reply, an integration's copy and a record are never a repeat, nor what one repeats."""
        person = {**reply(HOUR), "bot_id": None, "user": "U1"}
        webhook = reply(2 * HOUR, bot=("B9", "A9"))
        record = reply(3 * HOUR, key="something kept")
        thread = [reply(0), person, webhook, record, reply(4 * HOUR)]
        self.assertEqual(self.repeats(thread), [thread[-1]["ts"]])


if __name__ == "__main__":
    unittest.main()
