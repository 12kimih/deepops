"""A message that fails never stops or repeats the rest of the bot's work: each round
(project notices, account notices, the shared data's) records what it told and tries the
failed one again next round; a held request no approver heard of is withdrawn; a request
whose apply fails in any way is told as failed; a damaged state file is set aside, never
written over; a start that cannot succeed exits EX_CONFIG, which the unit does not
restart, and any other failure is restarted until it passes, with the settings the
host's systemd knows."""

import configparser
import io
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_handlers  # noqa: F401 - the slack_bolt stand-in, before cluster_bot.app
from test_admin_command import SITE
from test_handlers import CFG, DMs

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_bot/files"))
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "tests/lib"))
from ansible_yaml import load, render, role_defaults  # noqa: E402
from cluster_bot import app, data, onboarding, projects, projects_blocks, rounds  # noqa: E402
from cluster_tools import state  # noqa: E402
from cluster_bot.requests import Engine, Feature, Failed  # noqa: E402
from cluster_tools import slack  # noqa: E402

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
        self.assertIn('every(REMIND_EVERY, "project notices", project_round, done, start)', source)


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


LISTING = {"used": 0, "budget": 1, "cleanup": "enforce", "clock_known": True}


class SharedData(unittest.TestCase):
    def setUp(self):
        self.entries = {}
        self.feature = data.DataFeature(self.service, ["datasets"], "/home/shared")
        self.seen, self.failing, self.said = {}, set(), []

    def service(self, *words):
        if words[0] == "remove":
            self.entries.pop(f"{words[1]}/{words[2]}")
        return LISTING | {"entries": self.entries} if words[0] == "list" else {}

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

    def test_the_removal_waits_for_a_notice_that_arrived(self):
        """A removal follows a notice that reached its requester, the
        grace counted from the delivery. One nobody got keeps the entry, and the data
        removal log says once that it is kept."""
        for case, linked, broken, sent, gone in (
            ("delivered", {"x": "UX"}, (), 1, True),
            ("not linked", {}, (), 0, False),
            ("Slack refuses throughout", {"x": "UX"}, {"UX"}, 0, False),
        ):
            with self.subTest(case), tempfile.TemporaryDirectory() as tmp:
                cfg = {**CFG, "data": {"stale_days": 60, "grace_days": 14, "seen": f"{tmp}/seen.json"}}
                dms = Flaky(broken)
                entry = {"kind": "datasets", "name": "a", "requester": "x", "state": "done", "ended": 1}
                self.entries["datasets/a"] = entry
                with mock.patch.object(rounds, "DailyLog") as log, mock.patch("sys.stderr", io.StringIO()):
                    for day in (0, 61, 62, 74):
                        # A round of its own each time: the attempt is in the file, not the process.
                        with mock.patch.object(rounds.time, "time", lambda day=day: day * DAY):
                            rounds.data_rounds(dms, self.feature, cfg, linked.get)()
                        self.assertIn("datasets/a", self.entries, day)
                    with mock.patch.object(rounds.time, "time", lambda: 75 * DAY):
                        rounds.data_rounds(dms, self.feature, cfg, linked.get)()
                self.assertEqual("datasets/a" not in self.entries, gone)
                self.assertEqual(len([s for s in dms.sent if s[3] == "data-unused"]), sent)
                line = log.return_value.record.call_args.args[1][0][0]
                self.assertTrue(line.startswith("Removed " if gone else "Kept "), line)
                self.assertNotIn("not delivered", line)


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
                                                    view={"state": {"values": state}})  # fmt: skip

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
               "ssh": {}, "bans": {"hosts": {}}, "leave": {}, "help_channel": "#h", "rounds": {"metrics": d}, **changes}  # fmt: skip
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

    def test_a_database_still_starting_is_waited_for(self):
        """After a power cut the bot started before MariaDB had recovered: read as a config
        error, it was left down until a person started it."""
        with tempfile.TemporaryDirectory() as d:
            path = self.config(d, state={"database": "bot", "socket": f"{d}/none.sock", "documents": []})
            down = app.state.mariadb.Error("database bot: Can't connect to local server")
            with mock.patch.object(app.state.mariadb, "run", side_effect=down):
                code, err, socket = self.main(path, lambda *a, **k: {"ok": True})
                self.addCleanup(app.state.configure, None)
            self.assertNotIn(code, (0, app.EX_CONFIG))
            self.assertIn("cannot start yet", err)
            socket.assert_not_called()

    def test_a_token_slack_refuses_exits_ex_config_no_answer_raises(self):
        with tempfile.TemporaryDirectory() as d:
            path = self.config(d)
            refused = slack.Error("Slack auth.test failed: token_revoked", code="token_revoked")
            code, err, socket = self.main(path, refused)
            self.assertEqual(code, app.EX_CONFIG)
            self.assertIn("token_revoked", err)
            socket.assert_not_called()
            with self.assertRaises(slack.NoAnswer):
                self.main(path, slack.NoAnswer("Slack auth.test failed: timed out"))

    def test_the_bot_names_only_what_the_hosts_systemd_knows_and_never_stays_failed(self):
        """Rocky 9's systemd 252 has no RestartSteps (254): with a start limit of 6 an hour
        and its flat 30 s, a Slack outage of three minutes at a start left the bot failed
        until reset-failed."""
        for version in (252, 254, 257):
            with self.subTest(version=version):
                unit = parsed(
                    unit_text("cluster-bot.service.j2", ansible_facts={"systemd": {"version": version}})
                )
                service = unit["Service"]
                newer = {"RestartSteps", "RestartMaxDelaySec"} & set(service)
                self.assertEqual(bool(newer), version >= 254, newer)
                self.assertEqual(service["Restart"], "on-failure")
                self.assertEqual(service["RestartPreventExitStatus"].split(), [str(app.EX_CONFIG)])
                self.assertNotIn("StartLimitBurst", service, "start limits are [Unit] settings")
                # Restarts over a day of failing starts: no window of the start limit holds
                # its burst of them, so the unit is never left failed.
                interval = unit["Unit"].get("StartLimitIntervalSec", "10s")
                burst = int(unit["Unit"].get("StartLimitBurst", "5"))
                within = seconds(interval)
                delays = restart_delays(service, 24 * 3600)
                starts = [sum(delays[:n]) for n in range(len(delays) + 1)]
                tripped = within and any(starts[i + burst - 1] - starts[i] <= within
                                         for i in range(len(starts) - burst + 1))  # fmt: skip
                self.assertFalse(tripped, "a failure that passes is recovered by itself")
                self.assertGreaterEqual(min(delays), 30, "never a tight loop")
        unknown = parsed(unit_text("cluster-bot.service.j2"))
        self.assertNotIn("RestartSteps", unknown["Service"], "no fact: the oldest systemd's settings")


VARS = {**role_defaults("deepops_paths"), **load("roles/cluster_bot/vars/main.yml")}


def unit_text(name, **more):
    """A template of the role rendered with its vars, a site's and MORE."""
    text = (ROOT / "roles/cluster_bot/templates" / name).read_text()
    return render(text, {**VARS, **SITE, "ansible_facts": {}, **more})


def parsed(text):
    unit = configparser.ConfigParser(strict=False, interpolation=None)
    unit.optionxform = str
    unit.read_string(text)
    return unit


def seconds(text):
    """systemd's time span (one unit) in seconds."""
    m = re.fullmatch(r"(\d+)\s*(min|s|h)?", text.strip())
    return int(m[1]) * {"min": 60, "s": 1, "h": 3600, None: 1}[m[2]]


def restart_delays(service, total):
    """The delays before each restart over TOTAL seconds of failing starts: from RestartSec
    to RestartMaxDelaySec over RestartSteps, exponentially (systemd.service(5)), else flat."""
    first = seconds(service["RestartSec"])
    steps = int(service.get("RestartSteps", 0))
    longest = seconds(service.get("RestartMaxDelaySec", service["RestartSec"]))
    delays, n = [], 0
    while sum(delays) < total:
        delays.append(first * (longest / first) ** (min(n, steps) / steps) if steps else first)
        n += 1
    return delays


if __name__ == "__main__":
    unittest.main()
