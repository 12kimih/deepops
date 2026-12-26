"""cluster_bot.channels: each channel's guide (purpose, topic, canvas, bookmarks) kept
from the docs site's channels.json; people's own bookmarks and other channels untouched."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_bot/files"))
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))  # cluster_tools, which the bot imports
from cluster_bot import channels  # noqa: E402


class Refused(RuntimeError):
    pass


class FakeSlack:
    """The Web API the guides call, over one workspace's channels."""

    def __init__(self, existing_canvas=None):
        self.chan = {
            "C1": {"name": "news", "topic": "", "purpose": "", "canvas": existing_canvas, "bookmarks": {}},
            "C2": {"name": "ask", "topic": "", "purpose": "", "canvas": None, "bookmarks": {}},
        }
        self.calls, self.canvases, self.refuse, self.n = [], {}, set(), 0
        if existing_canvas:
            self.canvases[existing_canvas] = "made by hand"

    def _id(self, prefix):
        self.n += 1
        return f"{prefix}{self.n}"

    def call(self, method, **p):
        self.calls.append((method, p))
        if method in self.refuse:
            raise Refused(f"Slack {method} failed: not_allowed")
        c = self.chan.get(p.get("channel") or p.get("channel_id"))
        if method == "auth.test":
            return {"ok": True, "bot_id": "B1", "user_id": "UBOT"}
        if method == "bots.info":
            return {"ok": True, "bot": {"app_id": "A1"}}
        if method == "conversations.list":
            return {"channels": [{"id": i, "name": c["name"]} for i, c in self.chan.items()]}
        if method == "conversations.info":
            tab = {"type": "canvas", "label": c.get("tab", ""), "data": {"file_id": c["canvas"]}}
            if c.get("unnamed"):  # the channel's own canvas as Slack shows some: no ID, its own word
                tab = {"type": "channel_canvas", "label": "Canvas", "id": "channel_canvas"}
            props = {"tabs": [tab]} if c["canvas"] else {}
            props["who_can_manage_tabs"] = c.get("tabs_by", "everyone")
            return {
                "channel": {
                    "topic": {"value": c["topic"]},
                    "purpose": {"value": c["purpose"]},
                    "properties": props,
                }
            }
        if method == "conversations.setTopic":
            c["topic"] = p["topic"]
        elif method == "conversations.setPurpose":
            c["purpose"] = p["purpose"]
        elif method == "conversations.canvases.create" and c.get("tabs_by") == "managers":
            raise Refused("Slack conversations.canvases.create failed: restricted_action")
        elif method == "conversations.canvases.create":
            if c["canvas"]:
                raise Refused("Slack conversations.canvases.create failed: channel_canvas_already_exists")
            c["canvas"] = self._id("F")
            c["tab"] = p["title"]  # named here for good: a rename leaves the tab as it was
            c["unnamed"] = False
            self.canvases[c["canvas"]] = json.loads(p["document_content"])["markdown"]
            return {"canvas_id": c["canvas"]}
        elif method == "canvases.delete":
            del self.canvases[p["canvas_id"]]
            [held] = [x for x in self.chan.values() if x["canvas"] == p["canvas_id"]]
            held["canvas"] = None
        elif method == "canvases.edit":
            if p["canvas_id"] not in self.canvases:
                raise Refused("Slack canvases.edit failed: canvas_not_found")
            [change] = json.loads(p["changes"])
            if change["operation"] == "replace":
                self.assertNoSection(change)
                self.canvases[p["canvas_id"]] = change["document_content"]["markdown"]
        elif method == "bookmarks.list":
            return {"bookmarks": list(c["bookmarks"].values())}
        elif method == "bookmarks.add":
            bid = self._id("Bk")
            c["bookmarks"][bid] = {"id": bid, "title": p["title"], "link": p["link"], "emoji": p["emoji"],
                                   "app_id": None, "last_updated_by_user_id": "UBOT"}  # fmt: skip
            return {"bookmark": c["bookmarks"][bid]}
        elif method == "bookmarks.edit":
            c["bookmarks"][p["bookmark_id"]].update(link=p["link"], emoji=p["emoji"])
        elif method == "bookmarks.remove":
            del c["bookmarks"][p["bookmark_id"]]
        return {}

    def delete_canvas(self, cid):
        """A person deletes the channel's canvas."""
        del self.canvases[self.chan[cid]["canvas"]]
        self.chan[cid]["canvas"] = None

    @staticmethod
    def assertNoSection(change):
        assert "section_id" not in change, "a full replace names no section"

    def made(self, method):
        return [p for m, p in self.calls if m == method]


NAMES = {"announce": "#news", "help": "#ask"}


def guide(topic="Questions go to [[#help]]", markdown="# News\n\nAsk in [[#help]].", bookmarks=None):
    return {
        "purpose": "Notices only",
        "topic": topic,
        "canvas": {"title": "About this channel", "markdown": markdown},
        "bookmarks": bookmarks
        if bookmarks is not None
        else [{"title": "Docs", "url": "https://docs.example.org/", "emoji": ":books:"}],
    }


class Guides(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.tmp.name, "channel-guides.json")
        self.doc = {"channels": {"announce": guide()}}
        self.log = []

    def tearDown(self):
        self.tmp.cleanup()

    def round_(self, slack, names=NAMES, today="2026-01-01", urls=None, bare="help"):
        """One round; the docs of these tests describe the one channel, so it ends saying the
        other has no guide."""
        with self.assertRaisesRegex(RuntimeError, f"without their guide: {bare}"):
            channels.round_(lambda: self.doc, slack, names, self.state, today, self.log.append, urls)
        self.log = [line for line in self.log if "describes no guide" not in line]

    def run_round(self, slack, today="2026-01-01"):
        self.round_(slack, today=today)

    def test_a_round_succeeds_only_when_every_named_channel_has_its_guide(self):
        """2026-12-24: a cluster whose docs site had no slack/ page kept its channels bare,
        every round a success, and nobody heard."""
        self.doc["channels"]["help"] = guide()
        log = []
        channels.round_(lambda: self.doc, FakeSlack(), NAMES, self.state, "2026-01-01", log.append)
        for doc in (None, {}, {"channels": {}}):
            with self.assertRaisesRegex(RuntimeError, "announce, help"):
                channels.round_(lambda d=doc: d, FakeSlack(), NAMES, self.state, "2026-01-01", log.append)
        self.assertIn("the docs site describes no guide for announce, help", log[-1])

    def test_a_service_address_is_filled_from_the_config_or_its_line_left_out(self):
        """The public channels.json holds [[url:dashboard]], never the address."""
        self.doc = {"channels": {"announce": guide(
            markdown="# News\n\n- [Grafana]([[url:dashboard]]): charts\n- [Other]([[url:none]]): x\n",
            bookmarks=[{"title": "Grafana", "url": "[[url:dashboard]]", "emoji": ":chart_with_upwards_trend:"},
                       {"title": "Other", "url": "[[url:none]]", "emoji": ":globe_with_meridians:"}])}}  # fmt: skip
        slack = FakeSlack()
        urls = channels.service_urls({"dashboard_url": "https://grafana.example/"})
        self.round_(slack, urls=urls)
        news = slack.chan["C1"]
        self.assertEqual(
            slack.canvases[news["canvas"]], "# News\n\n- [Grafana](https://grafana.example/): charts\n"
        )
        self.assertEqual([(b["title"], b["link"]) for b in news["bookmarks"].values()],
                         [("Grafana", "https://grafana.example/")], "no address: no bookmark")  # fmt: skip
        self.assertNotIn("[[url:", json.dumps(slack.calls))

    def test_a_channel_gets_its_purpose_topic_canvas_and_bookmarks_once(self):
        slack = FakeSlack()
        self.run_round(slack)
        news = slack.chan["C1"]
        self.assertEqual((news["purpose"], news["topic"]), ("Notices only", "Questions go to #ask"))
        self.assertEqual(slack.canvases[news["canvas"]], "# News\n\nAsk in ![](#C2).")
        self.assertEqual([b["title"] for b in news["bookmarks"].values()], ["Docs"])
        self.assertEqual(slack.made("canvases.access.set")[0]["access_level"], "read")
        self.assertEqual(slack.chan["C2"]["topic"], "", "a channel the site does not describe is left alone")
        self.assertEqual(self.log, [f"announce: canvas {news['canvas']} created"])
        slack.calls.clear()
        self.run_round(slack)
        changed = {m for m, _ in slack.calls} - {"conversations.list", "conversations.info", "bookmarks.list"}
        self.assertEqual(changed, set(), "a converged channel changes nothing the same day")

    def test_the_canvas_is_replaced_when_its_text_changes_and_once_a_day(self):
        slack = FakeSlack()
        self.run_round(slack)
        canvas = slack.chan["C1"]["canvas"]
        slack.canvases[canvas] = "a hand edit"
        self.run_round(slack, "2026-01-02")
        self.assertEqual(slack.canvases[canvas], "# News\n\nAsk in ![](#C2).", "the daily replace undoes it")
        self.doc["channels"]["announce"] = guide(markdown="# News v2")
        self.run_round(slack, "2026-01-02")
        self.assertEqual(slack.canvases[canvas], "# News v2")
        self.assertEqual(len(slack.made("conversations.canvases.create")), 1)

    def test_a_deleted_canvas_is_made_again(self):
        """The stored ID of a canvas a person deleted stopped the channel's guide for
        good: every round's replace failed on it."""
        slack = FakeSlack()
        self.run_round(slack)
        old = slack.chan["C1"]["canvas"]
        slack.delete_canvas("C1")
        self.run_round(slack, "2026-01-02")
        new = slack.chan["C1"]["canvas"]
        self.assertNotEqual(new, old)
        self.assertEqual(slack.canvases[new], "# News\n\nAsk in ![](#C2).")
        self.assertIn(f"announce: canvas {new} created", self.log)
        self.assertFalse(
            [line for line in self.log if "Slack canvases.edit failed" in line and "making" not in line]
        )
        slack.calls.clear()
        self.run_round(slack, "2026-01-02")
        self.assertEqual(slack.made("conversations.canvases.create"), [], "the new ID is kept")

    def test_a_new_title_makes_the_canvas_again_and_only_once(self):
        """Slack names a canvas's tab when it is made; a rename left one channel's tab under
        its old title for weeks while the others read alike (2026-12-26)."""
        slack = FakeSlack()
        self.run_round(slack)
        old = slack.chan["C1"]["canvas"]
        self.doc["channels"]["announce"]["canvas"]["title"] = "The channel's guide"
        self.run_round(slack)
        new = slack.chan["C1"]["canvas"]
        self.assertNotEqual(new, old)
        self.assertEqual((list(slack.canvases), slack.chan["C1"]["tab"]), ([new], "The channel's guide"))
        # A record from before it kept the title is judged by the tab as well.
        state = json.loads(Path(self.state).read_text())
        del state["canvases"]["announce"]["title"]
        Path(self.state).write_text(json.dumps(state))
        self.run_round(slack)
        self.assertEqual(slack.chan["C1"]["canvas"], new, "the tab already says it")
        slack.chan["C1"]["tab"] = "An older title"
        self.run_round(slack)
        self.assertEqual(slack.chan["C1"]["tab"], "The channel's guide")
        # Slack writing a label its own way starts no loop.
        slack.chan["C1"]["tab"] = "THE CHANNEL'S GUIDE"
        made = len(slack.made("conversations.canvases.create"))
        self.run_round(slack, "2026-01-02")
        self.assertEqual(len(slack.made("conversations.canvases.create")), made)

    def test_a_tab_under_slacks_own_word_gets_the_guides_title(self):
        """One status channel's tab read "Canvas" where the others' read the guide's title:
        Slack names no canvas for such a tab, so nothing was compared (2026-12-26)."""
        slack = FakeSlack()
        self.run_round(slack)
        news = slack.chan["C1"]
        old, news["unnamed"] = news["canvas"], True
        state = json.loads(Path(self.state).read_text())
        del state["canvases"]["announce"]["title"]  # a record from before it kept the title
        Path(self.state).write_text(json.dumps(state))
        self.run_round(slack)
        self.assertNotEqual(news["canvas"], old)
        self.assertEqual((list(slack.canvases), news["tab"]), ([news["canvas"]], "About this channel"))
        news["unnamed"], made = True, news["canvas"]
        self.run_round(slack, "2026-01-02")
        self.assertEqual(news["canvas"], made, "made again once, whatever Slack calls it then")

    def test_a_canvas_that_could_not_be_made_again_is_kept(self):
        """A channel whose tabs only its managers may change lost its canvas: Slack let the
        bot delete the old one and refused the new (2026-12-26)."""
        slack = FakeSlack()
        self.run_round(slack)
        slack.chan["C1"]["tabs_by"] = "managers"
        canvas = slack.chan["C1"]["canvas"]
        self.doc["channels"]["announce"]["canvas"].update(title="The channel's guide", markdown="# New")
        self.run_round(slack)
        self.assertEqual((slack.chan["C1"]["canvas"], slack.canvases[canvas]), (canvas, "# New"))
        self.assertTrue([line for line in self.log if "only the channel's managers" in line])

    def test_a_channel_whose_tabs_are_closed_gets_the_rest_and_says_what_to_do(self):
        """Its first canvas refused (restricted_action) took the channel's bookmarks with it,
        and the journal held Slack's code alone."""
        slack = FakeSlack()
        slack.chan["C1"]["tabs_by"] = "managers"
        self.round_(slack, bare="announce, help")
        news = slack.chan["C1"]
        self.assertIsNone(news["canvas"])
        self.assertEqual((news["purpose"], len(news["bookmarks"])), ("Notices only", 1))
        [line] = [line for line in self.log if "restricted_action" in line]
        self.assertIn("one of them opens the channel's details in Slack, Settings", line)
        slack.chan["C1"]["tabs_by"] = "everyone"
        self.run_round(slack)
        self.assertTrue(news["canvas"], "made the next round")

    def test_a_canvas_the_bot_did_not_record_is_taken_over(self):
        slack = FakeSlack(existing_canvas="F9")
        self.run_round(slack)
        self.assertEqual(slack.canvases["F9"], "# News\n\nAsk in ![](#C2).")
        self.assertIn("announce: canvas F9 found in the channel, taken over", self.log)

    def test_a_refused_lock_is_logged_and_the_guide_still_kept(self):
        slack = FakeSlack()
        slack.refuse.add("canvases.access.set")
        self.run_round(slack)
        self.assertTrue(slack.chan["C1"]["canvas"])
        self.assertTrue(any("could not be made read-only" in line for line in self.log))

    def test_only_the_bots_own_bookmarks_are_kept(self):
        slack = FakeSlack()
        slack.chan["C1"]["bookmarks"]["P1"] = {"id": "P1", "title": "Mine", "link": "https://x/", "emoji": ""}
        self.run_round(slack)
        self.doc["channels"]["announce"] = guide(
            bookmarks=[{"title": "Docs", "url": "https://docs.example.org/v2/", "emoji": ":books:"},
                       {"title": "News", "url": "https://docs.example.org/news/", "emoji": ":newspaper:"}]
        )  # fmt: skip
        self.run_round(slack)
        marks = {b["title"]: b["link"] for b in slack.chan["C1"]["bookmarks"].values()}
        self.assertEqual(
            marks,
            {
                "Mine": "https://x/",
                "Docs": "https://docs.example.org/v2/",
                "News": "https://docs.example.org/news/",
            },
        )
        self.doc["channels"]["announce"] = guide(bookmarks=[])
        self.run_round(slack)
        self.assertEqual([b["title"] for b in slack.chan["C1"]["bookmarks"].values()], ["Mine"])

    def test_a_lost_state_adds_no_second_bookmark_and_removes_copies(self):
        """A state file lost re-added every bookmark beside the ones there."""
        slack = FakeSlack()
        self.run_round(slack)
        news = slack.chan["C1"]["bookmarks"]
        copy = dict(next(iter(news.values())), id="Bk99")
        news["Bk99"] = copy  # a copy an earlier lost state made
        os.unlink(self.state)
        self.run_round(slack)
        self.assertEqual([b["title"] for b in news.values()], ["Docs"])
        self.assertEqual(slack.made("bookmarks.add")[1:], [], "nothing added again")

    def test_an_unreadable_site_changes_nothing(self):
        slack = FakeSlack()

        def down():
            raise OSError("no route")

        with self.assertRaises(OSError):
            channels.round_(down, slack, NAMES, self.state, "2026-01-01", self.log.append)
        self.assertEqual(slack.calls, [])

    def test_a_channel_the_bot_cannot_see_is_logged_and_the_others_kept(self):
        slack = FakeSlack()
        self.doc["channels"]["help"] = guide()
        names = dict(NAMES, announce="#gone")
        self.round_(slack, names, bare="announce")
        self.assertIn("announce: #gone: no such channel the bot can see (invite it)", self.log)
        self.assertTrue(slack.chan["C2"]["canvas"])


if __name__ == "__main__":
    unittest.main()
