"""cluster_tools.cards: one look for every message the cluster posts (owner, 2026-11-27):
a header with the message's noun and time, parts under short bold labels with the CLI's
state marks, aligned tables, small print only for notes, and the step last with the rule's
own command. The reports and the rule DMs are built from it, never laid out by hand."""

import inspect
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "roles/cluster_tools_lib/files"
sys.path.insert(0, str(LIB))
from cluster_tools import cards, rich, rules  # noqa: E402

REPORTS = ("disk_report.py", "usage_report.py", "io_report.py")


class Cards(unittest.TestCase):
    def test_a_header_is_a_noun_and_its_time(self):
        self.assertEqual(
            cards.title("디스크 사용량", "2026-11-28")["text"]["text"], "디스크 사용량  2026-11-28"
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


if __name__ == "__main__":
    unittest.main()
