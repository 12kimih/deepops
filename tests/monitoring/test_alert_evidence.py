"""Every alert states its evidence, written by scripts/deepops/alert_evidence.py."""

import re
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

import promtool_runner

ROOT = promtool_runner.ROOT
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
            "{{ $s.Labels.user }} {{ $s.Value | humanize1024 }}B{{ end }}{{ else }}no data{{ end }}.",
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
        ):
            with self.subTest(macro=macro), self.assertRaises(ae.MacroError) as e:
                ae.expand(macro)
            self.assertIn(said, str(e.exception))

    def test_queries_come_out_with_sample_values(self):
        template = ae.expand(
            "rows('L', 'm{h=%q, n=~\"%s.*\"} %% 2', '{a}', by=('h', 'n')); rows('M', 'up', '{a}')"
        )
        self.assertEqual(ae.queries(template), ['m{h="x", n=~"x.*"} % 2', "up"])


class Render(unittest.TestCase):
    RULE = (
        "        annotations:\n"
        "          summary: s\n"
        "          # evidence: fact('a');\n"
        "          #   fact('b')\n"
    )

    def test_the_annotation_is_written_under_its_macro_and_stays(self):
        once = ae.render(self.RULE)
        self.assertEqual(once, self.RULE + '          evidence: "a. b."\n')
        self.assertEqual(ae.render(once), once)

    def test_a_changed_macro_rewrites_it(self):
        stale = self.RULE + '          evidence: "old"\n      - alert: Next\n'
        self.assertEqual(ae.render(stale), self.RULE + '          evidence: "a. b."\n      - alert: Next\n')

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
