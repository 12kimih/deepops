"""scripts/docs/site/channels.py: the Slack channels' guides from slack/<role>.md, every fact from
data/site.json, every link to a page that exists, within Slack's limits."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sitekit  # noqa: E402
import channels  # noqa: E402
import site_facts  # noqa: E402

DATA = dict(
    sitekit.data(),
    services=dict(sitekit.data()["services"], bot=True),
    bot=site_facts.bot({"cluster_bot_command": "/lab-cluster"}),
)
GUIDE = """---
purpose: Notices only
topic: Ask in [[#help]]
title: About
table: notices
bookmark: :books: | Docs | index.md
---
# News

Ask [[admins]] with [[/cluster]]; see [storage](guide/storage.md).
"""


class Guides(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "slack").mkdir()
        (self.root / "docs/guide").mkdir(parents=True)
        (self.root / "docs/index.md").write_text("# x\n")
        (self.root / "docs/guide/storage.md").write_text("# x\n")
        (self.root / "zensical.toml").write_text('[project]\nsite_url = "https://x.example/docs/"\n')
        self.data = dict(
            DATA, chat={"channels": {"announce": "#news", "help": "#ask"}, "admin_group": "@ops"}
        )

    def tearDown(self):
        self.tmp.cleanup()

    def guide(self, text=GUIDE, role="announce"):
        (self.root / "slack" / f"{role}.md").write_text(text)
        return channels.document(self.data, self.root)["channels"][role]

    def test_facts_filled_links_absolute_and_channels_left_for_the_bot(self):
        g = self.guide()
        self.assertEqual(g["topic"], "Ask in [[#help]]")
        self.assertIn("Ask @ops with " + DATA["bot"]["command"], g["canvas"]["markdown"])
        self.assertIn("[storage](https://x.example/docs/guide/storage/)", g["canvas"]["markdown"])
        self.assertEqual(
            g["bookmarks"], [{"title": "Docs", "url": "https://x.example/docs/", "emoji": ":books:"}]
        )

    def test_a_link_to_a_missing_page_is_refused(self):
        with self.assertRaisesRegex(ValueError, "no page docs/guide/gone.md"):
            self.guide(GUIDE.replace("guide/storage.md", "guide/gone.md"))

    def test_an_unknown_placeholder_or_channel_is_refused(self):
        with self.assertRaisesRegex(ValueError, "unknown placeholder"):
            self.guide(GUIDE.replace("[[admins]]", "[[nobody]]"))
        with self.assertRaisesRegex(ValueError, "no such channel role"):
            self.guide(GUIDE.replace("[[#help]]", "[[#lobby]]"))

    def test_a_topic_over_slacks_limit_counts_the_channel_names(self):
        long = "x" * 245 + " [[#help]]"  # 245 + 1 + "#ask" = 250: fits
        self.guide(GUIDE.replace("Ask in [[#help]]", long))
        with self.assertRaisesRegex(ValueError, "251 characters"):
            self.guide(GUIDE.replace("Ask in [[#help]]", "y" + long))

    def test_no_bot_no_command_and_no_slack_no_guides(self):
        """A guide names the bot only where it runs; a cluster whose people are not in its
        Slack (services.slack false) keeps no channel guides at all."""
        self.data = dict(self.data, services=dict(DATA["services"], bot=False), bot={})
        with self.assertRaisesRegex(ValueError, "runs no bot"):
            self.guide()
        self.data = dict(self.data, services=dict(DATA["services"], slack=False))
        with self.assertRaisesRegex(ValueError, "people do not use"):
            self.guide(GUIDE.replace(" with [[/cluster]]", "").replace("[[#help]]", "[[#announce]]"))

    def test_channels_people_do_not_read_have_guides_and_no_page_tells_of_them(self):
        """A cluster that tells nobody has its administrators' channels kept by its bot: the
        site holds their guides, by purpose alone, a guide for each and no other."""
        self.data = dict(self.data, services=dict(DATA["services"], bot=False, slack=False), bot={},
                         chat={"kept": ["admin", "status"]})  # fmt: skip
        text = (
            GUIDE.replace(" with [[/cluster]]", "")
            .replace("table: notices\n", "")
            .replace("#help", "#status")
        )
        with self.assertRaisesRegex(ValueError, "no guide here .status;"):
            self.guide(text, role="admin")
        (self.root / "slack/status.md").write_text(text)
        guide = self.guide(text, role="admin")
        self.assertEqual(guide["topic"], "Ask in [[#status]]")
        self.assertIn("Ask 관리자", guide["canvas"]["markdown"], "no handle in the public data")
        with self.assertRaisesRegex(ValueError, "no such channel"):
            self.guide(text.replace("[[#status]]", "[[#help]]"), role="admin")
        with self.assertRaisesRegex(ValueError, "characters; Slack keeps"):  # any name Slack allows fits
            self.guide(text.replace("Ask in", "x" * 170), role="admin")
        with self.assertRaisesRegex(ValueError, "people are told of no channel"):
            self.guide(text.replace("title: About", "title: About\ntable: alerts"), role="admin")
        self.guide(text, role="admin")
        with self.assertRaisesRegex(ValueError, "no bot keeps .help;"):
            self.guide(text, role="help")

    def test_a_malformed_source_is_refused(self):
        with self.assertRaisesRegex(ValueError, "bookmark is"):
            self.guide(GUIDE.replace(":books: | Docs | index.md", "Docs | index.md"))
        (self.root / "slack/announce.md").unlink()
        with self.assertRaisesRegex(ValueError, "named after one of"):
            self.guide(GUIDE, role="lobby")

    def test_schedules_as_korean_reads_them(self):
        self.assertEqual(channels.when("hourly"), "매시간")
        self.assertEqual(channels.when("Mon *-*-* 09:00:00"), "월요일 09:00")
        self.assertEqual(channels.when("*-*-* 09:30"), "매일 09:30")
        with self.assertRaisesRegex(ValueError, "teach"):
            channels.when("*:0/5")


class ASitesGuides(unittest.TestCase):
    def test_a_guide_builds_with_nothing_left_unfilled(self):
        with sitekit.site() as root:
            doc = channels.document(DATA, root)["channels"]
        self.assertEqual(set(doc), {"help"})
        self.assertNotRegex(json.dumps(doc, ensure_ascii=False), r"\[\[(?!#)")

    def test_the_help_pages_table_names_the_clusters_channels(self):
        with sitekit.site() as root:
            table = channels.help_table(DATA, root)
        self.assertIn(f"`{DATA['chat']['channels']['help']}`", table)
        self.assertNotIn(DATA["chat"]["channels"]["admin"], table, "the admin channel is not listed")
        self.assertNotIn("[[", table, "a guide's table line is filled like its other fields")

    def test_the_status_channel_lists_its_reports_from_the_data(self):
        """slack/status.md listed its report kinds by hand, one of them under an old name."""
        names = channels.fill("[[reports:names]]", DATA)
        self.assertEqual(names, ", ".join(DATA["report_titles"][k] for k in channels.REPORTS))
        self.assertIn(channels.blocks.term(DATA, "idle_job"), channels.fill("[[reports]]", DATA))


if __name__ == "__main__":
    unittest.main()
