"""cluster_bot.scopes: the scopes Slack granted the bot token against those it needs, as
metrics and once in the administrators' channel. 2026-11-27: a feature added since the
app's manifest was imported failed with missing_scope at the first person who used it."""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_bot/files"))
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))  # cluster_tools, which the bot imports
sys.path.insert(0, str(ROOT / "tests/lib"))
from ansible_yaml import render, role_defaults  # noqa: E402
from cluster_bot import commands, scopes  # noqa: E402
from cluster_tools.slack import Error  # noqa: E402

CFG = {"channels": {"admin": "C0ADMIN"}, "admin_mention": "<!subteam^S0ADMINS>", "manifest": "/etc/m.json"}


class FakeSlack:
    def __init__(self, granted=None, error=None):
        self.granted, self.error, self.posts = granted, error, []

    def granted_scopes(self):
        if self.error:
            raise Error(self.error)
        return set(self.granted)

    def post(self, channel, text, blocks=None, thread_ts=None, cls=None, key=None, repeat=None):
        assert cls == "action" and key and repeat, "missing scopes are an administrators' action"
        self.posts.append((channel, text))


class Scopes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.state = self.dir / "state.json"

    def run_with(self, slack):
        return scopes.run(CFG, slack, self.dir, self.state, 1000)

    def metrics(self):
        return (self.dir / scopes.TEXTFILE).read_text()

    def test_all_granted_is_quiet(self):
        slack = FakeSlack(set(commands.SCOPES) | {"extra:read"})
        self.assertEqual(self.run_with(slack), [])
        self.assertNotIn("cluster_bot_scope_missing{", self.metrics())
        self.assertIn("cluster_bot_scopes_last_success_timestamp_seconds 1000", self.metrics())
        self.assertEqual(slack.posts, [], "nothing was missing before: nothing to say")

    def test_a_missing_scope_is_a_series_and_told_once(self):
        lacking = sorted(commands.SCOPES)[0]
        slack = FakeSlack(set(commands.SCOPES) - {lacking})
        self.assertEqual(self.run_with(slack), [lacking])
        self.assertIn(f'cluster_bot_scope_missing{{scope="{lacking}"}} 1', self.metrics())
        self.assertEqual(len(slack.posts), 1)
        channel, text = slack.posts[0]
        self.assertEqual(channel, "C0ADMIN")
        self.assertTrue(text.startswith("<!subteam^S0ADMINS> "), "the administrators are mentioned")
        self.assertIn(f"`{lacking}`", text)
        self.assertIn("/etc/m.json", text, "what to import")
        self.run_with(slack)
        self.assertEqual(len(slack.posts), 1, "the same gap is not told again")
        self.run_with(FakeSlack(set(commands.SCOPES)))
        self.assertEqual(json.loads(self.state.read_text()), {"reported": []})

    def test_once_whole_again_it_says_so(self):
        lacking = sorted(commands.SCOPES)[0]
        self.run_with(FakeSlack(set(commands.SCOPES) - {lacking}))
        slack = FakeSlack(set(commands.SCOPES))
        self.run_with(slack)
        self.assertEqual(len(slack.posts), 1)
        self.assertIn("every scope it needs again", slack.posts[0][1])

    def test_slack_not_answering_fails_the_run_and_keeps_the_last_answer(self):
        self.run_with(FakeSlack(set(commands.SCOPES)))
        with self.assertRaises(Error):
            scopes.run(CFG, FakeSlack(error="Slack auth.test failed: timed out"), self.dir, self.state, 5000)
        self.assertIn("cluster_bot_scopes_last_success_timestamp_seconds 1000", self.metrics(), "as it was")

    def test_the_needed_scopes_are_the_manifests(self):
        manifest = commands.manifest("/cluster")
        self.assertEqual(set(manifest["oauth_config"]["scopes"]["bot"]), set(commands.SCOPES))


class AppName(unittest.TestCase):
    """One app per cluster, named <cluster_info.name>-bot whatever it does: in a shared
    workspace each cluster's posts show whose they are, and a post-only app keeps its
    name when it takes the bot's scopes."""

    def test_the_deploy_names_the_app_after_the_cluster(self):
        template = role_defaults("cluster_bot")["cluster_bot_app_name"]
        for info, want in (({"name": "c1-cluster"}, "c1-cluster-bot"), ({"name": ""}, commands.APP_NAME),
                           ({}, commands.APP_NAME)):  # fmt: skip
            with self.subTest(info=info):
                self.assertEqual(render(template, {"cluster_info": info}), want)

    def test_the_deploy_names_the_command_after_the_cluster(self):
        template = role_defaults("cluster_bot")["cluster_bot_command"]
        for info, want in (
            ({"name": "c1-cluster"}, "/c1-cluster"),
            ({"name": ""}, "/cluster"),
            ({}, "/cluster"),
        ):
            with self.subTest(info=info):
                self.assertEqual(render(template, {"cluster_info": info}), want)

    def test_both_manifests_default_to_the_same_name(self):
        self.assertEqual(commands.manifest("/c")["display_information"]["name"], commands.APP_NAME)
        self.assertEqual(commands.posts_manifest()["display_information"]["name"], commands.APP_NAME)


class PostsOnly(unittest.TestCase):
    """A cluster whose Slack app only posts (the second cluster of a shared workspace): the
    administrators' alerts, with the first notices' keeper, and the status reports;
    nothing that listens, and no scope beyond what those call."""

    def test_the_manifest_has_the_posting_scopes_and_nothing_that_listens(self):
        manifest = commands.posts_manifest("c1-cluster-bot")
        self.assertEqual(manifest["display_information"]["name"], "c1-cluster-bot")
        self.assertEqual(manifest["oauth_config"]["scopes"]["bot"], sorted(commands.POST_SCOPES))
        self.assertEqual(set(manifest["features"]), {"bot_user"}, "no slash command, shortcut or Home tab")
        self.assertFalse(manifest["settings"]["socket_mode_enabled"])
        self.assertNotIn("event_subscriptions", manifest["settings"])
        self.assertLessEqual(set(commands.POST_SCOPES), set(commands.SCOPES), "each one the bot's too")

    @staticmethod
    def scopes(methods):
        """The scopes METHODS need (API_SCOPES)."""
        needed = set()
        for method in methods:
            scope = commands.API_SCOPES[method]
            needed.update(scope if isinstance(scope, tuple) else [scope] if scope else [])
        return needed

    def test_the_scopes_are_what_a_round_calls(self):
        """One round of cluster_tools.alert_notices on a channel by #name, then by ID, its
        Web API methods mapped through API_SCOPES; Alertmanager posts and edits
        (chat:write)."""
        sys.path.insert(0, str(ROOT / "tests/lib"))
        from cluster_tools import alert_notices
        from fake_slack import FakeChannel, poster

        for channel in ("#admin", "CADMIN"):
            ch, called = FakeChannel(), {"chat.postMessage", "chat.update"}  # Alertmanager's own
            ts = ch.add(
                "", attachments=[{"title": "Critical: X", "text": "*x*", "footer": alert_notices.FOOTER}]
            )
            ch.add("", attachments=[{"title": "Warning: Y", "text": "*y*", "footer": alert_notices.FOOTER}])
            ch.at(ts)["reply_count"] = 1
            slack, call, send = poster(ch), ch.call, ch.wire

            def record(method, **p):
                called.add(method)
                return call(method, **p)

            def wire(*a, **kw):
                called.add("chat.postMessage")
                return send(*a, **kw)

            ch.call, ch.wire = record, wire
            alert_notices.round_(slack, channel, 1500.0, set(), lambda line: None)
            needed = self.scopes(called)
            with self.subTest(channel=channel):
                self.assertLessEqual(needed, set(commands.POST_SCOPES))
                if channel.startswith("#"):
                    self.assertIn("conversations.list", called, "a name is looked up")
                self.assertIn("conversations.replies", called)
                self.assertIn("bots.info", called)

    def test_the_scopes_are_what_a_status_report_calls(self):
        """A day's message kept, its hour's record appended and its pin moved, as
        cluster_tools.usage_report does."""
        from cluster_tools.slack import append, keep, pin_only
        from fake_slack import FakeChannel, poster

        ch, called = FakeChannel(), {"chat.postMessage"}
        slack, call = poster(ch), ch.call

        def record(method, **p):
            called.add(method)
            return call(method, **p)

        ch.call = record
        for day in ("2026-01-01", "2026-01-02"):
            kept = keep(slack, "CSTATUS", f"gpu-day {day}", (day, []), None)
            kept = keep(slack, "CSTATUS", f"gpu-day {day}", (f"{day} later", []), None, kept)
            append(slack, kept["channel"], kept["ts"], [("hour", [])], f"gpu-day {day} 01:00")
            pin_only(slack, kept["channel"], kept["ts"], "gpu-day", 0)
        self.assertLessEqual({"chat.update", "pins.add", "pins.remove"}, called)
        self.assertLessEqual(self.scopes(called), set(commands.POST_SCOPES))

    def test_the_command_prints_it(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(commands.main(["manifest", "--posts-only", "c1-cluster-bot"]), 0)
        self.assertEqual(json.loads(out.getvalue()), commands.posts_manifest("c1-cluster-bot"))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(commands.main(["manifest", "--posts-only", "a", "b"]), 2)


if __name__ == "__main__":
    unittest.main()
