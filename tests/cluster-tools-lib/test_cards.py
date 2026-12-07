"""cluster_tools.cards: one look for every message the cluster posts (owner, 2026-11-27):
a header with the message's noun and time, parts under short bold labels with the CLI's
state marks, aligned tables, small print only for notes, and the step last with the rule's
own command. The reports and the rule DMs are built from it, never laid out by hand."""

import ast
import inspect
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "roles/cluster_tools_lib/files"
sys.path.insert(0, str(LIB))
sys.path.insert(0, str(ROOT / "tests/lib"))
from cluster_tools import cards, rich, rules  # noqa: E402
from repo_scan import tracked  # noqa: E402

REPORTS = ("disk_report.py", "usage_report.py", "io_report.py")


class Cards(unittest.TestCase):
    def test_a_header_is_a_noun_and_its_time(self):
        self.assertEqual(
            cards.title("스토리지 사용량", "2026-11-28")["text"]["text"], "스토리지 사용량  2026-11-28"
        )

    def test_a_part_is_its_bold_name_with_no_mark(self):
        """Marks before section names hid where a section begins (owner 2026-11-30)."""
        divider, block = cards.part("디스크", "본문")
        self.assertEqual(divider, cards.DIVIDER, "a part begins with a divider")
        first = block["elements"][0]["elements"]
        self.assertEqual(first[0], {"type": "text", "text": "디스크", "style": {"bold": True}})
        self.assertNotIn("emoji", str(block))
        self.assertNotIn("state", inspect.signature(cards.part).parameters)

    def test_groups_within_a_part_have_a_blank_line_between(self):
        _, block = cards.part("master:/home", "게이지", cards.sub(cards.TITLES["past_users"], "- a"), "")
        self.assertEqual(rich.read([block]), "master:/home\n게이지\n\n경고 수준 초과 사용자\n- a")

    def test_a_title_is_a_qualifier_and_its_subject_alone(self):
        """Owner 2026-12-03: one title rule, "[qualifier] [subject]": no count, no unit,
        nothing in parentheses; part(), sub() and facts() refuse one that breaks it, and
        every title is written once, in TITLES."""
        for bad in ("중단 노드 (drain, down)", "상위 사용자 5명", "잡 알림 3건", "사용자별 사용량 (12명)"):
            for call in (lambda: cards.part(bad, "x"), lambda: cards.sub(bad, "x"),
                         lambda: cards.facts([(bad, "1", "")])):  # fmt: skip
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    call()
        for title in cards.TITLES.values():
            self.assertEqual(cards.check_label(title), title)
        self.assertEqual(cards.titled("per_user", "master:/home"), "master:/home 사용자별 사용량")
        self.assertEqual(len(set(cards.TITLES.values())), len(cards.TITLES), "each title once")

    def test_facts_stay_within_a_section(self):
        self.assertEqual(len(cards.facts([("a", "1", "ok")] * 10)["fields"]), 10)
        with self.assertRaises(ValueError):
            cards.facts([("a", "1", "")] * 11)

    def test_a_rule_dm_has_the_rules_title_and_its_facts_alone(self):
        """Owner 2026-12-04: no DM ends with a line naming a command ("내 현황: `usage`")."""
        text = "`n1:/home` 사용량 9.5T: 경고 수준 9T 초과, 한도 10T\n한도 적용 시작: 2026-12-09"
        fallback, blocks = cards.notice("disk", text)
        self.assertEqual(fallback, text)
        self.assertEqual(blocks[0]["text"]["text"], rules.BY_ID["disk"].title)
        self.assertEqual(blocks[1:], rich.blocks(text), "the facts, and no block after them")
        self.assertFalse(hasattr(rules, "check_note"), "no writer of the step line is left")
        self.assertEqual(len(cards.notice("disk", "한 줄")[1]), 2, "a one-line DM is a DM")

    def test_the_reports_lay_out_nothing_by_hand(self):
        """A header or a hand-written status emoji in a report is a second design."""
        lib = LIB / "cluster_tools"
        found = []
        for name in REPORTS:
            text = (lib / name).read_text()
            for pattern in (r'"type": "header"', r":(?:warning|no_entry|zzz|large_orange_circle):"):
                found += [f"{name}: {m.group(0)}" for m in re.finditer(pattern, text)]
        self.assertEqual(found, [], "build messages with cluster_tools.cards")


def header_builders(path):
    """["line: what"] of each header PATH's code builds itself: a call of rich's header
    (rich.header(...), or header(...) imported from it) or a block dict typed "header"."""
    tree = ast.parse(path.read_text())
    imported = {a.asname or a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
                and (n.module or "").endswith("rich") for a in n.names if a.name == "header"}  # fmt: skip
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            if (isinstance(f, ast.Attribute) and f.attr == "header" and isinstance(f.value, ast.Name)
                    and f.value.id == "rich") or (isinstance(f, ast.Name) and f.id in imported):  # fmt: skip
                found.append(f"{node.lineno}: {ast.unparse(node)[:60]}")
        if isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values):
                if (isinstance(k, ast.Constant) and k.value == "type" and isinstance(v, ast.Constant)
                        and v.value == "header"):  # fmt: skip
                    found.append(f"{node.lineno}: a header block by hand")
    return found


class Headers(unittest.TestCase):
    """Owner 2026-12-07: every header of every message (status, the administrators' logs,
    notices, DMs, the Home tab) goes through cards, where its title is checked; a header
    built anywhere else escaped the check (the maintenance DMs' did)."""

    def test_no_code_but_cards_builds_a_header(self):
        """Each Python file of the roles, read from the code (ast): a header built outside
        cards (and rich, which defines the block) fails here, naming the line."""
        scanned, found = 0, []
        for path in tracked("roles/*/files/**/*.py"):
            scanned += 1
            if path in (LIB / "cluster_tools/cards.py", LIB / "cluster_tools/rich.py"):
                continue
            found += [f"{path.relative_to(ROOT)}:{f}" for f in header_builders(path)]
        self.assertGreater(scanned, 50, "the roles' code was read")
        self.assertEqual(found, [], "build a header with cluster_tools.cards (title, status, notice)")

    def test_the_scan_sees_every_form_of_a_header(self):
        """The scan's own cases: a call through the module, through a name imported from
        it, and a block dict; a header's text read from a message is no header built."""
        import tempfile

        code = (
            "from cluster_tools import rich\nfrom cluster_tools.rich import header as h\n"
            "a = rich.header('x')\nb = h('y')\nc = {'type': 'header', 'text': {}}\n"
            "d = [b for b in m if b.get('type') == 'header']\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "m.py")
            path.write_text(code)
            self.assertEqual([f.split(":")[0] for f in header_builders(path)], ["3", "4", "5"])
            path.write_text("d = [b for b in m if b.get('type') == 'header']\n")
            self.assertEqual(header_builders(path), [])

    def test_a_header_title_is_checked_where_it_is_built(self):
        """cards.title refuses a title with a count or parentheses, as part() does; the
        maintenance DMs' titles (noun phrases, kept) pass; a notice the docs wrote is
        shown as written."""
        from cluster_tools import maintenance_window as mw

        for name in (mw.NOTICE_TITLE, mw.MOVE_TITLE, "공동작업 폴더"):
            self.assertEqual(cards.title(name)["text"]["text"], name)
        for bad in ("잡 알림 3건", "중단 노드 (drain, down)"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                cards.title(bad)
        self.assertEqual(cards.announcement("12월 9일 점검 (중요)")["text"]["text"], "12월 9일 점검 (중요)")


if __name__ == "__main__":
    unittest.main()
