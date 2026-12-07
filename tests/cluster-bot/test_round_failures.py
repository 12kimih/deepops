"""A message that fails never stops or repeats the rest of the bot's work: each round
(project notices, account notices, the shared data's) records what it told and tries the
failed one again next round; a held request no approver heard of is withdrawn; a request
whose apply fails in any way is told as failed; a damaged state file is set aside, never
written over; a start that cannot succeed exits EX_CONFIG, which the unit does not
restart, and any other failure is restarted within systemd's start limit."""

import configparser
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_handlers  # noqa: F401 - the slack_bolt stand-in, before cluster_bot.app
from test_admin_command import rendered
from test_alerts import notice
from test_handlers import CFG, DMs

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_bot/files"))
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "tests/lib"))
from cluster_bot import alerts, app, data, onboarding, projects, projects_blocks, state  # noqa: E402
from cluster_bot.requests import Engine, Feature, Failed  # noqa: E402
from cluster_tools import slack  # noqa: E402
from fake_slack import FakeChannel, poster  # noqa: E402

DAY = data.DAY


class Flaky(DMs):
    """DMs that fail for the members in BROKEN, as Slack would (conversations.open)."""

    def __init__(self, broken=()):
        super().__init__()
        self.broken = set(broken)

    def dm(self, member, text, blocks=None, *, kind, login, log=True):
        if member in self.broken:
            raise slack.Error("Slack conversations.open failed: user_disabled")
        return super().dm(member, text, blocks, kind=kind, login=login, log=log)


class ProjectNotices(unittest.TestCase):
    BEFORE = {"vision": {"owners": ["alice"], "members": ["bob", "carl"]}}
    AFTER = {"vision": {"owners": ["alice", "bob"], "members": ["carl"]}, "nlp": {"owners": ["carl"]}}

    def test_one_failing_dm_is_told_next_round_alone(self):
        with tempfile.TemporaryDirectory() as d:
            seen = os.path.join(d, "seen.json")
            slack_of = {"alice": "UA", "bob": "UB", "carl": "UC"}.get
            dms = Flaky(broken={"UB"})

            def round_():
                with mock.patch("sys.stderr", io.StringIO()):
                    projects.notify_deployed(self.AFTER, seen, "/p", slack_of, dms, projects_blocks.notice)

            state.write(seen, self.BEFORE)
            round_()
            self.assertEqual([m for m, *_ in dms.sent], ["UC"], "carl told; bob's DM failed, not the round")
            round_()
            self.assertEqual([m for m, *_ in dms.sent], ["UC"], "nothing told twice; bob still failing")
            dms.broken.clear()
            round_()
            self.assertEqual([m for m, *_ in dms.sent], ["UC", "UB"], "bob told once he can be")
            round_()
            self.assertEqual(len(dms.sent), 2)
            self.assertEqual(projects.changes(json.loads(Path(seen).read_text()), self.AFTER), [])

    def test_a_project_gone_is_told_again_until_heard(self):
        with tempfile.TemporaryDirectory() as d:
            seen = os.path.join(d, "seen.json")
            state.write(seen, self.BEFORE)
            dms = Flaky(broken={"UB"})
            with mock.patch("sys.stderr", io.StringIO()):
                projects.notify_deployed({}, seen, "/p", {"bob": "UB"}.get, dms, projects_blocks.notice)
            self.assertEqual(projects.changes(json.loads(Path(seen).read_text()), {}),
                             [("bob", "vision", "members", None)])  # fmt: skip

    def test_it_runs_as_a_round_never_before_the_bot_connects(self):
        """A failure at start no longer stops the bot before Socket Mode (a restart loop that
        re-sent every DM): the notices are a round of their own."""
        source = Path(app.__file__).read_text()
        self.assertIn('every(REMIND_EVERY, "project notices", project_round)', source)


class AccountNotices(unittest.TestCase):
    def test_one_failing_welcome_never_repeats_the_others(self):
        with tempfile.TemporaryDirectory() as d:
            seen, accounts = os.path.join(d, "w.json"), {"alice"}
            dms = Flaky(broken={"UB"})

            def run():
                with mock.patch("sys.stderr", io.StringIO()):
                    onboarding.welcome_round({"UA": "alice", "UB": "bob", "UC": "carl"}, seen,
                                             accounts.__contains__, dms, {}, "/c")  # fmt: skip

            run()  # the first look
            accounts.update({"bob", "carl"})
            run()
            run()
            self.assertEqual([m for m, *_ in dms.sent], ["UC"], "carl once; bob's failure stopped nothing")
            dms.broken.clear()
            run()
            run()
            self.assertEqual([m for m, *_ in dms.sent], ["UC", "UB"])


class SharedData(unittest.TestCase):
    def setUp(self):
        self.entries = {}
        self.feature = data.DataFeature(self.service, ["datasets"], "/home/shared")
        self.seen, self.failing, self.said = {}, set(), []

    def service(self, *words):
        if words[0] == "remove":
            self.entries.pop(f"{words[1]}/{words[2]}")
        return {"entries": self.entries, "used": 0, "budget": 1} if words[0] == "list" else {}

    def say(self, event, key, entry, **more):
        if key in self.failing:
            raise slack.Error("Slack chat.postMessage failed: fatal_error")
        self.said.append((event, key))

    def round(self, now):
        logged = []
        data.watch(self.feature, self.seen, now, 60, 14, self.say, log=logged.append)
        out, self.said = self.said, []
        return out, logged

    def test_a_failing_message_is_tried_again_alone_and_the_round_goes_on(self):
        self.round(0)
        for name in ("a", "b"):
            self.entries[f"datasets/{name}"] = {"kind": "datasets", "name": name, "requester": "x",
                                                 "state": "done", "ended": DAY}  # fmt: skip
        self.failing = {"datasets/a"}
        said, logged = self.round(DAY)
        self.assertEqual(said, [("done", "datasets/b")])
        self.assertEqual(len(logged), 1)
        self.assertEqual(self.round(DAY + 600)[0], [], "b not told twice; a still failing")
        self.failing = set()
        self.assertEqual(self.round(DAY + 1200)[0], [("done", "datasets/a")])
        self.failing = {"datasets/a"}
        self.assertEqual(self.round(62 * DAY)[0], [("notice", "datasets/b")])
        self.failing = set()
        self.assertEqual(self.round(62 * DAY + 600)[0], [("notice", "datasets/a")], "a's notice, late")
        self.failing = {"datasets/b"}
        said, logged = self.round(80 * DAY)
        self.assertEqual(said, [("removed", "datasets/a")])
        self.assertNotIn("datasets/b", self.entries, "removed though its telling failed")
        self.assertEqual(self.round(81 * DAY)[0], [], "a removal is never tried twice")

    def test_the_removal_follows_the_notice_tried_whether_or_not_it_arrived(self):
        """Owner 2026-12-07: every automatic measure runs even when its notice could not be
        delivered. The grace counts from the first attempt; a later one that arrives says
        the same date; the removal log says when none did."""
        for case, linked, broken, sent, untold in (
            ("delivered", {"x": "UX"}, (), 1, False),
            ("not linked", {}, (), 0, True),
            ("Slack refuses throughout", {"x": "UX"}, {"UX"}, 0, True),
        ):
            with self.subTest(case), tempfile.TemporaryDirectory() as tmp:
                cfg = {**CFG, "data": {"stale_days": 60, "grace_days": 14, "seen": f"{tmp}/seen.json"}}
                dms = Flaky(broken)
                entry = {"kind": "datasets", "name": "a", "requester": "x", "state": "done", "ended": 1}
                self.entries["datasets/a"] = entry
                with mock.patch.object(app, "DailyLog") as log, mock.patch("sys.stderr", io.StringIO()):
                    for day in (0, 61, 62, 74):
                        # A round of its own each time: the attempt is in the file, not the process.
                        with mock.patch.object(app.time, "time", lambda day=day: day * DAY):
                            app.data_rounds(dms, self.feature, cfg, linked.get)()
                        self.assertIn("datasets/a", self.entries, day)
                    with mock.patch.object(app.time, "time", lambda: 75 * DAY):
                        app.data_rounds(dms, self.feature, cfg, linked.get)()
                self.assertNotIn("datasets/a", self.entries)
                self.assertEqual(len([s for s in dms.sent if s[3] == "data-unused"]), sent)
                line = log.return_value.record.call_args.args[1][0][0]
                self.assertEqual("(notice before it not delivered)" in line, untold)


class Held(unittest.TestCase):
    """A held request nobody who could approve it heard of is withdrawn."""

    class Ask(Feature):
        def decide(self, req):
            return "admin", ""

        def apply(self, req):
            return "done", {}

        def describe(self, req):
            return f"요청 {req['reason']}"

        describe_en = describe

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.engine = Engine({"unban": self.Ask()}, f"{tmp.name}/pending.json")
        self.dms = DMs()
        self.app = app.build({**CFG, "prefs_file": f"{tmp.name}/p.json"}, self.engine, None, mock.Mock(),
                             dms=self.dms)  # fmt: skip

    def ask(self):
        state = {"ip": {"v": {"value": "192.0.2.7"}}, "reason": {"v": {"value": "r"}}}
        self.app.handlers[("view", "unban.submit")](ack=mock.Mock(), body={"user": {"id": "UALICE"}},
                                                    client=mock.Mock(), view={"state": {"values": state}})  # fmt: skip

    def test_a_post_that_fails_withdraws_it_so_it_may_be_asked_again(self):
        real = self.dms.post
        with mock.patch.object(self.dms, "post", side_effect=slack.Error("Slack chat.postMessage failed: x")), \
                mock.patch("sys.stderr", io.StringIO()):  # fmt: skip
            with self.assertRaises(slack.Error):
                self.ask()
        self.assertEqual(self.engine._pending(), {}, "withdrawn")
        self.dms.post = real
        self.ask()
        self.assertEqual(len(self.engine._pending()), 1, "asked again, held")

    def test_the_administrators_message_failing_withdraws_it_too(self):
        real = self.dms.post

        def post(channel, *args, **kw):
            if channel == "#admin":
                raise slack.Error("Slack chat.postMessage failed: x")
            return real(channel, *args, **kw)

        with mock.patch.object(self.dms, "post", side_effect=post), mock.patch("sys.stderr", io.StringIO()):
            with self.assertRaises(slack.Error):
                self.ask()
        self.assertEqual(self.engine._pending(), {})


class Apply(unittest.TestCase):
    def test_any_failure_of_apply_is_told_as_failed(self):
        class Broken(Feature):
            def decide(self, req):
                return "admin", ""

            def apply(self, req):
                raise ValueError("time data '2026' does not match format")

            def describe(self, req):
                return "x"

        with tempfile.TemporaryDirectory() as d:
            engine = Engine({"k": Broken()}, f"{d}/p.json")
            held = engine.submit({"kind": "k", "user": "a"})
            with mock.patch("sys.stderr", io.StringIO()):
                out = engine.approve(held.key, "boss")
        self.assertEqual(out.status, "refused")
        self.assertTrue(out.request, "the request comes back: its asker and approver are told")
        self.assertIn("does not match format", out.data["error"])

    def test_failed_and_refused_read_as_before(self):
        class Fails(Feature):
            def decide(self, req):
                return "auto", ""

            def apply(self, req):
                raise Failed("cannot connect")

        with tempfile.TemporaryDirectory() as d:
            out = Engine({"k": Fails()}, f"{d}/p.json").submit({"kind": "k", "user": "a"})
        self.assertEqual(out.text, "처리 실패: cannot connect")


class StateFiles(unittest.TestCase):
    def test_a_damaged_file_is_set_aside_not_written_over(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "pending.json")
            Path(path).write_text('{"abc": {"kind": "unban"')  # cut short
            with mock.patch("sys.stderr", io.StringIO()) as err:
                with state.locked(path, {}) as doc:
                    doc["new"] = 1
            aside = [p for p in os.listdir(d) if p.startswith("pending.json.bad.")]
            self.assertEqual(len(aside), 1)
            self.assertEqual(Path(d, aside[0]).read_text(), '{"abc": {"kind": "unban"')
            self.assertIn("set aside", err.getvalue())
            self.assertEqual(json.loads(Path(path).read_text()), {"new": 1})

    def test_an_absent_file_is_the_default_and_an_unreadable_one_raises(self):
        with tempfile.TemporaryDirectory() as d:
            with state.locked(os.path.join(d, "x.json"), {"a": 1}) as doc:
                self.assertEqual(doc, {"a": 1})
            os.mkdir(os.path.join(d, "dir.json"))
            with self.assertRaises(OSError):
                with state.locked(os.path.join(d, "dir.json"), {}):
                    pass


class Start(unittest.TestCase):
    """main(): EX_CONFIG for a config it cannot use and a token Slack refuses; a start
    that may pass later (no answer) raises, which the unit restarts."""

    def config(self, d, **changes):
        bot, app_token = Path(d, "bot"), Path(d, "app")
        bot.write_text("xoxb-1\n")
        app_token.write_text("xapp-1\n")
        cfg = {"bot_token_file": str(bot), "app_token_file": str(app_token), "channels": {"help": "#h", "admin": "#a"},
               "command": "/c", "members": {}, "admins": [], "admin_mention": "", "pending": f"{d}/p",
               "reminders": f"{d}/r", "welcomed": f"{d}/w", "dm_log": {"channel": ""}, "prefs_file": f"{d}/f",
               "ssh": {}, "bans": {"hosts": {}}, "leave": {}, **changes}  # fmt: skip
        for k in [k for k, v in cfg.items() if v is None]:
            del cfg[k]
        path = Path(d, "config.json")
        path.write_text(json.dumps(cfg))
        return str(path)

    def main(self, path, auth):
        socket = mock.MagicMock()
        bolt = {"slack_bolt.adapter": mock.MagicMock(),
                "slack_bolt.adapter.socket_mode": mock.MagicMock(SocketModeHandler=socket)}  # fmt: skip
        with mock.patch.dict(sys.modules, bolt), mock.patch.object(slack.Slack, "call", side_effect=auth), \
                mock.patch("sys.stderr", io.StringIO()) as err:  # fmt: skip
            code = app.main(["app", path])
        return code, err.getvalue(), socket

    def test_a_config_it_cannot_use_exits_ex_config(self):
        with tempfile.TemporaryDirectory() as d:
            for broken in (self.config(d, ssh=None), self.config(d, members=[]), str(Path(d, "none.json"))):
                with self.subTest(broken=broken):
                    code, err, socket = self.main(broken, lambda *a, **k: {"ok": True})
                    self.assertEqual(code, app.EX_CONFIG)
                    self.assertIn("cannot start", err)
                    socket.assert_not_called()
            path = self.config(d)
            Path(d, "app").unlink()  # a token file that cannot be read
            code, err, _ = self.main(path, lambda *a, **k: {"ok": True})
            self.assertEqual(code, app.EX_CONFIG)
            self.assertIn("app_token_file", err)

    def test_a_token_slack_refuses_exits_ex_config_no_answer_raises(self):
        with tempfile.TemporaryDirectory() as d:
            path = self.config(d)
            refused = slack.Error("Slack auth.test failed: token_revoked", code="token_revoked")
            code, err, socket = self.main(path, refused)
            self.assertEqual(code, app.EX_CONFIG)
            self.assertIn("token_revoked", err)
            socket.assert_not_called()
            with self.assertRaises(slack.Error):
                self.main(path, slack.Error("Slack auth.test failed: timed out"))

    def test_the_unit_restarts_within_its_start_limit_and_not_on_ex_config(self):
        unit = configparser.ConfigParser(strict=False, interpolation=None)
        unit.optionxform = str
        unit.read_string(rendered("cluster-bot.service.j2"))
        self.assertEqual(unit["Service"]["Restart"], "on-failure")
        self.assertEqual(unit["Service"]["RestartPreventExitStatus"].split(), [str(app.EX_CONFIG)])
        # Start limits are [Unit] settings (systemd.unit(5)); in [Service] systemd ignores them.
        self.assertNotIn("StartLimitBurst", unit["Service"])
        burst, interval = int(unit["Unit"]["StartLimitBurst"]), unit["Unit"]["StartLimitIntervalSec"]
        seconds = {"h": 3600, "min": 60, "s": 1}
        number = int("".join(c for c in interval if c.isdigit()))
        within = number * seconds["".join(c for c in interval if c.isalpha()) or "s"]
        steps = int(unit["Service"]["RestartSteps"])
        first = int(unit["Service"]["RestartSec"])
        longest = int(unit["Service"]["RestartMaxDelaySec"].rstrip("min")) * 60
        # systemd's delays grow from RestartSec to RestartMaxDelaySec over RestartSteps
        # (exponentially); a failure that persists runs out of starts within the interval.
        delays = [first * (longest / first) ** (min(n, steps) / steps) for n in range(burst - 1)]
        self.assertLess(sum(delays), within, "a failure that stays is left failed, never retried for good")
        self.assertGreater(sum(delays), 5 * 60, "an outage of a few minutes is waited out")


class AlertCopies(unittest.TestCase):
    def test_a_mention_anywhere_in_a_notice_is_copied_as_text(self):
        ch = FakeChannel()
        ts = ch.add("", attachments=notice("Critical: X", "on n1 <!subteam^S1> look", pretext="<!here>"))
        alerts.round_(poster(ch), "#admin", 1_800_000_000.0, set(), lambda line: None)
        [copy] = ch.thread(ts)
        [shown] = copy["attachments"]
        self.assertEqual((shown["text"], shown["pretext"]), ("on n1 @S1 look", "@here"))
        self.assertEqual(slack.mentions({"text": "", "blocks": [], "attachments": copy["attachments"]}),
                         (False, False))  # fmt: skip


if __name__ == "__main__":
    unittest.main()
