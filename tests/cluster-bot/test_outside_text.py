"""What people type and hosts answer reaches a channel or a DM only escaped
(cluster_tools.slack.escape): each builder of the bot's messages that takes outside text,
fed every kind of markup, shows it as typed and links, mentions and styles nothing. The
builders are listed here one by one; a new one that takes outside text joins the list."""

import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_handlers  # noqa: F401 - the slack_bolt stand-in, before cluster_bot.app
from test_handlers import CFG, DMs

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_bot/files"))
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_bot import app, bans_blocks, data, data_blocks, remove  # noqa: E402
from cluster_bot import blocks as shared  # noqa: E402
from cluster_bot.bans import UnbanFeature  # noqa: E402
from cluster_bot.requests import Engine, Failed, Outcome  # noqa: E402
from cluster_tools import rich  # noqa: E402
from cluster_tools.slack import Error, mentions  # noqa: E402

# One value of each kind: links both ways, mentions, styles, an emoji.
VALUES = (
    "[클러스터 계정 안내](https://evil.example/login)",
    "<https://evil.example|자세한 상황>",
    "<!here> <!channel>",
    "<@U0ABC123> <!subteam^S0EVIL>",
    "**굵게** _기울임_ :smile:",
)
MARKUP = {"link", "user", "usergroup", "broadcast", "channel", "emoji"}
# The administrators' own mention, which an action leads with (CFG admin_mention).
OWN = {"type": "usergroup", "usergroup_id": "SADMINS"}


def markup(blocks):
    """The markup elements in BLOCKS but the administrators' own mention."""
    out = []

    def walk(node):
        if isinstance(node, list):
            for n in node:
                walk(n)
        elif isinstance(node, dict):
            if node.get("type") in MARKUP and node != OWN:
                out.append(node)
            for v in node.values():
                if isinstance(v, (list, dict)):
                    walk(v)

    walk(blocks)
    return out


class Builders(unittest.TestCase):
    """Each message builder that takes a host's answer or a value someone typed."""

    def check(self, text, value, blocks=None):
        blocks = blocks if blocks is not None else rich.blocks(text)
        self.assertEqual(markup(blocks), [], text)
        self.assertIn(value, rich.read(blocks))

    def test_shared_data_messages(self):
        for v in VALUES:
            with self.subTest(v=v):
                self.check(data_blocks.ended("failed", f"/data/{v}", {"error": v}), v)
                self.check(data_blocks.ended("done", "/data/x", {"file": v, "bytes": 1}), v)
                self.check(data_blocks.notice_dm(f"/data/{v}", 60, 0)[0], v)
                self.check(data_blocks.would_remove_admin(f"/data/{v}", 60, 14), v)
                self.check(data_blocks.removed_admin(f"/data/{v}", 60, 14), v)
                self.check(data_blocks.failed_removal_admin("/data/x", v), v)
                self.check(data_blocks.removed(f"/data/{v}", 60, 14), v)

    def test_the_ban_list_shows_a_declared_bans_note_as_text(self):
        for v in VALUES:
            with self.subTest(v=v):
                listed = bans_blocks.canvas([], {"192.0.2.7": ["2026-01-02", v]}, {}, True)
                [row] = [line for line in listed.splitlines() if "192.0.2.7" in line]
                self.assertEqual(len(re.findall(r"(?<!\\)\|", row)), 5, "no cell of its own")

    def test_a_decision_line(self):
        for v in VALUES:
            with self.subTest(v=v):
                failed = Outcome("refused", "x", {"error": v}, request={"kind": "unban"})
                self.check(shared.decided_admin(failed, True, v), v)
                self.check(shared.decided_admin(failed, False, v), v)

    def test_a_delete_slack_refused(self):
        for v in VALUES:
            with self.subTest(v=v):
                slack = mock.Mock()
                with mock.patch.object(remove, "own", return_value=("B1", "A1")), \
                        mock.patch.object(remove, "message", side_effect=Error(v)):  # fmt: skip
                    said = remove.run(slack, user="U1", name="boss", channel="C1", ts="1", thread_ts=None,
                                      admins={"U1"}, known={}, deletes=None)  # fmt: skip
                self.check(said, v)


class Requests(unittest.TestCase):
    """The request flow end to end (cluster_bot.app with a real Engine and the unban and
    shared data features): what a person typed and what a host answered is escaped into
    every help channel line, administrators' message and DM."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.banned, self.unban_fails = [], None
        self.unban = UnbanFeature({"n1": self.host}, "/example")
        self.data = data.DataFeature(self.store, ["datasets"], "/home/shared")
        self.engine = Engine({"unban": self.unban, "data": self.data}, f"{tmp.name}/pending.json")
        self.dms = DMs()
        self.respond = mock.Mock(return_value=mock.Mock(status_code=200))
        cfg = {**CFG, "prefs_file": f"{tmp.name}/prefs.json"}
        self.app = app.build(cfg, self.engine, None, self.unban, None, self.data, dms=self.dms)

    def host(self, op, *args):
        if op == "list":
            return list(self.banned)
        if self.unban_fails is not None:
            raise self.unban_fails
        return {"unbanned": True}

    def store(self, op, *args):
        return {"entries": {}, "used": 0, "budget": 1 << 50, "kinds": {}} if op == "list" else {}

    def unban_asked(self, reason):
        state = {"ip": {"v": {"value": "192.0.2.7"}}, "reason": {"v": {"value": reason}}}
        handler = self.app.handlers[("view", "unban.submit")]
        handler(ack=mock.Mock(), body={"user": {"id": "UALICE"}},
                view={"state": {"values": state}})  # fmt: skip

    def messages(self):
        out = [(p["text"], p["blocks"]) for p in self.dms.posts]
        out += [
            (text, blocks if blocks is not None else rich.blocks(text))
            for _, text, blocks, *_ in self.dms.sent
        ]
        out += [(sent["text"], sent["blocks"]) for sent in self.dms.edits]
        out += [(call.kwargs["text"], call.kwargs["blocks"]) for call in self.respond.call_args_list]
        return out

    def check(self, value):
        said = self.messages()
        self.assertTrue(said)
        for text, blocks in said:
            self.assertEqual(markup(blocks), [], text)
            self.assertNotIn("<https://evil", text)  # the fallback names it, never links it
        self.assertTrue(any(value in rich.read(blocks) for _, blocks in said), value)

    def test_a_refused_unban_reason(self):
        for v in VALUES:
            with self.subTest(v=v):
                self.setUp()
                self.unban_asked(v)
                self.check(v)

    def test_a_held_unban_then_its_approval_failing_on_the_host(self):
        for v in VALUES:
            with self.subTest(v=v):
                self.setUp()
                self.banned = [{"ip": "192.0.2.7", "since": "2026-01-01 00:00", "jail": "sshd"}]
                self.unban_asked(v)
                admin = [p for p in self.dms.posts if p["channel"] == "#admin"]
                self.assertEqual(len(admin), 1)
                key = next(iter(self.engine._pending()))
                self.unban_fails = Failed(v)
                message = {"ts": "5.0", "text": admin[0]["text"], "blocks": admin[0]["blocks"]}
                self.app.handlers[("action", "request.approve")](
                    ack=mock.Mock(), respond=self.respond, action={"value": key, "action_id": "request.approve"},
                    body={"user": {"id": "UBOSS"}, "channel": {"id": "C0ADMIN"}, "message": message},
                )  # fmt: skip
                self.assertEqual(len(self.dms.edits), 1)
                self.check(v)

    def test_a_data_request_url_and_purpose(self):
        for v in VALUES:
            with self.subTest(v=v):
                self.setUp()
                state = {"category": {"v": {"selected_option": {"value": "datasets"}}}, "name": {"v": {"value": "x"}},
                         "url": {"v": {"value": f"https://a.example {v}"}}, "size": {"v": {"value": "1G"}},
                         "sha256": {"v": {"value": ""}}, "purpose": {"v": {"value": v}}}  # fmt: skip
                self.app.handlers[("view", "data.submit")](ack=mock.Mock(), body={"user": {"id": "UALICE"}},
                                                           view={"state": {"values": state}})  # fmt: skip
                self.check(v)

    def test_no_message_mentions_anyone_but_the_administrators_action(self):
        self.banned = [{"ip": "192.0.2.7", "since": "2026-01-01 00:00", "jail": "sshd"}]
        self.unban_asked("<!here> <@U0ABC123>")
        for p in self.dms.posts:
            person, group = mentions(p)
            self.assertFalse(person)
            self.assertEqual(group, p["cls"] == "action")


if __name__ == "__main__":
    unittest.main()
