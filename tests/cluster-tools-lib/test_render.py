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
        got = [
            render.count(n) for n in (0, 9999, 10000, 250000, 244140, 50000000, 12345.6, 100000000, 150000000)
        ]
        self.assertEqual(
            got,
            [
                "0개",
                "9,999개",
                "1만 개",
                "25만 개",
                "244,140개",
                "5,000만 개",
                "12,346개",
                "1억 개",
                "1억 5,000만 개",
            ],
        )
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

    def test_each_boundary_has_one_line(self):
        """usage drew the headers' rule and its first group's divider under each other; sq
        had to ask for no headers' rule. The table keeps it now (2026-12-26)."""
        for cols in (40, 9):  # a table, and records where none fits
            with self.subTest(cols=cols):
                g = render.Grid(render.Theme(color=False, ascii=True, cols=cols), ["NAME", "VALUE"])
                for group in ("One", "Two"):
                    g.divider(group, "acc")
                    g.row([(group * 2, ""), ("12", "")])
                    g.rule()
                g.rule()
                g.row([("total", ""), ("24", "")])
                lines = g.render("T").splitlines()[1:]
                ruled = [set(x.strip()) <= {"-"} or "--" in x for x in lines]
                self.assertFalse([x for x, (a, b) in zip(lines, zip(ruled, ruled[1:])) if a and b], lines)
                self.assertEqual(sum(ruled), 3, lines)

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


class FitTests(unittest.TestCase):
    """2026-12-14: no table or note runs past the terminal's width. Free-text columns
    wrap, balanced; a table too wide even so, or too tall wrapped, shows records."""

    LIMIT = "every allocated GPU at 5% or less for over 2 h"

    def grid(self, cols):
        t = render.Theme(color=False, ascii=True, cols=cols)
        g = render.Grid(t, ["RULE", "MINE", "LIMIT", "STATE"], wrap=[0, 2])
        g.row([("Jobs leaving GPUs idle", ""), ("no GPU job", ""), (self.LIMIT, ""), ("ok", "")])
        g.row([("Tunnel programs", ""), ("none", ""), ("forbidden", ""), ("ok", "")])
        g.row([("  login01", ""), ("0", ""), ("100 sessions in 10 min", ""), ("ok", "")])
        return g

    def widest(self, text):
        return max(render.width(line) for line in text.splitlines())

    def test_a_character_wider_than_the_line_has_one_to_itself(self):
        """balanced tries ever narrower lines, down to one column, where a wide character
        never fitted: wrap cut nothing off the line and went on for ever."""
        self.assertEqual(render.wrap("가나", 1), ["가", "나"])
        self.assertEqual(render.balanced("가나", 2), ["가", "나"])

    def test_wrap_breaks_at_spaces_commas_and_slashes(self):
        self.assertEqual(render.wrap("100 sessions in 10 min", 12), ["100 sessions", "in 10 min"])
        self.assertEqual(render.wrap("high_t1,high_t2,low", 9), ["high_t1,", "high_t2,", "low"])
        self.assertEqual(render.wrap("/home/kim/runs", 6), ["/home/", "kim/", "runs"])
        self.assertEqual(render.wrap("abcdefghij", 4), ["abcd", "efgh", "ij"])
        self.assertEqual(render.wrap("60 days, /scratch", 10), ["60 days,", "/scratch"], "nor at its root")
        self.assertEqual(render.wrap("storage I/O share", 10), ["storage", "I/O share"])

    def test_balanced_cuts_no_word_that_fits(self):
        """2026-12-31: "medium," in eight columns became "medium" and ",high", as many lines."""
        self.assertEqual(render.balanced("low,medium,high", 8), ["low,", "medium,", "high"])

    def priced(self, cols):
        """A table with a column to cut, one to go without, a group and a tail."""
        g = render.Grid(render.Theme(color=False, cols=cols, ascii=True), ["ID", "NAME", "SPARE", "USED", "PLACE(WHY)"],
                        align="llrrl", clip={1: 6, 4: 5}, drop=("SPARE", render.Grid.TAIL, "USED", "GONE"),
                        groups=[("LOAD", 2, 3)], tail_header="SHARE", tail_width=5)  # fmt: skip
        g.row([(x, "") for x in ("17", "a-long-name", "22", "333", "(Dependency)")], tail="##### ")
        return [x.rstrip() for x in g.render("t").splitlines()]

    def test_a_narrower_table_cuts_names_then_goes_without_columns(self):
        """What a wider window shows, it shows beside all a narrower one did."""
        seen = set()
        for cols in range(26, 70):
            lines = self.priced(cols)
            self.assertLessEqual(max(map(len, lines)), cols, lines)
            if lines[1].strip().startswith("17"):  # a record
                self.assertFalse(seen, "never once a table fitted")
                continue
            head = next(x for x in lines if x.strip().startswith("ID"))
            now = set(head.replace("PLACE(WHY)", "PLACE").split())
            self.assertLessEqual(seen, now, cols)
            seen = now
        self.assertEqual(seen, {"ID", "NAME", "SPARE", "USED", "PLACE", "SHARE"})
        whole = self.priced(69)
        self.assertIn("a-long-name", whole[-1])
        self.assertIn("PLACE(WHY)", whole[2])
        cut = self.priced(42)
        self.assertIn("(Dependency)", cut[-1], "the first of CLIP is cut first")
        self.assertRegex(cut[-1], r"a-\S+~ ")

    def test_room_goes_where_it_saves_lines(self):
        """Each column gives what its text can spare, not each the same share."""
        g = render.Grid(render.Theme(color=False, cols=60, ascii=True), ["A", "B", "C"], wrap=(0, 1, 2))
        for a in ("one two", "three four five"):
            g.row(
                [(x, "") for x in (a, "ok", "a text of a few words that goes on for more than a line of it")]
            )
        lines = g.render("t").splitlines()
        self.assertEqual(len(lines), 3 + 2 * 2, lines)
        self.assertTrue(any("three four five" in x for x in lines), lines)

    def test_a_number_is_never_broken_at_its_commas(self):
        self.assertEqual(render.wrap("43/4,096, CPU 1", 8), ["43/", "4,096,", "CPU 1"])
        self.assertEqual(render.wrap("15,000,000 files", 12), ["15,000,000", "files"])
        self.assertEqual(render.wrap("357287,357288", 8), ["357287,", "357288"], "a list still breaks")

    def test_a_link_is_never_broken(self):
        """2026-12-15: the login banner printed its AI agents link in two lines, neither
        of which opened; a link longer than the line runs past it, whole."""
        url = "https://org.example.io/cluster-docs/policy/ai-agents/"
        self.assertEqual(render.wrap(url, 30), [url])
        self.assertEqual(render.wrap("see " + url + " now", 30), ["see", url, "now"])
        self.assertEqual(render.balanced(url, 30), [url])
        self.assertEqual(render.wrap("/home/kim/runs", 6), ["/home/", "kim/", "runs"], "a path still breaks")

    def test_a_wide_table_keeps_its_natural_form(self):
        out = self.grid(200).render("usage", [("the numbers", "")])
        self.assertIn(self.LIMIT, out)
        self.assertEqual(len(out.splitlines()), 6)

    def test_free_text_wraps_within_the_width_and_loses_nothing(self):
        for cols in (60, 70, 80):
            with self.subTest(cols=cols):
                out = self.grid(cols).render("usage", [("the numbers", "")])
                self.assertLessEqual(self.widest(out), cols)
                self.assertIn("RULE", out.splitlines()[1])  # still a table
                words = " ".join(x.strip() for x in out.splitlines())
                for word in self.LIMIT.split() + ["login01", "forbidden"]:
                    self.assertIn(word, words)

    def test_a_wrapped_cell_is_balanced(self):
        # At 21 columns plain wrapping leaves "min" alone on a line; balanced, the two
        # lines share the words.
        self.assertEqual(render.wrap("100 sessions in 10 min", 21), ["100 sessions in 10", "min"])
        cell = self.grid(80)._wrapped(2, [("100 sessions in 10 min", "")], 21)
        self.assertEqual([x[0][0] for x in cell], ["100 sessions", "in 10 min"])

    def test_too_narrow_a_width_shows_records(self):
        out = self.grid(36).render("usage", [("the numbers the rules act on", "")])
        self.assertLessEqual(self.widest(out), 36)
        lines = out.splitlines()
        self.assertEqual(lines[0].strip(), "|usage".replace("|", lines[0].strip()[0]))
        self.assertIn("the numbers the rules act on", lines[1])
        self.assertIn("  Tunnel programs", lines)
        self.assertIn("    LIMIT  forbidden", lines)
        self.assertIn("    login01", lines)  # a row under another stays under it
        self.assertIn("      MINE   0", lines)

    def test_a_note_wraps_with_a_hanging_indent(self):
        t = render.Theme(color=True, ascii=True, cols=30)
        out = t.note([("alice", "self"), (" submits as normal unless --qos says otherwise.", "sub")])
        lines = [plain(x) for x in out.splitlines()]
        self.assertTrue(all(len(x) <= 30 for x in lines), lines)
        self.assertTrue(lines[0].startswith("  alice submits"))
        self.assertTrue(all(x.startswith("    ") for x in lines[1:]))
        self.assertEqual(
            " ".join(x.strip() for x in lines), "alice submits as normal unless --qos says otherwise."
        )

    def test_a_heading_too_wide_puts_its_tally_under_the_title(self):
        t = render.Theme(color=False, ascii=True, cols=30)
        lines = t.section(
            "folders worth cleaning", 30, [("unused the longest first", ""), ("scanned", "")]
        ).splitlines()
        self.assertEqual(lines[0].strip()[1:], "folders worth cleaning")
        self.assertTrue(all(len(x) <= 30 for x in lines), lines)
        self.assertIn("unused the longest first", " ".join(lines[1:]))

    def test_a_banner_stands_above_a_section_across_the_width(self):
        for ascii_ in (False, True):
            t = render.Theme(color=False, ascii=ascii_, cols=40)
            band = t.banner("CLUSTER bass", 40)
            self.assertEqual(render.width(band), 40, band)
            self.assertIn(" CLUSTER bass ", band)
            self.assertNotEqual(band.strip()[0], t.section("CLUSTER bass", 40).strip()[0])
        t = render.Theme(color=True, cols=40)
        band = t.banner("CLUSTER bass", 40)
        self.assertIn("\033[7m", band, "reverse video: a band, not a coloured word")
        self.assertEqual(render.width(plain(band)), 40)


if __name__ == "__main__":
    unittest.main()
