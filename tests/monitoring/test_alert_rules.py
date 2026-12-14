"""Run the alert rule unit tests (alert-rules*.test.yml) with promtool."""

import functools
import re
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

import promtool_runner

sys.path.insert(0, str(promtool_runner.ROOT / "tests" / "lib"))
import in_tree  # noqa: E402

# A Prometheus duration (1d12h, 90m) in seconds: the filter's one reading of it.
seconds = in_tree.load("plugins/filter/alertmanager.py", "alertmanager_filter").duration

HERE = Path(__file__).resolve().parent
# One file per evaluation interval: promtool evaluates every rule at the file's
# interval over each case's whole span.
CASE_FILES = sorted(p.name for p in HERE.glob("alert-rules*.test.yml"))
RULES = promtool_runner.ROOT / "roles/prometheus/files/rules"
# promtool evaluates every rule once a step (the file's evaluation_interval) from 0 to
# a case's last eval_time, so a case costs its span in steps. A day at a minute is 1440.
MAX_STEPS = 1500
# How long an alert keeps firing after its condition last held (keep_firing_for), the
# same on every alert: a missed scrape (a node_exporter timing out while an NFS server
# stalled, 2026-12-02 14:45-15:00) made the alerts on that host's series resolve and
# fire again, each time a new Slack message. Rule files are installed as written and
# read as written by promtool, the smoke test and the dashboards' checks, so the value
# is in each alert; this is the one it must be. Watchdog is the heartbeat. It is the
# time a person's state must be gone before it counts as cleared (cluster_tools.notices
# CLEARED, owner 2026-12-14), read from there: one figure in one place.
sys.path.insert(0, str(promtool_runner.ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import notices  # noqa: E402

KEEP_FIRING_FOR = f"{notices.CLEARED // 60}m"
KEEP_FIRING_EXEMPT = {
    "Watchdog": "the heartbeat, its absence is the alert: held, it would hide a Slack failure"
}
# A symptom of one lasting cause fires and resolves once an episode, hours apart, and
# Alertmanager has no quiet time after a resolve: each episode was a new message. Such
# an alert keeps firing longer, so a run of episodes is one message; its resolved
# notice comes that much after the last one. alert: (hold, why).
KEEP_FIRING_EPISODE = {
    "NfsClientStalled": ("6h", "stalls of one cause come hours apart; each called the administrators"),
}


def all_groups():
    """Every rule group Prometheus loads: the files installed as written and the ones
    rendered per measured mount (promtool_runner.render_rules)."""
    with tempfile.TemporaryDirectory() as tmp:
        paths = sorted(RULES.glob("*.yml")) + promtool_runner.render_rules(tmp)
        return [g for path in paths for g in yaml.safe_load(path.read_text())["groups"]]


def eval_order():
    """Every group, those that only record first. Without group_eval_order promtool
    evaluates the groups in random order, and at an hourly evaluation_interval a rule
    reading another group's recorded series sees this step's sample or, past the 5m
    lookback, none. Prometheus itself evaluates each group every minute or less, so
    there the series is always fresh; the order matters to the tests only."""
    groups = all_groups()
    records = [g["name"] for g in groups if all("record" in r for r in g["rules"])]
    return records + [g["name"] for g in groups if g["name"] not in records]


# The cases are dealt into SHARDS runs of promtool, each about as long: one run evaluated
# every case in turn, six minutes on one CPU, the full check's longest step (2026-12-13).
SHARDS = 6


def cost(case, step):
    """What promtool spends on CASE: every rule once a step to its last eval_time."""
    checks = case.get("alert_rule_test", []) + case.get("promql_expr_test", [])
    return max((seconds(c["eval_time"]) for c in checks), default=0) / step + 1


@functools.cache
def shards():
    """[{case file: [case]}] * SHARDS: the cases of every file, the costliest first, each to
    the shard that costs least so far."""
    dealt, load = [{} for _ in range(SHARDS)], [0.0] * SHARDS
    every = []
    for name in CASE_FILES:
        case_file = yaml.safe_load((HERE / name).read_text())
        step = seconds(case_file["evaluation_interval"])
        every += [(cost(c, step), name, n, c) for n, c in enumerate(case_file["tests"])]
    for spend, name, _, case in sorted(every, key=lambda e: (-e[0], e[1], e[2])):
        least = load.index(min(load))
        dealt[least].setdefault(name, []).append(case)
        load[least] += spend
    return dealt


class AlertRuleTests(unittest.TestCase):
    def promtool(self, shard):
        """promtool on the cases of SHARD (shards())."""
        order = eval_order()
        with tempfile.TemporaryDirectory() as tmp:
            # The rules rendered per measured mount, for the cases' one mount.
            rendered = [str(p) for p in promtool_runner.render_rules(Path(tmp, "rendered"))]
            names = []
            for name, cases in shards()[shard].items():
                case = yaml.safe_load((HERE / name).read_text())
                case["tests"] = cases
                case["rule_files"] = [str((HERE / f).resolve()) for f in case["rule_files"]] + rendered
                case["group_eval_order"] = order
                Path(tmp, name).write_text(yaml.safe_dump(case, sort_keys=False))
                names.append(name)
            result = promtool_runner.run(["test", "rules", *names], cwd=tmp, mounts=[RULES])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    # One method a shard, which scripts/check.sh runs as a step of its own (the suite is
    # .slow): the shards side by side take a sixth of the one run's six minutes.
    def test_alert_rules_0(self):
        self.promtool(0)

    def test_alert_rules_1(self):
        self.promtool(1)

    def test_alert_rules_2(self):
        self.promtool(2)

    def test_alert_rules_3(self):
        self.promtool(3)

    def test_alert_rules_4(self):
        self.promtool(4)

    def test_alert_rules_5(self):
        self.promtool(5)

    def test_the_shards_hold_every_case_once(self):
        dealt = [(name, c["name"]) for shard in shards() for name, cases in shard.items() for c in cases]
        every = [
            (name, c["name"])
            for name in CASE_FILES
            for c in yaml.safe_load((HERE / name).read_text())["tests"]
        ]
        self.assertEqual(sorted(dealt), sorted(every))
        self.assertEqual(
            len(shards()), len([m for m in dir(self) if re.fullmatch(r"test_alert_rules_[0-9]+", m)])
        )

    def test_every_alert_keeps_firing_over_a_gap(self):
        missing = []
        for path in sorted(RULES.glob("*.yml")):
            for group in yaml.safe_load(path.read_text())["groups"]:
                for rule in group["rules"]:
                    if "alert" in rule and rule["alert"] not in KEEP_FIRING_EXEMPT:
                        want = KEEP_FIRING_EPISODE.get(rule["alert"], (KEEP_FIRING_FOR,))[0]
                        if rule.get("keep_firing_for") != want:
                            missing.append(f"{path.name}: {rule['alert']}: {rule.get('keep_firing_for')}")
                    elif "keep_firing_for" in rule:
                        missing.append(
                            f"{path.name}: {rule.get('alert') or rule.get('record')}: not to have it"
                        )
        self.assertEqual(
            missing,
            [],
            f"keep_firing_for: {KEEP_FIRING_FOR} on every alert but {sorted(KEEP_FIRING_EXEMPT)}, "
            f"and the longer hold of each in {sorted(KEEP_FIRING_EPISODE)}",
        )

    def test_a_longer_hold_is_an_alerts_and_says_why(self):
        names = {r["alert"] for g in all_groups() for r in g["rules"] if "alert" in r}
        self.assertEqual(sorted(set(KEEP_FIRING_EPISODE) - names), [], "no such alert")
        self.assertEqual(sorted(set(KEEP_FIRING_EPISODE) & set(KEEP_FIRING_EXEMPT)), [])
        for name, (hold, why) in KEEP_FIRING_EPISODE.items():
            with self.subTest(alert=name):
                self.assertGreater(
                    seconds(hold), seconds(KEEP_FIRING_FOR), "a hold no longer than the default"
                )
                self.assertTrue(why.strip(), "why this alert holds longer")

    def test_recorded_series_are_fresh_where_read(self):
        # Each recording group comes before the groups that read it, with every group
        # named (an unnamed group sorts beside the first named one, in random order).
        order = eval_order()
        groups = all_groups()
        self.assertEqual(sorted(order), sorted(g["name"] for g in groups))
        self.assertEqual(len(order), len(set(order)), "group names must be unique across rule files")
        self.assertLess(order.index("components"), order.index("os-updates"))

    def test_every_case_fits_its_files_step(self):
        """2026-11-26: two cases of daily samples spanning 10 and 40 days sat in the
        minute file, 72,000 of its 76,834 steps, and the test took nine minutes. A case
        spanning days belongs in the file that evaluates hourly."""
        for name in CASE_FILES:
            case_file = yaml.safe_load((HERE / name).read_text())
            step = seconds(case_file["evaluation_interval"])
            for case in case_file["tests"]:
                checks = case.get("alert_rule_test", []) + case.get("promql_expr_test", [])
                steps = max((seconds(c["eval_time"]) for c in checks), default=0) / step
                with self.subTest(file=name, case=case["name"]):
                    self.assertLessEqual(steps, MAX_STEPS, "a span of days goes in alert-rules-long.test.yml")

    def test_every_alert_has_a_firing_case(self):
        alerts = {
            rule["alert"]
            for path in sorted(RULES.glob("*.yml"))
            for group in yaml.safe_load(path.read_text())["groups"]
            for rule in group["rules"]
            if "alert" in rule
        }
        cases = [case for name in CASE_FILES for case in yaml.safe_load((HERE / name).read_text())["tests"]]
        tested = {
            check["alertname"]
            for case in cases
            for check in case.get("alert_rule_test", [])
            if check.get("exp_alerts")
        }
        self.assertEqual(sorted(alerts - tested), [], "alert rules without a firing test case")

    def test_power_policy_waits_span_several_runs(self):
        # The rules are static; the timer runs every power_policy_interval. A wait under
        # a few runs would page between two runs that set a switched setting back.
        def timer_seconds(span):  # a systemd time span, the timer's interval
            number, unit = re.fullmatch(r"(\d+)\s*(s|min|m|h)?", str(span)).groups()
            return int(number) * {"h": 3600, "min": 60, "m": 60}.get(unit, 1)

        interval = timer_seconds(
            yaml.safe_load((promtool_runner.ROOT / "roles/power_policy/defaults/main.yml").read_text())[
                "power_policy_interval"
            ]
        )
        rules = {
            r["alert"]: r
            for g in yaml.safe_load((RULES / "power-policy.yml").read_text())["groups"]
            for r in g["rules"]
        }
        self.assertGreaterEqual(seconds(rules["PowerPolicyKeepsBeingReset"]["for"]), 3 * interval)
        stale = int(re.search(r"> (\d+)", rules["PowerPolicyStale"]["expr"]).group(1))
        self.assertGreaterEqual(stale, 3 * interval)

    def test_every_alert_says_what_to_do(self):
        # A summary says what happened; whoever is paged needs the next step too (which
        # unit, which command, on which host). Watchdog only feeds the dead man's switch.
        bare = [
            f"{path.name}: {rule['alert']}"
            for path in sorted(RULES.glob("*.yml"))
            for group in yaml.safe_load(path.read_text())["groups"]
            for rule in group["rules"]
            if "alert" in rule
            and rule["alert"] != "Watchdog"
            and not (rule.get("annotations") or {}).get("description")
        ]
        self.assertEqual(bare, [], "give each alert a description: what to run, where")

    def test_no_annotation_holds_markdown_slack_would_show_raw(self):
        """Owner 2026-12-05: every message reads in Slack as it was meant. An alert's
        notice is mrkdwn (roles/alertmanager slack.tmpl): its summary goes between stars
        (bold) or tildes (struck), so it holds neither and no line break, which would
        end the style; and no annotation holds Markdown mrkdwn draws nothing of (two
        stars, a [text](link), a heading, a table)."""
        raw = re.compile(r"\*\*|\]\(|^#{1,6} |^[ \t]*\|.*\|[ \t]*$|\|[ \t]*:?-{3,}", re.M)
        found = []
        for path in sorted(RULES.glob("*.yml")):
            for group in yaml.safe_load(path.read_text())["groups"]:
                for rule in group["rules"]:
                    notes = rule.get("annotations") or {}
                    for name in ("summary", "description", "evidence"):
                        if raw.search(notes.get(name, "")):
                            found.append(
                                f"{path.name}: {rule['alert']}: {name} holds Markdown mrkdwn shows raw"
                            )
                    if re.search(r"[*~\n]", notes.get("summary", "").strip()):
                        found.append(
                            f"{path.name}: {rule['alert']}: a star, a tilde or a line break in the summary"
                        )
        self.assertEqual(found, [])

    def test_no_two_alerts_watch_the_same_condition(self):
        # Two sessions once each added "the hosts run different kernels": every mismatch
        # then paged twice. An alert is its metrics (with their selectors), its thresholds
        # and its severity; two alerts sharing all three are one condition.
        functions = {"by", "on", "and", "or", "unless", "without", "ignoring", "group_left", "group_right",
                     "offset", "bool", "time", "vector", "scalar", "inf", "nan", "count", "sum", "max", "min",
                     "avg", "rate", "increase", "changes", "label_replace", "abs", "absent", "query"}  # fmt: skip
        seen = {}
        for path in sorted(RULES.glob("*.yml")):
            for group in yaml.safe_load(path.read_text())["groups"]:
                for rule in group["rules"]:
                    if "alert" not in rule:
                        continue
                    expr = re.sub(r"\[[^]]*\]|\s+", "", rule["expr"])  # windows and spacing aside
                    # each metric with its selector: two label filters are two conditions
                    metrics = {
                        m.group(0)
                        for m in re.finditer(r"([A-Za-z_:][A-Za-z0-9_:]*)(\{[^}]*\})?", expr)
                        if m.group(1) not in functions
                        and not m.group(1).startswith("__")
                        and not expr[m.end() :].startswith("(")
                    }
                    numbers = re.findall(r"(?<![\w.])\d+(?:\.\d+)?(?![\w.])", re.sub(r"\{[^}]*\}", "", expr))
                    severity = rule.get("labels", {}).get("severity")
                    key = (frozenset(metrics), tuple(sorted(numbers)), severity)
                    seen.setdefault(key, []).append(f"{path.name}:{rule['alert']}")
        self.assertEqual([names for names in seen.values() if len(names) > 1], [])


class Watchdog(unittest.TestCase):
    """The heartbeat stops while Slack refuses the notices (the review of 2026-12-10):
    AlertmanagerNotificationsFailing goes through the receiver that fails, so only the
    external check can say it. The metric and its labels are Alertmanager 0.35's
    (notify/metrics.go: notifications_failed_total, labels integration and reason, made
    at 0 for each integration it knows); promtool runs the case in alert-rules.test.yml."""

    def test_the_heartbeat_stops_on_a_slack_failure(self):
        (rule,) = [r for g in all_groups() for r in g["rules"] if r.get("alert") == "Watchdog"]
        self.assertEqual(
            rule["expr"],
            'vector(1) unless on () (increase(alertmanager_notifications_failed_total{integration="slack"}[15m]) > 0)',
        )
        self.assertNotIn("keep_firing_for", rule, "held, the heartbeat would ping on through a failure")
        self.assertNotIn("for", rule)

    def test_the_failing_alert_reads_the_same_counter(self):
        (rule,) = [
            r
            for g in all_groups()
            for r in g["rules"]
            if r.get("alert") == "AlertmanagerNotificationsFailing"
        ]
        self.assertIn("alertmanager_notifications_failed_total", rule["expr"])


if __name__ == "__main__":
    unittest.main()
