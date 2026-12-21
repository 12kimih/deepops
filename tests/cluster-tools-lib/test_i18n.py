"""cluster_tools.i18n: every message the terminal shows has its English, with the same
fields, and a command people run speaks English while Slack keeps Korean."""

import ast
import string
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "roles" / "cluster_tools_lib" / "files"
sys.path.insert(0, str(PACKAGE))

from cluster_tools import disk_report, enforcement, i18n, person_alerts, qos, rules, vocab  # noqa: E402
from cluster_tools.i18n import tr  # noqa: E402


# The functions that hand a literal to tr() themselves: (name, the argument's position).
TRANSLATING = {"tr": 0, "unknown": 1}


def literals():
    """{message: "file:line"} of every tr("...") of the package, and of every literal a
    function in TRANSLATING passes on to it."""
    out = {}
    for path in sorted((PACKAGE / "cluster_tools").glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            at = TRANSLATING.get(name)
            if at is None or len(node.args) <= at:
                continue
            arg = node.args[at]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                out[arg.value] = f"{path.name}:{node.lineno}"
    return out


def indirect():
    """The messages tr() is given by name rather than as a literal."""
    return {
        *(r.title for r in rules.RULES),
        *rules.IO_KINDS.values(),
        rules.NO_PROMETHEUS,
        rules.BARRED,
        rules.MUST_STOP,
        *person_alerts.OUTCOMES.values(),
        person_alerts.RUNS,
        person_alerts.WAITING,
        vocab.PENDING_REASON_KO[vocab.UNRUNNABLE],
        *person_alerts.PER.values(),
        disk_report.REFUSED,
        disk_report.HELD,
        disk_report.RELEASED,
        enforcement.REPORT_ONLY,
        vocab.IO_SHARE,
        *(w for w in qos.WHAT.values() if not w.isascii()),
        qos.JOBS,
    }


def fields(text):
    return sorted(name for _, name, spec, _ in string.Formatter().parse(text) if name is not None)


class Catalog(unittest.TestCase):
    def test_every_message_has_its_english(self):
        found = literals()
        missing = sorted(f"{where}: {m}" for m, where in found.items() if m not in i18n.EN)
        missing += sorted(m for m in indirect() if m not in i18n.EN)
        self.assertEqual(missing, [], "add each to cluster_tools.i18n.EN")

    def test_the_english_has_the_same_fields(self):
        odd = [k for k, v in i18n.EN.items() if fields(k) != fields(v)]
        self.assertEqual(odd, [])

    def test_no_english_without_its_message(self):
        used = set(literals()) | indirect()
        self.assertEqual(sorted(k for k in i18n.EN if k not in used), [], "an entry nothing says")


class Language(unittest.TestCase):
    def test_korean_by_default_english_where_set(self):
        self.assertEqual(i18n.current(), i18n.KO_LANG)
        self.assertEqual(tr("GPU 잡 없음"), "GPU 잡 없음")
        with i18n.language(i18n.EN_LANG):
            self.assertEqual(tr("GPU 잡 없음"), "no GPU job")
            self.assertEqual(
                tr("GPU 잡 {jobs}개 중 유휴 {idle}개").format(jobs=3, idle=1), "1 of 3 GPU jobs idle"
            )
        self.assertEqual(i18n.current(), i18n.KO_LANG)
        with self.assertRaises(ValueError):
            with i18n.language("fr"):
                pass

    def test_the_shared_phrasing_follows_the_language(self):
        from cluster_tools import dates, render

        self.assertEqual(render.span(5 * 3600 + 12 * 60), "5시간 12분")
        self.assertEqual(render.files(50_000_000), "파일 5,000만 개")
        with i18n.language(i18n.EN_LANG):
            self.assertEqual(render.span(5 * 3600 + 12 * 60), "5 h 12 min")
            self.assertEqual(render.files(50_000_000), "50,000,000 files")
            self.assertIn("(Wed)", dates.weekday_minute(1765324800))  # 2025-12-10, a Wednesday

    def test_the_rule_rows_follow_the_language(self):
        cfg = {"login": {"MemoryMax": "16G", "TasksMax": "4096", "CPUQuota": "800%"}}
        self.assertEqual(rules.login_limits(cfg["login"]), "메모리 16G, 프로세스 4,096개, CPU 8개")
        with i18n.language(i18n.EN_LANG):
            self.assertEqual(rules.login_limits(cfg["login"]), "memory 16G, 4,096 processes, 8 CPUs")
            self.assertEqual(rules.row("gpu-idle", "", "", "off").title, "Jobs leaving GPUs idle")


if __name__ == "__main__":
    unittest.main()
