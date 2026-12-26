"""cluster_tools.slack: the one Slack client. A member is found from the map, by email, or
not at all, and an answer is reused for a day; every DM goes through dm(),
logged for the administrators unless asked not to; a dry run prints instead of posting; a refusal names the method and Slack's reason."""

import email.message
import http.client
import io
import json
import sys
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests/lib"))
from cluster_tools import cards, rich, slack  # noqa: E402
from fake_slack import FakeChannel  # noqa: E402


class Fake(slack.Slack):
    def __init__(self, answers):
        super().__init__("xoxb-test", tells=True)
        self.answers, self.calls = answers, []

    def call(self, method, **params):
        self.calls.append((method, params))
        return self.answers[method]


class GrantedScopes(unittest.TestCase):
    """The token's scopes as Slack granted them: auth.test's x-oauth-scopes header."""

    def answer(self, body, header):
        reply = mock.MagicMock()
        reply.__enter__.return_value = reply
        reply.headers = email.message.Message()
        if header is not None:
            reply.headers["x-oauth-scopes"] = header
        reply.read.return_value = json.dumps(body).encode()
        return mock.patch("urllib.request.urlopen", return_value=reply)

    def test_the_header_is_the_set(self):
        with self.answer({"ok": True}, "chat:write, commands,pins:write"):
            self.assertEqual(slack.Slack("xoxb-t").granted_scopes(), {"chat:write", "commands", "pins:write"})

    def test_a_refusal_or_no_header_is_an_error(self):
        with self.answer({"ok": False, "error": "invalid_auth"}, "x"), self.assertRaises(slack.Error):
            slack.Slack("xoxb-t").granted_scopes()
        with self.answer({"ok": True}, None), self.assertRaises(slack.Error):
            slack.Slack("xoxb-t").granted_scopes()

    def test_it_stays_within_the_run_s_time_for_slack(self):
        with self.answer({"ok": True}, "chat:write") as sent:
            slack.Slack("xoxb-t", budget=5).granted_scopes()
            self.assertLessEqual(sent.call_args.kwargs["timeout"], 5)
            with self.assertRaises(slack.Error) as ctx:
                slack.Slack("xoxb-t", budget=0).granted_scopes()
        self.assertEqual((ctx.exception.code, sent.call_count), ("over_budget", 1))


class SlackTests(unittest.TestCase):
    def test_what_users_named_is_shown_as_text_and_columns_line_up(self):
        self.assertEqual(slack.escape("<!channel> & <@U1>"), "&lt;!channel&gt; &amp; &lt;@U1&gt;")
        out = slack.table(("PATH", "USER"), [("/scratch/x/<!here>", "alice"), ("/scratch/y", "bob")])
        self.assertNotIn("<!here>", out)
        lines = out.splitlines()[1:-1]
        shown = [line.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&") for line in lines]
        self.assertEqual(
            {line.index("alice") if "alice" in line else line.index("bob") for line in shown[1:]},
            {len("/scratch/x/<!here>") + 2},
        )

    def test_member_from_map_email_or_nothing_and_cached(self):
        client = Fake({"users.lookupByEmail": {"ok": True, "user": {"id": "U2"}}})
        cache = {}
        self.assertEqual(slack.member(client, "a", {"a": "U1"}, "", cache), "U1")
        self.assertEqual(slack.member(client, "b", {}, "example.org", cache), "U2")
        self.assertEqual(client.calls, [("users.lookupByEmail", {"email": "b@example.org"})])
        self.assertEqual(slack.member(client, "b", {}, "example.org", cache), "U2")
        self.assertEqual(len(client.calls), 1, "a cached answer is not looked up again")
        self.assertEqual(slack.member(client, "c", {}, "", cache), "")
        self.assertEqual(
            slack.member(client, "c", {"c": "U3"}, "", cache), "U3", "linked since: found at once"
        )

    def test_a_dm_is_delivered_only_once_slack_confirmed_it(self):
        """No rule acts on a notice whose delivery was not confirmed.
        A person not linked to Slack (no member) and a dry run raise NotDelivered, and
        an answer without the message's ts is a failure, never a delivery."""
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        path = str(Path(d.name) / "dm.prom")
        client = Fake(self.ANSWERS)
        client.counts = slack.DmCounts(path, "slurm-usage-report")
        with self.assertRaises(slack.NotDelivered) as cm:
            client.dm("", "x", kind="io-cancelled", login="zed")
        self.assertEqual(cm.exception.code, "unlinked")
        self.assertEqual(client.calls, [], "nothing sent")
        self.assertIn(
            'slack_dm_unlinked_total{kind="io-cancelled",login="zed",sender="slurm-usage-report"} 1',
            Path(path).read_text(),
        )
        no_ts = Fake({**self.ANSWERS, "chat.postMessage": {"ok": True}})
        with mock.patch("sys.stdout", io.StringIO()), self.assertRaises(slack.Error):
            no_ts.dm("U1", "x", kind="idle", login="kim")
        dry = slack.Slack("", dry_run=True, tells=True)
        with mock.patch("sys.stdout", io.StringIO()) as out, mock.patch("urllib.request.urlopen") as urlopen:
            with self.assertRaises(slack.NotDelivered) as cm:
                dry.dm("U1", "hello", kind="idle", login="kim")
        self.assertEqual(cm.exception.code, "dry_run")
        urlopen.assert_not_called()
        self.assertIn("hello", out.getvalue(), "a dry run prints what it would send")

    ANSWERS = {"conversations.open": {"ok": True, "channel": {"id": "D9"}}, "chat.postMessage": {"ok": True, "ts": "1.2", "channel": "C42"},
               "chat.getPermalink": {"ok": True, "permalink": "https://x/p1"}, "chat.update": {"ok": True},
               "conversations.list": {"ok": True, "channels": [{"name": "alerts", "id": "C42"}]},
               "auth.test": {"ok": True, "bot_id": "B1"}, "bots.info": {"ok": True, "bot": {"app_id": "A1"}},
               "conversations.history": {"ok": True, "messages": []}}  # fmt: skip

    def posts(self, client):
        return [(p["channel"], p["text"]) for m, p in client.calls if m == "chat.postMessage"]

    def test_a_message_to_a_person_is_refused_outside_dm(self):
        client = Fake(self.ANSWERS)
        with self.assertRaisesRegex(slack.Error, "a message to a person is a dm"):
            client.post("U1ABC", "x")
        self.assertEqual(client.calls, [])

    def test_dry_run_prints_and_posts_nothing(self):
        client = slack.Slack("", dry_run=True)
        out = io.StringIO()
        with mock.patch("sys.stdout", out), mock.patch("urllib.request.urlopen") as urlopen:
            self.assertEqual(client.post("#c", "hello", thread_ts="1.0"), "dry-run")
        urlopen.assert_not_called()
        self.assertIn("hello", out.getvalue())

    def test_a_refusal_names_the_method_and_reason(self):
        reply = io.BytesIO(json.dumps({"ok": False, "error": "channel_not_found"}).encode())
        with mock.patch("urllib.request.urlopen", return_value=reply):
            with self.assertRaisesRegex(slack.Error, "chat.postMessage failed: channel_not_found"):
                slack.Slack("xoxb-test").post("#nope", "x", thread_ts="1.0")

    def http_error(self, code, retry_after=None):
        headers = email.message.Message()
        if retry_after is not None:
            headers["Retry-After"] = retry_after
        return urllib.error.HTTPError(slack.API + "chat.postMessage", code, "x", headers, io.BytesIO(b"{}"))

    def test_a_rate_limited_call_is_sent_again_after_retry_after(self):
        ok = io.BytesIO(json.dumps({"ok": True, "ts": "1.2"}).encode())
        with (
            mock.patch("urllib.request.urlopen", side_effect=[self.http_error(429, "7"), ok]) as urlopen,
            mock.patch("time.sleep") as sleep,
        ):
            self.assertEqual(slack.Slack("xoxb-test").post("#c", "x", thread_ts="1.0"), "1.2")
        sleep.assert_called_once_with(7)
        self.assertEqual(urlopen.call_count, 2)

    def test_the_whole_retry_after_is_waited_whatever_a_call_may_take(self):
        """Cut to a call's TIMEOUT, the second call came too early and was refused as well."""
        self.assertGreater(slack.RETRY_MAX, slack.TIMEOUT)
        for budget, waited in ((None, slack.RETRY_MAX), (600, slack.RETRY_MAX), (45, 45)):
            ok = io.BytesIO(json.dumps({"ok": True}).encode())
            limited = self.http_error(429, str(slack.RETRY_MAX))
            with (
                self.subTest(budget=budget),
                mock.patch("time.monotonic", return_value=0.0),
                mock.patch("urllib.request.urlopen", side_effect=[limited, ok]),
                mock.patch("time.sleep") as sleep,
            ):
                slack.Slack("xoxb-test", budget=budget).call("auth.test")
                sleep.assert_called_once_with(waited)

    def test_a_second_429_or_another_error_fails_once(self):
        for errors in (
            [self.http_error(429, "1"), self.http_error(429, "1")],
            [self.http_error(429)],
            [self.http_error(429, "3600")],
            # Slack failed (5xx): no answer, so its copy is looked for, which fails as well.
            [self.http_error(500)] + [self.http_error(500) for _ in range(slack.TRANSIENT_TRIES)],
        ):
            with self.subTest(errors=[(e.code, e.headers.get("Retry-After")) for e in errors]):
                with (
                    mock.patch("sys.stderr", io.StringIO()),
                    mock.patch("urllib.request.urlopen", side_effect=errors),
                    mock.patch("time.sleep"),
                    self.assertRaisesRegex(slack.Error, "chat.postMessage failed: HTTP Error"),
                ):
                    slack.Slack("xoxb-test").post("#c", "x", thread_ts="1.0")

    def test_a_dm_that_went_is_delivered_whatever_becomes_of_its_journal_line(self):
        """job_notice forgot a message whose line it could not print, so the next job opened a
        second one beside it."""

        class Sent(slack.Slack):
            def call(self, method, **params):
                return {"ok": True, "ts": "1.2", "channel": {"id": "D1"}, "permalink": ""}

        class Gone(io.StringIO):
            def write(self, text):
                raise BrokenPipeError(32, "Broken pipe")

        closed = io.StringIO()
        closed.close()
        for stream in (Gone(), closed):
            broken = mock.Mock(record=mock.Mock(side_effect=OSError("no log")))
            with (
                self.subTest(type(stream).__name__),
                tempfile.TemporaryDirectory() as tmp,
                mock.patch("sys.stdout", stream),
                mock.patch("sys.stderr", stream),
            ):
                counts = slack.DmCounts(f"{tmp}/gone/x.prom", "test")
                client = Sent("xoxb-test", tells=True, dm_log=broken, counts=counts)
                self.assertEqual(client.dm("U1", "x", kind="job", login="kim"), ("D1", "1.2"))

    def test_an_edit_of_a_look_keeps_the_messages_mentions_and_adds_none(self):
        """The restyle on a cluster that tells people: Slack rings for nobody at an edit, and what
        an old message says stays; a mention it did not have would be news."""
        edits = []

        class Client(slack.Slack):
            def call(self, method, **params):
                edits.append(method)
                return {"ok": True}

        client = Client("xoxb-test", tells=True)
        old = {"ts": "1", "text": "<!here> <@U1> x", "blocks": rich.blocks("<!here> <@U1> <!subteam^S1> x")}
        for text in ("**x** <@U1>", "<!here> <@U1> x", "<!subteam^S1> <!here>", "x"):
            client.update("C0", "1", text, rich.blocks(text), old=old)
        self.assertEqual(len(edits), 4)
        for text in ("<@U2> x", "<!channel> x", "<!subteam^S2> x", "<!here> <@U1> <@U2>"):
            with self.subTest(text), self.assertRaisesRegex(slack.Error, "did not mention"):
                client.update("C0", "1", text, rich.blocks(text), old=old)
        with self.assertRaisesRegex(slack.Error, "did not mention"):
            client.update("C0", "1", "x", attachments=[{"text": "<@U2>"}], old=old)
        self.assertEqual(len(edits), 4)
        client.update("C0", "1", "<@U2> x")
        self.assertEqual(len(edits), 5, "an edit of the message itself, by its own maker")

    def test_a_budget_spent_sends_nothing_more_and_bounds_each_wait(self):
        """A run with a time to keep (the usage report's SLACK_BUDGET): no call is made once
        the budget is spent, and a timeout or a wait never runs past it."""
        ok = io.BytesIO(json.dumps({"ok": True, "ts": "1.2"}).encode())
        clock = iter([100.0, 100.0, 105.0, 110.0, 200.0])
        with (
            mock.patch("time.monotonic", lambda: next(clock)),
            mock.patch("urllib.request.urlopen", side_effect=[self.http_error(429, "30"), ok]) as urlopen,
            mock.patch("time.sleep") as sleep,
        ):
            client = slack.Slack("xoxb-test", budget=60)  # until 160
            self.assertEqual(client.post("#c", "x", thread_ts="1.0"), "1.2")
            self.assertEqual(urlopen.call_args_list[0].kwargs["timeout"], slack.TIMEOUT)
            self.assertEqual(sleep.call_args.args[0], 30, "the wait as asked: within the budget")
            self.assertEqual(urlopen.call_args_list[1].kwargs["timeout"], slack.TIMEOUT)
            with self.assertRaises(slack.Error) as spent:
                client.post("#c", "y", thread_ts="1.0")
        self.assertEqual((spent.exception.code, urlopen.call_count), ("over_budget", 2))

    def test_a_read_cut_short_is_sent_again_a_post_never(self):
        """2026-11-30: conversations.list's answer was cut short (IncompleteRead) and the
        restyle stopped with a traceback. A read, or a write whose second sending changes
        nothing, is sent again; a post is not (Slack may have taken it); each failure
        is an Error, never a traceback."""
        cut = http.client.IncompleteRead(b"{", 10)
        ok = io.BytesIO(json.dumps({"ok": True, "channels": []}).encode())
        with (
            mock.patch("urllib.request.urlopen", side_effect=[cut, ConnectionResetError(), ok]) as urlopen,
            mock.patch("time.sleep") as sleep,
        ):
            self.assertTrue(slack.Slack("xoxb-test").call("conversations.list")["ok"])
        self.assertEqual(urlopen.call_count, 3)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [2, 4])
        for method, side_effect, calls in (
            ("chat.postMessage", [cut], 1),
            ("conversations.history", [cut] * slack.TRANSIENT_TRIES, slack.TRANSIENT_TRIES),
            (
                "chat.update",
                [self.http_error(503) for _ in range(slack.TRANSIENT_TRIES)],
                slack.TRANSIENT_TRIES,
            ),
        ):
            with self.subTest(method=method):
                with (
                    mock.patch("urllib.request.urlopen", side_effect=side_effect) as urlopen,
                    mock.patch("time.sleep"),
                    self.assertRaisesRegex(slack.Error, f"{method} failed"),
                ):
                    slack.Slack("xoxb-test").call(method, channel="C0")
                self.assertEqual(urlopen.call_count, calls)

    def test_a_post_with_no_answer_is_sent_again_only_when_it_did_not_land(self):
        """2026-12-21: the day's disk report was lost to one timeout of its post. A post
        carries its own mark; one Slack gave no answer to is looked for by it, and sent
        again only when it is not there; when that cannot be read, never."""

        class Client(slack.Slack):
            def __init__(self, landed, readable=True):
                super().__init__("xoxb-test")
                self.landed, self.readable, self.posts, self.copy = landed, readable, [], None

            def call(self, method, **params):
                if method == "chat.postMessage":
                    self.posts.append(json.loads(params["metadata"]))
                    if len(self.posts) == 1:
                        if self.landed:
                            self.copy = {"ts": "9.9", "metadata": self.posts[0]}
                        raise slack.NoAnswer("Slack chat.postMessage failed: The read operation timed out")
                    return {"ok": True, "ts": "1.2"}
                if method == "conversations.replies":
                    if not self.readable:
                        raise slack.Error(
                            "Slack conversations.replies failed: missing_scope", code="missing_scope"
                        )
                    return {"ok": True, "messages": [{"ts": "1.0"}] + ([self.copy] if self.copy else [])}
                raise AssertionError(method)

        with mock.patch("time.sleep"):
            took = Client(landed=True)
            self.assertEqual(took.post("C1", "x", thread_ts="1.0"), "9.9")
            self.assertEqual(len(took.posts), 1)
            lost = Client(landed=False)
            self.assertEqual(lost.post("C1", "x", thread_ts="1.0"), "1.2")
            self.assertEqual(len(lost.posts), 2)
            self.assertEqual(lost.posts[0], lost.posts[1], "the same post, with the same mark")
            unread = Client(landed=False, readable=False)
            with mock.patch("sys.stderr", io.StringIO()) as err, self.assertRaises(slack.NoAnswer):
                unread.post("C1", "x", thread_ts="1.0")
            self.assertEqual(len(unread.posts), 1)
            self.assertIn("not sent again", err.getvalue())

    def test_every_post_carries_its_own_mark_beside_its_callers(self):
        client = Fake({"chat.postMessage": {"ok": True, "ts": "1.2"}})
        client.post("C1", "a", thread_ts="1.0")
        client.post("C1", "b", thread_ts="1.0", metadata={"event_type": "k", "event_payload": {"key": "x"}})
        first, second = (json.loads(c[1]["metadata"]) for c in client.calls)
        self.assertEqual(first["event_type"], slack.SENT)
        self.assertEqual(second["event_type"], "k")
        self.assertEqual(second["event_payload"]["key"], "x")
        self.assertNotEqual(first["event_payload"][slack.SENT_KEY], second["event_payload"][slack.SENT_KEY])

    def test_an_answer_that_is_not_an_object_fails(self):
        with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(b"[1]")):
            with self.assertRaisesRegex(slack.Error, "not a JSON object"):
                slack.Slack("xoxb-test").post("#c", "x", thread_ts="1.0")


class Sender(slack.Slack):
    """One sender (the bot, a usage report) on the Slack of CHANNEL (a FakeChannel), which
    every sender of a test shares: dm() and the DM log are the real ones."""

    def __init__(self, channel, log="#alerts", tells=True):
        super().__init__("xoxb-test", dm_log=slack.DmLog(log) if log else None, tells=tells)
        self.ch, self.stale = channel, 0

    def call(self, method, **params):
        if method == "conversations.open":
            return {"ok": True, "channel": {"id": "D" + params["users"]}}
        if method == "conversations.history" and self.stale:
            self.stale -= 1  # a read from before another sender's post
            return {"ok": True, "messages": []}
        return self.ch.call(method, **params)

    def _send(self, channel, msg, thread_ts=None, metadata=None):
        return self.ch.wire(channel, msg["text"], msg["blocks"], thread_ts, metadata)

    def update(self, channel, ts, text, blocks=None, metadata=None):
        return self.ch.update(channel, ts, text, blocks, metadata)


class DmLogTests(unittest.TestCase):
    """Each DM is logged as the person got it, under the day's one message, whose count is
    every sender's DMs: read from Slack, never from a sender's own file."""

    def setUp(self):
        self.ch = FakeChannel()
        self.ch.add("[FIRING:1] DiskFull", "#alerts", bot=("BX", "AX"))  # the channel's alerts
        self.out = mock.patch("sys.stdout", io.StringIO())
        self.out.start()
        self.addCleanup(self.out.stop)

    def days(self):
        return [
            m for m in self.ch.posts("CALERTS") if (m.get("metadata") or {}).get("event_type") == slack.KEPT
        ]

    def test_the_dm_is_logged_whole_under_a_line_naming_it(self):
        """The line naming it, then the DM as it was, a reply of its own (slack.copies)."""
        text = "Your disk use is high.\n" + "y" * 500 + "\nMore."
        channel, ts = Sender(self.ch).dm("U1", text, kind="disk", login="kim")
        sent = self.ch.at(ts)
        [day] = self.days()
        head, copy = self.ch.thread(day["ts"])
        line = slack.dm_log_line("disk", "kim", f"https://slack.example/archives/{channel}/p{ts}")
        # As Slack holds them (fake_slack.stored): what they show, not their JSON.
        self.assertTrue(slack.shows_alike(head["blocks"], rich.blocks(line)))
        self.assertTrue(slack.shows_alike(copy["blocks"], sent["blocks"]), "the DM's own blocks, nothing cut")
        self.assertEqual([r["metadata"]["event_payload"]["part"] for r in (head, copy)], [0, 1])
        self.assertEqual(day["text"], cards.day_log("dm-log", time.strftime("%Y-%m-%d"), 1)[0])
        # Its header the log's name and day, how many its first line.
        self.assertEqual(
            rich.read(day["blocks"]).split("\n")[:2],
            [f"Notices to people  {time.strftime('%Y-%m-%d')}", "1 notice, each in the thread"],
        )

    def test_a_dm_at_slacks_limit_is_copied_as_it_went(self):
        """Merged with the line naming it, a DM of 50 blocks was past Slack's limit
        (2026-11-30, msg_blocks_too_long): its copy is a reply of its own, as Slack took it."""
        blocks = [rich.section(f"line {i}") for i in range(50)]
        Sender(self.ch).dm("U1", "many", blocks, kind="io", login="kim")
        [day] = self.days()
        head, copy = self.ch.thread(day["ts"])
        self.assertTrue(slack.shows_alike(copy["blocks"], blocks))
        self.assertEqual(len(copy["blocks"]), 50, "as Slack took it")
        self.assertEqual(
            day["text"], cards.day_log("dm-log", time.strftime("%Y-%m-%d"), 1)[0], "one DM, two replies"
        )

    def test_two_senders_interleaving_share_one_day_message_and_its_count(self):
        bot, report = Sender(self.ch), Sender(self.ch)
        bot.dm("U1", "welcome", kind="welcome", login="kim")
        report.stale = 1  # it looked before the bot's day message was there
        report.dm("U2", "idle GPUs", kind="idle", login="lee")
        bot.dm("U3", "reminder", kind="data-reminder", login="park")
        [day] = self.days()
        self.assertEqual(len(self.ch.thread(day["ts"])), 6, "each DM: its line and its copy")
        self.assertEqual(day["text"], cards.day_log("dm-log", time.strftime("%Y-%m-%d"), 3)[0])

    def test_a_count_written_over_by_another_sender_is_set_right(self):
        bot, report = Sender(self.ch), Sender(self.ch)
        bot.dm("U1", "first", kind="welcome", login="kim")
        update, raced = self.ch.update, []

        def late(channel, ts, text, blocks=None, metadata=None):
            if not raced:  # the report logs a DM between the bot's count and its edit
                raced.append(True)
                report.dm("U2", "second", kind="idle", login="lee")
            return update(channel, ts, text, blocks, metadata)

        self.ch.update = late
        bot.dm("U3", "third", kind="project", login="park")
        [day] = self.days()
        self.assertEqual(day["text"], cards.day_log("dm-log", time.strftime("%Y-%m-%d"), 3)[0])

    def test_a_new_day_starts_a_new_message(self):
        log, sender = slack.DmLog("#alerts"), Sender(self.ch)
        for day in (24, 25):
            msg = rich.message("x")
            log.record(
                sender,
                slack.dm_log_entry("io", "kim", msg),
                now=time.mktime((2026, 11, day, 12, 0, 0, 0, 0, -1)),
            )
        self.assertEqual([m["text"] for m in self.days()],
                         [cards.day_log("dm-log", "2026-11-24", 1)[0], cards.day_log("dm-log", "2026-11-25", 1)[0]])  # fmt: skip

    def test_an_unlogged_dm_or_no_log_posts_the_dm_alone(self):
        for sender, log in ((Sender(self.ch), False), (Sender(self.ch, log=""), True)):
            with self.subTest(log=log):
                sender.dm("U1", "Job 42 ended.", kind="job", login="kim", log=log)
                self.assertEqual(self.days(), [])

    def test_a_cluster_that_tells_no_one_keeps_the_same_record_and_sends_nothing(self):
        """What a person would have been told is in the administrators'
        daily thread, word for word, and reaches no person."""
        sender = Sender(self.ch, tells=False)
        text = "Your job left its GPUs idle."
        self.assertEqual(sender.dm("", text, kind="idle-cancelled", login="kim"), ("", ""))
        sender.dm("U2", text, kind="io", login="lee")  # a member known or not: no DM
        sender.dm("", text, kind="io", login="kim")
        [day] = self.days()
        head, copy, *_ = self.ch.thread(day["ts"])
        self.assertIn("idle-cancelled about kim (not sent)", rich.read(head["blocks"]).replace("`", ""))
        self.assertEqual(rich.read(copy["blocks"]), text)
        self.assertEqual({m["channel"] for m in self.ch.messages}, {"CALERTS"}, "no DM channel was opened")
        shown = rich.read(day["blocks"])
        self.assertIn("3 notices, each in the thread", shown)
        rows = [line.split() for line in shown.splitlines()]
        self.assertLess(
            rows.index(["kim", "2", "idle-cancelled", "1,", "io", "1"]), rows.index(["lee", "1", "io", "1"])
        )

    def test_where_no_one_is_told_the_record_is_the_notice(self):
        """A record that fails is an error (the caller tries again), and with none kept no
        notice was made."""
        sender = Sender(FakeChannel(no_history=True), tells=False)
        sender.ch.add("x", "#alerts", bot=("BX", "AX"))
        with self.assertRaisesRegex(slack.Error, "was not recorded") as e:
            sender.dm("", "x", kind="io", login="kim")
        self.assertNotIsInstance(e.exception, slack.NotDelivered)
        with self.assertRaises(slack.NotDelivered):
            Sender(self.ch, log="", tells=False).dm("", "x", kind="io", login="kim")
        with self.assertRaises(slack.NotDelivered):
            Sender(self.ch, tells=False).dm("", "x", kind="job", login="kim", log=False)
        self.assertEqual(self.days(), [])

    def test_a_failed_log_never_fails_the_sent_dm(self):
        sender = Sender(FakeChannel(no_history=True))
        sender.ch.add("x", "#alerts", bot=("BX", "AX"))
        with mock.patch("sys.stderr", io.StringIO()) as err:
            channel, ts = sender.dm("U1", "x", kind="io", login="kim")
        self.assertEqual(sender.ch.at(ts)["channel"], "DU1")
        self.assertIn("the DM to kim (io) was sent; logging it failed", err.getvalue())


class DmCountTests(unittest.TestCase):
    """Each DM counts as sent or failed, a failed log as log_failed, per sender and kind,
    in the sender's textfile (cluster_tools.files.count_in_textfile: read back with
    prom.parse, written atomically): what SlackDmFailing and SlackDmLogFailing read."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = str(Path(d.name) / "slack-dm-cluster-bot.prom")
        self.out = mock.patch("sys.stdout", io.StringIO())
        self.out.start()
        self.addCleanup(self.out.stop)

    def counts(self):
        from cluster_tools import prom

        return {(dict(k[1])["kind"], dict(k[1])["result"]): v for k, v in prom.parse(Path(self.path).read_text()).items()
                if k[0] == "slack_dm_messages_total"}  # fmt: skip

    def test_sent_failed_and_log_failed_add_up_across_senders_runs(self):
        ch = FakeChannel()
        ch.add("x", "#alerts", bot=("BX", "AX"))
        for _ in range(2):  # two runs of one sender, each its own client
            sender = Sender(ch)
            sender.counts = slack.DmCounts(self.path, "cluster-bot")
            sender.dm("U1", "hi", kind="welcome", login="kim")
        broken = Sender(FakeChannel(no_history=True))
        broken.ch.add("x", "#alerts", bot=("BX", "AX"))
        broken.counts = slack.DmCounts(self.path, "cluster-bot")
        with mock.patch("sys.stderr", io.StringIO()):
            broken.dm("U2", "hi", kind="welcome", login="lee")
        failing = Sender(ch)
        failing.counts = slack.DmCounts(self.path, "cluster-bot")

        def refuse(channel, msg, thread_ts=None, metadata=None):
            raise slack.Error("Slack chat.postMessage failed: channel_not_found")

        failing._send = refuse
        with self.assertRaises(slack.Error):
            failing.dm("U3", "hi", kind="idle", login="park")
        self.assertEqual(
            self.counts(), {("welcome", "sent"): "3", ("welcome", "log_failed"): "1", ("idle", "failed"): "1"}
        )
        self.assertIn('sender="cluster-bot"', Path(self.path).read_text())

    def test_a_dry_run_counts_nothing_and_a_run_is_stamped(self):
        client = slack.Slack(
            "", dry_run=True, tells=True, counts=slack.DmCounts(self.path, "slurm-usage-report")
        )
        with mock.patch("urllib.request.urlopen"), self.assertRaises(slack.NotDelivered):
            client.dm("U1", "x", kind="io", login="kim")
        with self.assertRaises(slack.NotDelivered):
            client.dm("", "x", kind="io", login="zed")
        self.assertFalse(Path(self.path).exists())
        client.counts.ran(1700000000)
        self.assertIn(
            'slack_dm_last_success_timestamp_seconds{sender="slurm-usage-report"} 1700000000',
            Path(self.path).read_text(),
        )

    def test_counts_that_cannot_be_written_never_stop_the_dm(self):
        ch = FakeChannel()
        ch.add("x", "#alerts", bot=("BX", "AX"))
        sender = Sender(ch)
        sender.counts = slack.DmCounts("/nonexistent-dir/x.prom", "cluster-bot")
        with mock.patch("sys.stderr", io.StringIO()) as err:
            sender.dm("U1", "hi", kind="welcome", login="kim")
        self.assertIn("the DM counts were not written", err.getvalue())


class ClosingMention(unittest.TestCase):
    """A notice's mention opens its closing line ("궁금한 점은 ... 남겨
    주세요."), read as part of that sentence, not leading the message."""

    ASK = "궁금한 점은 #infra-help 채널에 편하게 남겨 주세요."

    def test_the_last_line_of_the_last_rich_text_opens_with_it(self):
        blocks = [rich.header("공지"), *rich.blocks(f"**팀 QoS**로 제출해 주세요.\n\n{self.ASK}"),
                  {"type": "actions", "elements": []}, rich.context("정책")]  # fmt: skip
        got = slack.mentioning_closing("<!here>", blocks)
        self.assertEqual(rich.read(got), f"공지\n팀 QoS로 제출해 주세요.\n\n<!here> {self.ASK}\n정책")
        self.assertEqual([b["type"] for b in got], [b["type"] for b in blocks], "no block added")

    def test_a_line_break_of_its_own_stays_before_it(self):
        """The docs' feed: a section of its own, a line break, then the sentence."""
        line = {"type": "rich_text_section", "elements": [{"type": "text", "text": "\n"},
                                                           {"type": "text", "text": self.ASK}]}  # fmt: skip
        blocks = [{"type": "rich_text", "elements": [line]}]
        self.assertEqual(rich.read(slack.mentioning_closing("<!here>", blocks)), f"\n<!here> {self.ASK}")

    def test_without_rich_text_it_leads_and_none_changes_nothing(self):
        blocks = [rich.header("공지")]
        self.assertEqual(
            slack.mentioning_closing("<!here>", blocks), slack.mentioning("<!here>", "", blocks)[1]
        )
        self.assertIs(slack.mentioning_closing("", blocks), blocks)

    def test_where_the_mention_stands_changes_nothing_said(self):
        body = rich.blocks(f"내용.\n\n{self.ASK}")
        leading = slack.mentioning("<!here>", "x", body)
        closing = ("<!here> x", slack.mentioning_closing("<!here>", body))
        self.assertEqual(slack.said(*leading), slack.said(*closing))
        self.assertEqual(slack.said(*closing), ("x", rich.read(body)))


class BlockTests(unittest.TestCase):
    def test_a_long_text_is_split_at_lines_and_nothing_is_lost(self):
        # Every line reaches Slack: a dropped one could be the mention that tells an owner.
        rows = [f"row {i:04d} " + "x" * 40 for i in range(200)]
        text = "head\n```\n" + "\n".join(rows) + "\n```"
        parts = [rich.read([b]) for b in slack.sections(text)]
        self.assertGreater(len(parts), 1)
        for p in parts:
            self.assertLessEqual(len(p), 3000)
        lines = [ln for p in parts for ln in p.splitlines() if ln.startswith("row ")]
        self.assertEqual(lines, rows)
        self.assertTrue(
            all(
                e["type"] == "rich_text_preformatted" for b in slack.sections(text)[1:] for e in b["elements"]
            ),
            "a table split in two is a code block in each part",
        )
        self.assertEqual([rich.read([b]) for b in slack.sections("short")], ["short"])
        long = slack.sections("y" * 7000)
        self.assertTrue(all(len(rich.read([b])) <= 3000 for b in long))
        self.assertEqual(
            sum(len(rich.read([b]).replace("\n", "")) for b in long), 7000, "a long line is split, not cut"
        )

    def test_bar(self):
        self.assertEqual(slack.bar(100), "█" * 10 + " 100%")
        self.assertEqual(slack.bar(96), "█" * 9 + "░  96%", "full at 100% alone")
        self.assertEqual(slack.bar(0), "░" * 10 + "   0%")
        self.assertTrue(slack.bar(None).startswith("-"))

    def test_a_korean_cell_takes_two_columns_per_character(self):
        """Padded by len(), a Korean header pushed every column after it out of line."""
        lines = slack.table(("사용자", "GPU"), [("alice", "8")]).splitlines()[1:3]
        self.assertEqual(lines, ["사용자  GPU", "alice   8"])

    def test_table_pads_columns_in_a_code_block(self):
        self.assertEqual(slack.table(("A", "BB"), [("xyz", 1)]), "```\nA    BB\nxyz  1\n```")


if __name__ == "__main__":
    unittest.main()
