"""What comes from outside (a name, a path, a reason, a host's answer, a label) enters a
message only through cluster_tools.slack.escape, and is then shown as it is: never a link,
a mention, a style or an emoji. A value shown literally mentions no one, so the post guard
never refuses it (mentions()); a list Slack pages is read to its end; a Prometheus label
is printable before any reader sees it."""

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import person_alerts, prometheus, rich, slack  # noqa: E402

# What a person or a host could put in a value: links in both forms, every mention,
# styles, an emoji, an entity, an escape, a backtick that would end a code span.
HOSTILE = (
    "[docs](https://evil.example/login)",
    "<https://evil.example|details>",
    "<!here>",
    "<!channel> <!everyone>",
    "<@U0ABC123>",
    "<!subteam^S0ABC>",
    "<#C0ABC>",
    "**bold** _italic_ ~struck~",
    ":smile:",
    "a&lt;b &amp; c\\*",
    "x`<!here>`y",
    "pt_main_thread",
)
# Element types a value must never become.
MARKUP = {"link", "user", "usergroup", "broadcast", "channel", "emoji"}


def elements(blocks):
    """Every rich text element of BLOCKS, at any depth."""
    out = []

    def walk(node):
        if isinstance(node, list):
            for n in node:
                walk(n)
        elif isinstance(node, dict):
            if node.get("type") in MARKUP | {"text"}:
                out.append(node)
            for v in node.values():
                if isinstance(v, (list, dict)):
                    walk(v)

    walk(blocks)
    return out


def markup(text):
    """The markup elements TEXT (Markdown) comes to."""
    return [e for e in elements(rich.blocks(text)) if e["type"] in MARKUP]


class Escape(unittest.TestCase):
    def test_a_value_is_shown_as_itself_and_nothing_else(self):
        for value in HOSTILE:
            with self.subTest(value=value):
                parts = elements(rich.blocks(f"before {slack.escape(value)} after"))
                self.assertEqual([e["type"] for e in parts], ["text"])
                self.assertEqual(parts[0]["text"], f"before {value} after")
                self.assertNotIn("style", parts[0])

    def test_between_backticks_a_value_is_one_code_span(self):
        for value in HOSTILE + ("two\nlines <!here>", "tab\there"):
            with self.subTest(value=value):
                parts = elements(rich.blocks(f"run `{slack.escape(value, code=True)}` now"))
                self.assertEqual([e["type"] for e in parts], ["text", "text", "text"])
                self.assertEqual(parts[1]["style"], {"code": True})
                self.assertEqual(parts[1]["text"], value.replace("\n", " ").replace("\t", " "))

    def test_a_code_span_reads_the_same_in_a_terminal(self):
        """cluster_tools.usage prints the Markdown as it is: a process name with an
        underscore keeps it, no backslash (only what can end the span is escaped)."""
        self.assertEqual(slack.escape("pt_main_thread", code=True), "pt_main_thread")
        self.assertEqual(slack.escape("ray::IDLE", code=True), "ray::IDLE")


class Mentions(unittest.TestCase):
    """mentions() reads what Slack reads: mention elements, and mentions written out in
    the fallback text, mrkdwn and an attachment's text; never a value shown literally."""

    def test_an_escaped_value_is_no_mention_and_posts(self):
        for value in ("<!here>", "<@U0ABC123>", "<!subteam^S0ABC>", "<!channel>"):
            with self.subTest(value=value):
                msg = rich.message(f"alice: {slack.escape(value)}")
                self.assertEqual(slack.mentions(msg), (False, False))
                table = rich.message(slack.table(["FOLDER"], [[value]]))
                self.assertEqual(slack.mentions(table), (False, False))
                self.assertEqual(slack.mentions(rich.message("x", [rich.header(value)])), (False, False))

    def test_a_post_of_an_escaped_value_is_sent_in_any_class(self):
        client = slack.Slack("xoxb-test", dry_run=True)
        with mock.patch("sys.stdout"):
            for cls in ("report", "answer", "kept"):
                self.assertEqual(client.post("#c", f"folder {slack.escape('<!here>')}", cls=cls), "dry-run")
            with self.assertRaises(slack.Error):  # a real one is still refused
                client.post("#c", "<!here> look", cls="report")

    def test_real_mentions_are_found_wherever_slack_reads_them(self):
        self.assertEqual(slack.mentions(rich.message("<@U0ABC123> hi")), (True, False))
        self.assertEqual(slack.mentions(rich.message("<!here> hi")), (False, True))
        mrkdwn = {
            "text": "x",
            "blocks": [{"type": "context", "elements": [{"type": "mrkdwn", "text": "<!here>"}]}],
        }
        self.assertEqual(slack.mentions(mrkdwn), (False, True))
        for field in ("text", "pretext", "title", "fallback", "footer"):
            with self.subTest(field=field):
                msg = {"text": "x", "blocks": [], "attachments": [{field: "fire <!channel>"}]}
                self.assertEqual(slack.mentions(msg), (False, True))
        fields = {
            "text": "x",
            "blocks": [],
            "attachments": [{"fields": [{"title": "a", "value": "<@U0ABC>"}]}],
        }
        self.assertEqual(slack.mentions(fields), (True, False))


class Pages(unittest.TestCase):
    """A list Slack pages (cursored()) is read to the answer whose next_cursor is empty,
    null or absent; a page that fails raises; each asks PAGE, within conversations.list's
    "under 1000"."""

    class Paged(slack.Slack):
        def __init__(self, pages):
            super().__init__("xoxb-test")
            self.pages, self.calls = list(pages), []

        def call(self, method, **params):
            self.calls.append((method, params))
            page = self.pages.pop(0)
            if isinstance(page, Exception):
                raise page
            return page

    def test_every_page_until_the_cursor_ends(self):
        for end in ({"next_cursor": ""}, {"next_cursor": None}, {}, None):
            with self.subTest(end=end):
                last = {"channels": [{"name": "c", "id": "C3"}]}
                if end is not None:
                    last["response_metadata"] = end
                client = self.Paged([
                    {"channels": [{"name": "a", "id": "C1"}], "response_metadata": {"next_cursor": "n1"}},
                    {"channels": [], "response_metadata": {"next_cursor": "n2"}},  # fewer than asked, not the end
                    last,
                ])  # fmt: skip
                self.assertEqual([c["id"] for c in slack.channels(client)], ["C1", "C3"])
                self.assertEqual([p.get("cursor") for _, p in client.calls], [None, "n1", "n2"])
                self.assertTrue(all(p["limit"] == slack.PAGE < 1000 for _, p in client.calls))

    def test_a_next_page_read_before_ends_the_list_as_failed(self):
        """Slack naming the same next page again was asked for it without end."""

        def page(cursor):
            return {"channels": [{"name": "a", "id": "C1"}], "response_metadata": {"next_cursor": cursor}}

        for cursors in (["n1", "n1"], ["n1", "n2", "n1"]):
            client = self.Paged([*map(page, cursors), page("")])
            with self.subTest(cursors), self.assertRaisesRegex(slack.Error, "one read before"):
                list(slack.channels(client))
            self.assertEqual(len(client.calls), len(cursors))

    def test_a_page_that_fails_is_never_taken_for_the_end(self):
        client = self.Paged([
            {"channels": [{"name": "a", "id": "C1"}], "response_metadata": {"next_cursor": "n1"}},
            slack.Error("Slack conversations.list failed: ratelimited"),
        ])  # fmt: skip
        with self.assertRaises(slack.Error):
            slack._look_up(client, "#b")
        client = self.Paged([
            {"messages": [{"ts": "1"}], "response_metadata": {"next_cursor": "n1"}},
            slack.Error("Slack conversations.history failed: internal_error"),
        ])  # fmt: skip
        with self.assertRaises(slack.Error):
            slack.history(client, "C1")

    def test_history_and_replies_read_every_page(self):
        client = self.Paged([
            {"messages": [{"ts": "1"}, {"ts": "2"}], "response_metadata": {"next_cursor": "n1"}},
            {"messages": [{"ts": "3"}]},
        ])  # fmt: skip
        self.assertEqual([m["ts"] for m in slack.replies(client, "C1", "1")], ["2", "3"])
        self.assertEqual(client.calls[0][1]["limit"], slack.PAGE)


class Refusals(unittest.TestCase):
    def test_slacks_refusal_carries_its_code_no_answer_none(self):
        body = mock.MagicMock()
        body.__enter__.return_value = body
        body.read.return_value = json.dumps({"ok": False, "error": "token_revoked"}).encode()
        with mock.patch("urllib.request.urlopen", return_value=body):
            with self.assertRaises(slack.Error) as refused:
                slack.Slack("xoxb-test").call("auth.test")
        self.assertEqual(refused.exception.code, "token_revoked")
        with mock.patch("urllib.request.urlopen", side_effect=TimeoutError("timed out")), \
                mock.patch("time.sleep"):  # fmt: skip
            with self.assertRaises(slack.Error) as lost:
                slack.Slack("xoxb-test").call("auth.test")
        self.assertIsNone(lost.exception.code)


class Labels(unittest.TestCase):
    """A Prometheus label is what a host or a person named (a process's name, a folder):
    printable before any terminal or message shows it (render.printable)."""

    def test_control_characters_in_a_label_never_reach_a_reader(self):
        answer = {"status": "success", "data": {"result": [
            {"metric": {"process": "a\x1b]52;c;eA==\x07", "path": "two\nlines"}, "value": [0, "1"]}]}}  # fmt: skip
        with mock.patch.object(prometheus.Prometheus, "get", return_value=answer):
            got = prometheus.Prometheus("http://p").query("up")
        self.assertEqual(got[0]["metric"], {"process": "a?]52;c;eA==?", "path": "two lines"})


class PersonAlerts(unittest.TestCase):
    """The labels of a person's alert in their DM, the log copy and the usage row."""

    def item(self, rule, **labels):
        return {"rule": rule, "user": "kim", "host": "n1<!here>", "labels": labels}

    def test_no_label_becomes_markup(self):
        for value in HOSTILE:
            with self.subTest(value=value):
                for item in (
                    self.item("tunnel", process=value),
                    self.item("gpu-outside-job", process=value, device=value),
                ):
                    text = person_alerts.dm_text(item)
                    self.assertEqual(markup(text), [], text)
                    self.assertEqual(slack.mentions(rich.message(text)), (False, False))
                    self.assertIn(value.replace("`", ""), rich.read(rich.blocks(text)).replace("`", ""))

    def test_a_plain_name_reads_as_before(self):
        self.assertEqual(person_alerts.fact(self.item("tunnel", process="pt_main_thread")),
                         "터널 프로그램 `pt_main_thread` 실행 중")  # fmt: skip


if __name__ == "__main__":
    unittest.main()
