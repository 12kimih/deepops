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


def notice(title, text, name="", **extra):
    """An attachment as Alertmanager's notice carries it (roles/alertmanager): the alert NAME
    in its footer, or the word its title begins with."""
    footer = f"{alerts.FOOTER}: {name or title.split(': ')[-1].split()[0]}"
    return [{"id": 1, "color": "danger", "title": title, "text": text, "footer": footer,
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

    def test_a_line_says_in_plain_words_what_is_wrong_and_at_which_node(self):
        """The list named each alert by its rule (GpuDiagFailed on the host that runs the
        tests), which only who wrote the rules could read. An info one is no warning."""
        found = group("GpuDiagFailed", {"severity": "warning", "host": "m1", "node": "n10"},
                      {"severity": "warning", "host": "m1", "node": "n2"})  # fmt: skip
        idle = group("SharedDataUnused", {"severity": "info", "host": "m1"})
        for g, title in ((found, "GPU test failed"), (idle, "Shared data not used")):
            for a in g["alerts"]:
                a["annotations"] = {"title": title}
        shown = self.read(idle, found)[1].split("\n")
        self.assertRegex(
            shown[1], r"^:large_orange_circle: .*GPU test failed.* \(2\) on n2, n10, since 2026-"
        )
        self.assertRegex(shown[2], r"^:large_blue_circle: .*Shared data not used.* on m1, since 2026-")

    def test_a_long_list_says_how_many_more_and_an_empty_one_says_none(self):
        hosts = [{"severity": "warning", "host": f"n{i:02}"} for i in range(alerts.OPEN_HOSTS + 3)]
        text, shown = self.read(*(group(f"A{i:03}", *hosts) for i in range(alerts.OPEN_ROWS + 2)))
        self.assertEqual(text, f"Open alerts: {alerts.OPEN_ROWS + 2}")
        self.assertIn("and 3 more, since", shown)
        self.assertIn("2 more are open.", shown)
        self.assertIn("No open alerts", self.read()[1])


class Closing(unittest.TestCase):
    """2026-12-25: messages that still said Warning a day after their alert had ended, was
    acknowledged or carried by a later message: Alertmanager sends no end of those."""

    WARN, CRIT = ":large_orange_circle: Warning: ", ":red_circle: Critical: "

    def setUp(self):
        self.ch, self.standing, self.now, self.asked = FakeChannel(), {}, NOW, []
        self.slack = poster(self.ch)

    def add(self, title, text="*x*"):
        return self.ch.add("", attachments=notice(title, text))

    def pass_(self, *groups, after=0, held=()):
        self.now += after
        alerts.close_ended(self.slack, "CADMIN", self.now, self.ch.posts(), self.standing, list(groups),
                           lambda: self.asked.append(1) or set(held))  # fmt: skip

    def title(self, ts):
        return self.ch.at(ts)["attachments"][0]["title"]

    def test_the_newest_message_carries_the_open_group_and_the_older_is_closed(self):
        disk = group("DiskFull", {"severity": "warning", "host": "n1"})
        old = self.add(self.WARN + "DiskFull (3)", "<!subteam^S1> *n1 is full*")
        new = self.add(self.WARN + "DiskFull on n1")
        self.pass_(disk)
        self.pass_(disk, after=alerts.SETTLE - 1)
        self.assertEqual(self.title(old), self.WARN + "DiskFull (3)", "not before it settled")
        self.pass_(disk, after=1)
        self.assertEqual(self.title(old), ":white_check_mark: Closed: DiskFull (3)")
        self.assertEqual(self.title(new), self.WARN + "DiskFull on n1")
        [shown] = self.ch.at(old)["attachments"]
        self.assertEqual(shown["color"], "good")
        self.assertIn("*n1 is full*\n_Closed: a later message carries this alert._", shown["text"])
        self.assertNotIn("<!subteam", shown["text"], "no one is notified again")
        self.assertEqual(self.asked, [])
        self.pass_(disk, after=alerts.SETTLE)
        self.assertEqual(len(self.ch.did("chat.update")), 1, "once")

    def test_a_warning_the_critical_one_replaced_and_why_the_others_ended(self):
        cert = self.add(self.WARN + "CertExpiring on n1")
        self.add(self.CRIT + "CertExpiring on n1")
        known, gone = self.add(self.WARN + "FanFailed on n2"), self.add(self.CRIT + "PeerDown (2)")
        now = group("CertExpiring", {"severity": "critical", "host": "n1"}, receiver="slack-critical")
        for after in (0, alerts.SETTLE):
            self.pass_(now, after=after, held={"CertExpiring", "FanFailed"})
        why = {
            ts: self.ch.at(ts)["attachments"][0]["text"].rsplit("_Closed: ")[-1] for ts in (cert, known, gone)
        }
        self.assertEqual(why, {cert: "a later message carries this alert._",
                               known: "acknowledged, or another open alert explains it._",
                               gone: "the alert has ended._"})  # fmt: skip

    def test_the_footer_names_the_alert_the_title_describes(self):
        """The title says what is wrong in words; which alert it is stands in the footer."""
        old = self.ch.add("", attachments=notice(self.CRIT + "Disk full (3)", "*x*", "DiskFull"))
        new = self.ch.add("", attachments=notice(self.CRIT + "/home on n1 is full", "x", "DiskFull"))
        info = self.ch.add("", attachments=notice(":large_blue_circle: Notice: x is old", "x", "Old"))
        self.assertEqual(
            [alerts.says_open(self.ch.at(ts)) for ts in (new, info)], [("DiskFull", True), ("Old", False)]
        )
        disk = group("DiskFull", {"severity": "critical", "host": "n1"}, receiver="slack-critical")
        for after in (0, alerts.SETTLE):
            self.pass_(disk, group("Old", {"severity": "info"}), after=after)
        self.assertEqual(self.title(old), ":white_check_mark: Closed: Disk full (3)")
        self.assertEqual(self.title(new), self.CRIT + "/home on n1 is full")
        self.assertTrue(self.title(info).startswith(":large_blue_circle:"))

    def test_a_notice_is_told_by_its_footer_whoever_posted_it(self):
        for footer, says in (
            ("Alertmanager: HostDown", True),
            ("Alertmanager", False),
            ("Alertmanager: X", True),
            ("Alertmanagers", False),
            ("", False),
        ):
            self.assertIs(alerts.by_alertmanager({"attachments": [{"title": "t", "footer": footer}]}), says)
        self.assertFalse(alerts.by_alertmanager({}))

    def test_a_gap_a_resolved_one_and_another_clusters_are_left(self):
        """A restarted Alertmanager holds nothing for a moment; one it resolved meanwhile
        shows so when it is read again; a title with a cluster's name is a shared channel's."""
        back, done = self.add(self.WARN + "A on n1"), self.add(self.WARN + "B on n1")
        other = self.add("[c2] " + self.WARN + "C on n1")
        mine = self.ch.add("Open alerts: 1")
        open_ = [group("A", {"severity": "warning"}), group("B", {"severity": "warning"})]
        self.pass_(*open_)
        self.pass_(after=60)
        self.pass_(*open_, after=60)
        self.pass_(open_[0], after=60)
        messages = [dict(m) for m in self.ch.posts()]
        self.ch.at(done)["attachments"][0]["title"] = ":white_check_mark: Resolved: B on n1"
        self.now += alerts.SETTLE
        alerts.close_ended(self.slack, "CADMIN", self.now, messages, self.standing, open_[:1], set)
        self.assertEqual(self.ch.did("chat.update"), [])
        self.assertEqual(set(self.standing), {back})
        self.assertEqual(
            (self.title(other), self.ch.at(mine)["text"]), ("[c2] " + self.WARN + "C on n1", "Open alerts: 1")
        )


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

            def names(self):
                return set()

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
