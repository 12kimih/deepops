"""roles/alertmanager's alertmanager.yml: one Slack message per kind of alert, and the
Slack bot's transport when it is on.

Grouped by alertname and host, one fleet-wide event (a reboot of every node) posted a
message per host. Through the webhook a resolved alert can only be a second message;
through the bot (slack_bot_token) Alertmanager 0.35 edits the first one and threads
the rest. The rendered file is checked here; tests/monitoring-smoke runs amtool on it.
"""

import re
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import condition, load, render, role_variables, same_name  # noqa: E402

TEMPLATE = (ROOT / "roles/alertmanager/templates/alertmanager.yml.j2").read_text()


def config(**overrides):
    """The rendered configuration; the cluster tells people (cluster_notices_made,
    roles/deploy_defaults vars) unless OVERRIDES say otherwise."""
    values = {**role_variables("alertmanager"), "ansible_managed": "", "grafana_root_url": "",
              "cluster_notices_made": True, **overrides}  # fmt: skip
    return yaml.safe_load(render(TEMPLATE, values))


def task(name, path="roles/alertmanager/tasks/present.yml"):
    """The task NAME of the role's PATH."""
    return next(t for t in load(path) if same_name(t.get("name"), name))


def slack(cfg):
    return {r["name"]: r.get("slack_configs") for r in cfg["receivers"] if r["name"].startswith("slack")}


class Grouping(unittest.TestCase):
    def test_one_message_per_kind_of_alert(self):
        self.assertEqual(config()["route"]["group_by"], ["alertname"])


class Repeat(unittest.TestCase):
    def test_an_unresolved_alert_is_said_again_once_a_day_whatever_its_severity(self):
        """2026-12-01: HostDown said again with @sysadmin every 65 minutes all night (the
        critical route's 1h); the administrators act on the first notice, and a change is
        said at once (group_interval). One reminder interval, slack_alert_repeat_hours,
        once a day; only the heartbeat repeats by the minute."""
        cfg = config()
        self.assertEqual(cfg["route"]["repeat_interval"], "24h")
        self.assertEqual(config(slack_alert_repeat_hours=48)["route"]["repeat_interval"], "48h")
        slack_routes = [r for r in cfg["route"]["routes"] if r["receiver"].startswith("slack")]
        self.assertTrue(slack_routes)
        for r in slack_routes:
            if r is deadline_route(cfg) or r is backlog_route(cfg):
                continue
            self.assertNotIn("repeat_interval", r, "no route of its own interval but the deadlines'")
        self.assertEqual(role_variables("slack_defaults")["slack_alert_repeat_hours"], 24)


def backlog_route(cfg):
    (route,) = [r for r in cfg["route"]["routes"] if 'class="backlog"' in r.get("matchers", [])]
    return route


def deadline_route(cfg):
    (route,) = [r for r in cfg["route"]["routes"] if 'class="deadline"' in r.get("matchers", [])]
    return route


def stage_seconds():
    """Each stage's upper bound in seconds, from rules/deadlines.yml's stage rule."""
    rules = yaml.safe_load((ROOT / "roles/prometheus/files/rules/deadlines.yml").read_text())
    (expr,) = [
        r["expr"]
        for g in rules["groups"]
        for r in g["rules"]
        if r.get("record") == "deadline:remaining_seconds:stage"
    ]
    return sorted({int(n) * 86400 for n in re.findall(r"<= (\d+) \* 86400", expr)})


class WhoCanAct(unittest.TestCase):
    """An alert reaches only whoever can act on it, by its class label."""

    def test_a_persons_own_state_reaches_no_one(self):
        """They are told by DM and on the status cards (cluster_tools.notices)."""
        cfg = config(alertmanager_slack_bot=True, slack_bot_token="xoxb-example")
        (route,) = [r for r in cfg["route"]["routes"] if 'class="user"' in r.get("matchers", [])]
        self.assertEqual(route["receiver"], "none")
        (none,) = [r for r in cfg["receivers"] if r["name"] == "none"]
        self.assertEqual(set(none), {"name"}, "nothing sent")
        names = [r.get("matchers") for r in cfg["route"]["routes"]]
        self.assertLess(
            names.index(route["matchers"]), names.index(['severity="critical"']), "before the pager"
        )

    def test_with_no_notice_made_a_persons_own_state_reaches_the_administrators(self):
        """Where no DM goes and no record of it is kept, the alert falls through to the
        administrators' routes rather than to no one."""
        for told in (False, "False"):
            cfg = config(
                alertmanager_slack_bot=True, slack_bot_token="xoxb-example", cluster_notices_made=told
            )
            self.assertFalse([r for r in cfg["route"]["routes"] if 'class="user"' in r.get("matchers", [])])
            self.assertTrue(cfg["route"]["receiver"].startswith("slack"), cfg["route"]["receiver"])

    def test_a_deadline_is_said_once_per_stage_and_daily_once_past(self):
        cfg = config()
        route = deadline_route(cfg)
        self.assertIn('stage!="expired"', route["matchers"], "an expired deadline is an outage: daily")
        stages = stage_seconds()
        self.assertEqual(stages, [86400, 7 * 86400, 14 * 86400, 30 * 86400])
        longest = max(b - a for a, b in zip([0, *stages], stages))
        self.assertGreater(int(route["repeat_interval"][:-1]) * 3600, longest, "no reminder within a stage")
        self.assertEqual([r["receiver"] for r in route["routes"]], ["slack-critical"])
        self.assertEqual(route["routes"][0]["matchers"], ['severity="critical"'])

    def test_a_backlog_is_said_when_it_begins_then_with_the_daily_reminder(self):
        """2026-12-05: a change across the roles left every component behind on every
        host, and the message of what was not deployed grew at each one's third day: a
        notice a commit. Work waiting for a run is said when it begins, then at most
        twice a day with what joined or left. Its reminder is the day's: Alertmanager
        repeats on the first round after repeat_interval has passed, and an interval
        equal to the round's misses it by the time the notice took (the heartbeat's
        1m/1m landed every second minute), so it is an hour short of the day and lands
        on the second round."""
        for hours in (24, 48):
            cfg = config(slack_alert_repeat_hours=hours)
            route = backlog_route(cfg)
            self.assertEqual(route["receiver"], "slack")
            self.assertNotIn("group_wait", route, "the first notice is not held back")
            round_, repeat = int(route["group_interval"][:-1]), int(route["repeat_interval"][:-1])
            self.assertEqual(round_ * 2, hours, "two rounds a reminder")
            self.assertLess(round_, repeat, "no reminder on the first round")
            self.assertLess(
                repeat, 2 * round_, "the second round is past the interval: the reminder is daily"
            )

    def test_every_class_is_one_routed(self):
        allowed = {"user", "deadline", "backlog"}
        rules = ROOT / "roles/prometheus/files/rules"
        found = {
            (r["alert"], r["labels"]["class"])
            for path in sorted(rules.glob("*.yml"))
            for g in yaml.safe_load(path.read_text())["groups"]
            for r in g["rules"]
            if "alert" in r and "class" in r.get("labels", {})
        }
        self.assertEqual({c for _, c in found} - allowed, set())
        self.assertIn(("TlsCertificateExpiring", "deadline"), found)
        self.assertIn(("DiskQuotaOverWarnLevel", "user"), found)
        self.assertIn(("ComponentNotDeployed", "backlog"), found)
        self.assertIn(("ComponentNeverDeployed", "backlog"), found)
        self.assertIn(("ComponentVersionNotPinned", "backlog"), found)
        self.assertIn(("HostHandChanges", "backlog"), found)


class Inhibition(unittest.TestCase):
    def test_a_cause_silences_its_symptoms(self):
        rules = {
            (tuple(r["source_matchers"]), tuple(r["target_matchers"])): r["equal"]
            for r in config()["inhibit_rules"]
        }
        self.assertEqual(
            rules[(('alertname="NfsClientStalled"',), ('alertname=~"NfsClientSlow|NfsServerSlow"',))],
            ["mountpoint"],
        )
        self.assertEqual(
            rules[
                (
                    ('alertname="HostDiskFull"',),
                    ('alertname=~"HostDiskAlmostFull|HostDiskFillingUp|NfsExportFilling"',),
                )
            ],
            ["host", "mountpoint"],
        )
        self.assertEqual(
            rules[
                (
                    ('alertname="SharedFilesystemFull"',),
                    ('alertname=~"SharedFilesystemAlmostFull|SharedFilesystemFillingUp"',),
                )
            ],
            ["device", "mountpoint"],
            "a shared filesystem has no host label",
        )


class Transport(unittest.TestCase):
    def test_webhook(self):
        cfg = config(alertmanager_slack_api_url="https://hooks.slack.example/x")
        self.assertEqual(cfg["global"]["slack_api_url"], "https://hooks.slack.example/x")
        self.assertNotIn("slack_app_token", cfg["global"])
        for name, configs in slack(cfg).items():
            with self.subTest(receiver=name):
                self.assertNotIn("update_message", configs[0])

    def test_the_bot_edits_its_message_and_threads_the_rest(self):
        """The message turns green once resolved; the first notice the
        edit replaces, this role keeps in the thread (cluster_tools.alert_notices)."""
        cfg = config(alertmanager_slack_bot=True, slack_bot_token="xoxb-example",
                     alertmanager_slack_api_url="https://hooks.slack.example/x")  # fmt: skip
        self.assertEqual(cfg["global"]["slack_app_token"], "xoxb-example")
        self.assertEqual(cfg["global"]["slack_app_url"], "https://slack.com/api/chat.postMessage")
        self.assertNotIn("slack_api_url", cfg["global"], "one transport, not both")
        for name, configs in slack(cfg).items():
            with self.subTest(receiver=name):
                self.assertTrue(configs[0]["update_message"])
                self.assertTrue(configs[0]["post_updates_to_thread"])
                self.assertTrue(configs[0]["send_resolved"])

    def test_the_bot_keeps_each_first_notice_before_the_first_edit(self):
        """Alertmanager edits a group's message no sooner than its route's group_interval;
        the role copies the first notice into the thread before (cluster_tools.alert_notices,
        every EVERY seconds): two of its rounds fit in every route that posts to Slack."""
        sys.path[:0] = [str(ROOT / "roles/cluster_tools_lib/files")]
        from cluster_tools import alert_notices

        cfg = config(alertmanager_slack_bot=True, slack_bot_token="xoxb-example")
        root, receivers = cfg["route"], set(slack(cfg))
        unit = {"s": 1, "m": 60, "h": 3600}
        intervals = [
            int(r.get("group_interval", root["group_interval"])[:-1])
            * unit[r.get("group_interval", root["group_interval"])[-1]]
            for r in [root, *root.get("routes", [])]
            if r["receiver"] in receivers
        ]
        self.assertEqual(
            len(intervals), 4, "the default, the deadlines', the backlog's and the critical route"
        )
        self.assertLessEqual(2 * alert_notices.EVERY, min(intervals))

    def test_neither_leaves_slack_out_and_a_deploy_says_so(self):
        """Without a transport the receivers carry no Slack and every alert goes nowhere,
        which a deploy warns of every time, never silently (the review of 2026-12-10)."""
        self.assertEqual(set(slack(config()).values()), {None})
        warn = task("Warn that alerts go nowhere")
        self.assertIn("msg", warn["warn"])
        for bot, url, warned in (
            (False, "", True),
            (True, "", False),
            (False, "https://hooks.example/x", False),
        ):
            with self.subTest(bot=bot, url=url):
                self.assertEqual(
                    condition(
                        warn["when"], {"alertmanager_slack_bot": bot, "alertmanager_slack_api_url": url}
                    ),
                    warned,
                )

    def test_a_deploy_says_when_the_alert_channel_is_a_name(self):
        """By ID a renamed channel breaks nothing (roles/slack_defaults); a #name, the
        default one derived from slack_channels.admin too, is warned of."""
        warn = task("Warn that the alert channel is given by name")
        for channel, bot, url, warned in (
            ("#alerts", True, "", True),
            ("#alerts", False, "https://hooks.example/x", True),
            ("#alerts", False, "", False),  # nowhere to post: the other warning says so
            ("C0123ABCD", True, "", False),
        ):
            values = {
                "slack_alert_channel": channel,
                "alertmanager_slack_bot": bot,
                "alertmanager_slack_api_url": url,
            }
            with self.subTest(**values):
                self.assertEqual(condition(warn["when"], values), warned)

    def test_a_deploy_says_when_no_heartbeat_watches(self):
        """The heartbeat is all that tells of a dead monitoring host or a Slack that
        refuses the notices (the Watchdog rule): a deploy without one warns."""
        warn = task("Warn that nothing outside watches the alerts")
        none = {
            "alertmanager_heartbeat_url": "",
            "_alertmanager_heartbeat_by_api": False,
            "ansible_check_mode": False,
        }
        self.assertTrue(condition(warn["when"], none))
        self.assertFalse(
            condition(warn["when"], {**none, "alertmanager_heartbeat_url": "https://hc.example/ping/x"})
        )
        # A preview where the API would make the check has no URL yet, and no reason to warn.
        self.assertFalse(
            condition(
                warn["when"], {**none, "_alertmanager_heartbeat_by_api": True, "ansible_check_mode": True}
            )
        )
        (heartbeat,) = [r for r in config()["receivers"] if r["name"] == "heartbeat"]
        self.assertEqual(set(heartbeat), {"name"}, "routed, and sent nowhere")

    def test_the_bot_needs_its_token(self):
        check = next(
            t for t in load("roles/alertmanager/tasks/present.yml")
            if same_name(t.get("name"), "Check that alerts through the Slack bot have its token")
        )  # fmt: skip
        self.assertFalse(
            condition(check["assert"]["that"], {"alertmanager_slack_bot": True, "slack_bot_token": ""})
        )
        self.assertTrue(
            condition(check["assert"]["that"], {"alertmanager_slack_bot": True, "slack_bot_token": "x"})
        )
        self.assertTrue(
            condition(check["assert"]["that"], {"alertmanager_slack_bot": False, "slack_bot_token": ""})
        )


class FirstNotices(unittest.TestCase):
    """The first notice of each group, which Alertmanager edits away through the bot, is
    kept by this role beside Alertmanager (tasks/notices.yml), with the bot token alone:
    run only inside the cluster bot, a cluster without the bot lost every first notice
    (the review of 2026-12-10)."""

    NOTICES = "roles/alertmanager/tasks/notices.yml"

    def test_it_runs_exactly_while_the_alerts_go_through_the_bot(self):
        run = task("Keep the first notices while the alerts go through the bot, else stop", self.NOTICES)
        for bot in (True, False):
            with self.subTest(bot=bot):
                values = {"alertmanager_slack_bot": bot}
                self.assertEqual(render(run["systemd_unit"]["enabled"], values), bot)
                self.assertEqual(
                    render(run["systemd_unit"]["state"], values), "started" if bot else "stopped"
                )
        self.assertIn(
            {"name": "Keep each alert group's first notice", "include_tasks": "notices.yml"},
            load("roles/alertmanager/tasks/present.yml"),
        )

    def test_the_token_is_roots_alone_and_the_config_its_tools(self):
        token = task("Write the bot token for the alert notices", self.NOTICES)
        self.assertEqual((token["copy"]["owner"], token["copy"]["mode"]), ("root", "0600"))
        self.assertTrue(token["no_log"])
        sys.path[:0] = [str(ROOT / "roles/cluster_tools_lib/files")]
        from cluster_tools import alert_notices

        written = yaml.safe_load((ROOT / "roles/alertmanager/vars/main.yml").read_text())[
            "_alert_notices_cfg"
        ]
        self.assertEqual(set(written), set(alert_notices.CONFIG_KEYS))
        cfg = task("Write the alert notices configuration", self.NOTICES)["copy"]
        self.assertIn("cluster_tools.alert_notices %s", cfg["validate"])

    def test_a_new_package_restarts_it(self):
        unit = (ROOT / "roles/alertmanager/templates/alert-notices.service.j2").read_text()
        self.assertIn("X-Imports-Cluster-Tools=yes", unit)
        self.assertIn("RestartPreventExitStatus=2", unit, "a config it cannot use is not retried")

    def test_the_cluster_bot_no_longer_copies_them(self):
        """One keeper: two would race to copy the same notice."""
        app = (ROOT / "roles/cluster_bot/files/cluster_bot/app.py").read_text()
        self.assertNotIn("alert notices", app, "no round of its own")
        self.assertNotIn("alert_notices", app)
        self.assertFalse((ROOT / "roles/cluster_bot/files/cluster_bot/alerts.py").exists())


class Retention(unittest.TestCase):
    """--data.retention bounds every notification log entry: a route repeating after
    longer than it repeats when the entry expires instead (configuration.md). Under the
    default 120h every deadline stage was said again every five days."""

    def setUp(self):
        sys.path.insert(0, str(ROOT / "tests" / "lib"))
        import in_tree

        self.filters = in_tree.load("plugins/filter/alertmanager.py")

    def test_the_retention_outlasts_every_route_of_the_rendered_config(self):
        for hours in (24, 48, 2000):
            with self.subTest(slack_alert_repeat_hours=hours):
                values = {**role_variables("alertmanager"), "slack_alert_repeat_hours": hours}
                text = render(TEMPLATE, {**values, "ansible_managed": "", "grafana_root_url": ""})
                retention = int(render(values["alertmanager_data_retention_hours"], values)) * 3600
                repeats = self.filters.alertmanager_repeat_seconds(text)
                self.assertGreater(retention, max(repeats))
                self.assertIn(30, repeats, "the heartbeat's own interval is read")

    def test_alertmanager_runs_with_it(self):
        run = next(
            t
            for t in load("roles/alertmanager/tasks/present.yml")
            if same_name(t.get("name"), "Run Alertmanager")
        )
        values = {
            **role_variables("alertmanager"),
            "alertmanager_web_password": "",
            "alertmanager_clustered": False,
        }
        args = render(run["vars"]["container_service"]["args"], values)
        self.assertIn(
            f"--data.retention={render(values['alertmanager_data_retention_hours'], values)}h", args
        )
        self.assertNotIn("--web.config.file=/etc/alertmanager/web.yml", args)
        values["alertmanager_web_password"] = "x"
        self.assertIn(
            "--web.config.file=/etc/alertmanager/web.yml",
            render(run["vars"]["container_service"]["args"], values),
        )

    def test_the_role_refuses_a_route_that_reaches_the_retention(self):
        check = next(
            t for t in load("roles/alertmanager/tasks/present.yml")
            if same_name(t.get("name"), "Check the notification log outlasts every reminder interval")
        )  # fmt: skip
        that = check["assert"]["that"]
        self.assertTrue(
            condition(
                that,
                {"alertmanager_data_retention_hours": "2880", "_alertmanager_repeats": [30, 86400, 5184000]},
            )
        )
        self.assertFalse(
            condition(
                that,
                {"alertmanager_data_retention_hours": "120", "_alertmanager_repeats": [30, 86400, 5184000]},
            )
        )

    def test_a_route_inherits_its_parents_interval(self):
        text = "route: {receiver: a, routes: [{receiver: b}, {receiver: c, repeat_interval: 2h, routes: [{receiver: d}]}]}"
        self.assertEqual(self.filters.alertmanager_repeat_seconds(text), [14400, 14400, 7200, 7200])


if __name__ == "__main__":
    unittest.main()
