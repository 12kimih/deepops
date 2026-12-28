"""cluster_bot.app's Slack handlers, driven with Slack's payload shapes through a stand-in
for slack_bolt: each command opens its form, each form submission becomes the request the
engine receives, and only administrators may decide or act for others."""

import inspect
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_bot/files"))
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "tests/lib"))
import in_tree  # noqa: E402
from fake_slack import FakeDM, refuse_unlinked  # noqa: E402


# Loaded before a test takes the PATH away (Harness): it asks git for the tree's modules.
LOGINS = in_tree.load("plugins/filter/people.py").logins


class FakeUnhandled(Exception):
    """slack_bolt.error.BoltUnhandledRequestError's stand-in."""


class FakeApp:
    """slack_bolt.App's stand-in: listeners in the order registered, each by its name or
    pattern, found as Bolt finds them (slack_bolt listener_matcher builtins _matches: a
    name equal, a pattern searched; the first that matches). The real Bolt's routing is
    tests/cluster-bot/test_bolt.py."""

    def __init__(self, token, raise_error_for_unhandled_request=False):
        self.handlers = {}
        self.before = None
        self.raise_unhandled = raise_error_for_unhandled_request
        self.error_handler = None

    def find(self, kind, name):
        """The listener Bolt would run for a request of KIND named NAME, or None."""
        for (k, key), fn in self.handlers.items():
            if k == kind and (key == name if isinstance(key, str) else key.search(name) is not None):
                return fn
        return None

    def middleware(self, fn):
        self.before = fn
        return fn

    def error(self, fn):
        self.error_handler = fn
        return fn

    def _register(self, kind, name):
        def deco(fn):
            self.handlers[(kind, name)] = fn
            return fn

        return deco

    def command(self, name):
        return self._register("command", name)

    def action(self, name):
        return self._register("action", name)

    def view(self, name):
        return self._register("view", name)

    def event(self, name):
        return self._register("event", name)

    def shortcut(self, name):
        return self._register("shortcut", name)


sys.modules["slack_bolt"] = types.SimpleNamespace(App=FakeApp)
sys.modules["slack_bolt.error"] = types.SimpleNamespace(BoltUnhandledRequestError=FakeUnhandled)
sys.modules.setdefault("slack_sdk", types.ModuleType("slack_sdk"))
sys.modules.setdefault(
    "slack_sdk.errors", types.SimpleNamespace(SlackApiError=type("SlackApiError", (Exception,), {}))
)
from cluster_tools import rich  # noqa: E402
from cluster_bot import account_queue, accounts, app, commands, requests, rounds, sender  # noqa: E402
from cluster_tools import job_notice  # noqa: E402
from cluster_tools.slack import CLASSES, MEMBER, mentions  # noqa: E402
from cluster_tools.slack import Error as SlackError  # noqa: E402


class DMs(FakeDM):
    """The bot's sender: each DM as (member, text, blocks, kind, login, log), each edit as
    Slack.update takes it, and each other call as (method, its parameters, a view read)."""

    def __init__(self):
        self.sent, self.posts, self.edits, self.calls = [], [], [], []

    def permit(self, method, params=None):
        pass

    def call(self, method, **params):
        self.calls.append((method, {**params, "view": json.loads(params["view"])}))

    def update(self, channel, ts, text, blocks=None):
        self.edits.append({"channel": channel, "ts": ts, **rich.message(text, blocks or None)})

    def views(self, method="views.open"):
        return [params["view"] for m, params in self.calls if m == method]

    def dm(self, member, text, blocks=None, *, kind, login, log=True):
        refuse_unlinked(member, kind, login)
        self.sent.append((member, text, blocks, kind, login, log))
        channel = self.dm_channel(member)
        return channel, self._send(channel, text, blocks)

    def _send(self, channel, text, blocks=None):
        return "1.0"

    def post(self, channel, text, blocks=None, thread_ts=None, metadata=None, *, cls=None, key=None):
        """A channel post as cluster_tools.slack.Slack.post takes it: a top-level one
        declares its class, none mentions a person, only an action (with its key)
        mentions a group."""
        msg = rich.message(text, blocks or None)
        person, group = mentions(msg)
        if (not thread_ts and cls not in CLASSES) or person or (group and cls != "action"):
            raise AssertionError(f"a post to {channel} the library refuses: {cls} {msg['text']!r}")
        if cls == "action" and not key:
            raise AssertionError("an action without its key")
        self.posts.append({"channel": channel, **msg, "thread_ts": thread_ts, "cls": cls, "key": key})
        return "1.0"

    def to(self, member):
        return [s for s in self.sent if s[0] == member]


CFG = {"bot_token": "x", "command": "/cluster", "members": {"UALICE": "alice", "UBOSS": "boss"}, "admins": ["UBOSS"],
       "channels": {"help": "#help", "admin": "#admin"}, "help_channel": "#help", "admin_group": "@admins",
       "admin_mention": "<!subteam^SADMINS>", "connect": {"login_host": "login.example.org", "ssh_port": 2222},
       "accounts": {"members": {}, "teams": ["team-a"], "hold_days": 7},
       "dm_log": {"channel": "#admin", "state": "/nonexistent/dm-log.json"}}  # fmt: skip


def submitted(state, user, callback, metadata=""):
    return {"user": {"id": user}}, {
        "state": {"values": state},
        "callback_id": callback,
        "private_metadata": metadata,
    }


class Harness(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.prefs = os.path.join(tmp.name, "prefs.json")
        # No Slurm to ask: the home tab asks it for a person's jobs, the live one's here.
        path = mock.patch.dict(os.environ, PATH=tmp.name)
        path.start()
        self.addCleanup(path.stop)
        CFG["prefs_file"] = self.prefs
        self.unanswered = os.path.join(tmp.name, "requests.prom")
        CFG["requests"] = {"metrics": self.unanswered}
        # Every request, as a cluster that has them all; one without some: test_a_request_the_cluster_has_not.
        self.engine = mock.Mock(features={s.feature: object() for s in commands.SUBCOMMANDS if s.feature})
        self.engine.approvers.return_value = []  # held for the administrators
        self.engine.submit.return_value = mock.Mock(status="done", text="ok", request={})
        self.queue = mock.Mock()
        self.respond = mock.Mock(return_value=mock.Mock(status_code=200))
        self.dms = DMs()
        self.app = app.build(CFG, self.engine, self.queue, unban=mock.Mock(), dms=self.dms)
        self.addCleanup(self.no_dm_bypasses_the_sender)

    def no_dm_bypasses_the_sender(self):
        """Every message goes through cluster_tools.slack: a DM through dm(), which logs
        the notices for the administrators, a channel post through post(), declared and
        counted. Bolt's own client is offered to no listener (call())."""
        self.assertEqual([p for p in self.dms.posts if MEMBER.fullmatch(p["channel"])], [], "a DM as a post")

    def call(self, kind, name, **kw):
        """As Bolt calls a listener: the one it finds, with only the arguments it declares."""
        fn = self.app.find(kind, name)
        self.assertIsNotNone(fn, f"no listener for the {kind} {name}")
        offered = {"ack": mock.Mock(), "respond": self.respond, **kw}
        if self.app.before:
            go = mock.Mock()
            self.app.before(ack=offered["ack"], body=kw["body"], respond=self.respond, next=go)
            if not go.called:
                return offered["ack"]
        fn(**{k: v for k, v in offered.items() if k in inspect.signature(fn).parameters})
        return offered["ack"]

    def counted(self):
        """{(problem, kind, name): count} of the unanswered requests' textfile."""
        from cluster_tools import prom

        out = {}
        for (_, pairs), v in prom.parse(
            Path(self.unanswered).read_text() if os.path.exists(self.unanswered) else ""
        ).items():
            labels = dict(pairs)
            out[(labels["problem"], labels["kind"], labels["name"])] = int(float(v))
        return out


class Handlers(Harness):
    def test_a_link_button_made_elsewhere_is_answered_and_any_other_action_is_counted(self):
        """2026-12-06: a notice's link button carries an action id Slack gave it; each
        click was an "Unhandled request" and a warning beside the button. The answer for
        any action comes last, after every handler of its own; one that is no link is
        counted (cluster_bot.unanswered)."""
        last = list(self.app.handlers)[-1]
        self.assertEqual((last[0], last[1].pattern), ("action", ".*"), "registered after every other handler")
        ack = mock.Mock()
        link = {"type": "block_actions", "actions": [{"action_id": "/H4fM", "url": "https://docs.example/"}]}
        gone = {"type": "block_actions", "actions": [{"action_id": "gone.button"}]}
        with mock.patch("sys.stderr"):
            self.app.handlers[last](ack=ack, action=link["actions"][0], body=link)
            self.assertEqual(self.counted(), {}, "a link is nothing to count")
            self.app.handlers[last](ack=ack, action=gone["actions"][0], body=gone)
        self.assertEqual(ack.call_count, 2)
        self.assertEqual(self.counted(), {("unhandled", "action", "gone.button"): 1})

    def test_what_the_manifest_subscribes_to_is_what_the_app_listens_for(self):
        """Slack sends an app only the events, shortcuts and command its manifest names:
        a listener for anything else never runs, and what it names without a listener
        goes unanswered."""
        m = commands.manifest(CFG["command"])
        listened = {
            kind: {name for k, name in self.app.handlers if k == kind} for kind in ("event", "shortcut")
        }
        self.assertEqual(listened["event"], set(m["settings"]["event_subscriptions"]["bot_events"]))
        self.assertEqual(listened["shortcut"], {s["callback_id"] for s in m["features"]["shortcuts"]})
        for c in m["features"]["slash_commands"]:
            self.assertIsNotNone(self.app.find("command", c["command"]), c["command"])

    def test_the_slash_command_is_answered_under_any_name_and_another_is_counted(self):
        """2026-12-15: the command became the cluster's name, Slack's copy of the app kept
        /cluster until the manifest was imported, and every /cluster went unanswered for
        two days. Socket Mode brings only this app's commands: each is answered, and a
        name other than the bot's is counted for the administrators."""
        CFG["command"] = "/example-cluster"
        self.addCleanup(CFG.__setitem__, "command", "/cluster")
        self.app = app.build(CFG, self.engine, self.queue, unban=mock.Mock(), dms=self.dms)
        for name in ("/example-cluster", "/cluster"):
            self.respond.reset_mock()
            with mock.patch("sys.stderr"):
                self.call(
                    "command",
                    name,
                    body={"command": name, "user_id": "UALICE", "channel_id": "D", "text": "help"},
                )
            self.assertIn("/example-cluster", self.respond.call_args.kwargs["text"], f"{name} answered")
        self.assertEqual(self.counted(), {("renamed", "command", "/cluster"): 1})

    def test_what_no_handler_takes_and_a_handler_that_raised_are_counted(self):
        """Bolt hands a request no listener matched, and a listener's exception, to the
        app's error handler (raise_error_for_unhandled_request): both counted, the
        exception's traceback in the journal."""
        self.assertTrue(self.app.raise_unhandled, "an unmatched request reaches the error handler")
        old_form = {"type": "view_submission", "view": {"callback_id": "old.submit"}}
        with mock.patch("sys.stderr") as err:
            self.app.error_handler(error=FakeUnhandled(), body=old_form)
            self.app.error_handler(
                error=RuntimeError("Slurm said no"), body={"command": "/cluster", "text": "usage"}
            )
            said = "".join(c.args[0] for c in err.write.call_args_list)
        self.assertIn("Slurm said no", said, "the traceback")
        self.assertEqual(
            self.counted(), {("unhandled", "view", "old.submit"): 1, ("failed", "command", "/cluster"): 1}
        )

    def test_an_answer_slack_refuses_is_said_in_the_log(self):
        """The response_url's refusal is a status, never an exception."""
        self.respond.return_value = mock.Mock(status_code=404, body="expired_url")
        with mock.patch("sys.stderr") as err:
            self.call("command", "/cluster", body={"user_id": "UALICE", "channel_id": "D", "text": "help"})
            self.assertIn("404 expired_url", "".join(c.args[0] for c in err.write.call_args_list))

    def test_join_opens_its_form_and_a_submission_becomes_a_join_request(self):
        self.call(
            "command",
            "/cluster",
            body={"user_id": "UNEW", "channel_id": "C", "trigger_id": "T", "text": "join"},
        )
        self.assertEqual(self.dms.views()[-1]["callback_id"], "join.submit")
        state = {"login": {"v": {"value": " carl "}}, "name": {"v": {"value": "Carl"}},
                 "team": {"v": {"selected_option": {"value": "team-a"}}}, "key": {"v": {"value": "ssh-ed25519 AAA"}}}  # fmt: skip
        body, view = submitted(state, "UNEW", "join.submit")
        self.call("view", "join.submit", body=body, view=view)
        req = self.engine.submit.call_args.args[0]
        self.assertEqual(
            (req["kind"], req["user"], req["account"], req["slack"]), ("join", "carl", "team-a", "UNEW")
        )

    def test_unban_checks_the_address_in_the_form_and_submits_it_written_one_way(self):
        self.call(
            "command",
            "/cluster",
            body={"user_id": "UALICE", "channel_id": "C", "trigger_id": "T", "text": "unban"},
        )
        self.assertEqual(self.dms.views()[-1]["callback_id"], "unban.submit")
        body, view = submitted({"ip": {"v": {"value": "not-an-ip"}}, "reason": {"v": {"value": None}}},
                               "UALICE", "unban.submit")  # fmt: skip
        ack = self.call("view", "unban.submit", body=body, view=view)
        self.assertEqual(ack.call_args.kwargs["response_action"], "errors", "the form says what is wrong")
        self.engine.submit.assert_not_called()
        body, view = submitted({"ip": {"v": {"value": " 2001:DB8::1 "}}, "reason": {"v": {"value": "typo"}}},
                               "UALICE", "unban.submit")  # fmt: skip
        self.call("view", "unban.submit", body=body, view=view)
        req = self.engine.submit.call_args.args[0]
        self.assertEqual(
            (req["kind"], req["user"], req["ip"], req["reason"]), ("unban", "alice", "2001:db8::1", "typo")
        )

    def test_a_request_held_for_the_administrators_mentions_them_there_only(self):
        self.engine.submit.return_value = mock.Mock(status="held", text="held", key="k1", request={})
        body, view = submitted({"ip": {"v": {"value": "192.0.2.1"}}, "reason": {"v": {"value": None}}},
                               "UALICE", "unban.submit")  # fmt: skip
        self.call("view", "unban.submit", body=body, view=view)
        posts = {p["channel"]: p for p in self.dms.posts}
        self.assertEqual((posts["#admin"]["cls"], posts["#help"]["cls"]), ("action", "answer"))
        self.assertEqual(posts["#admin"]["key"], "held k1", "held once, by the request's key")
        self.assertTrue(
            posts["#help"]["text"].startswith("alice: "), "the person named as text, never mentioned"
        )
        admin = posts["#admin"]
        self.assertTrue(admin["text"].startswith("<!subteam^SADMINS> "))
        self.assertEqual(
            admin["blocks"][0]["elements"][0]["elements"],
            [{"type": "usergroup", "usergroup_id": "SADMINS"}],
            "the blocks notify, not the text",
        )
        self.assertNotIn("SADMINS", posts["#help"]["text"])

    def test_a_request_reaches_the_administrators_of_a_cluster_with_no_help_channel(self):
        """Its line in the help channel failed there (a post to no channel), and the request was
        withdrawn before an administrator saw it."""
        self.engine.submit.return_value = mock.Mock(status="held", text="held", key="k1", request={})
        body, view = submitted({"ip": {"v": {"value": "192.0.2.1"}}, "reason": {"v": {"value": None}}},
                               "UALICE", "unban.submit")  # fmt: skip
        channels = {**CFG["channels"], "help": ""}
        with mock.patch.dict(CFG["channels"], channels):
            self.call("view", "unban.submit", body=body, view=view)
        self.assertEqual([p["channel"] for p in self.dms.posts], ["#admin"])
        self.engine.withdraw.assert_not_called()

    def test_the_shared_datas_cleanup_tells_the_requester_by_a_logged_dm(self):
        cfg = {
            **CFG,
            "data": {
                "stale_days": 60,
                "grace_days": 14,
                "seen": os.path.join(os.path.dirname(self.prefs), "seen.json"),
            },
        }

        def watch(data, seen, now, stale, grace, say, tells=True, requires_notice=None):
            self.assertIs(requires_notice, True, "an older config without the key waits")
            say("notice", "datasets/coco", {"requester": "alice"}, removal=now)
            say("removed", "datasets/coco", {"requester": "alice"})
            say("done", "datasets/coco", {"requester": "alice"})

        shared = mock.Mock(root="/home/shared")
        logged = []

        class Log:
            """The administrators' data log (cluster_tools.slack.DailyLog)."""

            def __init__(self, channel, key, kind):
                self.channel = channel

            def record(self, slack, entry):
                logged.append((self.channel, entry[0][0]))

        with mock.patch.object(rounds, "data_watch", watch), mock.patch.object(rounds, "DailyLog", Log):
            rounds.data_rounds(self.dms, shared, cfg, {"alice": "UALICE"}.get)()
        self.assertEqual([(k, who, log) for *_, k, who, log in self.dms.to("UALICE")],
                         [("data-unused", "alice", True), ("data-removed", "alice", True), ("data-done", "alice", True)])  # fmt: skip
        # Use is read from the files: the notice has nothing to press, and no channel post;
        # the removal is a record in the administrators' day log, in English.
        self.assertEqual(self.dms.posts, [])
        self.assertEqual(logged, [(CFG["channels"]["admin"], "Removed /home/shared/datasets/coco: no file read in "
                                   "60 days, nor within 14 days of the notice")])  # fmt: skip

    def test_where_nobody_is_told_the_shared_datas_cleanup_dms_no_one(self):
        """notify_medium none (cluster_person_notices false) with
        cluster_removal_requires_notice false: the round is told both, the requester gets
        no DM, and the removal is still the administrators' record."""
        cfg = {**CFG, "notify_medium": "none", "data": {
            "stale_days": 60, "grace_days": 14, "requires_notice": False,
            "seen": os.path.join(os.path.dirname(self.prefs), "seen.json")}}  # fmt: skip
        asked = []

        def watch(data, seen, now, stale, grace, say, tells=True, requires_notice=True):
            asked.append((tells, requires_notice))
            say("removed", "datasets/coco", {"requester": "alice"}, untold=True)
            say("done", "datasets/coco", {"requester": "alice"})

        logged = []

        class Log:
            def __init__(self, channel, key, kind):
                self.channel = channel

            def record(self, slack, entry):
                logged.append(self.channel)

        with mock.patch.object(rounds, "data_watch", watch), mock.patch.object(rounds, "DailyLog", Log):
            rounds.data_rounds(self.dms, mock.Mock(root="/home/shared"), cfg, {"alice": "UALICE"}.get)()
        self.assertEqual(
            (asked, list(self.dms.to("UALICE")), logged), ([(False, False)], [], [CFG["channels"]["admin"]])
        )
        self.assertFalse(sender.tells(cfg))
        self.assertTrue(sender.tells(CFG))

    def test_a_request_the_cluster_has_not_is_answered_with_those_it_has(self):
        self.engine.features = {"unban": object()}
        for word in ("join", "leave", "project", "data", "quota"):
            with self.subTest(word=word):
                self.respond.reset_mock()
                body = {"user_id": "UALICE", "trigger_id": "T", "text": word}
                self.call("command", "/cluster", body=body)
                said = str(self.respond.call_args.kwargs)
                self.assertIn(f"/cluster {word}", said)
                self.assertIn("없는 기능", said)
                self.assertIn("/cluster unban", said)
        self.assertEqual(self.dms.views(), [])

    def test_data_opens_its_form_and_checks_it_before_a_request(self):
        shared = mock.Mock(kinds=["datasets", "models"], root="/home/shared")
        built = app.build(CFG, self.engine, self.queue, unban=mock.Mock(), data=shared, dms=self.dms)
        self.app = built
        self.call(
            "command",
            "/cluster",
            body={"user_id": "UALICE", "channel_id": "C", "trigger_id": "T", "text": "data"},
        )
        self.assertEqual(self.dms.views()[-1]["callback_id"], "data.submit")
        state = {"category": {"v": {"selected_option": {"value": "datasets"}}}, "name": {"v": {"value": "coco"}},
                 "url": {"v": {"value": "http://insecure.example/coco.tar"}}, "size": {"v": {"value": "20G"}},
                 "sha256": {"v": {"value": None}}, "purpose": {"v": {"value": "detection"}}}  # fmt: skip
        body, view = submitted(state, "UALICE", "data.submit")
        ack = self.call("view", "data.submit", body=body, view=view)
        self.assertEqual(ack.call_args.kwargs["errors"].keys(), {"url"})
        self.engine.submit.assert_not_called()
        state["url"] = {"v": {"value": " https://data.example/coco.tar "}}
        self.call("view", "data.submit", body=body, view=view)
        req = self.engine.submit.call_args.args[0]
        self.assertEqual((req["kind"], req["user"], req["category"], req["url"], req["size"]),
                         ("data", "alice", "datasets", "https://data.example/coco.tar", 20 << 30))  # fmt: skip

    def test_unban_needs_a_person_of_the_roster(self):
        self.call(
            "command",
            "/cluster",
            body={"user_id": "USTRANGER", "channel_id": "C", "trigger_id": "T", "text": "unban"},
        )
        self.assertEqual(self.dms.calls, [])
        self.respond.assert_called_once()

    def test_someone_with_an_account_cannot_join_again(self):
        self.call(
            "command",
            "/cluster",
            body={"user_id": "UALICE", "channel_id": "C", "trigger_id": "T", "text": "join"},
        )
        self.assertEqual(self.dms.calls, [])
        reply = self.respond.call_args.kwargs["text"]
        self.assertIn("ssh -p 2222 alice@login.example.org", reply, "and how to log in, from the settings")

    def test_a_join_request_is_answered_with_how_to_log_in_once_the_account_exists(self):
        state = {"login": {"v": {"value": "carl"}}, "name": {"v": {"value": "Carl"}},
                 "team": {"v": {"selected_option": {"value": "team-a"}}}, "key": {"v": {"value": "ssh-ed25519 AAA"}}}  # fmt: skip
        body, view = submitted(state, "UNEW", "join.submit")
        self.call("view", "join.submit", body=body, view=view)
        dms = self.dms.to("UNEW")
        self.assertTrue(any("/cluster join" in t and "login.example.org" in t for _, t, *_ in dms))
        self.assertFalse(any(log for *_, log in dms), "the answer to one's own request is not logged")
        self.dms.sent.clear()
        self.engine.submit.return_value = mock.Mock(status="refused", text="no", request={})
        self.call("view", "join.submit", body=body, view=view)
        self.assertFalse(
            any("login.example.org" in t for _, t, *_ in self.dms.to("UNEW")), "not after a refusal"
        )

    def test_leave_gives_back_only_ones_own_account_unless_admin(self):
        way = lambda kind: {"v": {"selected_option": {"value": kind}}}  # noqa: E731
        state = {
            "how": way("leave"),
            "ends": {"v": {"selected_date": "2027-02-28"}},
            "login": {"v": {"value": "boss"}},
        }
        body, view = submitted(state, "UALICE", "leave.submit", "alice")
        self.call("view", "leave.submit", body=body, view=view)
        self.assertEqual(self.engine.submit.call_args.args[0]["user"], "alice", "not the login typed")
        body, view = submitted(state, "UBOSS", "leave.submit", "boss")
        self.call("view", "leave.submit", body=body, view=view)
        req = self.engine.submit.call_args.args[0]
        self.assertEqual((req["kind"], req["user"], req["ends"]), ("leave", "boss", "2027-02-28"))
        body, view = submitted({**state, "how": way("remove")}, "UALICE", "leave.submit", "alice")
        self.call("view", "leave.submit", body=body, view=view)
        self.assertEqual(self.engine.submit.call_args.args[0],
                         {"kind": "remove", "user": "alice", "slack": "UALICE", "asked_by": "alice"})  # fmt: skip

    def test_an_administrator_asks_for_somebody_else(self):
        body = {"user_id": "UBOSS", "channel_id": "C", "trigger_id": "T", "text": "join"}
        self.call("command", "/cluster", body=body)
        self.assertIn("slack", [b.get("block_id") for b in self.dms.views()[-1]["blocks"]])
        for chosen, slack in (("UNEW", "UNEW"), (None, "")):
            state = {"login": {"v": {"value": "carl"}}, "name": {"v": {"value": "Carl"}}, "key": {"v": {"value": "k"}},
                     "slack": {"v": {"selected_user": chosen}}}  # fmt: skip
            body, view = submitted(state, "UBOSS", "join.submit")
            self.call("view", "join.submit", body=body, view=view)
            req = self.engine.submit.call_args.args[0]
            self.assertEqual((req["slack"], req["asked_by"]), (slack, "boss"))
        self.assertFalse(
            any("/cluster join" in t for _, t, *_ in self.dms.to("UBOSS")), "not their own account"
        )

    def test_an_approved_account_request_keeps_a_button_that_stops_it(self):
        self.engine.approve.return_value = requests.Outcome("done", "ok", {"queued": "0000000a", "next": "Apply it."},
                                                   {"kind": "remove", "user": "alice"})  # fmt: skip
        body = {"user": {"id": "UBOSS"}, "channel": {"id": "CADMIN"}, "message": {"ts": "5.0", "text": "x"}}
        self.call(
            "action",
            "request.approve",
            body=body,
            action={"action_id": "request.approve", "value": "0000000a"},
        )
        self.queue.place.assert_called_once_with("0000000a", "CADMIN", "5.0")
        button = self.dms.edits[-1]["blocks"][-1]["elements"][0]
        self.assertEqual((button["action_id"], button["value"]), ("account.stop", "0000000a"))
        press = lambda who: self.call(  # noqa: E731
            "action", "account.stop", body={**body, "user": {"id": who}}, action={"value": "0000000a"})  # fmt: skip
        press("UALICE")
        self.queue.stop.assert_not_called()
        press("UBOSS")
        self.queue.stop.assert_called_once_with("0000000a", "boss")
        self.assertIn("Stopped by boss", self.dms.edits[-1]["text"])
        self.queue.stop.side_effect = app.account_queue.Refused(
            "0000000a is removing: it cannot become stopped"
        )
        before = len(self.dms.edits)
        press("UBOSS")
        self.assertIn("removing", self.respond.call_args.kwargs["text"])
        self.assertEqual(len(self.dms.edits), before)

    def test_the_delete_shortcut_answers_only_whoever_used_it(self):
        payload = {"user": {"id": "UALICE"}, "channel": {"id": "CNEWS"}, "message": {"ts": "5.0"}}
        with mock.patch.object(app.remove, "run", return_value="no") as run:
            self.call("shortcut", app.remove.SHORTCUT, shortcut=payload)
        self.assertEqual(run.call_args.kwargs["user"], "UALICE")
        self.assertEqual(
            run.call_args.kwargs["deletes"].channel, "#admin", "the day log in the admin channel"
        )
        self.assertEqual(run.call_args.kwargs["name"], "alice", "named by login, as text")
        self.respond.assert_called_once()
        self.assertEqual(self.respond.call_args.kwargs["response_type"], "ephemeral")
        self.assertEqual((self.dms.sent, self.dms.posts), ([], []))

    def test_only_an_admin_decides_a_held_request(self):
        body = {"user": {"id": "UALICE"}, "channel": {"id": "C"}, "message": {"ts": "1"}}
        self.call(
            "action", "request.approve", body=body, action={"action_id": "request.approve", "value": "k"}
        )
        self.engine.approve.assert_not_called()
        self.engine.approve.return_value = mock.Mock(text="done", request={}, data={})
        body["user"]["id"] = "UBOSS"
        self.call(
            "action", "request.approve", body=body, action={"action_id": "request.approve", "value": "k"}
        )
        self.engine.approve.assert_called_once_with("k", "boss")
        # One of the people a request is held for (a project's owner) decides it too.
        self.engine.approve.reset_mock()
        self.engine.approvers.return_value = ["alice"]
        body["user"]["id"] = "UALICE"
        self.call(
            "action", "request.approve", body=body, action={"action_id": "request.approve", "value": "k"}
        )
        self.engine.approve.assert_called_once_with("k", "alice")

    def test_a_decision_reaches_the_asker_as_a_logged_notice_the_answer_to_asking_not(self):
        self.engine.submit.return_value = mock.Mock(status="held", text="held", key="k1", request={})
        self.engine.approvers.return_value = ["boss"]  # held for a project's owner: buttons by DM
        body, view = submitted({"ip": {"v": {"value": "192.0.2.1"}}, "reason": {"v": {"value": None}}},
                               "UALICE", "unban.submit")  # fmt: skip
        self.call("view", "unban.submit", body=body, view=view)
        self.assertEqual(
            [(k, who, log) for _, _, _, k, who, log in self.dms.to("UBOSS")], [("approval", "boss", True)]
        )
        self.assertEqual([(k, log) for *_, k, _, log in self.dms.to("UALICE")], [("request", False)])
        self.dms.sent.clear()
        self.engine.approve.return_value = mock.Mock(text="done", request={"slack_id": "UALICE"})
        body = {"user": {"id": "UBOSS"}, "channel": {"id": "C"}, "message": {"ts": "1"}}
        self.call(
            "action", "request.approve", body=body, action={"action_id": "request.approve", "value": "k1"}
        )
        self.assertEqual([(t, k, who, log) for _, t, _, k, who, log in self.dms.to("UALICE")],
                         [("done", "request", "alice", True)])  # fmt: skip

    def test_a_decided_message_keeps_all_it_said_and_a_late_click_edits_nothing(self):
        """Deciding replaced the held message with "Approved by boss: ...", which named no
        asker, and a second click replaced it with "Already decided." (an
        edit never takes a record away): it keeps every block but its buttons, the
        decision below."""
        self.engine.deny.return_value = mock.Mock(status="refused", text="거절되었습니다 (boss)", data={},
                                                  request={"slack_id": "UALICE"})  # fmt: skip
        held = {"ts": "1", "text": "Approval needed: unban 192.0.2.1 (asked by alice)",
                "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": "*Approval needed*"}},
                           {"type": "actions", "elements": []}]}  # fmt: skip
        body = {"user": {"id": "UBOSS"}, "channel": {"id": "CADMIN"}, "message": held}
        self.call("action", "request.deny", body=body, action={"action_id": "request.deny", "value": "k1"})
        edit = self.dms.edits[-1]
        self.assertEqual(edit["text"], "Approval needed: unban 192.0.2.1 (asked by alice)\nDenied by boss.")
        self.assertEqual(edit["blocks"][0], held["blocks"][0], "what it said, as it said it")
        self.assertNotIn("actions", [b["type"] for b in edit["blocks"]], "its buttons gone")
        self.assertEqual(rich.read(edit["blocks"][-1:]), "Denied by boss.")
        body["channel"]["id"] = "DBOSS"  # held for an owner, by DM: the decision in Korean
        self.call("action", "request.deny", body=body, action={"action_id": "request.deny", "value": "k1"})
        self.assertTrue(self.dms.edits[-1]["text"].endswith("\n거절되었습니다 (boss)"))
        self.dms.edits.clear()
        self.engine.deny.return_value = mock.Mock(text="이미 처리된 요청", request=None, data={})
        for channel, said in (("CADMIN", "Already decided."), ("DBOSS", "이미 처리된 요청")):
            body["channel"]["id"] = channel
            self.call(
                "action", "request.deny", body=body, action={"action_id": "request.deny", "value": "k1"}
            )
            self.assertEqual(self.dms.edits, [])
            self.assertEqual(self.respond.call_args.kwargs["text"], said)

    def test_the_home_tab_turns_job_notices_off_and_job_notice_obeys(self):
        self.call("event", "app_home_opened", event={"tab": "home", "user": "UALICE"})
        view = self.dms.views("views.publish")[-1]
        toggle = next(b for b in view["blocks"] if b.get("accessory"))["accessory"]
        self.assertEqual((toggle["action_id"], toggle["value"]), ("home.notices", "off"))
        self.call("action", "home.notices", body={"user": {"id": "UALICE"}}, action={"value": "off"})
        self.assertEqual(json.loads(Path(self.prefs).read_text()), {"muted": ["alice"]})
        self.assertTrue(
            job_notice.muted({"prefs_file": self.prefs}, "alice"), "the notifier reads the same file"
        )
        self.call("action", "home.notices", body={"user": {"id": "UALICE"}}, action={"value": "on"})
        self.assertFalse(job_notice.muted({"prefs_file": self.prefs}, "alice"))

    def test_the_home_tab_says_how_to_ask_for_help(self):
        self.call("event", "app_home_opened", event={"tab": "home", "user": "UALICE"})
        view = self.dms.views("views.publish")[-1]
        text = rich.read(view["blocks"])
        self.assertIn("#help", text)
        self.assertIn("스레드", text)
        self.assertIn("@admins 잡이", text, "a ready-made example that tags the group")


class AdministratorsAlone(Harness):
    """The bot of a cluster whose people are not in Slack: it answers its administrators for
    whoever a request is about, where they asked, and sends no DM at all."""

    def setUp(self):
        super().setUp()
        cfg = {**CFG, "serves": "admins", "notify_medium": "none"}
        self.queue = account_queue.Queue(os.path.join(os.path.dirname(self.prefs), "queue.json"))
        settings = {"members": {}, "teams": [], "logins": ["alice", "boss"], "admins": ["boss"], "linked": {},
                    "hold_days": 7, "command": "apply"}  # fmt: skip
        self.engine = requests.Engine(accounts.features(settings, self.queue, LOGINS),
                                      os.path.join(os.path.dirname(self.prefs), "pending.json"))  # fmt: skip
        self.app = app.build(cfg, self.engine, self.queue, unban=mock.Mock(), dms=self.dms)
        self.addCleanup(lambda: self.assertEqual(self.dms.sent, [], "no DM"))

    def leave(self, login):
        state = {"how": {"v": {"selected_option": {"value": "remove"}}}, "ends": {"v": {"selected_date": "2027-02-28"}},
                 "login": {"v": {"value": login}}}  # fmt: skip
        body, view = submitted(state, "UBOSS", "leave.submit")
        view["id"] = "V1"
        return self.call("view", "leave.submit", body=body, view=view)

    def said(self):
        (view,) = self.dms.views("views.update")
        self.dms.calls.clear()
        return rich.read(view["blocks"])

    def test_the_form_says_what_became_of_the_request(self):
        ack = self.leave("ghost")
        self.assertEqual(ack.call_args.kwargs["response_action"], "update")
        self.assertIn("명부에 없는 아이디입니다: ghost", self.said())
        self.assertEqual(self.dms.posts, [])
        self.leave("alice")
        self.assertIn("승인 대기", self.said())
        (post,) = self.dms.posts
        self.assertEqual((post["channel"], post["cls"]), ("#admin", "action"))
        key = post["blocks"][-1]["elements"][0]["value"]
        body = {"user": {"id": "UBOSS"}, "channel": {"id": "CADMIN"}, "message": {"ts": "5.0", **post}}
        self.call(
            "action", "request.approve", body=body, action={"action_id": "request.approve", "value": key}
        )
        self.assertEqual([r["key"] for r in self.queue.waiting()], [key])

    def test_nobody_else_is_served(self):
        for word in commands.NAMES:
            body = {
                "command": "/cluster",
                "user_id": "UALICE",
                "channel_id": "C",
                "trigger_id": "T",
                "text": word,
            }
            self.call("command", "/cluster", body=body)
            self.assertIn("관리자만", self.respond.call_args.kwargs["text"])
        body, view = submitted({}, "UALICE", "leave.submit")
        self.call("view", "leave.submit", body=body, view=view)
        self.call("action", "request.approve", body={"user": {"id": "UALICE"}}, action={"value": "x"})
        self.assertEqual((self.dms.calls, self.dms.posts, self.queue.all()), ([], [], {}))


class NobodyTold(Harness):
    """People's side of the bot under the client of a cluster that tells nobody. It does not
    start there (main); were it started, everything it does for a person is refused before a
    request leaves, the forms, the Home tab and the answers as much as the DMs."""

    def setUp(self):
        super().setUp()
        off = {
            **CFG,
            "notify_medium": "none",
            "projects": {
                "places": {"home": "/home", "scratch": "/s", "scratch_kept": True},
                "deployed": {"p": {}},
            },
        }
        shared = mock.Mock(kinds=["datasets"], root="/s")
        rule = {"factor": 1.5, "places": 1, "guaranteed_days": 30, "max_days": 90, "notice_days": 3}
        now = {"rule": rule, "running": [], "waiting": []}
        quota = mock.Mock(of=mock.Mock(return_value=(None, now)), filesystem="/home")
        self.app = app.build(off, self.engine, self.queue, unban=mock.Mock(), project=mock.Mock(), data=shared,
                             quota=quota, dms=sender.messenger(off))  # fmt: skip
        rows = mock.patch.object(app, "usage_lines", return_value=["row"])  # its rows ask Prometheus
        rows.start()
        self.addCleanup(rows.stop)
        wire = mock.patch("urllib.request.urlopen", side_effect=AssertionError("a request left"))
        self.wire = wire.start()
        self.addCleanup(wire.stop)

    def refused(self, kind, name, **kw):
        with self.assertRaises(SlackError) as caught:
            self.call(kind, name, **kw)
        self.assertEqual(caught.exception.code, "tells_no_one")
        self.assertEqual([c.args[0].full_url for c in self.wire.call_args_list], [])
        self.respond.assert_not_called()

    def test_every_answer_form_and_view_is_refused(self):
        for word in commands.NAMES:
            for who in ("UALICE", "UNEW"):  # a person of the roster, and one it lacks
                with self.subTest(command=word, who=who):
                    self.refused(
                        "command", "/cluster", body={"user_id": who, "trigger_id": "T", "text": word}
                    )
        self.refused("event", "app_home_opened", event={"tab": "home", "user": "UALICE"})
        body = {"user": {"id": "UALICE"}, "trigger_id": "T"}
        self.refused("action", "home.notices", body=body, action={"value": "off"})
        self.refused("action", "project.new", body=body)
        for op in ("manage", "purpose"):
            menu = {"selected_option": {"value": f"{op}:p"}}
            self.refused("action", "project.menu", body=body, action=menu)
        shortcut = {"user": {"id": "UALICE"}, "channel": {"id": "CNEWS"}, "message": {"ts": "5.0"}}
        with mock.patch.object(app.remove, "run", return_value="no"):
            self.refused("shortcut", app.remove.SHORTCUT, shortcut=shortcut)

    def test_a_decision_in_a_dm_is_not_edited(self):
        self.engine.deny.return_value = mock.Mock(status="refused", text="x", data={}, request={"user": "a"})
        body = {"user": {"id": "UBOSS"}, "channel": {"id": "DBOSS"},
                "message": {"ts": "1", "text": "x", "blocks": []}}  # fmt: skip
        self.refused("action", "request.deny", body=body, action={"action_id": "request.deny", "value": "k"})


if __name__ == "__main__":
    unittest.main()
