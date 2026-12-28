"""cluster_bot.rounds: the rounds that act on other hosts (the bans shared, the shared
data's cleanup) run in timers of their own, never in the Socket Mode bot, and act
whether or not Slack answers: a token refused, Slack unreachable or a failure of the
list itself leaves the action done and recorded. Each round's last success is written
only when it did all it had to, the bot's own rounds' too, and its staleness alert
reads it."""

import configparser
import io
import json
import os
import re
import shlex
import signal
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_handlers  # noqa: F401 - the slack_bolt stand-in, before cluster_bot.app
import yaml
from test_admin_command import SITE
from test_bans import BAN, Host
from test_data import Service
from test_handlers import CFG, DMs

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_bot/files"))
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "tests/lib"))
from ansible_yaml import load, render  # noqa: E402
from cluster_bot import app, commands, data, remote, requests, rounds  # noqa: E402
from cluster_tools import state  # noqa: E402
from cluster_tools import prom, slack  # noqa: E402
from fake_slack import FakeChannel  # noqa: E402

DAY = data.DAY


class Down(FakeChannel):
    """Slack as the rounds see it while it does not answer, or while the list's own code
    fails (RAISES: the exception every call raises)."""

    def __init__(self, raises):
        super().__init__()
        self.raises = raises

    def call(self, method, **p):
        raise self.raises

    def dm(self, member, text, blocks=None, *, kind, login, log=True, thread_ts=None):
        raise self.raises

    def post(self, *args, **kw):
        raise self.raises


class Rounds(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = tmp.name
        self.metrics = f"{self.d}/rounds.prom"
        self.hosts = {"login": Host([BAN]), "node1": Host()}
        self.service = Service()
        self.cfg = {**CFG, "ssh": {"key": "k", "user": "bot", "known_hosts": "kh"},
                    "bans": {"hosts": {"login": "192.0.2.1", "node1": "192.0.2.2"}, "seen": f"{self.d}/bans.json"},
                    "data": {"host": "192.0.2.3", "kinds": ["datasets"], "root": "/home/shared", "stale_days": 60,
                             "grace_days": 14, "seen": f"{self.d}/data.json"},
                    "rounds": {"metrics": self.metrics}}  # fmt: skip
        by_address = {
            "192.0.2.1": self.hosts["login"],
            "192.0.2.2": self.hosts["node1"],
            "192.0.2.3": self.service,
        }
        patch = mock.patch.object(rounds, "remote", lambda cfg, host, service: by_address[host])
        patch.start()
        self.addCleanup(patch.stop)

    def run_round(self, name, dms, now=1000):
        with mock.patch("sys.stderr", io.StringIO()) as err:
            code = rounds.run(name, self.cfg, dms, now=now)
        return code, err.getvalue()

    def last_success(self, name):
        if not os.path.exists(self.metrics):
            return None
        found = prom.parse(Path(self.metrics).read_text()).get(prom.key(rounds.METRIC, round=name))
        return None if found is None else int(found)

    def ips(self, host):
        return sorted(b["ip"] for b in self.hosts[host].banned)

    def test_a_round_that_never_succeeds_is_watched_from_its_first_run(self):
        """Without a figure of its own the staleness alert had nothing to compare."""
        rounds.begun(self.metrics, "guides", now=100)
        self.assertEqual(self.last_success("guides"), 100)
        rounds.succeeded(self.metrics, "guides", now=200)
        rounds.begun(self.metrics, "guides", now=300)
        self.assertEqual(self.last_success("guides"), 200, "a success stands")

    def test_bans_are_shared_while_slack_does_not_answer(self):
        code, err = self.run_round("bans", Down(slack.Error("Slack chat.postMessage failed: timed out")))
        self.assertEqual(self.ips("node1"), [BAN["ip"]], "shared without Slack")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.last_success("bans"), 1000, "the list is a notice, not the round's work")
        self.assertIn("not posted", err)

    def test_hosts_that_keep_their_own_bans_are_passed_none_by_the_round(self):
        self.cfg["bans"]["share"] = False
        self.assertEqual(self.run_round("bans", FakeChannel())[0], 0)
        self.assertEqual((self.ips("login"), self.ips("node1")), ([BAN["ip"]], []))

    def test_what_a_host_was_given_survives_any_failure_of_the_list(self):
        """A failure of the list that is no Slack error lost the round's whole record: a
        ban lifted by hand on the host it was passed to was made there again."""
        code, err = self.run_round("bans", Down(TypeError("'NoneType' object is not subscriptable")))
        self.assertEqual(code, 0)
        self.assertIn("the list was not kept: TypeError", err)
        self.assertEqual(
            json.loads(Path(self.cfg["bans"]["seen"]).read_text())["known"]["node1"], [BAN["ip"]]
        )
        self.hosts["node1"].banned = []  # lifted there by hand
        self.run_round("bans", Down(TypeError("again")))
        self.assertEqual(self.ips("node1"), [], "not banned again where it was lifted")

    def test_a_failure_while_sharing_keeps_what_was_given_and_fails_the_round(self):
        self.hosts["node2"] = Host()
        self.cfg["bans"]["hosts"]["node2"] = "192.0.2.4"
        calls = []

        def node2(*words):
            calls.append(words)
            if words[0] == "ban":
                raise OSError("ssh: not found")
            return []

        with mock.patch.object(rounds, "remote", lambda cfg, host, service: {
            "192.0.2.1": self.hosts["login"], "192.0.2.2": self.hosts["node1"], "192.0.2.4": node2}[host]):  # fmt: skip
            with self.assertRaises(OSError), mock.patch("sys.stderr", io.StringIO()):
                rounds.run("bans", self.cfg, FakeChannel(), now=1000)
        seen = json.loads(Path(self.cfg["bans"]["seen"]).read_text())
        self.assertEqual(seen["known"]["node1"], [BAN["ip"]], "node1 took it before node2 failed: recorded")
        self.assertIsNone(self.last_success("bans"))

    def test_a_stop_while_sharing_keeps_what_was_given_and_ends_by_the_signal(self):
        """systemctl stop (or the unit's time limit) mid-round: Python's own end on a
        SIGTERM wrote no record, and a ban lifted by hand where it had been passed was made
        there again. The round ends as Stopped, its record written, no success, and the
        program by the SIGTERM again (the unit's SuccessExitStatus=SIGTERM)."""
        self.hosts["node2"] = Host()
        self.cfg["bans"]["hosts"]["node2"] = "192.0.2.4"

        def node2(*words):
            if words[0] == "ban":
                signal.raise_signal(signal.SIGTERM)
            return []

        cfg = {**self.cfg, "bot_token_file": f"{self.d}/missing.token"}
        cfg.pop("bot_token")
        Path(self.d, "config.json").write_text(json.dumps(cfg))
        before = signal.getsignal(signal.SIGTERM)
        with mock.patch.object(rounds, "remote", lambda cfg, host, service: {
                "192.0.2.1": self.hosts["login"], "192.0.2.2": self.hosts["node1"], "192.0.2.4": node2}[host]), \
                mock.patch.object(rounds, "messenger", return_value=FakeChannel()), \
                mock.patch.object(rounds.os, "kill") as kill, mock.patch("sys.stderr", io.StringIO()) as err:  # fmt: skip
            code = rounds.main([f"{self.d}/config.json", "bans"])
        kill.assert_called_once_with(os.getpid(), signal.SIGTERM)
        self.assertEqual(code, 128 + signal.SIGTERM)
        self.assertIn("stopped", err.getvalue())
        self.assertEqual(signal.getsignal(signal.SIGTERM), before, "the handler is the caller's again")
        seen = json.loads(Path(self.cfg["bans"]["seen"]).read_text())
        self.assertEqual(seen["known"]["node1"], [BAN["ip"]], "node1 took it before the stop: recorded")
        self.assertIsNone(self.last_success("bans"))

    def refusals(self):
        found = prom.parse(Path(self.metrics).read_text())
        return sorted(k for k in found if k[0] == rounds.REFUSED)

    def test_a_host_that_keeps_the_bot_out_is_told_by_name_and_fails_no_round(self):
        """2026-12-26: one login node refused the bot's key, and what the administrators got
        was a failed unit on another host, and the bot's own words in the ban list."""
        self.hosts["node1"].down = requests.Failed("the bot's key is not accepted", "run the playbook")
        code, err = self.run_round("bans", FakeChannel())
        self.assertEqual((code, self.last_success("bans")), (0, 1000), "login was read: the round went on")
        self.assertIn("node1: the bot's key is not accepted", err)
        why = {"round": "bans", "target": "node1", "reason": "the bot's key is not accepted"}
        self.assertEqual(self.refusals(), [prom.key(rounds.REFUSED, **why)])
        self.hosts["node1"].down = requests.Failed("a text that differs each time: 4711")
        self.run_round("bans", FakeChannel())
        self.assertEqual(
            self.refusals(), [prom.key(rounds.REFUSED, **{**why, "reason": "a request to it failed"})]
        )
        self.hosts["node1"].down = remote.Unreachable("cannot connect", "x")
        self.run_round("bans", FakeChannel())
        self.assertEqual(self.refusals(), [], "a host that is off is HostDown's to tell")
        self.hosts["node1"].down = True
        self.run_round("bans", FakeChannel())
        rounds.forget(self.metrics, ["bans"])
        self.assertEqual(
            Path(self.metrics).read_text().count("{"), 0, "a round that runs no more says nothing"
        )

    def test_no_host_read_is_a_failed_round(self):
        for host in self.hosts.values():
            host.down = True
        code, err = self.run_round("bans", FakeChannel())
        self.assertEqual((code, self.last_success("bans")), (1, None))
        self.assertIn("node1: no route to host", err)

    def test_the_list_has_a_success_of_its_own(self):
        """The bans go on without it, so nothing else said that the list stood still."""
        slack_ = FakeChannel()
        slack_.canvases.tabs_by["CADMIN"] = "managers"
        self.cfg["channels"] = {**self.cfg["channels"], "admin": "#admin"}

        def at(now):
            with mock.patch.object(rounds.time, "time", return_value=now):
                return self.run_round("bans", slack_, now=now)

        at(1000)
        code, err = at(2000)
        self.assertEqual((code, self.last_success("bans")), (0, 2000))
        self.assertEqual(self.last_success(rounds.LIST), 1000, "watched from its first run, never kept")
        self.assertIn("one of them opens the channel's details in Slack, Settings", err)
        slack_.canvases.tabs_by.clear()
        at(3000)
        self.assertEqual(self.last_success(rounds.LIST), 3000)

    def test_the_cleanup_removes_while_slack_does_not_answer(self):
        entry = {
            "kind": "datasets",
            "name": "a",
            "requester": "alice",
            "state": "done",
            "ended": 1,
            "used": 1,
        }
        self.service.entries["datasets/a"] = entry
        told = {"datasets/a": 61 * DAY}
        seen = {"told": {"datasets/a": 1}, "notices": told, "delivered": told}
        state.write(self.cfg["data"]["seen"], seen)
        down = Down(slack.Error("Slack chat.postMessage failed: timed out"))
        code, err = self.run_round("shared-data", down, now=75 * DAY)
        self.assertNotIn("datasets/a", self.service.entries, "removed with nobody told")
        self.assertEqual((code, self.last_success("shared-data")), (0, 75 * DAY), err)

    def test_a_removal_or_a_listing_that_fails_is_a_failed_round(self):
        entry = {
            "kind": "datasets",
            "name": "a",
            "requester": "alice",
            "state": "done",
            "ended": 1,
            "used": 1,
        }
        self.service.entries["datasets/a"] = entry
        told = {"datasets/a": 61 * DAY}
        seen = {"told": {"datasets/a": 1}, "notices": told, "delivered": told}
        state.write(self.cfg["data"]["seen"], seen)
        self.service.broken.add("remove")
        code, err = self.run_round("shared-data", DMs(), now=75 * DAY)
        self.assertEqual((code, self.last_success("shared-data")), (1, None))
        self.assertIn("datasets/a not removed: no answer", err)
        self.service.broken = {"list"}
        code, err = self.run_round("shared-data", DMs(), now=76 * DAY)
        self.assertEqual(code, 1)
        self.assertIn("could not be listed", err)

    def test_a_round_with_no_host_to_act_on_succeeds(self):
        self.cfg["bans"]["hosts"], self.cfg["data"]["host"] = {}, ""
        for name in rounds.ROUNDS:
            self.assertEqual(self.run_round(name, Down(AssertionError("no Slack call")))[0], 0, name)

    def test_a_round_by_the_docs_site_fails_no_unit_and_records_no_success(self):
        """The way to a site on the internet fails for a moment now and then: a failed unit
        is told within minutes, the age of the last success after three hours. It is watched
        from its first run."""
        self.cfg["guides"] = {"url": "https://docs.example/channels.json", "channels": {"admin": "#admin"},
                              "ids": {"admin": "C0ADMIN"}, "state": f"{self.d}/guides.json"}  # fmt: skip
        with mock.patch.object(rounds.docs_notices, "fetch_json", side_effect=OSError("no route")):
            code, err = self.run_round("channel-guides", Down(AssertionError("no Slack call")))
        self.assertEqual((code, self.last_success("channel-guides")), (0, 1000), err)
        self.assertIn("no route", err)
        with mock.patch.object(rounds.docs_notices, "fetch_json", side_effect=OSError("no route")):
            self.run_round("channel-guides", FakeChannel(), now=9000)
        self.assertEqual(self.last_success("channel-guides"), 1000, "no success since")
        with mock.patch.object(rounds.docs_notices, "fetch_json", return_value={"channels": {}}), \
                mock.patch.object(rounds.channels, "round_") as kept:  # fmt: skip
            self.run_round("channel-guides", FakeChannel(), now=9900)
        self.assertEqual(self.last_success("channel-guides"), 9900)
        self.assertEqual(kept.call_args.args[2:4], ({"admin": "#admin"}, f"{self.d}/guides.json"))

    def test_the_notices_round_keeps_the_announcement_channel(self):
        self.cfg["notices"] = {"url": "https://docs.example/notices.json", "channel": "#news",
                               "seen": f"{self.d}/n.json", "pinned": f"{self.d}/p.json", "mention": "<!here>"}  # fmt: skip
        with mock.patch.object(rounds.docs_notices, "round_") as kept:
            self.assertEqual(self.run_round("docs-notices", FakeChannel())[0], 0)
        self.assertEqual(kept.call_args.args[2:5], ("#news", f"{self.d}/n.json", f"{self.d}/p.json"))
        self.assertEqual(kept.call_args.kwargs, {"mention": "<!here>"})
        self.cfg["notices"]["channel"] = ""
        with mock.patch.object(rounds.docs_notices, "round_", side_effect=AssertionError("no channel")):
            self.assertEqual(self.run_round("docs-notices", FakeChannel())[0], 0)

    def test_a_round_that_runs_here_no_more_is_forgotten(self):
        """Its last success stayed in the textfile, and the staleness alert went by it."""
        for name in ("bans", "reminders"):
            rounds.succeeded(self.metrics, name, now=100)
        Path(self.d, "config.json").write_text(json.dumps({"rounds": {"metrics": self.metrics}}))
        with mock.patch("sys.stdout", io.StringIO()) as out:
            argv = [f"{self.d}/config.json", "--forget", "reminders", "join-teams"]
            self.assertEqual(rounds.main(argv), 0)
            self.assertEqual(rounds.main(argv), 0)
        self.assertEqual(out.getvalue().count("\n"), 1, "said once, for the one that was there")
        self.assertEqual((self.last_success("bans"), self.last_success("reminders")), (100, None))

    def test_an_administrator_lifts_a_ban_everywhere_without_slack(self):
        self.hosts["node1"].banned = [BAN]
        Path(self.d, "config.json").write_text(json.dumps({**self.cfg, "bot_token_file": f"{self.d}/none"}))
        with mock.patch("sys.stdout", io.StringIO()) as out, mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(rounds.bans.main([f"{self.d}/config.json", BAN["ip"]]), 0)
            self.assertEqual(rounds.bans.main([f"{self.d}/config.json", BAN["ip"]]), 0)
            self.assertEqual(rounds.bans.main([f"{self.d}/config.json", "nonsense"]), 2)
        self.assertEqual((self.ips("login"), self.ips("node1")), ([], []))
        self.assertIn("ban lifted on", out.getvalue())
        self.assertIn("banned on no host", out.getvalue())

    def test_main_needs_no_slack_token_nor_its_libraries(self):
        cfg = {**self.cfg, "bot_token_file": f"{self.d}/missing.token"}
        cfg.pop("bot_token")
        Path(self.d, "config.json").write_text(json.dumps(cfg))
        with mock.patch.dict(sys.modules, {"slack_bolt": None}), \
                mock.patch.object(rounds, "messenger", return_value=Down(slack.Error("not_authed"))) as made, \
                mock.patch("sys.stderr", io.StringIO()) as err:  # fmt: skip
            code = rounds.main([f"{self.d}/config.json", "bans"])
        self.assertEqual(code, 0, err.getvalue())
        self.assertEqual(made.call_args.args[0]["bot_token"], "")
        self.assertIn("the bot token cannot be read", err.getvalue())
        self.assertEqual(self.ips("node1"), [BAN["ip"]])
        with mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(rounds.main([f"{self.d}/config.json", "nonsense"]), 2)
            self.assertEqual(rounds.main([f"{self.d}/none.json", "bans"]), 2)


class TheBot(unittest.TestCase):
    def test_the_bot_runs_neither_round(self):
        """Its threads ran them: a token Slack refused (exit 78), Slack unreachable at its
        start or a slack_bolt that would not import stopped the bans and the cleanup."""
        source = Path(app.__file__).read_text()
        for gone in (
            "bans.watch",
            "data_watch",
            "data_rounds",
            "watch(unban",
            "docs_notices",
            "guides_round",
        ):
            self.assertNotIn(gone, source)
        self.assertNotIn(
            "slack_bolt", Path(rounds.__file__).read_text(), "the rounds never import Slack's libraries"
        )

    def test_each_of_its_rounds_records_a_success_and_never_a_failure(self):
        done, begun, ran = [], [], []

        def round_():
            ran.append(1)
            if len(ran) == 2:
                raise slack.Error("Slack conversations.history failed: timed out")
            if len(ran) == 3:
                raise SystemExit  # ends the loop

        with mock.patch.object(app.threading, "Thread") as thread, mock.patch.object(app.time, "sleep"), \
                mock.patch("sys.stderr", io.StringIO()):  # fmt: skip
            app.every(60, "alert notices", round_, done.append, begun.append)
            loop = thread.call_args.kwargs["target"]
            with self.assertRaises(SystemExit):
                loop()
        self.assertEqual(done, ["alert-notices"], "the failed round wrote none")
        self.assertEqual(begun, ["alert-notices"], "watched from its start")


class Units(unittest.TestCase):
    VARS = load("roles/cluster_bot/vars/main.yml")

    def rendered(self, name, **more):
        text = (ROOT / "roles/cluster_bot/templates" / name).read_text()
        return render(text, {**self.VARS, **SITE, "ansible_facts": {}, **more})

    def unit(self, text):
        parsed = configparser.ConfigParser(strict=False, interpolation=None)
        parsed.optionxform = str
        parsed.read_string(text)
        return parsed

    def test_each_round_is_a_timer_of_its_own_as_the_bot(self):
        rounds_ = yaml.safe_load((ROOT / "roles/cluster_bot/vars/main.yml").read_text())[
            "_cluster_bot_rounds"
        ]
        self.assertEqual(sorted(r["name"] for r in rounds_), sorted(rounds.ROUNDS))
        items = render("{{ _cluster_bot_round_items }}", self.VARS)
        self.assertIn("_cluster_bot_round_items", self.VARS["cluster_bot_record_items"])
        bot = self.unit(self.rendered("cluster-bot.service.j2"))
        for r in rounds_:
            with self.subTest(r["name"]):
                service = self.unit(self.rendered("cluster-bot-round.service.j2", _cluster_bot_round=r))
                argv = shlex.split(service["Service"]["ExecStart"])
                self.assertEqual(
                    argv[1:], ["-m", "cluster_bot.rounds", "/etc/cluster-bot/config.json", r["name"]]
                )
                self.assertEqual(
                    argv[0], shlex.split(bot["Service"]["ExecStart"])[0], "the bot's interpreter"
                )
                for key in ("User", "Environment"):
                    self.assertEqual(service["Service"][key], bot["Service"][key])
                self.assertEqual(service["Service"]["Type"], "oneshot")
                self.assertNotIn(
                    "X-Imports-Cluster-Tools", service["Unit"], "a oneshot is not restarted on a release"
                )
                timer = self.unit(self.rendered("cluster-bot-round.timer.j2", _cluster_bot_round=r))
                self.assertEqual(timer["Timer"]["OnUnitActiveSec"], f"{r['every']}s")
                for kind in ("service", "timer"):
                    self.assertIn(f"unit:cluster-bot-{r['name']}.{kind}", items)
                    self.assertIn(f"file:/etc/systemd/system/cluster-bot-{r['name']}.{kind}", items)
        self.assertIn("rounds", self.VARS["_cluster_bot_cfg"])

    SITE = {"cluster_bot_state": "present", "slack_bot_token": "xoxb-x", "slack_app_token": "xapp-x",
            "slack_channel_targets": {"status": "C1", "admin": "C2", "help": "", "announce": ""},
            "cluster_bot_connect": {"docs_url": "https://docs.example/"}, "_cluster_bot_ban_hosts": ["n1"],
            "_cluster_bot_data_hosts": [], "_cluster_bot_quota_hosts": [], "cluster_notify_medium": "none",
            "cluster_account_requests": {}, "cluster_bot_join_exclude": ["root", "admin"]}  # fmt: skip

    def site(self, name, **values):
        return render(
            self.VARS[name], {**self.VARS, **SITE, **self.SITE, "cluster_bot_serves": "nobody", **values}
        )

    def on(self, **values):
        return [r["name"] for r in self.site("_cluster_bot_rounds", **values) if r["runs"]]

    def test_the_channels_are_kept_with_the_bot_token_alone(self):
        """A cluster that tells nobody has no app-level token; the ban round needs none."""
        self.assertEqual(self.on(slack_app_token=""), ["bans", "channel-guides"])
        everything = {**self.SITE["slack_channel_targets"], "announce": "C3"}
        self.assertEqual(
            self.on(slack_channel_targets=everything), ["bans", "docs-notices", "channel-guides"]
        )
        self.assertEqual(self.on(slack_bot_token=""), ["bans"])
        self.assertEqual(
            self.on(cluster_bot_connect={"docs_url": ""}), ["bans"], "no docs site to keep them by"
        )

    def test_a_round_off_is_forgotten_the_bots_own_with_peoples_side(self):
        source = Path(app.__file__).read_text()
        own = {m.replace(" ", "-") for m in re.findall(r'every\(\w+, "([^"]+)"', source)}
        self.assertEqual(set(self.site("_cluster_bot_rounds_off")),
                         {"shared-data", "quota-increases", "docs-notices", "join-teams"} | own)  # fmt: skip
        taken = {"host": "h1", "members": {}, "hold_days": 7, "per_day": 5}
        self.assertFalse(own & set(self.site("_cluster_bot_rounds_off", cluster_bot_serves="people",
                                             cluster_account_requests=taken)))  # fmt: skip
        self.assertEqual(own & set(self.site("_cluster_bot_rounds_off", cluster_bot_serves="people")),
                         {"account-notices", "account-requests"})  # fmt: skip
        self.assertEqual(own & set(self.site("_cluster_bot_rounds_off", cluster_bot_serves="admins",
                                             cluster_account_requests=taken)),
                         {"reminders", "account-notices", "project-notices"}, "no DM of its own")  # fmt: skip

    def test_the_teams_a_new_person_picks_from(self):
        """The accounts without children, in the file's order, but those never offered; none
        where each kind of member has its own."""
        declared = {
            "accounts": {
                "root": None,
                "lab": {},
                "team-b": {"parent": "lab"},
                "admin": {},
                "team-a": {"parent": "lab"},
            }
        }
        rule = {"host": "h1", "members": {}, "hold_days": 7, "per_day": 5}
        for members, want in (({}, ["team-b", "team-a"]), ({"m": {"account": "x"}}, []),
                              ({"m": {"account": "x"}, "n": {}}, ["team-b", "team-a"])):  # fmt: skip
            with self.subTest(members=members):
                got = self.site("_cluster_bot_accounts", slurm_accounting_declared=declared, people={"alice": {}},
                                people_admins=["alice"], cluster_account_requests={**rule, "members": members})  # fmt: skip
                self.assertEqual((got["teams"], got["logins"]), (want, ["alice"]))

    def test_the_manifest_offers_what_the_config_does(self):
        """_cluster_bot_offers is of the config's own parts, as features() reads them."""
        whole, offers = self.VARS["_cluster_bot_cfg"], self.VARS["_cluster_bot_offers"]
        taken = {"host": "n1", "members": {}, "hold_days": 7, "per_day": 5}
        some = {"people": {}, "people_admins": [], "slurm_accounting_declared": {},
                "_cluster_bot_data_hosts": ["n1"], "_cluster_bot_quota_hosts": ["n1"], "cluster_bot_github_repo": "a/b",
                "cluster_account_requests": taken, "_cluster_bot_addresses": {"n1": "a"}, "_cluster_bot_projects": {"root": "/s"}}  # fmt: skip
        none = {"_cluster_bot_ban_hosts": [], "_cluster_bot_addresses": {}, "cluster_bot_github_repo": "",
                "_cluster_bot_projects": {"root": "/s"}}  # fmt: skip
        for values in (some, none):

            def of(vars_, part, key):
                """What PART's KEY renders to; a part that is one template is rendered whole."""
                one = vars_[part] if isinstance(vars_[part], str) else vars_[part][key]
                got = render(one, {**self.VARS, **SITE, **self.SITE, **values})  # noqa: B023
                return got.get(key) if key and isinstance(vars_[part], str) else got

            keys = {
                "github": "repo",
                "projects": None,
                "bans": "hosts",
                "data": "host",
                "quota": "host",
                "accounts": "queue",
            }
            self.assertEqual({*keys, "serves"}, set(offers))
            made = [{part: ({key: of(v, part, key)} if key else of(v, part, None)) for part, key in keys.items()}
                    for v in (whole, offers)]  # fmt: skip
            self.assertEqual(*(commands.features(m) for m in made))
            self.assertEqual(bool(commands.features(made[1])), values is some)

    def test_peoples_side_alone_is_left_out_where_the_bot_serves_nobody(self):
        found = {"ansible_facts": {"os_family": "RedHat"}, "_cluster_bot_round_items": [],
                 "deepops_state_dir": "/s", "node_exporter_prom_dir": "/p"}  # fmt: skip
        people = set(self.site("_cluster_bot_people_items"))
        self.assertIn("unit:cluster-bot.service", people)
        self.assertIn("file:/etc/cluster-bot/app.token", people)
        record = self.VARS["cluster_bot_record_items"].replace("('python3' | python_venv_items(ansible_facts.os_family))", "[]")  # fmt: skip
        with mock.patch.dict(self.VARS, cluster_bot_record_items=record):
            self.assertFalse(people & set(self.site("cluster_bot_record_items", **found)))
            self.assertLess(
                people, set(self.site("cluster_bot_record_items", **found, cluster_bot_serves="people"))
            )
            gone = self.site("cluster_bot_record_items", **found, cluster_bot_state="absent")
            self.assertLess(people, set(gone), "a removal takes an earlier deploy's too")


if __name__ == "__main__":
    unittest.main()
