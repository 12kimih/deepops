"""What every Slack message the cluster sends holds to:

- Its language is its place's (cluster_tools.slack.LANGUAGE): the administrators' channel
  and the status channel all English, the other places people read Korean. A text copied
  into a log stays as sent.
- An emoji only where cluster_tools.emoji puts one: no large circles, no pointer before
  every step, no icon before a log's title.
"""

import importlib.util
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "roles/cluster_bot/files"))
from cluster_bot import bans_blocks, data_blocks, remove, scopes  # noqa: E402
from cluster_bot import blocks as bot_blocks  # noqa: E402
from cluster_bot.requests import Outcome  # noqa: E402
from cluster_tools import cards, emoji, rich, slack  # noqa: E402
from cluster_tools import usage_report as report  # noqa: E402

HANGUL = re.compile(r"[가-힣]")
# An emoji as Slack reads one in a text: :name:, not inside a word or a metric name
# (job_device:dcgm_gpu_util_ratio:max), the same pattern cluster_tools.rich reads.
EMOJI = re.compile(r"(?<![\w:]):([a-z0-9_+-]*[a-z][a-z0-9_+-]*):(?![\w:])")
CODE = (ROOT / "roles/cluster_tools_lib/files/cluster_tools", ROOT / "roles/cluster_bot/files/cluster_bot")
TEMPLATE = ROOT / "roles/alertmanager/files/slack.tmpl"
# The bot's messages (tests/cluster-bot/test_messages.py) shown in the administrators'
# channel, checked as English below; the rest are read by people.
ADMIN_SHOWN = ("ban list", "new bans", "lifted bans", "held, administrators")
BAN = {"ip": "203.0.113.7", "host": "gpu1", "jail": "sshd", "since": "2026-11-25 10:00"}

_spec = importlib.util.spec_from_file_location("bot_messages", ROOT / "tests/cluster-bot/test_messages.py")
bot_messages = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bot_messages)


def shown(message):
    """What MESSAGE shows, as text: blocks, a view, (text, blocks), [(text, blocks)] or a text."""
    if isinstance(message, str):
        return message
    if isinstance(message, tuple):
        return f"{message[0]}\n{shown(message[1])}"
    if isinstance(message, dict):
        return shown(message.get("blocks") or [message])
    if message and isinstance(message[0], tuple):
        return "\n".join(shown(m) for m in message)
    return rich.read(message)


def admin_messages():
    """(name, message) of everything the cluster posts in the administrators' channel."""
    site_bans, link = {"198.51.100.1": ["2025-01-02", "n1 (sshd)"]}, "https://lab.slack.example/docs/T1/F1"
    yield "ban list", bans_blocks.ban_list([BAN] * 3, site_bans, {"n1": "2026-11-20 03:10"}, link)
    yield "ban list, none", bans_blocks.ban_list([], {}, {})
    yield "ban list, unread", bans_blocks.ban_list([], {}, {"n1": ""})
    yield "new bans", bans_blocks.new_bans([BAN] * 2)
    yield "lifted bans", bans_blocks.lifted_bans([BAN])
    yield "held", bot_blocks.held_admin("alice", "new account bob (team-a)", "k1")
    done = Outcome("done", "x", request={"kind": "join"})
    failed = Outcome("refused", "x", {"error": "GitHub PUT /x: 409 conflict"}, request={"kind": "join"})
    for outcome, approved in ((done, True), (failed, True), (done, False), (Outcome("refused", "x"), True)):
        yield (
            "decided",
            bot_blocks.decided_admin(outcome, approved, "carol"),
        )
    yield "scopes lacking", scopes.message(["bookmarks:read", "pins:write"], [], "/etc/cluster-bot/m.json")
    yield "scopes whole", scopes.message([], ["pins:write"], "/etc/cluster-bot/m.json")
    for key in cards.DAY_LOGS:
        yield f"day log {key}", cards.day_log(key, "2026-11-28", 1)
    yield (
        "delete entry",
        remove.log_entry("alice", "C1", [({"text": "x", "blocks": rich.blocks("x")}, [{"text": "y"}])]),
    )
    yield "dm log line", slack.dm_log_line("disk", "alice", "https://slack.example/p1")
    yield "repeaters", report.render_repeaters(
        ["bob"], {"bob": [{"idle": 90, "held": 120}] * 2},
        [{"label": "1", "user": "bob", "gpus": [("n1", 0)]}],
        {"repeat_weeks": 2, "repeat_idle_gpu_hours": 50, "repeat_idle_share": 0.5},
    )  # fmt: skip
    yield "data log entry", data_blocks.removed_admin("/home/shared/datasets/x", 60, 14)
    yield "data not removed", data_blocks.failed_removal_admin("/home/shared/datasets/x", "SSH failed")


def status_messages():
    """(name, message) of the status channel's reports."""
    yield "weekly", report.render_week([{"user": "alice", "held": 120, "idle": 90}], 5)
    cfg = {"idle_util_threshold": 5, "idle_hours": 2, "cancel_after_hours": 6}
    data = {"jobs": [], "idle": [], "total_gpus": 8, "now": 0, "reasons": [], "pending": {}}
    yield "hourly", report.status_card(data, cfg)
    yield "hourly line", report.hour_line(data, hot=[("n1", ["alice"])])
    yield "hourly record", report.hour_record(data, cfg, hot=[("n1", ["alice"])])
    yield "day summary", report.day_summary("2026-11-28", [report.day_sample(data)])


def korean_messages():
    """(name, message) of what the bot says to people."""
    for name, message in bot_messages.messages():
        if not name.startswith(ADMIN_SHOWN):
            yield name, message


class Language(unittest.TestCase):
    def test_the_places_languages_are_named_once(self):
        self.assertEqual({slack.LANGUAGE[r] for r in ("admin", "status")}, {"en"})
        self.assertEqual({slack.LANGUAGE[r] for r in ("help", "announce", "dm")}, {"ko"})

    def test_the_administrators_and_the_status_channel_are_english(self):
        for name, message in (*admin_messages(), *status_messages()):
            with self.subTest(name):
                text = shown(message)
                self.assertEqual(HANGUL.findall(text), [], f"{name}: {text[:300]}")
                self.assertEqual(
                    rich.problems(message if not isinstance(message, str) else rich.blocks(message)), []
                )

    def test_the_places_people_read_are_korean(self):
        for name, message in korean_messages():
            with self.subTest(name):
                self.assertTrue(HANGUL.search(shown(message)), name)

    def test_a_log_mentions_no_one(self):
        """A day log is read when wanted; a mention would ring for an entry no one acts on."""
        for name, message in admin_messages():
            if "log" in name or "entry" in name or name == "new bans":
                with self.subTest(name):
                    self.assertNotRegex(shown(message), r"<[@!]", name)


class Emoji(unittest.TestCase):
    def test_the_code_names_only_the_policys_emoji(self):
        found = []
        for root in CODE:
            for path in sorted(root.glob("*.py")):
                for n, line in enumerate(path.read_text().splitlines(), 1):
                    for m in EMOJI.finditer(line):
                        if f":{m.group(1)}:" not in emoji.ALLOWED and m.group(1) != "emoji":  # rich's grammar
                            found.append(f"{path.relative_to(ROOT)}:{n}: :{m.group(1)}:")
        self.assertEqual(found, [], "choose emoji in cluster_tools.emoji")

    def test_the_alert_template_uses_the_alert_marks(self):
        used = {f":{m}:" for m in EMOJI.findall(TEMPLATE.read_text())}
        self.assertEqual(used, set(emoji.ALERT.values()))

    def test_every_message_shows_only_the_policys_emoji(self):
        messages = [*admin_messages(), *status_messages(), *korean_messages()]
        for name, message in messages:
            with self.subTest(name):
                used = {f":{m}:" for m in EMOJI.findall(shown(message))}
                self.assertLessEqual(used, emoji.ALLOWED, name)

    def test_the_marks_are_the_circles_and_no_pointer(self):
        """An orange circle warns, a red one is at its limit, a white
        check mark is resolved; no pointer anywhere."""
        self.assertEqual((emoji.STATE["warn"], emoji.STATE["act"]), (":large_orange_circle:", ":red_circle:"))
        self.assertEqual(emoji.ALERT["resolved"], ":white_check_mark:")
        for e in emoji.ALLOWED:
            self.assertNotRegex(e, r"point_")

    def test_a_report_title_has_the_report_mark(self):
        self.assertEqual(cards.status("usage", "now")["text"]["text"], ":bar_chart: Daily GPU usage  now")
        self.assertEqual(cards.title("x")["text"]["text"], "x")

    def test_a_notice_is_its_title_and_its_facts(self):
        """A DM names no command or page to look at: cards.notice adds
        the rule's title and nothing after the facts."""
        text, blocks = cards.notice("disk", "`n1:/home` 사용량 9.5T: 경고 수준 9T 초과")
        self.assertEqual([b["type"] for b in blocks], ["header", "rich_text"])
        self.assertEqual(text, "`n1:/home` 사용량 9.5T: 경고 수준 9T 초과")


if __name__ == "__main__":
    unittest.main()
