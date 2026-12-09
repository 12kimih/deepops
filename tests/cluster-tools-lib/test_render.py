"""Unit tests for cluster_tools.render (roles/cluster_tools_lib), no terminal needed."""

import io
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import render  # noqa: E402

ANSI = re.compile(r"\033\[[0-9;]*m")


def plain(s):
    return ANSI.sub("", s)


class ColourTests(unittest.TestCase):
    def test_reference_points(self):
        self.assertEqual(render.x256(255, 255, 255), 231)
        self.assertEqual(render.x256(0, 0, 0), 16)
        self.assertEqual(render.x16(*render.rgb(render.PALETTES["mocha"]["green"])), 92)
        self.assertEqual(render.x16(*render.rgb(render.PALETTES["latte"]["red"])), 31)
        self.assertEqual(render.x16(*render.rgb(render.PALETTES["mocha"]["text"])), 37)

    def test_every_role_resolves_in_every_flavour(self):
        for f in render.FLAVOURS:
            for depth in (24, 256, 16):
                t = render.Theme(f, color=True, depth=depth)
                self.assertTrue(all(t.c[r].startswith("\033[") for r in render.ROLES))

    def test_no_colour_means_no_escape(self):
        t = render.Theme(color=False)
        self.assertEqual(t.paint("crit", "x"), "x")
        self.assertEqual(t.bar(1, 2, 4), "##--" if t.ascii else "██░░")

    def test_flavour_names(self):
        self.assertEqual(render.flavour_name("Frappé"), "frappe")
        self.assertIsNone(render.flavour_name("solarized"))


class DurationTests(unittest.TestCase):
    def test_squeue_form_and_limit_form(self):
        self.assertEqual([render.duration(x) for x in (59, 3599, 3600, 93784)],
                         ["0:59", "59:59", "1:00:00", "1-02:03:04"])  # fmt: skip
        self.assertEqual([render.duration(x, short=False) for x in (59, 86400)], ["00:00:59", "1-00:00:00"])


class SizeTests(unittest.TestCase):
    def test_binary_units_three_figures(self):
        sizes = (0, 512, 1536, 20 * 2**30, 120 * 2**30, 1.25 * 2**40, 1023 * 2**30, 3 * 2**50)
        self.assertEqual([render.size(n) for n in sizes],
                         ["0", "512B", "1.5K", "20G", "120G", "1.25T", "1023G", "3P"])  # fmt: skip
        self.assertEqual(render.size(-5 * 2**30), "-5G")
        self.assertEqual(render.size(999.6 * 2**30), "1000G")


class CountTests(unittest.TestCase):
    def test_a_round_count_in_man_and_any_other_with_commas(self):
        """2026-12-09: one notice said 파일 5,000만 개 and 244,140개; the bot 50,000,000개."""
        got = [render.count(n) for n in (0, 9999, 10000, 250000, 244140, 50000000, 12345.6)]
        self.assertEqual(got, ["0개", "9,999개", "1만 개", "25만 개", "244,140개", "5,000만 개", "12,346개"])
        self.assertEqual(render.files(25000000), "파일 2,500만 개")


class WidthTests(unittest.TestCase):
    def test_wide_and_combining(self):
        self.assertEqual(render.width("ab"), 2)
        self.assertEqual(render.width("한글"), 4)
        self.assertEqual(render.width("é"), 1)

    def test_trunc_and_pad(self):
        self.assertEqual(render.trunc("abcdef", 4), "abc~")
        self.assertEqual(render.trunc("한글한글", 5), "한글~")
        self.assertEqual(render.trunc("abc", 4), "abc")
        self.assertEqual(render.pad("ab", 4, "r"), "  ab")


class BarAndLoadTests(unittest.TestCase):
    def setUp(self):
        self.t = render.Theme(color=False, ascii=True)

    def test_bar(self):
        self.assertEqual(self.t.bar(0, 10, 10), "-" * 10)
        self.assertEqual(self.t.bar(1, 1000, 10), "#" + "-" * 9)  # any use shows
        self.assertEqual(self.t.bar(20, 10, 4), "####")  # clamped
        self.assertEqual(self.t.bar(3, 0, 4), "    ")  # no such resource

    def test_load_thresholds(self):
        self.assertEqual(
            [self.t.load(u, 100) for u in (0, 10, 50, 80, 95)], ["faint", "ok", "warn", "hot", "crit"]
        )
        self.assertEqual(self.t.load(1, 0), "faint")

    def test_tone_ladder(self):
        self.assertEqual(
            [self.t.tone(s) for s in (0, 1, 2, 3, 9)], ["text", "sub", "muted", "faint", "faint"]
        )


class GridTests(unittest.TestCase):
    def test_alignment_follows_plain_text(self):
        for color in (False, True):
            t = render.Theme(color=color, ascii=True, cols=80)
            g = render.Grid(t, ["NAME", "N"], align=["l", "r"])
            g.row([("alpha", "text"), ("3", "ok")])
            g.row([("b", "crit"), ("12", "")], gutter=(">", "self"))
            lines = [plain(x) for x in g.render("T", [("2 rows", "sub")]).splitlines()]
            self.assertEqual(lines[1], "  NAME   N")
            self.assertEqual(lines[3], "  alpha  3")
            self.assertEqual(lines[4], "> b     12")

    def test_multi_piece_cells_and_total(self):
        t = render.Theme(color=True, ascii=True, cols=80)
        g = render.Grid(t, ["GPU"], align=["l"])
        g.row([[("3/8", "warn"), (" ", "")] + t.bar_pieces(3, 8, 4)])
        g.row([("12/16", "ok")])
        self.assertEqual(g.widths(), [8])
        self.assertEqual(g.total(), 10)
        lines = [plain(x) for x in g.render("T").splitlines()]
        self.assertEqual(lines[3], "  3/8 ##--")  # 1.5 of 4 rounds up
        self.assertEqual(lines[4], "  12/16")

    def test_heading_widens_a_narrow_table(self):
        t = render.Theme(color=False, ascii=True)
        g = render.Grid(t, ["A"])
        g.row([("x", "")])
        head = g.render("WHY", [("17 jobs waiting", "")]).splitlines()[0]
        self.assertIn("WHY   17 jobs waiting", head)

    def test_detect_respects_never_and_columns(self):
        t = render.detect(color_when="never", stream=io.StringIO(), env={"COLUMNS": "77", "LANG": "C.UTF-8"})
        self.assertFalse(t.color)
        self.assertEqual(t.cols, 77)
        self.assertFalse(t.ascii)
        self.assertTrue(render.detect(stream=io.StringIO(), env={"LANG": "C"}).ascii)


class PunctuationTests(unittest.TestCase):
    def test_no_typographic_punctuation_in_glyphs(self):
        for ascii in (False, True):
            glyphs = "".join(render.Theme(ascii=ascii).g.values())
            self.assertIsNone(re.search("[–—·…]", glyphs))


class GroupTests(unittest.TestCase):
    """Grid's column groups: a label line over the columns it names, never narrower than
    its label, the columns widened evenly."""

    def setUp(self):
        self.t = render.Theme(color=False, ascii=True)

    def test_a_group_label_sits_over_its_columns(self):
        g = render.Grid(self.t, ["USER", "HIGH", "LOW"], align=["l", "r", "r"], groups=[("A10", 1, 2)])
        g.row([("alice", ""), ("6", ""), ("-", "")])
        lines = g.render("USERS").splitlines()
        group, head = lines[1], lines[2]
        self.assertEqual(group.strip(), "- A10 --")
        self.assertEqual(group.index("-"), head.index("HIGH"))
        self.assertEqual(len(group), len(head.rstrip()))

    def test_a_long_label_widens_its_columns_evenly(self):
        # 1 + 1 + a space is 8 short of the 11 that "- A30 GPU -" needs: 4 each.
        g = render.Grid(self.t, ["A", "B"], groups=[("A30 GPU", 0, 1)])
        self.assertEqual(g.widths(), [5, 5])


if __name__ == "__main__":
    unittest.main()
