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
import yaml_load  # noqa: E402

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
# CLEARED), read from there: one figure in one place.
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
    "GpuSlowdown": ("6h", "a card with a poor heatsink slows with each heavy job, an hour apart"),
    "HostMemoryOutsideJobsHigh": ("6h", "what fills the reserve comes and goes within the hour"),
}


def rule_files(directory):
    """{path: its groups} of every rule file Prometheus loads: the files installed as
    written and the ones rendered per measured mount into DIRECTORY
    (promtool_runner.render_rules)."""
    paths = sorted(RULES.glob("*.yml")) + promtool_runner.render_rules(directory)
    return {path: yaml_load.load(path.read_text())["groups"] for path in paths}


def all_groups():
    """Every rule group Prometheus loads."""
    with tempfile.TemporaryDirectory() as tmp:
        return [g for groups in rule_files(tmp).values() for g in groups]


def eval_order():
    """Every group, those that only record first. Without group_eval_order promtool
    evaluates the groups in random order, and at an hourly evaluation_interval a rule
    reading another group's recorded series sees this step's sample or, past the 5m
    lookback, none. Prometheus itself evaluates each group every minute or less, so
    there the series is always fresh; the order matters to the tests only."""
    groups = all_groups()
    records = [g["name"] for g in groups if all("record" in r for r in g["rules"])]
    return records + [g["name"] for g in groups if g["name"] not in records]


# A case runs against the rule files it reads, not all of them: promtool evaluates every
# rule it is given once a step, so one run of every case against every file evaluated
# ten times the rules the cases read, six minutes on one CPU (2026-12-13). What a file
# or a case reads: a series a rule records (by its name, or a __name__ matcher), and an
# alert's ALERTS series (by its alertname, every alert's without one).
NAME = re.compile(r"[a-zA-Z_:][a-zA-Z0-9_:]*")
NAME_MATCHER = re.compile(r"""__name__\s*(=~|!~|!=|=)\s*["'`]([^"'`]*)["'`]""")
ALERTS_READ = re.compile(r"""\bALERTS(?:_FOR_STATE)?\b(?:\s*\{[^}]*?\balertname\s*=\s*["'`](\w+)["'`])?""")


def text(node):
    """Every string of NODE (parsed YAML), one a line: its expressions, labels and
    annotations as Prometheus reads them, unescaped."""
    if isinstance(node, dict):
        return "\n".join(text(v) for v in node.values())
    if isinstance(node, list):
        return "\n".join(text(v) for v in node)
    return str(node)


def readers(files):
    """{file name: the file names whose series it reads}, and the reader of a text: what
    the files of FILES ({path: groups}) record and alert, read wherever named in a rule."""
    records, alerts = {}, {}
    for path, groups in files.items():
        for rule in (r for g in groups for r in g["rules"]):
            if "record" in rule:
                records.setdefault(rule["record"], set()).add(path.name)
            if "alert" in rule:
                alerts.setdefault(rule["alert"], set()).add(path.name)

    def read(text):
        found = set()
        for name in set(NAME.findall(text)) & set(records):
            found |= records[name]
        for op, value in NAME_MATCHER.findall(text):
            if op in ("!=", "!~"):
                found |= {f for made in records.values() for f in made}
            for name in records:
                if re.fullmatch(value, name) if op == "=~" else name == value:
                    found |= records[name]
        for alertname in ALERTS_READ.findall(text):
            found |= alerts.get(alertname, set()) if alertname else {f for a in alerts.values() for f in a}
        return found

    reads = {path.name: read(text(groups)) - {path.name} for path, groups in files.items()}
    return reads, read, alerts


def needed(case, reads, read, alerts):
    """The rule file names CASE reads: those of the alerts it checks and the series its
    expressions read, with every file those read in turn."""
    todo = set()
    for check in case.get("alert_rule_test", []):
        todo |= alerts.get(check["alertname"], set())
    for check in case.get("promql_expr_test", []):
        todo |= read(check["expr"])
    found = set()
    while todo:
        name = todo.pop()
        if name not in found:
            found.add(name)
            todo |= reads[name]
    return found


@functools.cache
def case_files():
    """{case file name: its parsed content}, read once; nobody changes it."""
    return {name: yaml_load.load((HERE / name).read_text()) for name in CASE_FILES}


# The cases run as this many tests side by side, each a like share of the work: as one it
# was the check's longest step, four minutes on one CPU.
PARTS = 8


def cost(case, interval, rules):
    """What CASE costs promtool: its steps times the RULES evaluated at each."""
    last = max(seconds(str(c.get("eval_time", "0s"))) for kind in ("alert_rule_test", "promql_expr_test")
               for c in case.get(kind) or [{}])  # fmt: skip
    return (last / seconds(interval) + 1) * (rules + 1)


def shares(costs, parts):
    """The part (0 to PARTS - 1) of each of COSTS: the dearest first, each to the part with
    the least so far."""
    load, out = [0] * parts, [0] * len(costs)
    for i in sorted(range(len(costs)), key=lambda i: (-costs[i], i)):
        out[i] = load.index(min(load))
        load[out[i]] += costs[i]
    return out


def part(n):
    def run(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = promtool_runner.run(["test", "rules", *self.runs(tmp, n - 1)], cwd=tmp)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    return run


class AlertRuleTests(unittest.TestCase):
    def runs(self, tmp, share):
        """promtool's test files written into TMP: the cases of the part SHARE of each case
        file, by the rule files they read, with one case of none that loads every rule
        file. [file name]."""
        files = rule_files(Path(tmp, "rendered"))
        by_name = {path.name: path for path in files}
        reads, read, alerts = readers(files)
        order = eval_order()
        written, every = [], []
        for name, content in case_files().items():
            # The files the case file names (a glob, relative to it), and those rendered.
            given = {p.name for f in content["rule_files"] for p in HERE.glob(f)} | {
                p.name for p in files if p.parent != RULES
            }
            loads = {"name": f"{name}: every rule file loads", "interval": content["evaluation_interval"]}
            for case in [*content["tests"], loads]:
                names = frozenset(given if case is loads else needed(case, reads, read, alerts) & given)
                rules = sum(len(g["rules"]) for f in names for g in files[by_name[f]])
                every.append((name, names, case, cost(case, content["evaluation_interval"], rules)))
        mine = [e for e, s in zip(every, shares([e[3] for e in every], PARTS)) if s == share]
        for name, content in case_files().items():
            sets = {}
            for of, names, case, _ in mine:
                if of == name:
                    sets.setdefault(names, []).append(case)
            for n, (names, cases) in enumerate(sorted(sets.items(), key=lambda s: sorted(s[0]))):
                groups = {g["name"] for f in names for g in files[by_name[f]]}
                run = {**content, "rule_files": [str(by_name[f]) for f in sorted(names)],
                       "group_eval_order": [g for g in order if g in groups], "tests": cases}  # fmt: skip
                written.append(f"{Path(name).stem.removesuffix('.test')}-{n}.test.yml")
                Path(tmp, written[-1]).write_text(yaml.safe_dump(run, sort_keys=False))
        return written

    test_alert_rules_1 = part(1)
    test_alert_rules_2 = part(2)
    test_alert_rules_3 = part(3)
    test_alert_rules_4 = part(4)
    test_alert_rules_5 = part(5)
    test_alert_rules_6 = part(6)
    test_alert_rules_7 = part(7)
    test_alert_rules_8 = part(8)

    def test_every_part_is_a_test(self):
        named = [n for n in dir(self) if re.fullmatch(r"test_alert_rules_\d+", n)]
        self.assertEqual(len(named), PARTS)

    def test_the_runs_hold_every_case_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            ran = [
                (case["name"], yaml.safe_dump(case))
                for share in range(PARTS)
                for name in self.runs(tmp, share)
                for case in yaml_load.load(Path(tmp, name).read_text())["tests"]
                if not case["name"].endswith(": every rule file loads")
            ]
        every = [
            (c["name"], yaml.safe_dump(c)) for content in case_files().values() for c in content["tests"]
        ]
        self.assertEqual(sorted(ran), sorted(every))

    def test_a_case_reads_the_files_of_what_it_reads(self):
        # What an alert's annotation queries counts too.
        alert = {
            "alert": "Down",
            "expr": "job:up:sum == 0",
            "annotations": {"evidence": '{{ query `{__name__="x_tls_ok"}` }}'},
        }
        groups = {
            "a": [{"name": "a", "rules": [{"record": "job:up:sum", "expr": "sum(up)"}]}],
            "b": [{"name": "b", "rules": [alert]}],
            "c": [{"name": "c", "rules": [{"record": "x_tls_ok", "expr": "vector(1)"}]}],
            "d": [{"name": "d", "rules": [{"alert": "Other", "expr": "vector(1)"}]}],
        }
        reads, read, alerts = readers({Path(f"{name}.yml"): content for name, content in groups.items()})
        down = {"a.yml", "b.yml", "c.yml"}
        self.assertEqual(needed({"alert_rule_test": [{"alertname": "Down"}]}, reads, read, alerts), down)
        for expr, want in (
            ('{__name__=~".+_tls_ok"}', {"c.yml"}),
            ('count(ALERTS{alertname="Down"})', down),
            ("count(ALERTS)", down | {"d.yml"}),
            ('{__name__!="x"}', {"a.yml", "c.yml"}),
            ("up", set()),
        ):
            with self.subTest(expr=expr):
                self.assertEqual(needed({"promql_expr_test": [{"expr": expr}]}, reads, read, alerts), want)

    def test_every_alert_keeps_firing_over_a_gap(self):
        missing = []
        for path in sorted(RULES.glob("*.yml")):
            for group in yaml_load.load(path.read_text())["groups"]:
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
            case_file = yaml_load.load((HERE / name).read_text())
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
            for group in yaml_load.load(path.read_text())["groups"]
            for rule in group["rules"]
            if "alert" in rule
        }
        cases = [case for name in CASE_FILES for case in yaml_load.load((HERE / name).read_text())["tests"]]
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
            yaml_load.load((promtool_runner.ROOT / "roles/power_policy/defaults/main.yml").read_text())[
                "power_policy_interval"
            ]
        )
        rules = {
            r["alert"]: r
            for g in yaml_load.load((RULES / "power-policy.yml").read_text())["groups"]
            for r in g["rules"]
        }
        self.assertGreaterEqual(seconds(rules["PowerPolicyKeepsBeingReset"]["for"]), 3 * interval)
        stale = int(re.search(r"> (\d+)", rules["PowerPolicyStale"]["expr"]).group(1))
        self.assertGreaterEqual(stale, 3 * interval)

    def notes(self):
        """(file, alert, its annotations) of every alert a person reads; Watchdog only feeds
        the dead man's switch."""
        for path in sorted(RULES.glob("*.yml")):
            for group in yaml_load.load(path.read_text())["groups"]:
                for rule in group["rules"]:
                    if "alert" in rule and rule["alert"] != "Watchdog":
                        yield path.name, rule["alert"], rule.get("annotations") or {}

    def test_every_alert_reads_from_the_top(self):
        """What is wrong (title), where (summary), how bad (description), what to do (action):
        whoever is paged may not know deepops."""
        bare = [f"{file}: {alert}: no {name}" for file, alert, notes in self.notes()
                for name in ("title", "summary", "description", "action") if not notes.get(name, "").strip()]  # fmt: skip
        self.assertEqual(bare, [])

    def test_an_alert_is_worded_for_who_does_not_know_deepops(self):
        """A title and a summary are plain words: a title names no host and no figure, as it
        heads several alerts, neither names a command, and what is wrong is never the name
        of an alert. The effect on people names no command either; that is the action's."""
        names = {alert for _, alert, _ in self.notes()}
        odd = []
        for file, alert, notes in self.notes():
            here = f"{file}: {alert}"
            title = notes.get("title", "")
            if "{{" in title or re.search(r"\d", title) or len(title) > 50 or title.endswith("."):
                odd.append(
                    f"{here}: a title is up to 50 characters, with no label, figure or full stop: {title!r}"
                )
            if notes.get("summary", "").rstrip().endswith("."):
                odd.append(f"{here}: a summary has no full stop")
            for name in ("title", "summary", "description"):
                if "`" in notes.get(name, ""):
                    odd.append(f"{here}: a command in the {name}: it belongs in the action")
            for name in ("title", "summary", "description", "action"):
                said = names & set(
                    re.findall(r"\b[A-Z][a-z]\w+\b", re.sub(r"\{\{.*?\}\}", "", notes.get(name, "")))
                )
                odd += [f"{here}: the {name} names the alert {n}: say what it is about" for n in sorted(said)]
                if "(s)" in notes.get(name, ""):
                    odd.append(f"{here}: (s) in the {name}: write the word for one and for several")
        self.assertEqual(odd, [])

    def test_no_annotation_holds_markdown_slack_would_show_raw(self):
        """Every message reads in Slack as it was meant. An alert's
        notice is mrkdwn (roles/alertmanager slack.tmpl): its summary goes between stars
        (bold) or tildes (struck), so it holds neither and no line break, which would
        end the style; and no annotation holds Markdown mrkdwn draws nothing of (two
        stars, a [text](link), a heading, a table)."""
        raw = re.compile(r"\*\*|\]\(|^#{1,6} |^[ \t]*\|.*\|[ \t]*$|\|[ \t]*:?-{3,}", re.M)
        found = []
        for path in sorted(RULES.glob("*.yml")):
            for group in yaml_load.load(path.read_text())["groups"]:
                for rule in group["rules"]:
                    notes = rule.get("annotations") or {}
                    for name in ("title", "summary", "description", "action", "evidence"):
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
            for group in yaml_load.load(path.read_text())["groups"]:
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
