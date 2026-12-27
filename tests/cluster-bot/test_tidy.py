"""cluster_bot.tidy: the owner's tidy of the channels the bot posts in. A survey says who
posted what; of the messages today's code no longer manages (alerts of an incoming webhook,
notices of another integration, and here a made-up look of the bot's own, OLD_LOOK) the bot's
are deleted with its replies, an integration's are listed with a link to delete by hand
and never tried (Slack's chat.delete acts on the token's bot's messages alone: the fake
refuses the rest as Slack does, tests/lib/fake_slack.py), and an integration's notice
is recorded as announced so the notices round never posts it again."""

import json
from datetime import datetime
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_bot/files"))
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))  # cluster_tools, which the bot imports
from cluster_bot import notices, remove, tidy  # noqa: E402
from cluster_tools import cards, rich, slack as slack_lib  # noqa: E402
from cluster_tools.slack import mentioning, unmentioning  # noqa: E402

sys.path.insert(0, str(ROOT / "tests/lib"))
from fake_slack import FakeChannel  # noqa: E402

ALERTS, NEWS = "#alerts", "#news"
CHANNELS = {"admin": ALERTS, "announce": NEWS, "help": "#help"}
WEBHOOK = ("B9", "A1")  # the app's incoming webhook: its own bot_id, the app's app_id
RETIRED = ("BOLD", "AOLD")  # an older integration the config knows by name
KNOWN = {RETIRED[0]: "the retired notice webhook"}
OTHER = ("BX", "AX")  # another app
SITE = "https://docs.example.org/news/"
# No rule of the code takes a message of the bot's own away, so the tests bring one.
OLD_LOOK = tidy.Rule("admin", "a look of before", lambda m, ctx: unmentioning(m.get("text"))[1].startswith("Old look"),
                     "a test", "a test")  # fmt: skip
ADMINS = "<!subteam^S0123ABCD>"  # the admin mention bans.py puts first


def alert(slack, title="[FIRING:1] DiskFull", bot=WEBHOOK, footer=None):
    """An Alertmanager message: through the webhook (subtype bot_message), or the bot's. As
    Slack shows a webhook's, its text is empty: what it says is in the attachment."""
    attachment = {"title": title, "fallback": title, **({"footer": footer} if footer else {})}
    shown = {} if bot == FakeChannel.BOT else {"subtype": "bot_message"}
    return slack.add("", ALERTS, bot=bot, attachments=[attachment], **shown)


def old_look(slack):
    # As the bot posts to the administrators: the admin mention first (slack.mentioning).
    text, blocks = mentioning(ADMINS, "Old look", rich.blocks("**Old look**\n- a"))
    return slack.add(text, ALERTS, blocks=blocks)


def notice_post(slack, nid, bot=RETIRED):
    blocks = [{"type": "header", "text": {"type": "plain_text", "text": nid}},
              {"type": "actions", "elements": [{"type": "button", "url": f"{SITE}{nid}/"}]}]  # fmt: skip
    return slack.add(nid, NEWS, bot=bot, blocks=blocks)


def notes(*nids):
    """The notices as the bot reads them (notices.notices_of), never a hand copy of its shape."""
    return notices.notices_of({"notices": [{"id": f"{SITE}{n}/", "date": "2026-11-19", "text": n, "blocks": [
        {"type": "header", "text": {"type": "plain_text", "text": n}}]} for n in nids]})  # fmt: skip


def run(slack, dry_run, known=KNOWN, seen=None, posted=("a", "b"), seen_path=None):
    ctx = tidy.Context(FakeChannel.BOT, FakeChannel.USER, known, notes(*posted),
                       {f"{SITE}{n}/": {"date": "2026-11-19"} for n in posted} if seen is None else seen,
                       seen_path)  # fmt: skip
    lines, pauses = [], []
    actions = tidy.tidy(slack, CHANNELS, ctx, lines.append, remove.log("CADMIN"), dry_run=dry_run,
                        pause=pauses.append)  # fmt: skip
    return actions, lines, pauses


class Tidy(unittest.TestCase):
    def setUp(self):
        self.slack = FakeChannel()
        s = self.slack
        self.webhook = alert(s)
        self.webhook_old = alert(s, title=":red_circle: Critical: NodeDown", footer="Alertmanager")
        self.bot_alert = alert(s, title=":red_circle: Critical: NodeDown", footer="Alertmanager",
                               bot=FakeChannel.BOT)  # fmt: skip
        self.old = old_look(s)
        self.enterContext(mock.patch.object(tidy, "RULES", (OLD_LOOK, *tidy.RULES)))
        self.new_bans = s.add("새로 차단된 주소 3개", ALERTS, blocks=[
            {"type": "section", "text": {"type": "mrkdwn", "text": "*새로 차단된 주소 3개*\n호스트별: h 3개"}}])  # fmt: skip
        self.reply_own = s.add("전체 목록", ALERTS, thread_ts=self.old)
        self.reply_person = s.add("thanks", ALERTS, bot=("", ""), user="U1", thread_ts=self.old)
        self.person = s.add("[FIRING:1] pasted by a person", ALERTS, bot=("", ""), user="U2",
                            attachments=[{"title": "[FIRING:1] X"}])  # fmt: skip
        self.foreign_alert = alert(s, bot=OTHER)
        self.retired_a = notice_post(s, "a")
        self.retired_b = notice_post(s, "b")
        self.bot_notice = notice_post(s, "a", bot=FakeChannel.BOT)
        self.other_notice = notice_post(s, "b", bot=OTHER)
        s.add("a question", "#help", bot=("", ""), user="U3")

    def deleted(self):
        return {ts for kind, ts in self.slack.did("chat.delete")}

    def test_the_dry_run_surveys_and_says_what_becomes_of_each_and_changes_nothing(self):
        actions, lines, pauses = run(self.slack, dry_run=True)
        self.assertEqual(self.slack.did("chat.delete"), [])
        self.assertEqual(pauses, [])
        text = "\n".join(lines)
        self.assertIn("bot_id=B9 app_id=A1 subtype=bot_message: 2 messages", text)
        self.assertIn("the app's, not its bot", text)
        self.assertIn("bot_id=BX app_id=AX subtype=bot_message: 1 messages", text)
        self.assertIn("another app's", text)
        self.assertIn("bot_id=BOLD app_id=AOLD: 2 messages", text)
        self.assertIn("the retired notice webhook", text, "a known integration by its name")
        self.assertIn("user=U2: 1 messages", text)
        self.assertEqual(self.doing(actions), self.fates())
        self.assertIn(f"delete {self.old}", text)
        self.assertIn("with 1 replies of the bot; 1 replies of others stay", text)

    def doing(self, actions):
        return {a["ts"]: a["do"] for a in actions}

    def fates(self):
        hand = (self.webhook, self.webhook_old, self.foreign_alert, self.retired_a, self.retired_b,
                self.other_notice)  # fmt: skip
        return {self.old: "delete", self.person: "left", **{ts: "by hand" for ts in hand}}

    def test_the_real_run_decides_the_same_and_tries_only_the_bots_own(self):
        dry, _, _ = run(self.slack, dry_run=True)
        actions, lines, pauses = run(self.slack, dry_run=False)
        self.assertEqual(self.doing(dry), self.fates())
        self.assertEqual(self.doing(actions), self.fates(), "decided before acting, alike in both runs")
        tried = [ts for _, ts in self.slack.did("chat.delete")]
        self.assertEqual(tried, [self.old, self.reply_own], "the parent first; nothing else tried")
        kept = {m["ts"] for m in self.slack.messages}
        for ts in (self.bot_alert, self.new_bans, self.reply_person, self.person, self.webhook,
                   self.foreign_alert, self.retired_a, self.bot_notice, self.other_notice):  # fmt: skip
            self.assertIn(ts, kept)
        self.assertEqual(pauses, [tidy.PAUSE] * 2)
        self.assertTrue(next(a for a in actions if a["ts"] == self.old).get("done"))
        # Logged whole first, with the reply it took.
        [day] = [
            m for m in self.slack.posts("CADMIN") if m["text"].startswith(f"{cards.DAY_LOGS[remove.LOG][0]} ")
        ]
        entry, *copied = self.slack.thread(day["ts"])
        self.assertEqual(len(copied), 2, "the message and its reply, a copy each")
        self.assertIn(f"{tidy.TIDY} deleted a bot message in <#", entry["text"])
        self.assertIn("with 1 of its replies", entry["text"])

    def test_an_integrations_messages_are_counted_and_with_by_hand_each_linked(self):
        """2026-11-30: 173 links a run made the output unreadable; a count per poster by
        default, each link with --by-hand."""
        _, lines, _ = run(self.slack, dry_run=False)
        heads = [line for line in lines if "by hand in the Slack client" in line]
        self.assertEqual(
            heads,
            ["  by hand in the Slack client (an admin), 3 messages (each with its link: --by-hand)"] * 2,
        )
        self.assertFalse([line for line in lines if "slack.example/archives" in line], "no link by default")
        self.assertTrue(
            [line for line in lines if line.startswith("    ") and " by " in line and " to " in line]
        )
        ctx = tidy.Context(FakeChannel.BOT, FakeChannel.USER, KNOWN, notes("a", "b"),
                           {f"{SITE}{n}/": {"date": "2026-11-19"} for n in ("a", "b")})  # fmt: skip
        out = []
        actions = tidy.tidy(self.slack, CHANNELS, ctx, out.append, remove.log("CADMIN"), dry_run=True,
                            pause=lambda _: None, every_link=True)  # fmt: skip
        for a in actions:
            if a["do"] == "by hand":
                self.assertTrue(a["link"].endswith(f"p{a['ts']}"), a)
                self.assertTrue(any(line.startswith(f"    {a['link']}  by hand {a['ts']}") for line in out))

    def test_a_refused_delete_is_said_and_left_and_its_replies_stay(self):
        self.slack.refuse.add(self.old)
        actions, lines, _ = run(self.slack, dry_run=False)
        kept = {m["ts"] for m in self.slack.messages}
        self.assertIn(self.old, kept)
        self.assertIn(self.reply_own, kept)
        self.assertTrue(any("cant_delete_message" in line and "by hand" in line for line in lines))
        self.assertFalse(next(a for a in actions if a["ts"] == self.old).get("done"))

    def test_an_integrations_notice_is_recorded_once_and_never_posted_again(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "notices-seen.json")
            # b was never recorded; a's record is under its URL, as kept before the key
            seen = {f"{SITE}a/": {"date": "2026-11-19", "ts": "1.0"}}
            a_id, b_id = notices.key(f"{SITE}a/"), notices.key(f"{SITE}b/")
            path.write_text(json.dumps(seen))
            _, lines, _ = run(self.slack, dry_run=True, seen=seen, seen_path=str(path))
            self.assertEqual(json.loads(path.read_text()), seen, "the dry run records nothing")
            self.assertIn(f"  would record {b_id} as announced: an integration's copy stands ({self.retired_b})",
                          lines)  # fmt: skip
            run(self.slack, dry_run=False, seen=seen, seen_path=str(path))
            recorded = json.loads(path.read_text())
            self.assertEqual(set(recorded), {a_id, b_id})
            self.assertNotIn("ts", recorded[b_id])
            self.assertEqual(recorded[b_id]["digest"], notes("a", "b")[b_id]["digest"])
            for still in (True, False):  # the copy still there, then deleted by hand
                left = [m for m in self.slack.posts("CNEWS") if still or m["ts"] != self.retired_b]
                plan = notices.plan(left, notes("a", "b"), recorded, FakeChannel.BOT, "2026-11-27",
                                    adopt=True, most=3)  # fmt: skip
                about_b = [a["do"] for a in plan if a.get("id") == b_id]
                self.assertNotIn("post", about_b)
                self.assertNotIn("pin", about_b, "a notice without a post is never pinned")
                if not still:
                    self.assertIn("missing", about_b)
            plan = notices.plan(
                [], notes("a", "b"), recorded, FakeChannel.BOT, "2026-11-27", adopt=True, most=3
            )
            self.assertNotIn(("pin", b_id), [(a["do"], a.get("id")) for a in plan], "nor by the record")

    def test_every_line_names_its_message(self):
        actions, lines, _ = run(self.slack, dry_run=True)
        self.assertTrue(actions)
        for a in actions:
            self.assertTrue(a["text"], a)
            self.assertNotIn(" '':", tidy.describe(a))
        self.assertEqual(next(a for a in actions if a["ts"] == self.webhook)["text"], "[FIRING:1] DiskFull")
        self.assertEqual(next(a for a in actions if a["ts"] == self.old)["text"], "Old look")

    def test_every_poster_line_names_its_newest_message(self):
        _, lines, _ = run(self.slack, dry_run=True)
        posters = [line for line in lines if " messages, " in line and line.startswith("  ")]
        self.assertTrue(posters)
        for line in posters:
            self.assertRegex(line, r", newest: '[^']+'$")
        self.assertTrue(any(line.startswith("  bot_id=B9 ") and line.endswith("newest: ':red_circle: Critical: NodeDown'")
                            for line in posters), posters)  # fmt: skip

    def test_the_title_reads_blocks_then_attachments_then_text(self):
        self.assertEqual(tidy.title({"text": "t", "attachments": [{"fallback": "f"}]}), "f")
        self.assertEqual(tidy.title({"text": "t", "attachments": [{"title": "a", "fallback": "f"}]}), "a")
        self.assertEqual(tidy.title({"text": f"{ADMINS} t"}), "t")
        self.assertEqual(tidy.title({"text": "", "blocks": [{"type": "header", "text": {"text": "h"}}]}), "h")
        self.assertEqual(tidy.title({}), "")

    def test_every_rule_names_a_channel_role_and_why(self):
        for rule in tidy.RULES:
            self.assertIn(rule.channel, ("status", "admin", "help", "announce"))
            self.assertTrue(rule.what and rule.why and callable(rule.match))

    def test_with_the_bot_user_unknown_no_alert_is_taken_for_the_webhooks(self):
        ctx = tidy.Context(FakeChannel.BOT, "", {}, {}, {})
        self.assertEqual(
            [a for a in tidy.plan("admin", self.slack.posts("CALERTS"), ctx) if a["what"] == "an alert"], []
        )

    def test_every_run_ends_saying_what_it_did_or_that_nothing_changed(self):
        actions, _, _ = run(self.slack, dry_run=True)
        self.assertEqual(
            tidy.summary(actions, True),
            "would delete 1 messages, 6 to delete by hand, 1 left; nothing changed",
        )
        self.slack.refuse.add(self.old)
        actions, _, _ = run(self.slack, dry_run=False)
        self.assertEqual(
            tidy.summary(actions, False), "nothing deleted: 1 to delete, 6 to delete by hand, 1 left"
        )
        self.slack.refuse.clear()
        actions, _, _ = run(self.slack, dry_run=False)
        self.assertEqual(tidy.summary(actions, False), "deleted 1 of 1 messages, 6 to delete by hand, 1 left")

    def test_an_unreadable_history_is_said(self):
        slack = FakeChannel(no_history=True)
        for channel in CHANNELS.values():
            slack.add("x", channel)
        _, lines, _ = run(slack, dry_run=True)
        self.assertTrue(any("not readable" in line for line in lines))


class Unmentioning(unittest.TestCase):
    def test_it_is_the_inverse_of_mentioning(self):
        for who in (ADMINS, "<@U0123ABCD>", "<!here>", "<!channel>", "<!subteam^S0123ABCD|admins>"):
            with self.subTest(who=who):
                self.assertEqual(
                    unmentioning(mentioning(who, "새로 차단된 주소 3개")[0]), (who, "새로 차단된 주소 3개")
                )
        self.assertEqual(unmentioning(mentioning("", "x")[0]), ("", "x"))
        self.assertEqual(
            unmentioning("<https://example.org|a link> x"), ("", "<https://example.org|a link> x")
        )


class AlertRepeats(unittest.TestCase):
    """An unresolved alert is said once until it changes; the copies an alert thread holds
    that only repeated the one before go (cluster_tools.alert_notices.repeats), logged
    whole first; a change and the first notice's record stay."""

    def say(self, n, text, **extra):
        """An alert notice of N hosts in the group's thread, as Alertmanager posts it."""
        attachments = [{"title": f":red_circle: Critical: HostDown ({n})", "text": text,
                        "footer": "Alertmanager", "color": "danger"}]  # fmt: skip
        return self.slack.add("", ALERTS, thread_ts=self.group, attachments=attachments, **extra)

    def setUp(self):
        s = self.slack = FakeChannel()
        self.group = alert(s, title=":white_check_mark: Resolved: HostDown (2)", footer="Alertmanager",
                           bot=FakeChannel.BOT)  # fmt: skip
        two, one = "<!subteam^S1> n1 down\nn2 down", "<!subteam^S1> n1 down"
        first = {"event_type": "cluster_record", "event_payload": {"key": f"alert-first {self.group}"}}
        self.record = self.say(2, "n1 down\nn2 down", metadata=first)
        self.hourly = [self.say(2, two), self.say(2, two)]
        self.fewer = self.say(1, one)
        self.again = self.say(1, one)
        self.person = s.add("on it", ALERTS, bot=("", ""), user="U1", thread_ts=self.group)
        s.at(self.group)["reply_count"] = len(s.thread(self.group))
        for other in (NEWS, "#help"):  # the other channels the tidy reads
            s.add("a question", other, bot=("", ""), user="U3")

    def run_tidy(self, dry_run):
        ctx = tidy.Context(FakeChannel.BOT, FakeChannel.USER, alerts=ALERTS)
        lines = []
        actions = tidy.tidy(self.slack, CHANNELS, ctx, lines.append, remove.log("CADMIN"), dry_run=dry_run,
                            pause=lambda _: None)  # fmt: skip
        return actions, lines

    def test_the_repeats_go_and_the_rest_stays(self):
        dry, lines = self.run_tidy(dry_run=True)
        want = {ts: "delete" for ts in (*self.hourly, self.again)}
        self.assertEqual({a["ts"]: a["do"] for a in dry}, want)
        self.assertEqual(self.slack.did("chat.delete"), [])
        self.assertTrue(any("a repeated alert notice" in line for line in lines))
        actions, _ = self.run_tidy(dry_run=False)
        self.assertEqual({a["ts"]: a["do"] for a in actions}, want, "decided alike in both runs")
        self.assertEqual([ts for _, ts in self.slack.did("chat.delete")], [*self.hourly, self.again])
        kept = {m["ts"] for m in self.slack.thread(self.group)}
        self.assertEqual(kept, {self.record, self.fewer, self.person})
        [day] = [
            m for m in self.slack.posts("CADMIN") if m["text"].startswith(f"{cards.DAY_LOGS[remove.LOG][0]} ")
        ]
        self.assertEqual(len(self.slack.thread(day["ts"])) - 1, 3, "each logged whole first")

    def test_no_alert_channel_no_thread_read(self):
        ctx = tidy.Context(FakeChannel.BOT, FakeChannel.USER)
        actions = tidy.tidy(self.slack, CHANNELS, ctx, lambda _: None, remove.log("CADMIN"), dry_run=True)
        self.assertEqual(actions, [])


class Config(unittest.TestCase):
    def test_the_bot_config_names_the_channels_and_the_known_integrations(self):
        sys.path.insert(0, str(ROOT / "tests/lib"))
        from ansible_yaml import load

        cfg = load("roles/cluster_bot/vars/main.yml")["_cluster_bot_cfg"]
        self.assertEqual(cfg["tidy"]["channels"], "{{ slack_channel_targets }}")
        self.assertIn("cluster_bot_known_integrations", cfg["tidy"]["known"])
        self.assertEqual(load("roles/cluster_bot/defaults/main.yml")["cluster_bot_known_integrations"], {})
        retired = load("roles/retired_settings/vars/main.yml")["retired_settings"]
        self.assertIn("cluster_bot_known_integrations", retired["cluster_bot_retired_bot_ids"])

    def test_main_refuses_a_config_without_channels(self):
        import tempfile

        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "config.json")
            path.write_text(json.dumps({"bot_token_file": str(Path(d, "t"))}))
            with self.assertRaises(SystemExit):
                tidy.main([str(path), "--dry-run"])


class Clearances(unittest.TestCase):
    """What the administrators approved clearing goes through its day and no later, and one the
    bot keeps up to date stays whatever its look."""

    def test_a_clearance_takes_its_messages_through_its_day_and_no_later(self):
        one = tidy.Clearance("status", "a report of a look", lambda m, ctx: m["text"] == "Look", "2026-11-26",
                             "approved 2026-12-01")  # fmt: skip
        self.assertEqual(tidy.CLEARANCES, (), "one that has run is taken out again")
        s, found = FakeChannel(), {}
        for when in ("2026-11-26 09:00", "2026-11-27 00:00"):
            m = s.at(s.add("Look", "#status"))
            m["ts"] = m["thread_ts"] = f"{datetime.fromisoformat(when).timestamp():.1f}"
            found[when] = m["ts"]
        ctx = tidy.Context(FakeChannel.BOT, FakeChannel.USER, today="2026-12-01")
        with mock.patch.object(tidy, "CLEARANCES", (one,)):
            planned = tidy.plan("status", s.posts("CSTATUS"), ctx)
        self.assertEqual([(a["ts"], a["what"]) for a in planned], [(found["2026-11-26 09:00"], one.what)])


class Records(unittest.TestCase):
    """A tidy never takes the only copy of a record (after c5d372cc's rule
    took three days' disk reports): each rule says where what it deletes survives, a
    message the bot keeps is never planned, and no rule matches a message the cluster's code
    posts in a channel."""

    def test_each_rule_says_where_what_it_deletes_survives(self):
        for rule in tidy.RULES:
            self.assertTrue(rule.kept_in and rule.kept_in.strip(), rule.what)

    def test_a_kept_message_is_never_planned(self):
        """Whatever a rule says: a rule matching everything plans no message with a key."""
        s = FakeChannel()
        keyed = s.add("x", ALERTS, metadata=slack_lib.marked("any-family 2026-11-29"))
        plain = s.add("x", ALERTS)
        ctx = tidy.Context(FakeChannel.BOT, FakeChannel.USER, today="2026-11-30")
        every = tidy.Rule("admin", "anything", lambda m, c: True, "a test", "a test")
        saved = tidy.RULES
        tidy.RULES = (every,)
        try:
            planned = {a["ts"] for a in tidy.plan("admin", s.posts("CALERTS"), ctx)}
        finally:
            tidy.RULES = saved
        self.assertEqual(planned, {plain})
        self.assertNotIn(keyed, planned)

    def test_no_rule_matches_a_message_the_code_posts(self):
        """Every message the renderers draw (tests/lib/channel_messages.py), posted by the bot
        with no key in every channel the tidy reads: none is planned."""
        import channel_messages

        ctx = tidy.Context(FakeChannel.BOT, FakeChannel.USER, today="2099-01-01")
        for case, messages in channel_messages.posted().items():
            for m in messages:
                s = FakeChannel()
                for role, name in CHANNELS.items() | {("status", "#status")}:
                    found = s.at(s.add(m["text"], name, blocks=m.get("blocks")))
                    planned = tidy.plan(role, [found], ctx)
                    self.assertEqual(planned, [], f"{case} in {role}: {[a['what'] for a in planned]}")

    def test_a_batch_of_copies_with_the_same_block_ids_is_logged_once(self):
        """2026-11-30: a report and its reply carried the same block_id; their copies in one
        log entry were refused (invalid_blocks), and a record per delete took minutes."""
        s = FakeChannel()
        same = [
            {**b, "block_id": f"b{i}"} for i, b in enumerate([cards.title("Old look"), *rich.blocks("x")])
        ]
        for _ in range(30):
            ts = s.add("Old look", ALERTS, blocks=same)
            s.add("p", ALERTS, thread_ts=ts, blocks=same)
        ctx = tidy.Context(FakeChannel.BOT, FakeChannel.USER, today="2026-11-30")
        with mock.patch.object(tidy, "RULES", (OLD_LOOK,)):
            actions = tidy.tidy(s, {"admin": ALERTS}, ctx, [].append, remove.log("CADMIN"), dry_run=False,
                                pause=lambda _: None)  # fmt: skip
        self.assertEqual(sum(1 for a in actions if a.get("done")), 30)
        [day] = [m for m in s.posts("CADMIN") if m["text"].startswith(f"{cards.DAY_LOGS[remove.LOG][0]} ")]
        heads = {
            re.sub(r" \(\d+/\d+\)$", "", m["text"]) for m in s.thread(day["ts"]) if " deleted " in m["text"]
        }
        self.assertEqual(len(heads), 2, "30 deletes in two entries of at most LOG_BATCH")
        heads = sorted(heads)
        self.assertIn("deleted 25 bot messages in <#", heads[0])


if __name__ == "__main__":
    unittest.main()
