"""Every status message and every administrators' day log is titled in one place
(cluster_tools.cards), and each message the code posts carries the title written there."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests/lib"), str(ROOT / "roles/cluster_tools_lib/files")]
import channel_messages  # noqa: E402
from cluster_tools import cards, emoji, rich  # noqa: E402
from repo_scan import tracked  # noqa: E402

# Each case of a status message (channel_messages), by the report whose message it is.
STATUS_CASES = {"status": "usage", "day": "usage", "day-empty": "usage", "weekly": "weekly",
                "weekly-empty": "weekly", "disk": "disk"}  # fmt: skip


class StatusTitles(unittest.TestCase):
    def test_each_title_is_a_period_a_resource_and_the_status_word(self):
        self.assertEqual({r: cards.status_title(r) for r in cards.STATUS_MESSAGES},
                         {"usage": "Daily GPU usage", "weekly": "Weekly GPU usage", "monthly": "Monthly GPU usage",
                          "disk": "Daily storage usage"})  # fmt: skip

    def test_every_status_message_is_titled_by_cards(self):
        """Its header is the one cards.status builds and its fallback starts with its title; no
        other message carries the report's mark, so none is titled by hand."""
        for case, messages in channel_messages.posted().items():
            report = STATUS_CASES.get(case)
            for m in messages:
                heads = [b["text"]["text"] for b in m["blocks"] if b["type"] == "header"]
                with self.subTest(case=case, text=m["text"][:40]):
                    if report is None:
                        self.assertFalse(
                            any(h.startswith(emoji.REPORT) for h in heads), "not a status message"
                        )
                        continue
                    title = cards.status_title(report)
                    self.assertTrue(m["text"].startswith(f"{title} "), m["text"])
                    if not m.get("thread"):
                        self.assertEqual(len(heads), 1)
                        when = heads[0].removeprefix(f"{emoji.REPORT} {title}  ")
                        self.assertEqual(cards.status(report, when)["text"]["text"], heads[0])

    def test_the_source_writes_a_status_title_nowhere_but_cards(self):
        words = [cards.status_title(r) for r in cards.STATUS_MESSAGES]
        written = re.compile("[\"'](?:" + "|".join(map(re.escape, words)) + ")[\"' ]")
        for path in tracked("roles/*/files/*.py"):
            if path.name == "cards.py":
                continue
            text = path.read_text()
            with self.subTest(path.relative_to(ROOT).as_posix()):
                self.assertIsNone(written.search(text))
                self.assertNotRegex(text, r"header\([^)]*emoji\.REPORT")


class DayLogs(unittest.TestCase):
    def test_each_day_log_has_a_name_of_its_own_and_no_count(self):
        names = [name for name, _, _ in cards.DAY_LOGS.values()]
        self.assertEqual(len(set(names)), len(names), "one name per log")
        for key, (name, _, _) in cards.DAY_LOGS.items():
            text, blocks = cards.day_log(key, "2026-12-07", 3)
            with self.subTest(key):
                self.assertEqual(blocks[0], cards.title(name, "2026-12-07"))
                self.assertEqual(rich.read(blocks[1:]).split(",")[0].split()[0], "3")
                self.assertTrue(text.startswith(f"{name} 2026-12-07: 3 "), text)
        self.assertIn("1 notice,", cards.day_log("dm-log", "2026-12-07", 1)[0])
        with self.assertRaises(ValueError):
            cards.title("New bans: 3")

    def test_the_source_writes_a_day_log_title_nowhere_but_cards(self):
        written = re.compile(
            "[\"'](?:" + "|".join(re.escape(n) for n, _, _ in cards.DAY_LOGS.values()) + ")[\"' {]"
        )
        for path in tracked("roles/*/files/*.py"):
            if path.name != "cards.py":
                with self.subTest(path.relative_to(ROOT).as_posix()):
                    self.assertIsNone(written.search(path.read_text()))


if __name__ == "__main__":
    unittest.main()
