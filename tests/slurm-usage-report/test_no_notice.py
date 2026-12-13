"""The usage report on a cluster that tells nobody (notify_medium none, the site's
cluster_notify_medium): each cancel comes once its condition has held its time, with no
warning before it, nobody is sent anything, and the journal says what was done. Where the
administrators keep the record of people's notices (dm_log_channel) each notice and each
cancel is in it; with no Slack at all nothing tries to reach it (no cluster needed)."""

import contextlib
import io
import json
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

ROLES = Path(__file__).resolve().parents[2] / "roles"
sys.path.insert(0, str(ROLES / "cluster_tools_lib/files"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests/lib"))
import test_io  # noqa: E402
import test_report  # noqa: E402
from ansible_yaml import render, role_variables  # noqa: E402
from slurm_reply import job_reply  # noqa: E402
from cluster_tools import ladder, notices  # noqa: E402
from cluster_tools import usage_report as report  # noqa: E402

NOW = test_report.NOW
NONE = {"notify_medium": "none", "slack_token": "", "channel": "", "user_map": {}, "admin_channel": ""}


class NoSlack:
    """A Slack client any use of which fails the test: built (client() makes one), never
    asked anything."""

    token = ""
    counts = None

    def __init__(self, *_, **__):
        pass

    def __getattr__(self, name):
        raise AssertionError(f"Slack.{name} called on a cluster that tells nobody")


def no_network(*_, **__):
    raise AssertionError("a request left the host on a cluster that tells nobody")


class Ladder(unittest.TestCase):
    """cluster_tools.ladder takes the channel: the one place a cancel waits for a notice."""

    def test_nobody_told_cancels_at_the_threshold_with_no_notice_tried(self):
        record = {"since": NOW - 7200, "notified": None, "warned": None}
        self.assertTrue(ladder.cancel_due(record, NOW, 7200, 3600, lead=3600, channel="none"))
        self.assertFalse(
            ladder.cancel_due(record, NOW - 1, 7200, 3600, channel="none"), "not before its time"
        )
        self.assertFalse(ladder.cancel_due(record, NOW, 0, 0, channel="none"), "0 is never")
        self.assertFalse(ladder.warn_due(record, NOW, 7200, 3600, channel="none"), "no warning")

    def test_on_slack_the_warning_still_comes_first(self):
        record = {"since": NOW - 7200, "notified": None, "warned": None}
        self.assertFalse(ladder.cancel_due(record, NOW, 7200, 3600, channel="slack"))
        self.assertTrue(ladder.warn_due(record, NOW, 7200, 3600, channel="slack"))
        self.assertTrue(ladder.cancel_due(dict(record, warned=NOW - 3600), NOW, 7200, 3600, channel="slack"),
                        "the reminder (notified) holds nothing back")  # fmt: skip
        self.assertFalse(ladder.cancel_due(dict(record, warned=NOW), NOW, 7200, 3600),
                         "a warning of this run is none yet")  # fmt: skip

    def test_the_channel_is_one_of_the_known(self):
        self.assertEqual(notices.CHANNELS, ("slack", "none"))
        self.assertEqual((notices.tells("slack"), notices.tells("none")), (True, False))
        with self.assertRaisesRegex(notices.ConfigError, "notify_medium is one of slack, none"):
            notices.channel("email", "notify_medium")


class Config(unittest.TestCase):
    def load(self, **change):
        return test_report.ConfigTests.load(self, **change)

    BASE = dict(test_report.ConfigTests.BASE, **NONE)

    def test_the_cancel_may_come_at_the_idle_hours_and_the_warning_is_not_read(self):
        cfg = self.load(cancel_after_hours=2, cancel_warn_hours=5)
        self.assertEqual((cfg["notify_medium"], cfg["cancel_after_hours"]), ("none", 2))
        cfg = self.load(io_cancel_after_hours=1, io_cancel_warn_hours=2)
        self.assertEqual(cfg["io_cancel_after_hours"], 1)

    def test_what_cannot_hold_is_still_refused(self):
        for change, word in (({"cancel_after_hours": 1}, "idle_hours or more"),
                             ({"io_cancel_after_hours": 4}, "at most io_cancel_window_hours"),
                             ({"notify_medium": "email"}, "notify_medium is one of")):  # fmt: skip
            with self.subTest(change=change), self.assertRaisesRegex(report.ConfigError, word):
                self.load(**change)

    def test_without_a_warning_ahead_the_cancel_may_come_once_idle(self):
        base = test_report.ConfigTests.BASE
        with tempfile.TemporaryDirectory() as d:
            Path(f"{d}/c.json").write_text(json.dumps(dict(base, cancel_after_hours=2, cancel_warn_hours=0)))
            self.assertEqual(report.load_config(f"{d}/c.json")["cancel_after_hours"], 2)
            Path(f"{d}/c.json").write_text(json.dumps(dict(base, cancel_after_hours=1, cancel_warn_hours=0)))
            with self.assertRaisesRegex(report.ConfigError, "idle_hours or more"):
                report.load_config(f"{d}/c.json")

    def test_slack_is_the_default_and_keeps_its_steps(self):
        base = test_report.ConfigTests.BASE
        with tempfile.TemporaryDirectory() as d:
            Path(f"{d}/c.json").write_text(json.dumps(dict(base, cancel_after_hours=2)))
            with self.assertRaisesRegex(report.ConfigError, "exceed"):
                report.load_config(f"{d}/c.json")
            Path(f"{d}/c.json").write_text(json.dumps(base))
            self.assertEqual(report.load_config(f"{d}/c.json")["notify_medium"], "slack")


class Installed(unittest.TestCase):
    """What the role installs and configures, by whom the cluster tells (cluster_notify_medium)
    and whether it has a bot token: cluster_person_notices (roles/deploy_defaults) and
    cluster_notices_made (roles/slack_defaults)."""

    ACTS, ALL = ["hourly", "io", "alerts"], ["hourly", "weekly", "disk", "io", "ssh", "alerts"]

    def installed(self, medium, token, log="#admins"):
        values = {**role_variables("slurm_usage_report"), "cluster_notify_medium": medium,
                  "slack_bot_token": token, "slack_dm_log_channel": log}  # fmt: skip
        runs = [r["run"] for r in render("{{ slurm_usage_report_runs }}", values)]
        return (
            runs,
            render("{{ cluster_person_notices }}", values),
            render("{{ cluster_notices_made }}", values),
        )

    def test_every_run_where_people_are_told_or_the_record_is_kept(self):
        self.assertEqual(self.installed("slack", "xoxb-example"), (self.ALL, True, True))
        self.assertEqual(self.installed("none", "xoxb-example"), (self.ALL, False, True))

    def test_no_run_that_only_makes_notices_where_none_is_made(self):
        self.assertEqual(self.installed("none", "xoxb-example", log=""),
                         (["hourly", "weekly", "disk", "io", "alerts"], False, False), "the reports stay")  # fmt: skip
        for medium in ("slack", "none"):
            self.assertEqual(self.installed(medium, ""), (self.ACTS, False, False), "no token: the enforcer")


class Hourly(unittest.TestCase):
    """The hourly run: a job leaving its GPUs idle cancelled the run that first finds it
    idle for its cancel_after_hours (here the idle hours themselves), no status message,
    no DM."""

    def run_hourly(self, d, idle, argv=(), now=NOW, **cfg):
        config = dict(test_report.CONFIG, **NONE, state_file=f"{d}/state.json", **cfg)
        Path(f"{d}/config.json").write_text(json.dumps(config))
        gone, err = set(), io.StringIO()

        def slurm_answer(*cmd):
            if cmd[0] == "scancel":
                gone.update(cmd[1:])
            if cmd[:4] != ("scontrol", "--json", "show", "jobs"):
                return ""
            return job_reply(cmd[-1], *(("CANCELLED", "COMPLETING") if cmd[-1] in gone else ("RUNNING",)),
                             user="alice")  # fmt: skip

        def refused(*_, **__):
            raise AssertionError("no status message where nobody is told")

        data = {"jobs": [dict(j) for j in idle], "nodes": {"gpu1": 8}, "reasons": [], "pending": {}}
        with mock.patch.object(sys, "argv", ["r", "--config", f"{d}/config.json", *argv]), \
                mock.patch.object(report, "collect_slurm", lambda now: dict(data)), \
                mock.patch.object(report, "collect_gpus", lambda *_: {}), \
                mock.patch.object(report, "idle_for", lambda jobs, prom, window, *_: {j["id"]: window for j in jobs}), \
                mock.patch.object(report, "analyze", lambda jobs, *_: jobs), \
                mock.patch.object(report, "site_info", lambda: {}), \
                mock.patch.object(report, "keep", refused), mock.patch.object(report, "append", refused), \
                mock.patch.object(report, "pin_only", refused), mock.patch.object(report, "Slack", NoSlack), \
                mock.patch.object(urllib.request, "urlopen", no_network), \
                mock.patch.object(report, "run", slurm_answer), \
                mock.patch.object(report.time, "time", lambda: now), \
                mock.patch("sys.stderr", err), mock.patch("sys.stdout", io.StringIO()) as out:  # fmt: skip
            code = report.main()
        return code, sorted(gone), err.getvalue(), out.getvalue()

    def test_an_idle_job_is_cancelled_at_the_threshold_with_no_notice(self):
        with tempfile.TemporaryDirectory() as d:
            code, gone, journal, _ = self.run_hourly(
                d, [test_report.idle_job("7", "alice")], cancel_after_hours=2
            )
            self.assertEqual((code, gone), (0, ["7"]), journal)
            self.assertIn("cancelled 7 of alice (gpu-idle): its GPUs idle 2시간", journal)
            state = json.loads(Path(f"{d}/state.json").read_text())
            self.assertEqual((state["idle"]["7"]["notified"], state["told"]), (None, {}), "nobody told")

    def test_before_its_time_nothing_happens(self):
        with tempfile.TemporaryDirectory() as d:
            code, gone, _, _ = self.run_hourly(d, [test_report.idle_job("7", "alice")], cancel_after_hours=3)
            self.assertEqual((code, gone), (0, []))
            code, gone, _, _ = self.run_hourly(d, [test_report.idle_job("7", "alice")], now=NOW + 3600,
                                               cancel_after_hours=3)  # fmt: skip
            self.assertEqual((code, gone), (0, ["7"]), "an hour later: idle three hours")

    def test_with_the_cancel_off_the_run_does_nothing_at_all(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(self.run_hourly(d, [test_report.idle_job("7", "alice")])[:2], (0, []))

    def test_a_dry_run_says_what_would_go_and_cancels_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            code, gone, _, out = self.run_hourly(d, [test_report.idle_job("7", "alice")], argv=["--dry-run"],
                                                 cancel_after_hours=2)  # fmt: skip
            self.assertEqual((code, gone, out), (0, [], "would cancel 7 of alice (gpu-idle)\n"))

    def test_a_run_that_came_through_says_so_in_its_own_textfile(self):
        """A run every few minutes fails and passes too quickly for its unit's failed
        state to reach an alert: its last success does (SlurmUsageReportRunStale)."""
        with tempfile.TemporaryDirectory() as d:
            ok = f"{d}/ok-{{run}}.prom"
            self.run_hourly(d, [test_report.idle_job("7", "alice")], argv=["--dry-run"], success_textfile=ok)
            self.assertFalse(Path(ok.format(run="hourly")).exists(), "a dry run says nothing")
            code, _, _, _ = self.run_hourly(d, [test_report.idle_job("7", "alice")], success_textfile=ok)
            self.assertEqual(code, 0)
            self.assertEqual(Path(ok.format(run="hourly")).read_text(),
                             f'slurm_usage_report_last_success_timestamp_seconds{{run="hourly"}} {NOW}\n')  # fmt: skip

    def test_the_runs_with_nowhere_to_report_refuse(self):
        for argv in (
            ["--weekly"],
            ["--disk"],
            ["--ssh"],
            ["--alerts", "--to", "#x"],
            ["--to", "#x"],
            ["--io", "--to", "#x"],
        ):
            with self.subTest(argv=argv), tempfile.TemporaryDirectory() as d, \
                    self.assertRaises(SystemExit) as stop:  # fmt: skip
                self.run_hourly(d, [], argv=argv)
            self.assertEqual(stop.exception.code, 2)


class StatusChannel(unittest.TestCase):
    """A cluster that tells no person may still have a status channel: the hourly, weekly
    and daily reports go there, and nobody gets a DM."""

    class Client:
        """Posts are recorded; a DM or a member lookup fails the test."""

        token, counts = "xoxb", None

        def __init__(self, *_, **__):
            self.posts = []

        def post(self, channel, text, blocks=None, thread_ts=None, cls=None, **_):
            self.posts.append((channel, cls))
            return "1.0"

        def __getattr__(self, name):
            raise AssertionError(f"Slack.{name} called: nobody is told")

    SETTINGS = {"cancel_after_hours": 2}

    def run_(self, d, *argv, **patches):
        cfg = dict(test_report.CONFIG, **dict(NONE, slack_token="xoxb", channel="C0STATUS"),
                   state_file=f"{d}/state.json", **self.SETTINGS)  # fmt: skip
        Path(f"{d}/config.json").write_text(json.dumps(cfg))
        client, kept = self.Client(), []
        idle = [test_report.idle_job("7", "alice")]

        def keep(slack, channel, key, *_, **__):
            kept.append((channel, key.split()[0]))
            return {"channel": channel, "ts": "1.0"}

        gone = set()

        def slurm_answer(*cmd):
            if cmd[0] == "scancel":
                gone.update(cmd[1:])
            if cmd[:4] != ("scontrol", "--json", "show", "jobs"):
                return ""
            states = ("CANCELLED", "COMPLETING") if cmd[-1] in gone else ("RUNNING",)
            return job_reply(cmd[-1], *states, user="alice")

        data = {"jobs": idle, "nodes": {"gpu1": 8}, "reasons": [], "pending": {}}
        fakes = {"collect_slurm": lambda now: dict(data), "collect_gpus": lambda *_: {},
                 "idle_for": lambda jobs, prom, window, *_: {j["id"]: window for j in jobs},
                 "analyze": lambda jobs, *_: jobs, "site_info": dict, "keep": keep,
                 "append": lambda *_: None, "pin_only": lambda *_: None, "client": lambda *_: client,
                 "run": slurm_answer, "day_hours": lambda *_, **__: None, **patches}  # fmt: skip
        with contextlib.ExitStack() as stack:
            for name, fake in fakes.items():
                stack.enter_context(mock.patch.object(report, name, fake))
            stack.enter_context(mock.patch.object(sys, "argv", ["r", "--config", f"{d}/config.json", *argv]))
            stack.enter_context(mock.patch.object(report.time, "time", lambda: NOW))
            err = stack.enter_context(mock.patch("sys.stderr", io.StringIO()))
            stack.enter_context(mock.patch("sys.stdout", io.StringIO()))
            code = report.main()
        return code, kept, client.posts, err.getvalue()

    def test_the_hourly_run_cancels_and_keeps_the_days_message(self):
        with tempfile.TemporaryDirectory() as d:
            code, kept, posts, err = self.run_(d)
        self.assertEqual((code, kept, posts), (0, [("C0STATUS", report.DAY_KEY.split()[0])], []), err)
        self.assertIn("cancelled 7 of alice (gpu-idle)", err)

    def test_the_weekly_report_is_posted(self):
        with tempfile.TemporaryDirectory() as d:
            code, _, posts, err = self.run_(d, "--weekly", collect_week=lambda *_: [])
        self.assertEqual((code, posts), (0, [("C0STATUS", "report")]), err)

    def test_the_disk_report_names_people_past_a_level_and_tells_none(self):
        data = {"rows": True}
        row = ("h", "/home", "alice", {})
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(report.disk_report, "collect", lambda *_: data), \
                mock.patch.object(report.disk_report, "over_warn", lambda _: [row]), \
                mock.patch.object(report.disk_report, "projects_owned", lambda _: []), \
                mock.patch.object(report.disk_report, "row_key", lambda _: "alice /home warn"), \
                mock.patch.object(report.disk_report, "row_kind", lambda _: "disk-warn"), \
                mock.patch.object(report.disk_report, "render", lambda *_, **__: (("t", []), [])):  # fmt: skip
            code, kept, posts, err = self.run_(d, "--disk")
            self.assertFalse(Path(f"{d}/disk.json").exists(), "nobody told, nothing recorded")
        self.assertEqual((code, kept, posts), (0, [("C0STATUS", report.DISK_KEY.split()[0])], []), err)

    def test_what_only_tells_a_person_still_refuses(self):
        for argv in (["--ssh"], ["--alerts", "--to", "#x"], ["--io", "--to", "#x"]):
            with self.subTest(argv=argv), tempfile.TemporaryDirectory() as d:
                with self.assertRaises(SystemExit) as stop:
                    self.run_(d, *argv)
                self.assertEqual(stop.exception.code, 2)


class Recorded(StatusChannel):
    """The same cluster with the administrators' record (dm_log_channel): every notice a
    person would get is made once, at its tier, through the one dm() (which sends none
    there: tests/cluster-tools-lib/test_slack.py), and so is each cancel's. The inherited
    tests hold too: the reports are the same, and no cancel waits."""

    SETTINGS = {"cancel_after_hours": 2, "dm_log_channel": "#admins"}

    class Client(StatusChannel.Client):
        def __init__(self, *_, **__):
            super().__init__()
            self.notices = []

        def dm(self, member, text, blocks=None, *, kind, login, **_):
            self.notices.append((kind, login))
            return "", ""

    def run_(self, d, *argv, **patches):
        client = self.Client()
        out = super().run_(d, *argv, **{"client": lambda *_: client, **patches})
        self.made = client.notices
        return out

    def test_the_hourly_run_cancels_and_keeps_the_days_message(self):
        super().test_the_hourly_run_cancels_and_keeps_the_days_message()
        self.assertEqual(self.made, [("idle-cancelled", "alice")], "the cancel alone: no warning came first")

    def test_the_weekly_report_is_posted(self):
        with tempfile.TemporaryDirectory() as d:
            code, _, _, err = self.run_(d, "--weekly", collect_week=lambda *_: [])
        self.assertEqual((code, self.made), (0, []), err)

    def test_an_idle_job_before_its_cancel_is_recorded_once_an_hour(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(self.SETTINGS, cancel_after_hours=0):
            self.run_(d)
            self.assertEqual(self.made, [("idle", "alice")])
            self.run_(d)
            self.assertEqual(self.made, [], "within its repeat: not again")

    def test_the_disk_report_names_people_past_a_level_and_tells_none(self):
        row = ("h", "/home", "alice", {})
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(report.disk_report, "collect", lambda *_: {"rows": True}), \
                mock.patch.object(report.disk_report, "collect_purge", lambda *_: {"due": {}, "last": {}}), \
                mock.patch.object(report.disk_report, "over_warn", lambda _: [row]), \
                mock.patch.object(report.disk_report, "projects_owned", lambda _: []), \
                mock.patch.object(report.disk_report, "row_key", lambda _: "alice /home warn"), \
                mock.patch.object(report.disk_report, "row_kind", lambda _: "disk-warn"), \
                mock.patch.object(report.disk_report, "dm_text", lambda *_: "past its level"), \
                mock.patch.object(report.disk_report, "render", lambda *_, **__: (("t", []), [])):  # fmt: skip
            code, _, _, err = self.run_(d, "--disk")
            self.assertEqual((code, self.made), (0, [("disk", "alice")]), err)
            self.assertEqual(
                json.loads(Path(f"{d}/disk.json").read_text())["told"], {"alice /home warn": NOW}
            )
            self.run_(d, "--disk")
            self.assertEqual(self.made, [], "a warning level is said once a week")

    def test_what_only_tells_a_person_still_refuses(self):
        """It makes the notices the record keeps, so here it runs."""
        item = {"rule": "tunnel", "user": "alice", "host": "n1", "labels": {}}
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(report.person_alerts, "collect", lambda *_: [item]), \
                mock.patch.object(report.person_alerts, "key", lambda _: "tunnel n1 alice"), \
                mock.patch.object(report.person_alerts, "dm_text", lambda _: "a tunnel"):  # fmt: skip
            code, _, _, err = self.run_(d, "--alerts")
            self.assertEqual((code, self.made), (0, [("tunnel", "alice")]), err)


class IoNone(unittest.TestCase):
    """The I/O rule where nobody is told: alice's largest jobs on /home are cancelled once
    she has held it io_cancel_after_hours, added up, with no DM before or after; the
    warning hours are not read."""

    CFG = dict(test_io.IoCancel.CFG, notify_medium="none")
    CANCELS = test_io.IoCancel.CANCELS
    run_io = test_io.IoCancel.run_io
    held = test_io.IoCancel.held
    steps = test_io.IoCancel.steps

    def test_cancelled_at_the_threshold_with_no_dm(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(urllib.request, "urlopen", no_network), \
                mock.patch("sys.stderr", io.StringIO()) as err:  # fmt: skip
            posted, calls, _ = self.steps(d, 55)
            self.assertEqual((posted, calls), ([], []), "no DM and no cancel before its time")
            posted, calls, saved = self.run_io(self.held(60), d, NOW + 3600)
        self.assertEqual((posted, calls), ([], self.CANCELS), "cancelled, nobody told")
        self.assertEqual(sorted(saved["cancelled"]), ["101", "102", "103"])
        self.assertEqual(saved["told"], {}, "no notice recorded")
        self.assertIn("cancelled job 101 of alice (io-heavy)", err.getvalue())
        self.assertEqual(saved["holders"], {}, "her clock starts afresh")

    def test_first_seen_past_its_time_it_goes_at_once(self):
        """On slack the warning comes first and the cancel its lead after; with nobody to
        warn, the run that finds the time held past cancels."""
        with tempfile.TemporaryDirectory() as d, mock.patch("sys.stderr", io.StringIO()):
            posted, calls, _ = self.run_io(self.held(90), d, NOW)
        self.assertEqual((posted, calls), ([], self.CANCELS))


class IoRecorded(unittest.TestCase):
    """The I/O rule where nobody is told and the administrators keep the record: holding the
    disk is recorded, with the time the cancel comes at, then the cancel; it comes at the
    same time as with no record."""

    CFG = dict(IoNone.CFG, dm_log_channel="#admins")
    CANCELS = test_io.IoCancel.CANCELS
    run_io = test_io.IoCancel.run_io
    held = test_io.IoCancel.held

    def test_the_notice_then_the_cancel_at_its_own_time(self):
        with tempfile.TemporaryDirectory() as d, mock.patch("sys.stderr", io.StringIO()):
            posted, calls, saved = self.run_io(self.held(55), d, NOW + 3300)
            self.assertEqual((len(posted), calls), (1, []), posted)
            self.assertIn("자동 취소: 누적 1시간", str(posted))
            self.assertIsNone(next(iter(saved["holders"].values()))["warned"], "a record is no warning")
            posted, calls, _ = self.run_io(self.held(60), d, NOW + 3600)
        self.assertEqual((len(posted), calls), (1, self.CANCELS))


if __name__ == "__main__":
    unittest.main()
