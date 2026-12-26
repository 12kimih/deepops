"""cluster_bot.canvases: a canvas beside the channel's own is kept as its caller writes it, made
once, found again without its record, never one of another title, and no table in it is
longer than Slack takes."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "roles/cluster_bot/files"), str(ROOT / "roles/cluster_tools_lib/files"),
                str(ROOT / "tests/lib")]  # fmt: skip
from cluster_bot import canvases  # noqa: E402
from cluster_tools import slack as cluster_slack  # noqa: E402
from fake_slack import FakeChannel, poster  # noqa: E402


class Keep(unittest.TestCase):
    def setUp(self):
        self.slack, self.said = FakeChannel(), []
        self.board = self.slack.canvases

    def keep(self, held=None, title="A list", text="one", today="2026-01-01", main=False, others=()):
        return canvases.keep(
            self.slack, "C1", lambda: self.slack.call("conversations.info", channel="C1")["channel"],
            held, title, text, today, self.said.append, main=main, others=others,
        )  # fmt: skip

    def test_two_canvases_of_one_channel_stand_beside_each_other(self):
        guide = self.keep(title="The guide", main=True, others=("A list",))
        held = self.keep()
        self.assertEqual(sorted(self.board.of("C1")), ["A list", "The guide"])
        self.assertEqual({c["access"] for c in self.board.by_id.values()}, {"read"})
        done = len(self.board.calls)
        self.assertEqual((self.keep(held), self.keep(guide, "The guide", main=True)), (held, guide))
        self.assertEqual(len(self.board.calls), done, "nothing to do")

    def test_a_lost_record_takes_the_tab_of_its_title_and_no_other(self):
        guide = self.keep(title="The guide", main=True)
        held = self.keep()
        again = self.keep(text="two")
        self.assertEqual(again["id"], held["id"])
        self.assertEqual(self.board.by_id[held["id"]]["markdown"], "two")
        # The guide's record lost, its tab under an older title: the list is not taken for it.
        self.board.by_id[guide["id"]]["tab"] = "An older title"
        found = self.keep(title="The guide", main=True, others=("A list",), text="three")
        self.assertEqual(found["id"], guide["id"])
        self.assertEqual(self.board.by_id[held["id"]]["markdown"], "two")

    def test_a_canvas_deleted_in_slack_is_made_again(self):
        held = self.keep()
        self.board.by_id.clear()
        new = self.keep(held, today="2026-01-02")
        self.assertEqual(list(self.board.by_id), [new["id"]])

    def test_a_canvas_that_is_no_tab_is_a_failure_and_does_not_stay(self):
        call = self.slack.call

        def untabbed(method, **p):
            return {
                **call(method, **p),
                **({"warning": canvases.NOT_A_TAB} if method == "canvases.create" else {}),
            }

        self.slack.call = untabbed
        with self.assertRaisesRegex(cluster_slack.Error, canvases.NOT_A_TAB):
            self.keep()
        self.assertEqual(self.board.by_id, {}, "one nobody would find")

    def test_a_cluster_that_tells_nobody_may_keep_them(self):
        """Its client refuses every method not known to reach no person."""
        self.slack = poster(self.slack, tells=False)
        self.keep()
        self.assertEqual(list(self.board.of("C1")), ["A list"])


class Tables(unittest.TestCase):
    def test_a_long_table_is_cut_where_slack_would_refuse_it(self):
        rows = [(f"{i:03d}", "a|b", "c", "d") for i in range(150)]
        out = canvases.tables(("A", "B", "C", "D"), rows, lambda part: f"{part[0][0]} to {part[-1][0]}")
        self.assertEqual([line for line in out.splitlines() if line.startswith("#")],
                         ["### 000 to 073", "### 074 to 147", "### 148 to 149"])  # fmt: skip
        self.assertEqual(out.count("| a\\|b |"), 150, "a bar in a cell starts no other")
        self.assertNotIn("#", canvases.tables(("A", "B", "C", "D"), rows[:74], str), "one table, no heading")
        with self.assertRaises(ValueError):
            canvases.table(("A", "B", "C", "D"), rows)


if __name__ == "__main__":
    unittest.main()
