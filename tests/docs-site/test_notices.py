"""scripts/docs/site/notices.py: a docs site's notices, their format, their pins, a
notice for every change of the rules, and notices.json as the cluster bot reads it
(rendered and checked by cluster_bot.notices, the bot's own code)."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sitekit  # noqa: E402, F401  (the toolkit on sys.path)
import checks  # noqa: E402
import notices  # noqa: E402

GOOD = """---
date: 2026-11-19
slug: docs-site
categories: [notice, policy]
---

# 제목

- **2026-11-19부터** 요약 **강조**와 [규정](../../policy/index.md#디버깅), [연결](../../start/connect.md).

<!-- more -->

본문.
"""


class ParseTests(unittest.TestCase):
    def test_good(self):
        n = notices.parse("docs/news/posts/2026-11-19-docs-site.md", GOOD)
        self.assertEqual((n.slug, n.categories, n.title), ("docs-site", ["notice", "policy"], "제목"))
        self.assertEqual(
            n.url("https://x.example/docs/"), "https://x.example/docs/news/2026/11/19/docs-site/"
        )

    def test_a_generated_value_reads_as_the_value(self):
        text = GOOD.replace(
            "**2026-11-19부터**",
            "**<!-- BEGIN GENERATED: date:x -->2030-01-02<!-- END GENERATED: date:x -->부터**",
            1,
        )
        summary = notices.parse("docs/news/posts/2026-11-19-docs-site.md", text).summary
        self.assertNotIn("GENERATED", summary)
        self.assertIn("**2030-01-02부터**", summary)

    def test_the_lead_is_a_short_title_and_dated_bullets_only(self):
        """What Slack shows is what people must newly know: no framing sentence, no
        undated item; a bullet's further lines are indented."""
        path = "docs/news/posts/2026-11-19-docs-site.md"
        two = GOOD.replace("<!-- more -->", "  이어지는 줄.\n- **2026-12-09부터** 둘째.\n\n<!-- more -->")
        self.assertIn("둘째", notices.parse(path, two).summary)
        grouped = GOOD.replace("- **2026-11-19부터** 요약", "- **2026-11-19부터**\n  - 요약")
        self.assertIn("  - 요약", notices.parse(path, grouped).summary)
        refused = {
            "framing": GOOD.replace(
                "- **2026-11-19부터**", "바뀐 것을 알려 드립니다.\n\n- **2026-11-19부터**"
            ),
            "undated": GOOD.replace("- **2026-11-19부터** ", "- "),
            "paragraph": GOOD.replace("- **2026-11-19부터** ", ""),
            "unbolded date": GOOD.replace("**2026-11-19부터**", "2026-11-19부터"),
            "long title": GOOD.replace("# 제목", "# " + "가" * (notices.TITLE_MAX + 1)),
        }
        for what, text in refused.items():
            with self.assertRaises(ValueError, msg=what):
                notices.parse(path, text)

    def test_the_lead_is_noun_phrases_with_one_sentence_at_most(self):
        """Owner 2026-12-05: a notice reads as every Slack message of the cluster does, in
        noun phrases; a correction or an apology may be said once, as a bullet of its own."""
        path = "docs/news/posts/2026-11-19-docs-site.md"
        nouns = GOOD.replace(
            "- **2026-11-19부터** 요약",
            "- **2026-11-19부터**\n  - 대상: 내 잡\n  - 한도에 이르면 새 잡 제출 보류. 그 전에 정리 필요",
        )
        self.assertIn("대상: 내 잡", notices.parse(path, nouns).summary)
        sorry = nouns.replace(
            "- **2026-11-19부터**\n",
            "- **2026-11-18** 알려 드린 점검을 진행하지 못했습니다.\n- **2026-11-19부터**\n",
        )
        self.assertIn("진행하지 못했습니다", notices.parse(path, sorry).summary)
        refused = {
            "a sentence in an item": nouns.replace("대상: 내 잡", "내 잡이 취소됩니다."),
            "a request": nouns.replace("대상: 내 잡", "미리 정리해 주세요"),
            "two sentences": sorry.replace("못했습니다.", "못했습니다. 죄송합니다."),
            "a second sentence": sorry.replace("대상: 내 잡", "내 잡이 취소됩니다."),
        }
        for what, text in refused.items():
            with self.assertRaisesRegex(ValueError, "noun phrases", msg=what):
                notices.parse(path, text)
        notices.parse(path, GOOD + "\n자세한 내용입니다.\n")  # below the lead a notice explains in sentences

    def test_a_link_to_another_notice_reads_as_its_page(self):
        """A notice file is served at news/YYYY/MM/DD/slug/, not at its path."""
        text = notices.absolute("- **2026-11-25부터** [지난 공지](2026-11-19-gpu-count-rule.md)", "https://x.example/docs/",
                                "news/posts/2026-11-25-rules-revised.md")  # fmt: skip
        self.assertIn("[지난 공지](https://x.example/docs/news/2026/11/19/gpu-count-rule/)", text)

    def test_errors(self):
        cases = {
            "front matter": "# 제목\n",
            "date": GOOD.replace("2026-11-19\n", "yesterday\n"),
            "slug": GOOD.replace("slug: docs-site", "slug: 문서"),
            "categories": GOOD.replace("[notice, policy]", "[news]"),
            "title": GOOD.replace("# 제목", "제목"),
            "more": GOOD.replace("<!-- more -->", ""),
            "summary": GOOD.replace(
                "- **2026-11-19부터** 요약 **강조**와 [규정](../../policy/index.md#디버깅), [연결](../../start/connect.md).",
                "",
            ),
            "file name": GOOD,
        }
        for what, text in cases.items():
            path = (
                "docs/news/posts/2026-11-19-other.md"
                if what == "file name"
                else "docs/news/posts/2026-11-19-docs-site.md"
            )
            with self.assertRaises(ValueError, msg=what):
                notices.parse(path, text)

    def test_unwrap_joins_paragraph_lines_only(self):
        src = (
            "긴 문장이\n다음 줄로 이어집니다.\n\n- 항목 하나가\n  두 줄입니다\n- 항목 둘\n"
            "강제 줄바꿈\\\n다음\n```\ncode a\ncode b\n```\n끝"
        )
        self.assertEqual(
            notices.unwrap(src),
            "긴 문장이 다음 줄로 이어집니다.\n\n- 항목 하나가 두 줄입니다\n- 항목 둘 강제 줄바꿈\n"
            "다음\n```\ncode a\ncode b\n```\n끝",
        )

    def test_the_message_is_markdown_the_bot_renders(self):
        """The docs converted each notice to Slack blocks with a renderer of their own, a
        second reading of the grammar cluster_tools.rich reads (until 2026-12-10)."""
        n = notices.parse("docs/news/posts/2026-11-19-docs-site.md", GOOD)
        m = notices.message(n, "https://x.example/docs/", "#help")
        self.assertEqual(m["title"], ":mega: 제목")
        self.assertEqual(
            m["markdown"],
            "- **2026-11-19부터** 요약 **강조**와 [규정](https://x.example/docs/policy/#디버깅), "
            "[연결](https://x.example/docs/start/connect/).\n궁금한 점은 #help 채널에 편하게 남겨 주세요.",
        )
        self.assertEqual(
            m["link"], {"text": "자세히 보기", "url": "https://x.example/docs/news/2026/11/19/docs-site/"}
        )
        self.assertIn("공지, 규정", m["context"])
        self.assertEqual(checks.bot_notices().check({"notices": [m]}), [], "the bot posts it as written")
        wrapped = GOOD.replace("요약 **강조**와", "요약\n  **강조**와")
        m = notices.message(
            notices.parse("docs/news/posts/2026-11-19-docs-site.md", wrapped),
            "https://x.example/docs/",
            "#help",
        )
        self.assertTrue(
            m["markdown"].startswith("- **2026-11-19부터** 요약 **강조**와"), "a wrapped item stays one item"
        )

    def test_what_the_bot_cannot_show_is_named(self):
        n = notices.parse(
            "docs/news/posts/2026-11-19-docs-site.md", GOOD.replace("요약 **강조**와", "요약 *강조*와")
        )
        m = notices.message(n, "https://x.example/docs/", "#help")
        self.assertTrue(checks.bot_notices().check({"notices": [m]}), "*one star* shows as typed")


class PinTests(unittest.TestCase):
    """How long a notice stays pinned in Slack: what people must know now, not only the
    newest (before, the bot pinned the newest notice alone, so a rule change came off the
    pins with the next notice of any kind)."""

    PATH = "docs/news/posts/2026-11-19-docs-site.md"

    def notice(self, categories, extra="", dates=None):
        text = GOOD.replace("categories: [notice, policy]", f"categories: [{categories}]" + extra)
        return notices.parse(self.PATH, text, dates)

    def test_a_rule_change_stays_pinned_its_kinds_days(self):
        from datetime import date, timedelta

        self.assertEqual(
            self.notice("policy").pin_until, date(2026, 11, 19) + timedelta(days=notices.PINS["policy"])
        )

    def test_a_plain_notice_is_not_pinned(self):
        self.assertIsNone(self.notice("notice").pin_until)
        self.assertIsNone(self.notice("update").pin_until)

    def test_several_kinds_take_the_longest(self):
        self.assertEqual(self.notice("notice, policy").pin_until, self.notice("policy").pin_until)

    def test_a_maintenance_states_its_end(self):
        with self.assertRaisesRegex(ValueError, "states its end"):
            self.notice("maintenance")
        from datetime import date

        self.assertEqual(self.notice("maintenance", "\npin_until: 2026-12-05").pin_until, date(2026, 12, 5))

    def test_the_end_can_be_a_date_of_the_schedule(self):
        from datetime import date

        n = self.notice("maintenance", "\npin_until: date:downtime", {"downtime": "2026-12-05"})
        self.assertEqual(n.pin_until, date(2026, 12, 5))
        with self.assertRaisesRegex(ValueError, "no such date"):
            self.notice("maintenance", "\npin_until: date:nope", {})

    def test_the_front_matter_overrides_or_turns_it_off(self):
        self.assertIsNone(self.notice("policy", "\npin_until: none").pin_until)
        with self.assertRaisesRegex(ValueError, "before the notice"):
            self.notice("policy", "\npin_until: 2026-01-01")
        with self.assertRaisesRegex(ValueError, "YYYY-MM-DD"):
            self.notice("policy", "\npin_until: soon")

    def test_every_kind_has_a_pin_rule(self):
        self.assertEqual(set(notices.PINS), set(notices.CATEGORIES))


class GitTests(unittest.TestCase):
    """check and export against a throwaway repository."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")
        (self.root / "zensical.toml").write_text('[project]\nsite_url = "https://x.example/docs/"\n')
        (self.root / "docs/policy").mkdir(parents=True)
        (self.root / "docs/news/posts").mkdir(parents=True)
        (self.root / "docs/policy/index.md").write_text("# 규정\n")
        (self.root / "data").mkdir()
        (self.root / "data/site.json").write_text(
            '{"chat": {"channels": {"help": "#help", "announce": "#news"}}}'
        )
        self.commit("base")
        self.base = self.git("rev-parse", "HEAD").strip()

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        return subprocess.run(
            ["git", *args], cwd=self.root, check=True, capture_output=True, text=True
        ).stdout

    def commit(self, msg):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)

    def test_policy_change_needs_notice(self):
        (self.root / "docs/policy/index.md").write_text("# 규정\n\n바뀜\n")
        self.commit("policy")
        self.assertRegex(" ".join(notices.problems(self.root, self.base)), "without a notice")
        (self.root / "docs/news/posts/2026-11-19-docs-site.md").write_text(GOOD)
        self.commit("notice")
        self.assertEqual(notices.problems(self.root, self.base), [])

    def test_a_site_without_news_asks_for_no_notice(self):
        """Owner 2026-12-14: a cluster that tells nobody keeps no news section; its policy
        page is the notice."""
        shutil.rmtree(self.root / "docs/news")
        (self.root / "docs/policy/index.md").write_text("# 규정\n\n바뀜\n")
        self.commit("policy")
        self.assertFalse(notices.keeps_notices(self.root))
        self.assertEqual(notices.problems(self.root, self.base), [])

    def test_snippet_change_needs_notice(self):
        (self.root / "snippets").mkdir()
        (self.root / "snippets/rules.md").write_text("- rule\n")
        self.commit("rule block")
        self.assertTrue(notices.problems(self.root, self.base))

    def test_rule_neutral_edit_can_waive_the_notice(self):
        (self.root / "docs/policy/index.md").write_text("# 규정\n\n문장만 다듬음\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "docs: reword\n\nNo-Notice: wording only, no rule changed")
        self.assertEqual(notices.problems(self.root, self.base), [])

    def test_a_waiver_covers_its_own_commit_only(self):
        """One rewording's trailer waived every other rule change in the same push."""
        (self.root / "docs/policy/index.md").write_text("# 규정\n\n문장만 다듬음\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "docs: reword\n\nNo-Notice: wording only, no rule changed")
        (self.root / "docs/policy/gpu.md").write_text("# GPU\n\n새 규칙\n")
        self.commit("policy: a new rule")
        found = " ".join(notices.problems(self.root, self.base))
        self.assertRegex(found, "without a notice")
        self.assertIn(self.git("rev-parse", "HEAD").strip()[:12], found, "the commit is named")
        self.assertNotIn(self.git("rev-parse", "HEAD~1").strip()[:12], found, "the waived one is not")

    def test_a_removed_policy_page_needs_a_notice(self):
        (self.root / "docs/policy/gpu.md").write_text("# GPU\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "docs: a page\n\nNo-Notice: an empty page")
        base = self.git("rev-parse", "HEAD").strip()
        (self.root / "docs/policy/gpu.md").unlink()
        self.commit("policy: drop the GPU page")
        self.assertRegex(" ".join(notices.problems(self.root, base)), "without a notice")

    def test_export_writes_each_notice_as_the_bot_reads_it(self):
        """The cluster bot posts what this file holds (cluster_bot.notices): one entry per
        notice, its page as the id, its date, its Markdown."""
        (self.root / "docs/news/posts/2026-11-19-docs-site.md").write_text(GOOD)
        out = self.root / "site/notices.json"
        self.assertEqual(notices.export(out, self.root), 0)
        doc = json.loads(out.read_text())
        [n] = doc["notices"]
        self.assertEqual(n["id"], "https://x.example/docs/news/2026/11/19/docs-site/")
        self.assertEqual(n["date"], "2026-11-19")
        self.assertTrue(n["text"])
        self.assertIn("#help 채널에 편하게 남겨 주세요.", n["markdown"])
        self.assertNotIn("blocks", n)
        self.assertEqual(checks.bot_notices().check(doc), [])
        self.assertEqual(doc["pins_max"], notices.PINS_MAX)
        self.assertEqual(
            n["pin_until"],
            f"{notices.parse(notices.POSTS + '/2026-11-19-docs-site.md', GOOD).pin_until:%Y-%m-%d}",
        )

    def test_export_refuses_a_broken_notice(self):
        (self.root / "docs/news/posts/broken.md").write_text("no front matter\n")
        self.assertEqual(notices.export(self.root / "site/notices.json", self.root), 1)
        self.assertFalse((self.root / "site/notices.json").exists())

    def test_a_cluster_without_a_chat_exports_none(self):
        (self.root / "data/site.json").write_text('{"chat": {"channels": {}}}')
        (self.root / "docs/news/posts/2026-11-19-docs-site.md").write_text(GOOD)
        self.assertEqual(notices.export(self.root / "site/notices.json", self.root), 0)
        self.assertFalse((self.root / "site/notices.json").exists())

    def test_a_chat_without_a_channel_for_notices_exports_none(self):
        # Alerts and usage reports only (no announce, no help channel): nothing to post to.
        (self.root / "data/site.json").write_text('{"chat": {"channels": {"admin": "#a", "status": "#s"}}}')
        (self.root / "docs/news/posts/2026-11-19-docs-site.md").write_text(GOOD)
        self.assertEqual(notices.export(self.root / "site/notices.json", self.root), 0)
        self.assertFalse((self.root / "site/notices.json").exists())

    def test_where_to_ask_is_said_only_with_a_help_channel(self):
        (self.root / "data/site.json").write_text('{"chat": {"channels": {"announce": "#news"}}}')
        (self.root / "docs/news/posts/2026-11-19-docs-site.md").write_text(GOOD)
        out = self.root / "site/notices.json"
        self.assertEqual(notices.export(out, self.root), 0)
        [n] = json.loads(out.read_text())["notices"]
        self.assertNotIn("채널에 편하게 남겨 주세요", n["markdown"])

    def test_no_slack_credential_is_read(self):
        source = Path(notices.__file__).read_text()
        self.assertNotIn("WEBHOOK", source)
        self.assertNotIn("urlopen", source)


if __name__ == "__main__":
    unittest.main()
