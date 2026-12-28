"""A cluster that tells no one (cluster_notify_medium none) sends no person anything:
every way to Slack is one client, which takes only what is known to reach no person unless its
maker says the cluster tells people; every maker of a client is named here with how it decides,
and each is driven on such a cluster with the network recorded; people's side of the bot is not
installed there, and would be refused each call if it ran; no channel setting may hold a
person."""

import ast
import contextlib
import io
import json
import re
import sys
import tempfile
import types
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [
    str(ROOT / p) for p in ("roles/cluster_bot/files", "roles/cluster_tools_lib/files", "tests/lib")
]
from ansible_yaml import condition, load, render, role_variables  # noqa: E402
from cluster_bot import app, commands, rounds, sender  # noqa: E402
from cluster_tools import job_notice, maintenance_window, slack, usage_report  # noqa: E402
from repo_scan import tracked  # noqa: E402
from tool_config import REPORT  # noqa: E402

# Every place that makes a client, and whether it says how the cluster tells people: one
# that does not ("") tells no one, whatever the cluster. A new sender is added here, and
# to the ones driven below when it says so.
TOOLS = "roles/cluster_tools_lib/files/cluster_tools"
BOT = "roles/cluster_bot/files/cluster_bot"
MAKERS = {
    f"{TOOLS}/usage_report.py": "notices.tells(notify_of(cfg))",
    f"{TOOLS}/maintenance_window.py": "self.tells_people()",
    f"{TOOLS}/job_notice.py": "tells",
    f"{BOT}/sender.py": "tells(cfg)",
    f"{BOT}/scopes.py": "",
    f"{BOT}/notices.py": "tells(cfg)",
    f"{BOT}/tidy.py": "",
    f"{BOT}/restyle.py": "tells(cfg)",
    f"{BOT}/restore.py": "",
}
# The files that name Slack's addresses: the client; Alertmanager's own sender, whose one
# channel is slack_alert_channel; the deploy's lookup of the administrators' group; where
# Grafana sends a browser to sign in.
ADDRESSES = {"roles/grafana/vars/main.yml", f"{TOOLS}/slack.py", "roles/alertmanager/templates/alertmanager.yml.j2",
             "roles/slack_defaults/vars/main.yml"}  # fmt: skip
CODE = ("roles", "playbooks", "scripts", "plugins")
MEMBER, DM = "U0PERSON", "D0PERSON"
# Slack's own methods that reach a person or may, by its list (https://docs.slack.dev/reference/methods,
# read 2026-12-26), and one it has not: the client judges none of them by name, it takes only
# those it knows.
REACHING = (
    "conversations.open", "conversations.invite", "conversations.inviteShared", "conversations.create",
    "conversations.kick", "views.open", "views.publish", "views.push", "views.update", "dialog.open",
    "chat.postEphemeral", "chat.scheduleMessage", "chat.meMessage", "chat.startStream", "chat.appendStream",
    "chat.stopStream", "chat.unfurl", "files.upload", "files.completeUploadExternal", "files.remote.share",
    "files.sharedPublicURL", "reminders.add", "reactions.add", "calls.add", "calls.participants.add",
    "canvases.create", "slackLists.access.set", "slackLists.items.create", "todos.create",
    "assistant.threads.setStatus", "agents.conversations.create", "agents.sessions.setStatus",
    "usergroups.users.update", "admin.users.invite", "admin.conversations.invite", "users.profile.set",
    "workflows.triggers.permissions.add", "apps.collaborators.add", "response_url", "a.methodOfNextYear", "",
)  # fmt: skip


class Wire:
    """urllib's urlopen: every request recorded as (method, its parameters), none answered
    but with ok and an ID of each kind."""

    def __init__(self):
        self.sent = []

    def __call__(self, req, timeout=None):
        url = req if isinstance(req, str) else req.full_url
        data = b"" if isinstance(req, str) else req.data or b""
        self.sent.append((url.removeprefix(slack.API), dict(urllib.parse.parse_qsl(data.decode()))))
        body = {"ok": True, "ts": "1.0", "channel": {"id": "C0"}, "bot_id": "B0", "user_id": "U0BOT",
                "bot": {"app_id": "A0"}, "messages": [], "channels": [], "user": {"id": MEMBER}}  # fmt: skip
        return contextlib.closing(io.BytesIO(json.dumps(body).encode()))

    def to_people(self):
        return [(m, p) for m, p in self.sent if slack.reaches_person(m, p) or m.startswith("users.lookup")]


class Sent(unittest.TestCase):
    def setUp(self):
        self.wire = Wire()
        patch = mock.patch.object(slack.urllib.request, "urlopen", self.wire)
        patch.start()
        self.addCleanup(patch.stop)
        for stream in ("stdout", "stderr"):
            quiet = mock.patch(f"sys.{stream}", io.StringIO())
            quiet.start()
            self.addCleanup(quiet.stop)


class TheClient(Sent):
    def test_one_that_was_not_told_reaches_no_person_by_any_method(self):
        client = slack.Slack("xoxb-x")
        self.assertFalse(client.tells, "a maker that says nothing tells no one")
        for method in REACHING:
            with self.subTest(method), self.assertRaisesRegex(slack.Error, "tells no one"):
                client.call(method, channel="C0", users=MEMBER)
        for place in (DM, MEMBER, "W0PERSON", "@kim", "kim", "", f" {MEMBER}", f"{MEMBER},C0", f"C0\n{DM}"):
            for method in ("chat.postMessage", "chat.update"):
                with self.subTest(place=place, method=method), self.assertRaisesRegex(slack.Error, "tells no one"):  # fmt: skip
                    client.call(method, channel=place, text="x")
            with self.assertRaises(slack.Error):
                client.post(place, "x", cls="report")
        with self.assertRaises(slack.Error):
            client.dm_channel(MEMBER)
        self.assertEqual(self.wire.to_people(), [], "refused here, before Slack is asked")
        self.assertFalse([m for m, _ in self.wire.sent if m.startswith("chat.")])

    def test_one_that_answers_reaches_the_one_who_asked_alone(self):
        """A bot of the administrators' alone: a form by the trigger of their own command, the
        open form by its ID, an answer only they see. Nothing else, however it is put."""
        client = slack.Slack("xoxb-x", answers=True)
        mine = [
            ("views.open", {"trigger_id": "1.2", "view": "{}"}),
            ("views.update", {"view_id": "V1", "view": "{}"}),
            ("response_url", {"text": "x"}),
            ("response_url", {"text": "x", "response_type": "ephemeral", "replace_original": False}),
        ]
        for method, params in mine:
            client.permit(method, params)
            with self.assertRaises(slack.Error):
                slack.Slack("xoxb-x").permit(method, params)
        others = [
            ("response_url", {"text": "x", "response_type": "in_channel"}),
            ("response_url", {"text": "x", "replace_original": True}),
            ("response_url", {"delete_original": True}),
            ("views.open", {"view": "{}"}),
            ("views.open", {"trigger_id": "1.2", "user_id": MEMBER, "view": "{}"}),
            ("views.update", {"external_id": "home", "view": "{}"}),
            ("views.publish", {"user_id": MEMBER, "view": "{}"}),
        ]
        others += [
            (method, {"channel": "C0", "users": MEMBER}) for method in REACHING if method != "response_url"
        ]
        for method, params in others:
            with self.subTest(method, **params), self.assertRaisesRegex(slack.Error, "tells no one"):
                client.permit(method, params)
        for place in (DM, MEMBER):
            with self.assertRaises(slack.Error):
                client.call("chat.postMessage", channel=place, text="x")
        with self.assertRaises(slack.Error):
            client.dm_channel(MEMBER)

    def test_a_canvas_is_a_channels_and_mentions_no_person(self):
        client = slack.Slack("xoxb-x")
        said, rings = (
            json.dumps({"type": "markdown", "markdown": f"see ![]({to})"}) for to in ("#C1", f"@{MEMBER}")
        )
        for method in sorted(slack.CANVASES):
            what = "changes" if method == "canvases.edit" else "document_content"
            client.call(method, channel_id="C0", **{what: said})
            with self.subTest(method), self.assertRaisesRegex(slack.Error, "tells no one"):
                client.call(method, channel_id="C0", **{what: rings})
            if method != "canvases.edit":
                for place in ("", DM, MEMBER):
                    with (
                        self.subTest(method, place=place),
                        self.assertRaisesRegex(slack.Error, "tells no one"),
                    ):
                        client.call(method, channel_id=place, document_content=said)

    def test_a_message_in_a_channel_mentions_no_person(self):
        """A mention rings for its person wherever the message stands. post() refuses one; so
        does the call below it, which an edit and a caller of its own reach."""
        client = slack.Slack("xoxb-x")
        element = {"type": "rich_text", "elements": [{"type": "rich_text_section", "elements": [
            {"type": "user", "user_id": MEMBER}]}]}  # fmt: skip
        for said in ({"text": f"<@{MEMBER}> x"}, {"text": "x", "blocks": json.dumps([element])},
                     {"text": "x", "attachments": json.dumps([{"text": f"<@{MEMBER}>"}])},
                     {"text": "x", "blocks": "[cut"}, {"text": "@kim", "link_names": "true"},
                     {"text": "@kim", "parse": "full"}, {"markdown_text": f"<@{MEMBER}>"}):  # fmt: skip
            for method in ("chat.postMessage", "chat.update"):
                with self.subTest(said=said, method=method), self.assertRaisesRegex(slack.Error, "tells no one"):  # fmt: skip
                    client.call(method, channel="C0", ts="1", **said)
        with self.assertRaisesRegex(slack.Error, "tells no one"):
            client.call("canvases.access.set", canvas_id="F0", access_level="read", user_ids=f'["{MEMBER}"]')
        self.assertEqual(self.wire.sent, [])
        client.call("canvases.access.set", canvas_id="F0", access_level="read", channel_ids='["C0"]')
        client.call("chat.postMessage", channel="#a", text="x")
        self.assertEqual(len(self.wire.sent), 2)

    def test_of_groups_only_the_administrators_own_is_called_and_in_their_channel_alone(self):
        """Their alerts must call somebody; nothing else may ring for anyone, everyone least."""
        admins, places = "<!subteam^S0ADMINS>", {"C0ADMIN": "admin", "#alerts": "admin", "C0NEWS": "announce"}
        client = slack.Slack("xoxb-x", places=places, admins=admins)

        def element(kind, **of):
            return json.dumps([{"type": "rich_text", "elements": [{"type": "rich_text_section", "elements": [
                {"type": kind, **of}]}]}])  # fmt: skip

        for channel in ("C0ADMIN", "#alerts"):
            for said in ({"text": f"{admins} x"}, {"text": "<!subteam^S0ADMINS|@admins> x"},
                         {"text": "x", "blocks": element("usergroup", usergroup_id="S0ADMINS")}):  # fmt: skip
                self.wire.sent.clear()
                client.call("chat.postMessage", channel=channel, **said)
                self.assertEqual([m for m, _ in self.wire.sent][-1:], ["chat.postMessage"])
        self.wire.sent.clear()
        client.post("C0ADMIN", f"{admins} disk full", cls="action", key="k")
        self.assertIn("chat.postMessage", [m for m, _ in self.wire.sent])
        everyone = [{"text": f"<!{w}> x"} for w in ("here", "channel", "everyone", "here|here")]
        everyone += [
            {"text": "x", "blocks": element("broadcast", range=w)} for w in ("here", "channel", "everyone")
        ]
        others = [{"text": "<!subteam^S0ALL> x"}, {"text": f"{admins} <!subteam^S0ALL> x"}, {"text": f"{admins} <!here>"},
                  {"text": f"{admins} <@{MEMBER}>"}, {"text": "x", "blocks": element("usergroup", usergroup_id="S0ALL")}]  # fmt: skip
        self.wire.sent.clear()
        refused = [(client, c, said) for said in (*everyone, *others) for c in ("C0ADMIN", "C0NEWS", "#x")]
        refused += [(client, c, {"text": f"{admins} x"}) for c in ("C0NEWS", "#x", DM, MEMBER)]
        # Without the group, or with anything else in its place, nobody is spared.
        for named in ("", "<!here>", "<!channel>", f"<@{MEMBER}>", "S0ADMINS"):
            other = slack.Slack("xoxb-x", places=places, admins=named)
            refused += [(other, "C0ADMIN", {"text": f"{named or admins} <!here> x"})]
            refused += [(other, "C0ADMIN", {"text": f"{admins} x"})]
        for who, channel, said in refused:
            for method in ("chat.postMessage", "chat.update"):
                with self.subTest(admins=who.admins, channel=channel, said=said, method=method):
                    with self.assertRaisesRegex(slack.Error, "tells no one"):
                        who.call(method, channel=channel, ts="1", **said)
        self.assertEqual([m for m, _ in self.wire.sent if m.startswith("chat.")], [])

    def test_an_edit_that_keeps_a_mention_is_refused_too(self):
        old = {"ts": "1", "text": "<!here> x"}
        with self.assertRaisesRegex(slack.Error, "tells no one"):
            slack.Slack("xoxb-x").update("C0", "1", "<!here> **x**", old=old)
        self.assertEqual(self.wire.sent, [])

    def test_a_channel_is_still_written_and_a_person_told_where_the_cluster_tells(self):
        client = slack.Slack("xoxb-x")
        client.call("chat.postMessage", channel="C0", text="x")
        client.call("chat.update", channel="G0", ts="1", text="x")
        slack.Slack("xoxb-x", tells=True).dm(MEMBER, "x", kind="disk", login="kim", log=False)
        self.assertIn("conversations.open", [m for m, _ in self.wire.sent])

    def test_nobody_is_looked_up_to_be_told_nothing(self):
        cache = {}
        self.assertEqual(slack.member(slack.Slack("xoxb-x"), "kim", {}, "example.org", cache), "")
        self.assertEqual((self.wire.sent, cache), ([], {}), "and no answer kept for the day it changes")

    def test_every_method_the_code_calls_is_judged(self):
        """A method that reaches a person needs a scope the app of such a cluster has not,
        or is refused by the client: those of the quiet app reach channels alone."""
        for method, scope in commands.API_SCOPES.items():
            scopes = {scope} if isinstance(scope, str) else set(scope or ())
            if slack.reaches_person(method, {"channel_id" if method in slack.CANVASES else "channel": "C0"}):
                self.assertFalse(scopes and scopes <= commands.needed("channels"), method)

    def test_no_method_is_let_through_that_no_code_calls(self):
        """The list is of what the code calls, each judged when it was added: not a guess at
        what Slack's others do."""
        code = "".join(p.read_text() for p in tracked("roles") if p.suffix in (".py", ".yml")
                       and p.relative_to(ROOT).as_posix() != f"{TOOLS}/slack.py")  # fmt: skip
        own = (ROOT / TOOLS / "slack.py").read_text().split("\nclass Error(", 1)[1]
        self.assertEqual(
            [m for m in sorted(slack.REACHES_NOBODY) if m not in code and f'"{m}"' not in own], []
        )
        self.assertFalse(slack.REACHES_NOBODY & {*REACHING, *slack.POSTS})


class Makers(unittest.TestCase):
    def test_every_client_is_made_where_it_is_named_here_as_it_says(self):
        found = {}
        for path in (p for p in tracked(*CODE) if p.suffix == ".py"):
            for node in ast.walk(ast.parse(path.read_text())):
                if (
                    isinstance(node, ast.Call)
                    and getattr(node.func, "id", getattr(node.func, "attr", "")) == "Slack"
                ):
                    said = next((ast.unparse(k.value) for k in node.keywords if k.arg == "tells"), "")
                    found[path.relative_to(ROOT).as_posix()] = said
        self.assertEqual(found, MAKERS)

    def test_nothing_else_speaks_to_slack(self):
        address = re.compile(r"https?://(?:slack\.com/api|hooks\.slack\.com)")
        found, libraries = set(), set()
        for path in (p for p in tracked(*CODE) if p.is_file() and p.suffix in (".py", ".j2", ".yml", ".sh", ".lua", "")):  # fmt: skip
            text, name = path.read_text(errors="replace"), path.relative_to(ROOT).as_posix()
            if address.search(text) and not name.endswith(".test.yml"):
                found.add(name)
            if path.suffix == ".py" and re.search(r"^\s*(?:import|from) slack_(?:bolt|sdk)", text, re.M):
                libraries.add(name)
        self.assertEqual(found, ADDRESSES)
        self.assertEqual(libraries, {f"{BOT}/app.py"}, "people's side alone has Bolt")

    def test_nothing_is_sent_by_bolts_own_client(self):
        """Bolt hands a listener a client, say() and respond() of its own, which ask nobody
        whether the cluster tells people: no listener takes the first two, and respond() is
        called in one place, after the check (Slack.permit)."""
        tree = ast.parse((ROOT / BOT / "app.py").read_text())
        names = {n.arg for n in ast.walk(tree) if isinstance(n, ast.arg)}
        names |= {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        names |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        self.assertEqual(names & {"client", "say", "context", "WebClient"}, set())

        def calls(node, name):
            return [n.lineno for n in ast.walk(node) if isinstance(n, ast.Call)
                    and getattr(n.func, "id", getattr(n.func, "attr", "")) == name]  # fmt: skip

        answer = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "answer")
        self.assertEqual(calls(tree, "respond"), calls(answer, "respond"))
        self.assertLess(calls(answer, "permit"), calls(answer, "respond"))


class Driven(Sent):
    """Each maker's client on a cluster that tells no one, asked for a DM."""

    BOT_CFG = {"bot_token": "xoxb-x", "notify_medium": "none", "channels": {"admin": "C0ADMIN", "help": ""},
               "dm_log": {"channel": "C0ADMIN"}, "command": "", "members": {MEMBER: "kim"},
               "admin_mention": "<!subteam^S0ADMINS>"}  # fmt: skip

    def clients(self):
        yield "the bot and its rounds", sender.messenger(self.BOT_CFG)
        args = types.SimpleNamespace(dry_run=False, to="")
        yield "the usage report", usage_report.client(
            {**REPORT, "notify_medium": "none", "slack_token": "xoxb-x", "dm_log_channel": "C0ADMIN", "channel": "C0STATUS",
             "admin_channel": "C0ADMIN", "admin_mention": "<!subteam^S0ADMINS>"}, args)  # fmt: skip
        window = object.__new__(maintenance_window.Run)
        window._slack, window.rehearsal = None, False
        window.host = types.SimpleNamespace(read=lambda path: "xoxb-x")
        window.cfg = {"token_file": "/t", "notify_medium": "none", "dm_log_channel": "C0ADMIN",
                      "admin_channel": "C0ADMIN", "admin_group_id": "S0ADMINS"}  # fmt: skip
        yield "the maintenance window", window.slack()

    def test_the_notice_is_recorded_for_the_administrators_and_sent_to_no_one(self):
        for name, client in self.clients():
            with self.subTest(name):
                self.wire.sent.clear()
                client.dm(MEMBER, "a notice", kind="disk", login="kim")
                self.assertEqual(self.wire.to_people(), [])
                self.assertEqual({p["channel"] for m, p in self.wire.sent if m == "chat.postMessage"}, {"C0ADMIN"})  # fmt: skip

    def test_every_sender_still_calls_the_administrators(self):
        """An action in their channel mentions their group, on such a cluster as on any."""
        for name, client in self.clients():
            with self.subTest(name):
                self.wire.sent.clear()
                client.post(
                    "C0ADMIN", *slack.mentioning("<!subteam^S0ADMINS>", "disk full"), cls="action", key="k"
                )
                posts = [p for m, p in self.wire.sent if m == "chat.postMessage"]
                self.assertEqual([p["channel"] for p in posts], ["C0ADMIN"])
                self.assertIn("S0ADMINS", posts[0]["blocks"])
                with self.assertRaisesRegex(slack.Error, "tells no one"):
                    client.call("chat.postMessage", channel="C0ADMIN", text="<!here> x")

    def test_a_job_notice_calls_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "token").write_text("xoxb-x")
            cfg = {"token_file": f"{tmp}/token", "members": {"kim": MEMBER}, "email_domain": "", "prefs_file": "",
                   "state_file": f"{tmp}/s.json", "coalesce_seconds": 600, "dm_metrics": "", "notify_medium": "none"}  # fmt: skip
            Path(tmp, "c.json").write_text(json.dumps(cfg))
            argv = ["job-notice", f"{tmp}/c.json", "-s", "Slurm Job_id=1 Name=x Ended", "kim"]
            env = {"SLURM_JOB_USER": "kim", "SLURM_JOB_ID": "1"}
            self.assertEqual(job_notice.main(argv, env, now=0), 0)
            self.assertEqual(self.wire.sent, [])
            Path(tmp, "c.json").write_text(json.dumps({**cfg, "notify_medium": "slack"}))
            job_notice.main(argv, env, now=0)
            self.assertTrue(self.wire.to_people(), "the same job where people are told")

    def test_peoples_side_does_not_start(self):
        with mock.patch.object(app, "load", return_value=self.BOT_CFG), mock.patch.dict(
            sys.modules, {"slack_bolt": mock.MagicMock(), "slack_bolt.adapter": mock.MagicMock(),
                          "slack_bolt.adapter.socket_mode": mock.MagicMock()}):  # fmt: skip
            self.assertEqual(app.main(["app", "config"]), app.EX_CONFIG)
        self.assertEqual(self.wire.sent, [])

    def test_every_round_tells_no_one(self):
        """Each round with something to tell a person: a download ended, an unused entry
        about to go, a larger limit started."""
        cfg = {**self.BOT_CFG, "data": {"stale_days": 60, "grace_days": 14}}
        entry = {"requester": "kim", "kind": "datasets", "name": "a", "state": "done", "error": ""}
        dms = sender.messenger(cfg)
        made = []

        def watch(data, seen, now, stale, grace, say, tells, requires_notice):
            made.append(tells)
            for event in ("done", "failed", "removed"):
                say(event, "datasets/a", entry)
            return []

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(rounds, "data_watch", watch):
            cfg["data"]["seen"] = f"{tmp}/seen.json"
            rounds.data_rounds(dms, types.SimpleNamespace(root="/r"), cfg, {"kim": MEMBER}.get)()
            cfg["quota"] = {
                "host": "h",
                "filesystem": "/home",
                "channel": "C0STATUS",
                "seen": f"{tmp}/i.json",
            }
            cfg["ssh"] = {"key": "", "user": "", "known_hosts": ""}
            with mock.patch.object(rounds.quota, "round_",
                                   lambda feature, dms, channel, seen, say: say("kim", "started") or []):  # fmt: skip
                rounds.quota_round(cfg, dms)
        self.assertEqual(made, [False])
        self.assertTrue(self.wire.sent, "the administrators' log is kept")
        self.assertEqual(self.wire.to_people(), [])


class TheDeploy(unittest.TestCase):
    BOT_VARS = {**role_variables("slack_defaults"), **load("roles/cluster_bot/vars/main.yml")}

    def bot(self, name, **values):
        return render(self.BOT_VARS[name], {**self.BOT_VARS, "slack_bot_token": "xoxb-x", "slack_app_token": "xapp-x",
                                            "cluster_bot_state": "present", **values})  # fmt: skip

    def test_peoples_side_follows_the_medium_and_is_refused_where_none(self):
        self.assertEqual(self.bot("cluster_bot_serves", cluster_notify_medium="slack"), "people")
        self.assertEqual(self.bot("cluster_bot_serves", cluster_notify_medium="none"), "nobody")
        check = next(t for t in load("roles/cluster_bot/tasks/main.yml") if "serves people only" in t["name"])
        that = check["assert"]["that"]
        for serves, medium, passes in (("people", "slack", True), ("nobody", "none", True), ("nobody", "slack", True),
                                       ("admins", "none", True), ("people", "none", False), (True, "slack", False)):  # fmt: skip
            values = {"cluster_bot_serves": serves, "cluster_notify_medium": medium}
            self.assertEqual(condition(that, values), passes, values)

    def test_the_app_is_what_the_cluster_does(self):
        for serves, medium, shape in (("people", "slack", "people"), ("nobody", "slack", "dms"),
                                      ("nobody", "none", "channels"), ("admins", "none", "admins")):  # fmt: skip
            got = self.bot("_cluster_bot_shape", cluster_bot_serves=serves, cluster_notify_medium=medium)
            self.assertEqual(got, shape)
            self.assertIn(got, commands.SHAPES)
        self.assertFalse(self.bot("_cluster_bot_ready", cluster_bot_serves="nobody"), "no Socket Mode bot")
        self.assertTrue(self.bot("_cluster_bot_ready", cluster_bot_serves="admins"))

    def test_an_announcement_rings_for_nobody(self):
        config = (ROOT / "roles/cluster_bot/vars/main.yml").read_text()
        mention = re.search(r"^    mention: \"(.*)\"$", config, re.M)[1]
        for told, said in ((True, "<!here>"), (False, "")):
            self.assertEqual(render(mention, {"slack_announce_mention": "<!here>", "cluster_person_notices": told}), said)  # fmt: skip

    def test_a_person_is_no_channel(self):
        base = {"cluster_notify_medium": "none", "slack_channel_ids": {}, "slack_channels": {"admin": "#a"}}
        wrong = lambda **v: self.bot("_slack_not_channels", **{**base, **v})  # noqa: E731
        self.assertEqual(wrong(), [])
        self.assertEqual(wrong(slack_channel_ids={"admin": "C0A", "status": "G0A"}), [])
        self.assertEqual(wrong(slack_alert_channel=MEMBER), ["slack_alert_channel"])
        self.assertEqual(wrong(slack_dm_log_channel="@kim"), ["slack_dm_log_channel"])
        self.assertIn("slack_channels.status", wrong(slack_channel_ids={"status": DM}))
        checks = [t["assert"]["that"] for t in load("roles/slack_defaults/tasks/main.yml") if "assert" in t]
        self.assertIn("_slack_not_channels | length == 0", checks)


if __name__ == "__main__":
    unittest.main()
