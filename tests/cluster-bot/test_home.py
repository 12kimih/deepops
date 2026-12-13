"""The bot's Home tab (cluster_bot.home_blocks.home): one header per part, in the
glossary's nouns; the rule rows the CLI's usage prints, each led by its state's mark; the
commands as lists in sections, never in a context block (small print is for notes); all
within Slack's limits. The owner found it messy (2026-11-27): one section held every rule
row, and one context block every command."""

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_bot/files"))
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))  # cluster_tools, which the bot imports
from cluster_bot import commands, home_blocks, projects_blocks  # noqa: E402
from cluster_tools import disk_usage, emoji, rich, rules  # noqa: E402

# The site's facts are the host's own file (cluster_tools.site: the docs URL a rule's name
# links to, tests/cluster-tools-lib/test_rules.py): none here, so a run reads the same on any host.
_site = mock.patch("cluster_tools.site.info", return_value={})


def setUpModule():
    _site.start()


def tearDownModule():
    _site.stop()


# Slack's limits (Block Kit reference: views, blocks): a Home tab of at most 100 blocks, a
# section's text of 3000 characters and 10 fields, a header's text of 150.
MAX_BLOCKS, MAX_TEXT, MAX_FIELDS, MAX_HEADER = 100, 3000, 10, 150
PROJECT = {"owners": ["alice"], "members": ["bob"], "viewers": [], "purpose": "비전 모델"}


def full():
    rows = [
        rules.row(r.id, "3개", "10개", state, where="로그인 노드")
        for r, state in zip(rules.RULES, rules.STATES * 2)
    ]
    view = home_blocks.home("alice", False, {s.feature for s in commands.SUBCOMMANDS if s.feature}, "/cluster", "<#C1>", "<!subteam^S1>", web=[("Grafana", "https://grafana.example/")],
                            cluster=["sq", "qos", "usage"], usage=rules.lines(rows))  # fmt: skip
    view["blocks"] += projects_blocks.home("alice", {f"p{i}": PROJECT for i in range(5)}, "/home/shared")
    return view


def empty():
    view = home_blocks.home("alice", True, set())
    view["blocks"] += projects_blocks.home("alice", {}, "/home/shared")
    return view


def headers(view):
    return [b["text"]["text"] for b in view["blocks"] if b["type"] == "header"]


class Home(unittest.TestCase):
    def test_each_part_has_its_noun_header(self):
        self.assertEqual(
            headers(full()),
            ["alice님의 클러스터", "내 현황", "잡 알림", "명령", "도움 받기", "공동작업 폴더"],
        )
        self.assertEqual(headers(empty()), ["alice님의 클러스터", "잡 알림", "명령", "공동작업 폴더"])

    def test_within_slacks_limits(self):
        for name, view in (("full", full()), ("empty", empty())):
            self.assertLessEqual(len(view["blocks"]), MAX_BLOCKS, name)
            for b in view["blocks"]:
                if b["type"] == "header":
                    self.assertLessEqual(len(b["text"]["text"]), MAX_HEADER, name)
                if b["type"] == "section":
                    self.assertLessEqual(len((b.get("text") or {}).get("text", "")), MAX_TEXT, name)
                    self.assertLessEqual(len(b.get("fields") or []), MAX_FIELDS, name)
            self.assertEqual(rich.problems(view["blocks"], name), [], "nothing shows raw")

    def test_each_rule_is_a_bullet_marked_by_its_state_not_a_word(self):
        """Owner 2026-11-30: "괜찮음" before every rule read as noise. A bullet each, its mark
        (orange or red) only when something needs a look, the rule's name in bold, then its
        limit and command a level below."""
        shown = rich.read(full()["blocks"])
        for r, state in zip(rules.RULES, rules.STATES * 2):
            if state == "off":  # a rule not run here is left out
                self.assertNotIn(f"{r.title}: 3개", shown)
                continue
            mark = emoji.mark(state)
            stand = rules.UNKNOWN_KO if state == "?" else "3개"
            self.assertIn(f"- {mark}{r.title}: {stand}", shown)
            self.assertNotIn(f"괜찮음 {r.title}", shown)
        self.assertIn("  - 기준: 10개", shown)
        lists = [e for b in full()["blocks"] if b["type"] == "rich_text" for e in b["elements"]
                 if e["type"] == "rich_text_list"]  # fmt: skip
        self.assertTrue(any(e.get("indent") == 1 for e in lists), "the limit and command a level below")

    def test_an_empty_figure_is_left_out(self):
        """Owner 2026-11-30: "확인 불가 (로그인 노드 집계 없음)" told nothing. A rule measured
        only on another host shows its limit and where to look; one not run is left out."""
        bot = rules.elsewhere("login-limits", "메모리 64G", "로그인 노드")
        self.assertEqual(rules.lines([bot]),
                         ["- **로그인 노드 한도**\n  - 기준: 메모리 64G\n  - 내 현황: 로그인 노드에서 `usage login-node`"])  # fmt: skip
        down = rules.unknown("disk", "Prometheus 응답 없음")
        self.assertEqual(
            rules.lines([down]),
            ["- **스토리지 한도**: 확인 불가 (Prometheus 응답 없음)\n  - 자세히: `usage storage`"],
        )
        self.assertEqual(
            rules.lines([rules.row("disk", "", "5 TB", "ok")]), ["- **스토리지 한도**\n  - 기준: 5 TB"]
        )
        self.assertEqual(rules.lines([rules.row("disk", "", "", "off")]), [])

    def test_the_commands_are_lists_not_small_print(self):
        view = full()
        notes = [e["text"] for b in view["blocks"] if b["type"] == "context" for e in b["elements"]]
        self.assertFalse(
            [n for n in notes if "/cluster " in n or "`sq`" in n], "no command list in a context"
        )
        shown = rich.read(view["blocks"])
        for title in (commands.BOT_GROUP, commands.LOGIN_GROUP):
            self.assertIn(title, shown)
        lists = [b for b in view["blocks"] if b["type"] == "rich_text"
                 for e in b["elements"] if e["type"] == "rich_text_list"]  # fmt: skip
        self.assertGreaterEqual(len(lists), 2, "each group a list")
        flat = commands.cluster_lines(["usage"])
        self.assertIn("- `usage storage`: " + disk_usage.COMMAND.summary_ko, flat)
        self.assertFalse([line for line in flat if line.startswith(" ")],
                         "a subcommand an item of the same list, as /cluster's (owner 2026-12-01)")  # fmt: skip
        self.assertIn("- `usage storage`: ", commands.help_lines("/cluster", (), cluster=["usage"]))


if __name__ == "__main__":
    unittest.main()
