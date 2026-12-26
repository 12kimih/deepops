"""Every series an alert or recording rule reads has a producer in the repository, with
the labels the rule selects on. A rule reading a name nothing writes is blind and never
fires, and so is one matching a label its producer does not set: renaming a metric or a
label in one place and not the other passed every test (NfsExportFilling, ContainerOutside
Slurm, 2026-11-23 audit). An alert's evidence is held to the same: a query of nothing says
"never" or "no data" of what is there.

A name counts as produced when it is the output of a recording rule, a metric the
pinned Slurm serves on an endpoint Prometheus scrapes (tests/cluster-tools/slurm-names.json),
one of the exporters' own families (node_exporter, ipmi-exporter, Prometheus,
Alertmanager, VictoriaLogs; DCGM's fields are held to the exporter's counters file by
test_dcgm_counters), or a name the code of a writer writes: a file that writes the text
format (scripts/deepops/metric_labels.py), its comments and docstrings aside, since what
they say a metric is called is what a rename forgets. A name the code puts together
(f"io_usage_job_{side}_bytes_total", a module's PREFIX before it) counts as every name it
can make. Each label a matcher selects on is one such a writer puts on its series (scrape
labels aside): a writer's labels are told together, not by series. Whether a component that produces a series is deployed is the hosts'
business: the staleness alerts watch that (test_textfile_producers)."""

import ast
import json
import re
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "validation"))
from validate_monitoring import metric_names, repo_rules  # noqa: E402

sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import alert_evidence  # noqa: E402
import metric_labels  # noqa: E402

sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402

# The labels arguments the scanner cannot read, and what each carries.
BY_HAND = in_tree.load("tests/metric-labels/test_metric_labels.py", "metric_labels_test").BY_HAND

EXPORTER_FAMILIES = ("node_", "ipmi_", "prometheus_", "alertmanager_", "thanos_", "DCGM_", "vl_")
BUILTIN = {"up", "ALERTS", "ALERTS_FOR_STATE"}
SCRAPE_LABELS = {"host", "instance", "job", "__name__"}
SELECTOR = re.compile(r'([A-Za-z_:][A-Za-z0-9_:]*)\{((?:[^}"]|"(?:[^"\\]|\\.)*")*)\}')
MATCHER = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*(?:=~|!~|!=|=)")
FILLED = "\0"  # a part of a name the code fills in
TOKEN = re.compile(f"[A-Za-z_:{FILLED}][A-Za-z0-9_:{FILLED}]*")


def strings(tree):
    """The string constants of a Python module, docstrings aside, a filled-in part as FILLED."""
    said = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            yield "".join(p.value if isinstance(p, ast.Constant) else FILLED for p in node.values)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in said:
            yield node.value


def tokens(name, text):
    """The words of the code of the writer NAME with TEXT, a filled-in part as FILLED."""
    if metric_labels.is_python(name, text):
        return {t for s in strings(ast.parse(text)) for t in TOKEN.findall(s)}
    lines = [line for line in text.splitlines()
             if not re.match(r"\s*(#|//)", line) or metric_labels.HEADER.search(line)]  # fmt: skip
    return {t for line in lines for t in TOKEN.findall(re.sub(r"\{\{.*?\}\}|\$\{?\w+\}?", FILLED, line))}


def assigned(text, name):
    """The string a module's NAME = "..." gives it, else ""."""
    m = re.search(rf'^{name} = "(\w+)"', text, re.M)
    return m[1] if m else ""


def names_of(found):
    """A pattern of every name the words FOUND make: a filled-in part is any other word of
    the same code (f"raid_{name}_active" with "patrol_read" beside it), never any at all."""
    plain = {t for t in found if FILLED not in t}
    fill = "(?:" + "|".join(sorted(map(re.escape, (t for t in plain if t.islower())))) + ")"
    made = {
        re.escape(t).replace(re.escape(FILLED), fill) for t in found if FILLED in t and t.strip(FILLED + "_")
    }
    return plain, [re.compile(p) for p in sorted(made)]


def producers():
    """{path: (names, patterns of names put together, label names)} of the repository's
    writers. A module's PREFIX stands before its own words and those of the writers it
    imports (cluster_tools.ldap_backup writes slurm_backup's series under its own)."""
    files = {p.relative_to(ROOT).as_posix(): p.read_text() for p in metric_labels.writers()}
    words, out = {name: tokens(name, text) for name, text in files.items()}, {}
    for name, text in files.items():
        found = set(words[name])
        if prefix := assigned(text, "PREFIX"):
            shared = [words.get(f"{Path(name).parent}/{m}.py", set())
                      for m in re.findall(r"^from \. import (\w+)(?: as \w+)?$", text, re.M)]  # fmt: skip
            found |= {prefix + t for t in found.union(*shared)}
        labels, unread = metric_labels.labels_of(name, text)
        out[name] = (*names_of(found), labels.union(*(BY_HAND[name, argument] for argument in unread)))
    return out


def native_slurm():
    served = json.loads((ROOT / "tests/cluster-tools/slurm-names.json").read_text())["metrics"]
    scraped = yaml.safe_load((ROOT / "roles/prometheus/defaults/main.yml").read_text())[
        "prometheus_slurmctld_metrics"
    ]
    return {name for endpoint in scraped for name in served[endpoint]}


def queries(rule):
    """The PromQL of RULE: its expression and its evidence's queries."""
    return [rule["expr"], *alert_evidence.queries((rule.get("annotations") or {}).get("evidence", ""))]


def recorded(rules):
    """What the recording rules write, those rendered for each measured mount too."""
    rendered = (ROOT / "roles/prometheus/templates/rules/io-mounts.yml").read_text()
    return {rule["record"] for _, rule in rules if "record" in rule} | set(
        re.findall(r"record: (\S+)", rendered)
    )


def outside(name, records, native):
    """Is NAME produced by something other than a written producer?"""
    return name in records or name in native or name in BUILTIN or name.startswith(EXPORTER_FAMILIES)


def writers_of(name, written):
    return [
        path
        for path, (names, patterns, _) in written.items()
        if name in names or any(p.fullmatch(name) for p in patterns)
    ]


def unproduced(rules, written, native):
    """rule: name for each name a rule reads that nothing produces."""
    records, found = recorded(rules), []
    for path, rule in rules:
        for name in sorted({n for query in queries(rule) for n in metric_names(query)}):
            if not outside(name, records, native) and not writers_of(name, written):
                found.append(f"{path}: {rule.get('alert') or rule.get('record')}: {name}")
    return found


def unwritten_labels(rules, written, native):
    """rule: name{label} for each label a matcher selects on that no producer of the name sets."""
    records, found = recorded(rules), []
    for path, rule in rules:
        for name, body in (m.groups() for query in queries(rule) for m in SELECTOR.finditer(query)):
            if outside(name, records, native):
                continue
            by = [written[p][2] for p in writers_of(name, written)]
            for label in MATCHER.findall(re.sub(r'"(?:[^"\\]|\\.)*"', '""', body)):
                if label not in SCRAPE_LABELS and not any(label in labels for labels in by):
                    found.append(f"{path}: {rule.get('alert') or rule.get('record')}: {name}{{{label}}}")
    return sorted(set(found))


class RuleProducers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = list(repo_rules())
        cls.written = producers()
        cls.native = native_slurm()

    def test_every_series_a_rule_reads_has_a_producer(self):
        self.assertEqual(unproduced(self.rules, self.written, self.native), [])

    def test_every_label_a_rule_selects_on_is_written(self):
        self.assertEqual(unwritten_labels(self.rules, self.written, self.native), [])

    def test_the_checks_catch_a_rename(self):
        rules = [("x.yml", {"alert": "A", "expr": 'thing_seconds{kind="a"} > 0'}),
                 ("x.yml", {"alert": "B", "expr": "node_load1 > 1 and up == 0"})]  # fmt: skip

        def written(names, labels=()):
            return {"writer.py": (*names_of(set(names)), set(labels))}

        self.assertEqual(unproduced(rules, {}, set()), ["x.yml: A: thing_seconds"])
        self.assertEqual(unproduced(rules, written(["thing_seconds"]), set()), [])
        self.assertEqual(
            unproduced(rules, written(["thing_seconds_total"]), set()), ["x.yml: A: thing_seconds"]
        )
        self.assertEqual(
            unwritten_labels(rules, written(["thing_seconds"], ["sort"]), set()),
            ["x.yml: A: thing_seconds{kind}"],
        )
        self.assertEqual(unwritten_labels(rules, written(["thing_seconds"], ["kind"]), set()), [])

    def test_an_evidence_query_is_held_to_the_same(self):
        evidence = "Last: {{ with printf `thing_seconds{host=%q, kind=%q}` $labels.host $labels.kind | query }}{{ end }}."
        rules = [("x.yml", {"alert": "A", "expr": "up == 0", "annotations": {"evidence": evidence}})]
        self.assertEqual(unproduced(rules, {}, set()), ["x.yml: A: thing_seconds"])
        self.assertEqual(
            unwritten_labels(rules, {"w": (*names_of({"thing_seconds"}), {"sort"})}, set()),
            ["x.yml: A: thing_seconds{kind}"],
        )

    def test_a_name_in_a_comment_is_no_producer(self):
        """The renamed metric's old name stays longest in what the file says of itself."""
        text = '"""thing_seconds: how long."""\n# thing_seconds\nfrom .prom import key\nNEW = key("thing_age_seconds")\n'
        self.assertEqual(tokens("w.py", text), {"thing_age_seconds"})
        shell = "# thing_seconds, by kind\n# TYPE thing_age_seconds gauge\necho thing_age_seconds 1\n"
        self.assertNotIn("thing_seconds", tokens("w.sh", shell))
        self.assertIn("thing_age_seconds", tokens("w.sh", shell))

    def test_a_name_put_together_is_one_its_own_words_make(self):
        text = 'S = ("read", "written")\ndef f(s):\n    return f"io_{s}_bytes_total"\n'
        names, patterns = names_of(tokens("w.py", text))
        for name, made in (("io_read_bytes_total", True), ("io_write_bytes_total", False)):
            with self.subTest(name=name):
                self.assertEqual(name in names or any(p.fullmatch(name) for p in patterns), made)


if __name__ == "__main__":
    unittest.main()
