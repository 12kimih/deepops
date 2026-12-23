"""No tool may flood a channel ("메시지가 넘치지 않도록, 과다로 올라올
수 있는 상황 모두 검사하고 다시 발생하지 않게"). Every channel post goes through
cluster_tools.slack.Slack.post: a top-level one says what it is (CLASSES) or is refused,
each is counted by channel role, class and place, and past POST_BUDGET top-level posts
of the bot in a channel within the hour the rest go in one message's thread. The code
holds to it at every call site."""

import ast
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "tests/lib"))
from cluster_tools import prom, rich, slack  # noqa: E402
from fake_slack import FakeChannel, poster  # noqa: E402
from repo_scan import tracked  # noqa: E402

CODE = [p for p in tracked("roles/*/files/**/*.py", "scripts/**/*.py") if p.suffix == ".py"]


class Posts(unittest.TestCase):
    def setUp(self):
        self.ch = FakeChannel()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.textfile = os.path.join(tmp.name, "slack.prom")
        self.slack = poster(self.ch, counts=slack.DmCounts(self.textfile, "test"),
                            places={"#admin": "admin", "#status": "status", "#help": "help"})  # fmt: skip

    def counted(self):
        return {tuple(sorted(dict(labels).items())): float(v) for (name, labels), v in
                prom.parse(Path(self.textfile).read_text()).items() if name == "slack_posts_total"}  # fmt: skip

    def test_a_top_level_post_says_what_it_is_a_reply_need_not(self):
        with self.assertRaisesRegex(slack.Error, "says what it is"):
            self.slack.post("#admin", "x")
        with self.assertRaisesRegex(slack.Error, "says what it is"):
            self.slack.post("#admin", "x", cls="chatter")
        ts = self.slack.post("#admin", "x", cls="answer")
        self.slack.post("#admin", "y", thread_ts=ts)
        self.assertEqual(len(self.ch.posts("CADMIN")), 1)
        self.assertEqual(len(self.ch.thread(ts)), 1)

    def test_each_post_is_counted_by_role_class_and_place(self):
        ts = self.slack.post("#admin", "x", cls="answer")
        self.slack.post("#admin", "y", thread_ts=ts)
        self.slack.post("#status", "z", cls="report")
        self.slack.post("#other", "w", cls="answer")
        got = self.counted()
        base = (("sender", "test"),)

        def at(role, cls, place):
            return tuple(sorted((*base, ("channel_role", role), ("class", cls), ("place", place))))

        self.assertEqual(got[at("admin", "answer", "top")], 1)
        self.assertEqual(got[at("admin", "reply", "thread")], 1)
        self.assertEqual(got[at("status", "report", "top")], 1)
        self.assertEqual(got[at("other", "answer", "top")], 1, "a channel not in places")

    def test_past_the_budget_the_rest_of_the_hour_goes_in_one_thread(self):
        for i in range(slack.POST_BUDGET):
            self.slack.post("#admin", f"notice {i}", cls="answer")
        a = self.slack.post("#admin", "one more", cls="answer")
        b = self.slack.post("#admin", "and another", cls="answer")
        top = self.ch.posts("CADMIN")
        self.assertEqual(len(top), slack.POST_BUDGET + 1, "one fold message, no more top-level posts")
        fold = top[-1]
        self.assertIn("More than 20 messages within the hour", fold["text"])
        self.assertEqual([m["ts"] for m in self.ch.thread(fold["ts"])], [a, b])
        self.assertEqual(sum(v for k, v in self.counted().items() if ("place", "folded") in k), 2)

    def test_the_fold_speaks_its_channels_language(self):
        for i in range(slack.POST_BUDGET + 1):
            self.slack.post("#status", f"report {i}", cls="report")
        self.assertRegex(self.ch.posts("CSTATUS")[-1]["text"], r"More than \d+ messages within the hour")
        for i in range(slack.POST_BUDGET + 1):
            self.slack.post("#help", f"notice {i}", cls="report")
        self.assertRegex(
            self.ch.posts("CHELP")[-1]["text"],
            r"최근 1시간 메시지 \d+개 초과, (\d{4}-\d\d-\d\d )?\d\d:00까지 이 스레드에 게시",
        )  # dated past midnight

    def test_a_day_log_is_never_folded_and_no_history_never_stops_a_post(self):
        for i in range(slack.POST_BUDGET):
            self.slack.post("#admin", f"notice {i}", cls="answer")
        self.slack.post("#admin", "DM log", cls="log")
        self.assertEqual(self.ch.posts("CADMIN")[-1]["text"], "DM log")
        dark = FakeChannel(no_history=True)
        blind = poster(dark)
        for i in range(slack.POST_BUDGET + 2):
            blind.post("#admin", f"notice {i}", cls="answer")
        self.assertEqual(len(dark.posts("CADMIN")), slack.POST_BUDGET + 2, "counted, not folded")

    def test_every_class_and_the_folds_text_are_named(self):
        self.assertEqual(
            set(slack.CLASSES), {"kept", "notice", "log", "report", "event", "action", "answer", "restored"}
        )
        self.assertEqual(set(slack.FOLD_TEXT), set(slack.LANGUAGE.values()))
        for text in slack.FOLD_TEXT.values():
            self.assertEqual(rich.problems(rich.blocks(text.format(n=1, until="10:00"))), [])


# A post sent around Slack.post: Bolt's client method, or the API method called by name
# (a scope list naming the method is no call).
AROUND = re.compile(r"\bchat_postMessage\(|\bcall\(\s*\"chat\.postMessage\"")


class Mentions(unittest.TestCase):
    """Decision 12 (2026-11-28): a person is told only by DM; only an administrators'
    action mentions their group, once per its key within its repeat; an announcement in
    the announce channel alone besides leads with everyone's mention."""

    def setUp(self):
        self.ch = FakeChannel()
        self.slack = poster(self.ch)

    def test_no_post_mentions_a_person_in_any_class_or_a_reply(self):
        ts = self.slack.post("#admin", "x", cls="report")
        for kw in ({"cls": c} for c in slack.CLASSES):
            with self.subTest(**kw), self.assertRaisesRegex(slack.Error, "told by DM"):
                self.slack.post("#admin", "<@U123> look", **kw, key="k", repeat=1)
        with self.assertRaisesRegex(slack.Error, "told by DM"):
            self.slack.post("#admin", "x", rich.blocks("hi <@U123>"), thread_ts=ts)

    def test_only_an_action_mentions_a_group_and_carries_its_key_and_repeat(self):
        for cls in ("kept", "log", "report", "answer"):
            with self.subTest(cls), self.assertRaisesRegex(slack.Error, "only an administrators' action"):
                self.slack.post("#admin", "<!subteam^S1> look", cls=cls)
        with self.assertRaisesRegex(slack.Error, "only an administrators' action"):
            self.slack.post("#admin", "<!here> look", cls="report")
        with self.assertRaisesRegex(slack.Error, "key and repeat"):
            self.slack.post("#admin", "<!subteam^S1> look", cls="action")
        self.slack.post("#admin", "<!subteam^S1> look", cls="action", key="k", repeat=3600)

    def test_an_announcement_leads_with_its_mention_in_the_announce_channel_only(self):
        news = poster(self.ch, places={"#admin": "admin", "CNEWS": "announce"})
        news.post("CNEWS", *slack.mentioning("<!here>", "공지", rich.blocks("공지")), cls="notice")
        self.assertEqual(self.ch.posts("CNEWS")[0]["text"], "<!here> 공지")
        with self.assertRaisesRegex(slack.Error, "announce channel"):
            news.post("#admin", "<!here> 공지", cls="notice")
        with self.assertRaisesRegex(slack.Error, "told by DM"):
            news.post("CNEWS", "<@U1> 공지", cls="notice")

    def test_an_edit_that_changes_only_the_mention_records_no_earlier_version(self):
        """An earlier notice gaining the channel's mention ("이전 공지들에도
        모두 적용") lost nothing it said: no "이전 내용" reply under each."""
        said = slack.said("공지", rich.blocks("**공지** 본문"))
        self.assertEqual(slack.said(*slack.mentioning("<!here>", "공지", rich.blocks("**공지** 본문"))), said)
        self.assertNotEqual(slack.said("공지", rich.blocks("**공지** 바뀐 본문")), said)

    def test_an_action_is_posted_once_within_its_repeat_by_any_sender(self):
        a = self.slack.post("#admin", "<!subteam^S1> scopes", cls="action", key="scopes x", repeat=3600)
        b = poster(self.ch).post("#admin", "<!subteam^S1> scopes", cls="action", key="scopes x", repeat=3600)
        self.assertEqual(a, b)
        self.slack.post("#admin", "<!subteam^S1> other", cls="action", key="scopes y", repeat=3600)
        self.assertEqual(len(self.ch.posts("CADMIN")), 2)
        self.slack.post("#admin", "<!subteam^S1> again", cls="action", key="scopes x", repeat=0)
        self.assertEqual(len(self.ch.posts("CADMIN")), 3, "no repeat: posted each time")

    def test_a_log_copy_shows_who_was_named_and_rings_no_one(self):
        blocks = rich.blocks("<@U123> and <!subteam^S9> and <!here>")
        shown = rich.read(rich.quiet(blocks))
        self.assertEqual(shown, "@U123 and @S9 and @here")
        self.assertEqual(slack.mentions(rich.message("x", rich.quiet(blocks))), (False, False))
        context = [
            {
                "type": "context",
                "elements": [{"type": "mrkdwn", "text": "by <@U1|kim> for <!subteam^S2|ops>"}],
            }
        ]
        self.assertEqual(rich.quiet(context)[0]["elements"][0]["text"], "by @U1 for @S2")


def calls(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            yield node


class CallSites(unittest.TestCase):
    """The rule holds at the source: a tool cannot post around it."""

    def test_every_post_declares_a_class_or_is_a_reply(self):
        found = []
        for path in CODE:
            for node in calls(ast.parse(path.read_text())):
                func = node.func
                if isinstance(func, ast.Attribute) and func.attr == "post" and node.args:
                    words = {k.arg for k in node.keywords}
                    if not words & {"cls", "thread_ts"} and not any(k.arg is None for k in node.keywords):
                        found.append(f"{path.relative_to(ROOT)}:{node.lineno}")
        self.assertEqual(found, [], "post(..., cls=<one of cluster_tools.slack.CLASSES>) or a reply")

    def test_nothing_posts_around_cluster_tools_slack(self):
        """slack_bolt's client.chat_postMessage, or the method called by name, skips the
        class, the count and the fold."""
        found = []
        for path in CODE:
            if path.name == "slack.py" and path.parent.name == "cluster_tools":
                continue  # Slack._send itself
            found += [f"{path.relative_to(ROOT)}: {m.group(0)}" for m in AROUND.finditer(path.read_text())]
        self.assertEqual(found, [])

    def test_no_play_or_template_posts_to_slack(self):
        """2026-12-01: the maintenance window posted its notice by Ansible's uri, around the
        class, the mention rule, the language and the edits; the announcement is now the
        docs notice the bot posts. Only Alertmanager sends of its own, its first notices kept
        by cluster_tools.alert_notices."""
        sends = re.compile(r"slack\.com/api/chat\.(?:postMessage|update|delete)")
        own = {"roles/alertmanager/templates/alertmanager.yml.j2"}
        files = tracked("roles/**/*.yml", "roles/**/*.j2", "playbooks/**/*.yml", "scripts/**/*.sh")
        found = [str(p.relative_to(ROOT)) for p in files if sends.search(p.read_text())]
        self.assertEqual(sorted(set(found) - own), [])


if __name__ == "__main__":
    unittest.main()
