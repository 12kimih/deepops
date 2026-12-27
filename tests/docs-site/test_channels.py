"""scripts/docs/site/channels.py: the Slack channels' guides, one text a kind of channel for every
cluster (guides/<role>.md), every fact from data/site.json, every link to a page that exists,
within Slack's limits."""

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1] / "lib")]
import sitekit  # noqa: E402
import channels  # noqa: E402
import site_facts  # noqa: E402
from repo_scan import tracked  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DATA = dict(
    sitekit.data(),
    services=dict(sitekit.data()["services"], bot=True),
    bot=site_facts.bot(
        {"cluster_bot_command": "/lab-cluster", "cluster_bot_github_repo": "lab/config"},
        ("fail2ban", "shared_space"),
    ),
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
        (self.root / "guides").mkdir()
        self.enterContext(mock.patch.object(channels, "GUIDES", self.root / "guides"))
        (self.root / "docs/guide").mkdir(parents=True)
        (self.root / "docs/index.md").write_text("# x\n")
        (self.root / "docs/guide/storage.md").write_text("# x\n")
        (self.root / "zensical.toml").write_text('[project]\nsite_url = "https://x.example/docs/"\n')
        self.data = dict(
            DATA, chat={"channels": {"announce": "#news", "help": "#ask"}, "admin_group": "@ops"}
        )
        (self.root / "guides/help.md").write_text(GUIDE)

    def tearDown(self):
        self.tmp.cleanup()

    def guide(self, text=GUIDE, role="announce"):
        (self.root / "guides" / f"{role}.md").write_text(text)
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

    def test_a_guide_says_only_what_is_so_of_the_cluster(self):
        text = GUIDE.replace("Ask [[admins]] with [[/cluster]]; ", "[[if:requests]]Ask with [[/cluster]].[[end]]\n\n"
                             "- one[[if:!requests]] and [[if:news]]two[[end]] more[[end]]\n[[if:told]]- told[[end]]\n")  # fmt: skip
        self.data["services"] = dict(self.data["services"], notify="slack")
        self.assertIn("Ask with /lab-cluster.\n\n- one\n- told\n", self.guide(text)["canvas"]["markdown"])
        self.data.update(services=dict(DATA["services"], bot=False, notify="none"), bot={},
                         chat={"channels": {"announce": "#news"}})  # fmt: skip
        text = text.replace("[[#help]]", "[[#announce]]")
        self.assertIn("# News\n\n- one and  more\nsee [", self.guide(text)["canvas"]["markdown"])
        for bad, said in (("[[if:rich]]x[[end]]", "no such fact"), ("[[if:told]]x", "stand on one line"),
                          ("x[[end]]", "stand on one line")):  # fmt: skip
            with self.subTest(bad), self.assertRaisesRegex(ValueError, said):
                self.guide(GUIDE + bad)
        with self.assertRaisesRegex(ValueError, "runs no bot"):
            self.guide(GUIDE.replace("#help", "#announce"))

    def test_channels_people_do_not_read_have_guides_and_no_page_tells_of_them(self):
        """A cluster that tells nobody has its administrators' channels kept by its bot: the
        site publishes their guides, by purpose alone, and those of no other."""
        self.data = dict(self.data, services=dict(DATA["services"], bot=False, slack=False), bot={},
                         chat={"kept": ["announce"]})  # fmt: skip
        text = GUIDE.replace(" with [[/cluster]]", "").replace("#help", "#announce")
        guide = self.guide(text)
        self.assertEqual(guide["topic"], "Ask in [[#announce]]")
        self.assertIn("Ask 관리자", guide["canvas"]["markdown"], "no handle in the public data")
        self.assertEqual(list(channels.document(self.data, self.root)["channels"]), ["announce"])
        with self.assertRaisesRegex(ValueError, "no such channel"):
            self.guide(text.replace("[[#announce]]", "[[#help]]"))
        with self.assertRaisesRegex(ValueError, "characters; Slack keeps"):  # any name Slack allows fits
            self.guide(text.replace("Ask in", "x" * 170))

    def test_a_malformed_source_is_refused(self):
        with self.assertRaisesRegex(ValueError, "bookmark is"):
            self.guide(GUIDE.replace(":books: | Docs | index.md", "Docs | index.md"))
        with self.assertRaisesRegex(ValueError, "needs title"):
            self.guide(GUIDE.replace("title: About\n", ""))

    def test_schedules_as_korean_reads_them(self):
        self.assertEqual(channels.when("hourly"), "매시간")
        self.assertEqual(channels.when("Mon *-*-* 09:00:00"), "월요일 09:00")
        self.assertEqual(channels.when("*-*-* 09:30"), "매일 09:30")
        with self.assertRaisesRegex(ValueError, "teach"):
            channels.when("*:0/5")


class OneHour(unittest.TestCase):
    """When a report comes stands in its schedule alone (roles/slurm_usage_report): the topic, the
    canvas and the pages are filled from it, and no text beside them names an hour."""

    HOUR = re.compile(r"\b[0-2]?\d:[0-5]\d\b")

    def test_the_guides_say_the_schedules_hours_and_type_none(self):
        for path in sorted(channels.GUIDES.glob("*.md")):
            with self.subTest(guide=path.name):
                self.assertEqual(self.HOUR.findall(path.read_text()), [])
        reports = {
            "usage": "hourly",
            "disk": "*-*-* 01:02:00",
            "weekly": "Tue *-*-* 03:04:00",
            "monthly": "*-*-05 06:07:00",
        }
        data = dict(DATA, reports=reports, report_titles={k: k for k in reports})
        for shown in (channels.fill("[[reports:inline]]", data), channels.fill("[[reports]]", data)):
            for when in ("매일 01:02", "화요일 03:04", "매월 5일 06:07"):
                self.assertIn(when, shown)
            self.assertEqual(len(self.HOUR.findall(shown)), 3, "no other")

    def test_the_operators_page_names_the_roles_hours(self):
        role = yaml.safe_load((ROOT / "roles/slurm_usage_report/defaults/main.yml").read_text())
        cluster = yaml.safe_load((ROOT / "roles/deploy_defaults/defaults/main.yml").read_text())
        page = (ROOT / "docs/slurm-cluster/slurm-monitor.md").read_text()
        text = " ".join(
            page[
                page.index("The reports go by the calendar") : page.index(
                    "On the first of every month it posts"
                )
            ].split()
        )
        at = [
            role[f"slurm_usage_report_{run}_schedule"].split()[-1][:5]
            for run in ("disk", "weekly", "monthly")
        ]
        at.append(cluster["cluster_morning_time"][:5])
        self.assertEqual(set(self.HOUR.findall(text)), set(at))
        for path in tracked(
            "roles/cluster_tools_lib/files/cluster_tools/*.py", "roles/cluster_bot/files/cluster_bot/*.py"
        ):
            self.assertNotIn("09:00", (ROOT / path).read_text(), path)


# What each cluster is, as far as the guides go: one that serves people, one that has no
# channel to ask in, one that tells nobody.
CLUSTERS = {
    "serves": ({"bot": True, "slack": True, "notify": "slack", "shared_space": True},
               {"channels": {r: f"#{r}" for r in channels.ROLES}, "admin_group": "@ops"}),
    "asks": ({"bot": True, "slack": True, "notify": "slack", "shared_space": False},
             {"channels": {"admin": "#a", "status": "#s"}, "admin_group": "@ops"}),
    "tells nobody": ({"bot": False, "slack": False, "notify": "none", "shared_space": False},
                     {"kept": ["admin", "status"]}),
}  # fmt: skip


def guides(cluster):
    """channels.json's channels for CLUSTERS[CLUSTER]."""
    services, chat = CLUSTERS[cluster]
    data = dict(DATA, chat=chat, services=dict(DATA["services"], **services))
    data["bot"] = DATA["bot"] if services["bot"] else {}
    with sitekit.site() as root:
        return channels.document(data, root)["channels"]


class TheGuides(unittest.TestCase):
    def test_every_cluster_has_a_guide_for_each_of_its_channels_and_no_other(self):
        for cluster, (_, chat) in CLUSTERS.items():
            with self.subTest(cluster):
                doc = guides(cluster)
                self.assertEqual(set(doc), set(chat.get("channels") or chat.get("kept")))
                self.assertNotRegex(json.dumps(doc, ensure_ascii=False), r"\[\[(?!#)")

    def test_the_guides_of_one_kind_of_channel_are_alike_in_every_cluster(self):
        """2026-12-26: the administrators' channels of three clusters named two pinned
        messages, one or none, and logs of three names, each from its own site's text."""
        seen = {cluster: guides(cluster) for cluster in CLUSTERS}
        for role in ("admin", "status"):
            of_role = [doc[role] for doc in seen.values()]
            self.assertEqual(len({g["canvas"]["title"] for g in of_role}), 1)
            heads = {tuple(re.findall(r"(?m)^#+ .*", g["canvas"]["markdown"])) for g in of_role}
            self.assertEqual(len(heads), 1, "the same sections in the same order")
            self.assertEqual(len({g["topic"].split(" | ")[0] for g in of_role}), 1)

    def test_a_cluster_that_tells_nobody_promises_no_message_and_no_command(self):
        said = json.dumps(guides("tells nobody"), ensure_ascii=False)
        self.assertNotRegex(said, r"(?<![A-Za-z])DM(?![A-Za-z])|신청|/lab-cluster unban|알려 주세요")
        self.assertIn("sudo cluster-bot unban", said)
        self.assertIn("/lab-cluster unban", json.dumps(guides("asks"), ensure_ascii=False))

    def test_the_administrators_guide_names_the_posts_as_they_are_titled(self):
        for path in ("roles/cluster_bot/files", "roles/cluster_tools_lib/files"):
            sys.path.insert(0, str(sitekit.ROOT / path))
        from cluster_bot import bans_blocks, blocks
        from cluster_tools import cards

        said = guides("serves")["admin"]["canvas"]["markdown"]
        for title in (cards.TITLES["open_alerts"], cards.DAY_LOGS["dm-log"][0], bans_blocks.LIST_TITLE,
                      bans_blocks.INITIAL, blocks.held_admin("a", "b", "k")[0].split(":")[0]):  # fmt: skip
            self.assertIn(f"`{title}`", said)

    def test_the_status_guide_names_the_reports_that_stay_pinned(self):
        sys.path.insert(0, str(sitekit.ROOT / "roles/cluster_tools_lib/files"))
        from cluster_tools import cards

        said = guides("serves")["status"]["canvas"]["markdown"]
        pinned = re.findall(r"(?m)^- (.*)$", said.split("## 고정 메시지")[1].split("\n## ")[0])
        self.assertEqual(pinned, [DATA["report_titles"][k] for k in cards.PINNED_REPORTS])


class ASitesGuides(unittest.TestCase):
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
