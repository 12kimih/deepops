"""cluster_tools.alert_notices: each alert group's first notice, which Alertmanager edits
away, copied into its thread once, as it showed, mentioning no one;
the copies that only repeated the one before them, told apart for `cluster-bot tidy`;
and the pinned list of what is open. It
runs on its own, beside Alertmanager (roles/alertmanager), with the bot token alone."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "roles/cluster_tools_lib/files"), str(ROOT / "tests/lib")]
from cluster_tools import alert_notices as alerts  # noqa: E402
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
    def repeats(self, thread):
        return [r["ts"] for r in alerts.repeats(thread, FakeChannel.BOT)]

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

    def test_a_daily_reminder_goes_too(self):
        """2026-12-24: an alert is said once until it changes, so a day apart is a repeat."""
        thread = [reply(0), reply(DAY + 300), reply(2 * DAY + 600)]
        self.assertEqual(self.repeats(thread), [r["ts"] for r in thread[1:]])

    def test_only_alertmanagers_copies_through_the_bot(self):
        """A person's reply, an integration's copy and a record are never a repeat, nor what one repeats."""
        person = {**reply(HOUR), "bot_id": None, "user": "U1"}
        webhook = reply(2 * HOUR, bot=("B9", "A9"))
        record = reply(3 * HOUR, key="something kept")
        thread = [reply(0), person, webhook, record, reply(4 * HOUR)]
        self.assertEqual(self.repeats(thread), [thread[-1]["ts"]])


class AlertCopies(unittest.TestCase):
    def test_a_mention_anywhere_in_a_notice_is_copied_as_text(self):
        ch = FakeChannel()
        ts = ch.add("", attachments=notice("Critical: X", "on n1 <!subteam^S1> look", pretext="<!here>"))
        alerts.round_(poster(ch), "#admin", 1_800_000_000.0, set(), lambda line: None)
        [copy] = ch.thread(ts)
        [shown] = copy["attachments"]
        self.assertEqual((shown["text"], shown["pretext"]), ("on n1 @S1 look", "@here"))
        self.assertEqual(slack.mentions({"text": "", "blocks": [], "attachments": copy["attachments"]}),
                         (False, False))  # fmt: skip


def group(name, *labels, receiver="slack", start="2026-12-23T18:48:10.123Z"):
    """A group as Alertmanager's API gives it (/api/v2/alerts/groups)."""
    return {"labels": {"alertname": name}, "receiver": {"name": receiver},
            "alerts": [{"labels": {"alertname": name, **x}, "startsAt": start} for x in labels]}  # fmt: skip


class Open(unittest.TestCase):
    """The channel's pinned list of open alerts: said once, an alert is found here."""

    def read(self, *groups):
        text, blocks = alerts.open_card(list(groups))
        return text, alerts.rich.read(blocks)

    def test_the_critical_first_with_their_hosts_and_since_when(self):
        text, shown = self.read(
            group("DiskFull", {"severity": "warning", "host": "n1"}),
            group("PeerDown", {"severity": "critical", "peer": "n3"}, {"severity": "critical", "peer": "n2"},
                  receiver="slack-critical"),
            group("Watchdog", {}, receiver="heartbeat"),
            group("SshLoginRefused", {"user": "u"}, receiver="none"),
        )  # fmt: skip
        self.assertEqual(text, "Open alerts: 2")
        self.assertRegex(
            shown, r"(?s):red_circle: .*PeerDown.* \(2\) on n2, n3, since 2026-12-2\d \d\d:\d\d.*DiskFull"
        )
        self.assertNotIn("Watchdog", shown)
        self.assertNotIn("SshLoginRefused", shown)

    def test_a_long_list_says_how_many_more_and_an_empty_one_says_none(self):
        hosts = [{"severity": "warning", "host": f"n{i:02}"} for i in range(alerts.OPEN_HOSTS + 3)]
        text, shown = self.read(*(group(f"A{i:03}", *hosts) for i in range(alerts.OPEN_ROWS + 2)))
        self.assertEqual(text, f"Open alerts: {alerts.OPEN_ROWS + 2}")
        self.assertIn("and 3 more, since", shown)
        self.assertIn("2 more are open.", shown)
        self.assertIn("None.", self.read()[1])


class OnItsOwn(unittest.TestCase):
    """The service roles/alertmanager runs: its config, the token in a file of its own,
    and a round every EVERY seconds that survives a failed one."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.token = Path(self.dir.name, "token")
        self.token.write_text("xoxb-test\n")
        self.cfg = Path(self.dir.name, "alert-notices.json")
        self.cfg.write_text(json.dumps({"channel": "CADMIN", "token_file": str(self.token)}))
        self.ch = FakeChannel()

    def client(self, token):
        self.assertEqual(token, "xoxb-test", "the file's token, stripped")
        return poster(self.ch)

    def test_rounds_copy_each_first_notice_once_and_wait_between(self):
        ts = self.ch.add("", attachments=notice("Critical: X", "*x*"))
        slept = []
        status = alerts.main(
            ["alert-notices", str(self.cfg)],
            client=self.client,
            sleep=slept.append,
            clock=lambda: 1500.0,
            rounds=3,
        )
        self.assertEqual(status, 0)
        self.assertEqual(len(self.ch.thread(ts)), 1)
        self.assertEqual(slept, [alerts.EVERY, alerts.EVERY], "between rounds, not after the last")

    def test_the_open_alerts_are_one_pinned_message_edited_as_they_change(self):
        """No second message, and none after a restart or on the host that takes over: found
        by its mark. A cluster whose config names no Alertmanager yet has no list."""
        self.cfg.write_text(json.dumps({"channel": "CADMIN", "token_file": str(self.token),
                                        "alertmanager_url": "http://localhost:9093", "auth_file": "",
                                        "ca_file": ""}))  # fmt: skip
        now = [[group("PeerDown", {"severity": "critical", "peer": "n2"})]] * 2 + [[]] * 2

        class Api:
            def __init__(self, url, auth=None, ca=None):
                self.url = url

            def groups(self):
                return now.pop(0)

        for _ in range(2):  # the second: a new process
            status = alerts.main(["alert-notices", str(self.cfg)], client=self.client, sleep=lambda s: None,
                                 clock=lambda: 1500.0, rounds=2, api=Api)  # fmt: skip
            self.assertEqual(status, 0)
        [message] = self.ch.posts("CADMIN")
        self.assertEqual(message["text"], "Open alerts: 0")
        self.assertEqual(self.ch.pins, {message["ts"]})
        self.assertEqual(len(self.ch.did("chat.update")), 1, "edited only when the list changed")

    def test_a_failed_round_is_said_and_the_next_runs(self):
        calls = []

        def failing(slack, channel, now, done, log):
            calls.append(channel)
            if len(calls) == 1:
                raise slack_error("ratelimited")

        original, alerts.round_ = alerts.round_, failing
        self.addCleanup(setattr, alerts, "round_", original)
        status = alerts.main(
            ["alert-notices", str(self.cfg)], client=self.client, sleep=lambda s: None, rounds=2
        )
        self.assertEqual((status, calls), (0, ["CADMIN", "CADMIN"]))
        once = alerts.main(["alert-notices", str(self.cfg), "once"], client=self.client, sleep=lambda s: None)
        self.assertEqual(once, 0)
        calls.clear()
        self.assertEqual(alerts.main(["alert-notices", str(self.cfg), "once"], client=self.client), 3)

    def test_a_config_or_token_it_cannot_use_stops_it(self):
        self.token.write_text("\n")
        self.assertEqual(alerts.main(["alert-notices", str(self.cfg)], client=self.client), 2)
        self.cfg.write_text(json.dumps({"channel": "C1", "token_file": "/nonexistent/token"}))
        self.assertEqual(alerts.main(["alert-notices", str(self.cfg)], client=self.client), 2)
        self.cfg.write_text(json.dumps({"channel": "C1", "token_file": str(self.token), "extra": 1}))
        with self.assertRaises(alerts.config.ConfigError):
            alerts.load_config(str(self.cfg))
        self.assertEqual(alerts.main(["alert-notices"]), 2, "usage")


def slack_error(text):
    return slack.Error(text)


if __name__ == "__main__":
    unittest.main()
