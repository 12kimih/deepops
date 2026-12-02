"""cluster_bot.restyle on messages as Slack holds them (fake_slack.stored: its own block
ids and flags, rich text split its own way). 2026-12-03: two rules compared what they
drew with the stored JSON, never equal, and edited the same messages on every run. Every
earlier message the code posted (restyle's fixtures), restyled, stored as Slack stores
it and read back, takes no rule a second time; and a message already in today's look,
stored, takes none at all."""

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "roles/cluster_tools_lib/files"), str(ROOT / "roles/cluster_bot/files"),
                str(ROOT / "tests/lib"), str(Path(__file__).parent)]  # fmt: skip
import restyle_cases  # noqa: E402
from cluster_bot import restyle  # noqa: E402
from cluster_tools import rich, slack  # noqa: E402  (bound here: restyle_cases.Package swaps modules)
from fake_slack import stored  # noqa: E402
from test_restyle import FIXTURES, kst  # noqa: E402


def as_slack_holds(m, salt):
    return {**m, "blocks": stored(m.get("blocks"), salt)}


class Stored(unittest.TestCase):
    def setUp(self):
        from cluster_tools import site, usage_report

        with kst(), mock.patch.object(site, "info", lambda path=None: {}), \
                mock.patch.object(usage_report, "load", usage_report.load):  # fmt: skip
            pkg = restyle_cases.Package("cluster_tools")
            self.ctx = restyle.Context(
                hidden=restyle_cases.hidden(pkg), hours=lambda start, end: restyle_cases.WEEK
            )
            self.today = {case: (restyle_cases.TODAY.get(case) or restyle_cases.CASES[case])(pkg)
                          for case in {restyle_cases.case_of(p) for p in FIXTURES.glob("*.json")}}  # fmt: skip

    def restyled(self, msgs, salt):
        thread = tuple(as_slack_holds(m, f"{salt}{i}") for i, m in enumerate(msgs) if m.get("thread"))
        ctx = self.ctx
        return [restyle.restyled(as_slack_holds(m, f"{salt}{i}"), ctx if m.get("thread") else ctx._replace(thread=thread))
                for i, m in enumerate(msgs)]  # fmt: skip

    def test_a_second_run_on_what_slack_holds_changes_nothing(self):
        for path in sorted(FIXTURES.glob("*.json")):
            old = json.loads(path.read_text())
            msgs = old.get("messages") or [old]
            if restyle_cases.case_of(path) == "weekly-empty":
                continue  # its own context (no hours): the main fixture test covers it
            with self.subTest(path.name), kst():
                once = [m for m, _ in self.restyled(msgs, "a")]
                again = [names for _, names in self.restyled(once, "b")]
                self.assertEqual(again, [[]] * len(msgs))

    def test_todays_look_as_slack_holds_it_takes_no_rule(self):
        for case, msgs in sorted(self.today.items()):
            if case == "weekly-empty":
                continue
            with self.subTest(case), kst():
                self.assertEqual([names for _, names in self.restyled(msgs, "t")], [[]] * len(msgs))


class StoredRead(unittest.TestCase):
    def test_a_stored_table_reads_whole(self):
        """A code block Slack holds in several elements reads as the whole table (rich's
        readers took the first element alone, and a disk card's thread read as no rows)."""
        table = slack.table(("user", "size"), [("alice", "9T"), ("bob", "1T")])
        sent = rich.blocks(f"**m1:/home table**\n{table}")
        held = stored(sent)
        held[0]["elements"][-1]["elements"] = [{"type": "text", "text": line + "\n"} for line in
                                               table.strip("`\n").split("\n")]  # fmt: skip
        self.assertEqual(rich.read(held).rstrip("\n`"), rich.read(sent).rstrip("\n`"))
        self.assertIn("bob", rich.read(held))


if __name__ == "__main__":
    unittest.main()
