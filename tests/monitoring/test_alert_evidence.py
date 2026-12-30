"""Every alert states its evidence, written by scripts/deepops/alert_evidence.py."""

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

import promtool_runner

ROOT = promtool_runner.ROOT
sys.path.insert(0, str(ROOT / "tests/lib"))
from repo_scan import tracked  # noqa: E402

sys.path.insert(0, str(ROOT / "scripts/deepops"))
import alert_evidence as ae  # noqa: E402

RULES = ROOT / ae.RULES
HERE = Path(__file__).resolve().parent


def alerts():
    """(file, alert rule) of every alert."""
    for path in sorted(RULES.glob("*.yml")):
        for group in yaml.safe_load(path.read_text())["groups"]:
            for rule in group["rules"]:
                if "alert" in rule:
                    yield path.name, rule


class Fragments(unittest.TestCase):
    def test_a_fact_is_the_alerts_own_labels_and_value(self):
        self.assertEqual(
            ae.expand("fact('{value:percent} free on {host}')"),
            "{{ $value | humanizePercentage }} free on {{ $labels.host }}.",
        )
        self.assertEqual(ae.expand("fact('{value:count} of {value:bytes}')"),
                         '{{ printf "%.0f" $value }} of {{ $value | humanize1024 }}B.')  # fmt: skip

    def test_rows_list_each_result_in_one_order_and_say_when_there_is_none(self):
        got = ae.expand("rows('Largest', 'used{host=%q}', '{user} {value:bytes}', by='host')")
        self.assertEqual(
            got,
            "Largest: {{ with printf `used{host=%q}` $labels.host | query }}"
            '{{ range $i, $s := sortByLabel "user" . }}{{ if $i }}, {{ end }}'
            "{{ $s.Labels.user }}"
            "{{ range printf `max by (teams) (slurm_user_teams{user=%q})` $s.Labels.user | query }}"
            " ({{ .Labels.teams }}){{ end }}"  # a person is named with their team, where they have one
            " {{ $s.Value | humanize1024 }}B{{ end }}{{ else }}no data{{ end }}.",
        )
        # The first label of the row is the most significant key (the sorts are stable).
        self.assertIn('sortByLabel "a" (sortByLabel "b" .)', ae.expand("rows('L', 'm', '{a} {b}')"))
        # A query that orders its own results keeps its order; an absence can be the fact.
        kept = ae.expand("rows('L', 'topk(1, m)', '{a}', ordered=True, none='no job')")
        self.assertIn("range $i, $s := . }}", kept)
        self.assertIn("{{ else }}no job{{ end }}", kept)

    def test_parts_join_into_sentences(self):
        self.assertEqual(ae.expand("fact('a'); fact('b')"), "a. b.")

    def test_a_wrong_macro_is_named(self):
        for macro, said in (
            ("nothing('x')", "unknown fragment"),
            ("rows('L', 'm{a=%q, b=%q}', '{a}', by='a')", "2 placeholders for 1 labels"),
            ("fact('{value:furlongs}')", "unknown format"),
            ("fact('{host:bytes}')", "only {value} takes a format"),
            ("fact('{{ $value }}')", "no template action"),
            ("rows('L', 'm`', '{a}')", "no backquote"),
            ("fact(host)", "literals"),
            ("1 + 1", "a call of a fragment"),
            ("fact(", "not a list of calls"),
            ("", "no fragment"),
            ("fact()", "missing"),
            ("items_on('L', 'm{a=%q}', 'item', 'host')", "1 placeholders for 0 labels"),
            ("items_on('L', 'm', 'item', 'host')", "ends in its matchers"),
        ):
            with self.subTest(macro=macro), self.assertRaises(ae.MacroError) as e:
                ae.expand(macro)
            self.assertIn(said, str(e.exception))

    def test_queries_come_out_with_sample_values(self):
        template = ae.expand(
            "rows('L', 'm{h=%q, n=~\"%s.*\"} %% 2', '{a}', by=('h', 'n')); rows('M', 'up', '{a}')"
        )
        self.assertEqual(ae.queries(template), ['m{h="x", n=~"x.*"} % 2', "up"])
        at = ae.expand("rows('L', 'last_over_time(m{h=%q}[1h] @ %.0f)', '{value}', by=('h', 'value'))")
        self.assertIn("printf `last_over_time(m{h=%q}[1h] @ %.0f)` $labels.h $value | query", at)
        self.assertEqual(ae.queries(at), ['last_over_time(m{h="x"}[1h] @ 0)'])

    def test_items_on_names_each_item_with_where_it_is_and_counts_the_rest(self):
        template = ae.expand("items_on('Items', 'm{kind=%q}', 'item', 'host', by='kind', limit=2, cut=9)")
        self.assertEqual(ae.queries(template), [
            'count by (item) (m{kind="x"})',
            ae.placed('count by (host) (m{kind="x", item="x"})', "host"),
            'count(count by (item) (m{kind="x"})) - 2 > 0',
        ])  # fmt: skip
        self.assertIn("{{ if lt $i 2 }}", template)
        self.assertIn('reReplaceAll "^(.{9}).+$" "${1} (cut)"', template)
        self.assertTrue(template.startswith("Items: ") and "no data" in template)


class Order(unittest.TestCase):
    """The rows of an alert's text stand as every list has the site's hosts, partitions and
    QoS (cluster_tools.order): Prometheus sorts by a label's text alone, n10 before n2."""

    def test_a_placed_label_is_sorted_by_its_place_then_its_name(self):
        template = ae.expand("rows('Down', 'up{job=%q} == 0', '{host}', by='job')")
        place, name = 'sortByLabel "host_place"', 'sortByLabel "host"'
        self.assertLess(template.index(place), template.index(name), "the last sort has the last word")
        self.assertIn("group_left (host_place) deepops:host_place:info", template)

    def test_a_job_stands_where_it_runs(self):
        template = ae.expand("rows('Jobs', 'j', '{user} job {job_id} on {partition} {host}')")
        self.assertEqual(
            re.findall(r'sortByLabel "(\w+)"', template),
            ["partition_place", "partition", "host_place", "host", "user", "job_id"],
        )

    def test_every_placed_label_has_its_rule(self):
        rules = yaml.safe_load((ROOT / "roles/prometheus/files/rules/list-order.yml").read_text())
        recorded = {r["record"] for g in rules["groups"] for r in g["rules"]}
        self.assertEqual(recorded, {f"deepops:{label}_place:info" for label in ae.PLACED})


class Dashboards(unittest.TestCase):
    def test_a_dashboard_is_a_path_with_its_variables_where_the_alert_has_the_label(self):
        self.assertEqual(
            ae.dashboard("hosts()"),
            "d/node-exporter-hosts?{{ with $labels.host }}var-nodename={{ . | urlquery }}&{{ end }}",
        )
        self.assertIn("{{ with $labels.node }}var-hostname=", ae.dashboard("gpus('node')"))
        self.assertEqual(ae.dashboard("storage()"), "d/storage-io?")
        self.assertIsNone(ae.dashboard("none()"))
        self.assertIsNone(ae.dashboard(None))
        for macro, said in (("hosts(); storage()", "one call"), ("fact('x')", "unknown fragment")):
            with self.subTest(macro=macro), self.assertRaises(ae.MacroError) as e:
                ae.dashboard(macro)
            self.assertIn(said, str(e.exception))

    def test_each_names_a_dashboard_the_repository_builds_and_its_variables(self):
        boards = {}
        for path in tracked("src/dashboards/*.json"):
            board = json.loads(path.read_text())
            boards[board["uid"]] = {v["name"] for v in board["templating"]["list"]}
        for name, fragment in ae.DASHBOARD_FRAGMENTS.items():
            link = fragment()
            if link is None:
                continue
            with self.subTest(fragment=name):
                uid = re.match(r"d/([\w-]+)\?", link).group(1)
                self.assertIn(uid, boards)
                self.assertLessEqual(set(re.findall(r"var-(\w+)=", link)), boards[uid])

    def test_every_rule_file_with_alerts_has_its_dashboard_or_none(self):
        files = {file for file, _ in alerts()}
        self.assertEqual(sorted(files - set(ae.DASHBOARDS)), [], "name the file in DASHBOARDS")
        for file, macro in ae.DASHBOARDS.items():
            with self.subTest(file=file):
                ae.dashboard(macro)


class Render(unittest.TestCase):
    RULE = (
        "        annotations:\n"
        "          summary: s\n"
        "          # evidence: fact('a');\n"
        "          #   fact('b')\n"
    )

    def test_the_annotation_is_written_under_its_macro_and_stays(self):
        once = ae.render(self.RULE, "tls.yml")
        self.assertEqual(once, self.RULE + '          evidence: "a. b."\n')
        self.assertEqual(ae.render(once, "tls.yml"), once)

    def test_a_changed_macro_rewrites_it(self):
        stale = self.RULE + '          evidence: "old"\n      - alert: Next\n'
        self.assertEqual(
            ae.render(stale, "tls.yml"), self.RULE + '          evidence: "a. b."\n      - alert: Next\n'
        )

    def test_the_dashboard_is_the_files_or_the_alerts_own(self):
        board = '          dashboard: "d/storage-io?"\n'
        # the file's
        once = ae.render(self.RULE, "rules/raid-metrics.yml")
        self.assertEqual(once, self.RULE + '          evidence: "a. b."\n' + board)
        self.assertEqual(ae.render(once, "rules/raid-metrics.yml"), once)
        # the alert's own, and only that alert's
        own = "      - alert: A\n          # dashboard: storage()\n" + self.RULE
        nxt = "      - alert: B\n" + self.RULE
        got = ae.render(own + nxt, "tls.yml")
        self.assertEqual(
            got, own + '          evidence: "a. b."\n' + board + nxt + '          evidence: "a. b."\n'
        )
        # none() takes the file's away, and a file's that went leaves no line behind
        none = "      - alert: A\n          # dashboard: none()\n" + self.RULE
        self.assertEqual(
            ae.render(none + '          evidence: "x"\n' + board, "raid-metrics.yml"),
            none + '          evidence: "a. b."\n',
        )
        with self.assertRaises(ae.MacroError) as e:
            ae.render(self.RULE, "new-file.yml")
        self.assertIn("no dashboard is set for new-file.yml", str(e.exception))

    def test_an_evidence_written_by_hand_is_refused(self):
        with self.assertRaises(ae.MacroError) as e:
            ae.render('          summary: s\n          evidence: "mine"\n', "x.yml")
        self.assertIn("x.yml:2", str(e.exception))

    def test_a_mistake_names_its_line(self):
        with self.assertRaises(ae.MacroError) as e:
            ae.render("  # evidence: nothing()\n", "x.yml")
        self.assertIn("x.yml:1: unknown fragment", str(e.exception))


class Rules(unittest.TestCase):
    def test_the_rule_files_hold_what_their_macros_say(self):
        for path in sorted(RULES.glob("*.yml")):
            with self.subTest(file=path.name):
                text = path.read_text()
                self.assertEqual(ae.render(text, path.name), text, "run scripts/deepops/alert_evidence.py")

    def test_every_alert_states_its_evidence_or_why_it_has_none(self):
        names, missing, extra = set(), [], []
        for file, rule in alerts():
            names.add(rule["alert"])
            has = bool((rule.get("annotations") or {}).get("evidence"))
            if rule["alert"] in ae.EXEMPT:
                if has:
                    extra.append(f"{file}: {rule['alert']} has an evidence: take it out of EXEMPT")
            elif not has:
                missing.append(f"{file}: {rule['alert']}")
        self.assertEqual(
            missing, [], "an alert without a `# evidence:` line (scripts/deepops/alert_evidence.py)"
        )
        self.assertEqual(extra, [])
        self.assertEqual(sorted(set(ae.EXEMPT) - names), [], "EXEMPT names no alert")
        self.assertTrue(all(reason.strip() for reason in ae.EXEMPT.values()))

    def test_every_evidence_query_is_promql(self):
        # promtool checks a rule's templates with a query that returns nothing, so a
        # query's own text is never parsed there: each goes in as a recording rule here.
        queries = sorted(
            {q for _, rule in alerts() for q in ae.queries(rule["annotations"].get("evidence", ""))}
        )
        self.assertGreater(len(queries), 50)
        rules = [{"record": f"evidence:query:n{n}", "expr": q} for n, q in enumerate(queries)]
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "queries.yml").write_text(
                yaml.safe_dump({"groups": [{"name": "evidence", "rules": rules}]})
            )
            result = promtool_runner.run(["check", "rules", "--lint=none", "queries.yml"], cwd=tmp)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_the_alert_reference_is_what_the_rules_say(self):
        import alert_reference

        page = ROOT / alert_reference.PAGE
        self.assertEqual(
            page.read_text(),
            alert_reference.render(alert_reference.alerts()),
            "run scripts/deepops/alert_reference.py",
        )
        # Each alert has the entry a notice links to: its name, as a heading.
        headings = set(re.findall(r"^### (\w+)$", page.read_text(), re.MULTILINE))
        self.assertEqual(headings, {rule["alert"] for _, rule in alerts()})
        self.assertEqual(
            alert_reference.plain(
                '{{ $labels.user }} at {{ $value | humanize }}{{ if eq $labels.a "b" }} x{{ end }}'
            ),
            "{user} at {value} x",
        )
        # A value in one of its forms and a label a function rewrites leave no hole.
        self.assertEqual(
            alert_reference.plain(
                'opened {{ (toTime $value).Local.Format "15:04" }}, {{ . | first | value }} of '
                '{{ reReplaceAll "_" "-" $labels.table }}'
            ),
            "opened {value}, {value} of {table}",
        )
        self.assertEqual(
            alert_reference.leads(
                "Seen anew (all of them: no mains): {{ $s.Value }}. Behind {{ $m }}: a: b."
            ),
            ["Seen anew (all of them: no mains)", "Behind {mountpoint}"],
        )

    def test_no_case_expects_a_template_error(self):
        # A template that fails prints its error as the annotation, and a case written
        # from promtool's output would then expect it.
        seen = {"data": 0, "none": 0}
        for path in sorted(HERE.glob("alert-rules*.test.yml")):
            for line in path.read_text().splitlines():
                m = re.match(r"\s*evidence: (.*)$", line)
                if not m:
                    continue
                self.assertNotRegex(
                    m.group(1), r"error expanding template|<no value>|%!", f"{path.name}: {line.strip()}"
                )
                seen["none" if ae.NO_DATA in m.group(1) else "data"] += 1
        self.assertGreater(seen["data"], 10, "cases whose evidence has every result")
        self.assertGreater(seen["none"], 10, "cases whose evidence has an empty result")


if __name__ == "__main__":
    unittest.main()
