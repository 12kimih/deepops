"""Unit tests for cluster_tools.banner (roles/cluster_tools_lib): the login banner."""

import io
import json
import re
import subprocess
import sys
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import banner, render  # noqa: E402

ANSI = re.compile(r"\033\[[0-9;]*m")
COMMANDS = [{"name": "sq", "text": "queue and node usage"}, {"name": "qos", "text": "your QoS"}]
LINKS = [{"name": "guide", "text": "https://example.org/docs/"}]


def shown(script):
    """What a login prints: the fragment run by sh."""
    return subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=True).stdout


class BannerTests(unittest.TestCase):
    def test_layout(self):
        out = shown(banner.script("my cluster", COMMANDS, LINKS, color=False)).splitlines()
        self.assertEqual(out[1], "  ▎my cluster")
        self.assertEqual(out[3], "   sq     queue and node usage")
        self.assertEqual(out[6], "   guide  https://example.org/docs/")
        self.assertEqual(len(out[2].strip()), 3 + len("guide") + len("https://example.org/docs/"))

    def test_text_is_printed_as_written_never_run(self):
        title = "it's $HOME and `id` and $(whoami)"
        out = shown(banner.script(title, COMMANDS, color=False))
        self.assertIn(title, out)

    def test_colours_come_from_the_shared_palette(self):
        script = banner.script("t", COMMANDS, LINKS, flavour="latte")
        for role in ("acc", "part", "info", "sub", "rule"):
            self.assertIn(render.Theme("latte").c[role], script)
        self.assertEqual(ANSI.sub("", shown(script)), shown(banner.script("t", COMMANDS, LINKS, color=False)))

    def test_a_command_named_alone_says_what_its_own_definition_says(self):
        from cluster_tools import sq, usage

        out = shown(banner.script("t", ["sq", "usage", {"name": "sinfo", "text": "nodes"}], color=False))
        self.assertIn(sq.COMMAND.summary, out)
        self.assertIn(usage.COMMAND.summary, out)
        self.assertIn("sinfo", out)
        with self.assertRaisesRegex(ValueError, "no command 'no-such-command'"):
            banner.script("t", ["no-such-command"], color=False)

    def test_settings_it_cannot_draw_are_one_line(self):
        """Each was a traceback in the deploy's output."""
        row = {"name": "a", "text": "b"}
        for given, why in (
            ("{", "-: not JSON: "),
            ("[]", "-: not a JSON object"),
            ("{}", "-: title is missing or not a str"),
            ({"title": "t", "colour": True}, "-: colour: not a setting of this tool"),
            ({"title": "t", "form": "html"}, "form is one of script, text, not 'html'"),
            ({"title": "t", "flavour": "solarized"}, "unknown flavour 'solarized'; choose one of mocha"),
            ({"title": "a\nb"}, "banner title: 'a\\nb' holds a control character"),
            ({"title": "t", "commands": ["render"]}, "banner: no command 'render'"),
            ({"title": "t", "commands": [5]}, "banner: no command 5"),
            ({"title": "t", "commands": [row, {"name": "x"}]}, "banner row {'name': 'x'}: it has a name"),
        ):
            with self.subTest(given=given), mock.patch.object(sys, "stderr", io.StringIO()) as err, \
                    mock.patch.object(sys, "stdout", io.StringIO()) as out, \
                    mock.patch.object(sys, "stdin", io.StringIO(given if isinstance(given, str) else json.dumps(given))):  # fmt: skip
                self.assertEqual((banner.main(), out.getvalue()), (2, ""))
                self.assertTrue(err.getvalue().startswith(f"banner: {why}"), err.getvalue())
                self.assertEqual(err.getvalue().count("\n"), 1)

    def test_unknown_flavour_fails_loudly(self):
        with self.assertRaisesRegex(ValueError, "unknown flavour"):
            banner.script("t", COMMANDS, flavour="solarized")

    def test_multi_line_text_is_refused(self):
        # A newline would let a line read BANNER and run the rest as shell.
        for kw in (
            {"title": "Hi\nBANNER"},
            {"title": "Hi", "commands": [{"name": "sq", "text": "q\nBANNER\necho RAN"}]},
        ):
            with self.assertRaisesRegex(ValueError, "control character"):
                banner.script(color=False, **kw)

    def test_the_text_is_what_the_fragment_prints(self):
        """pam_motd (the RHEL family) prints the text as it stands; update-motd (Debian)
        runs the fragment: both show the same banner, to the byte, and end on a blank
        line, so "Last login" and the prompt stand apart from it."""
        for color in (True, False):
            with self.subTest(color=color):
                text = banner.text("t", COMMANDS, LINKS, color=color)
                self.assertEqual(text, shown(banner.script("t", COMMANDS, LINKS, color=color)))
                self.assertTrue(text.startswith("\n") and text.endswith("\n\n"), repr(text[-20:]))

    def test_main_writes_the_form_asked(self):
        settings = {"title": "t", "commands": COMMANDS, "links": LINKS, "color": False}
        for form, want in (("script", banner.script), ("text", banner.text), (None, banner.script)):
            with self.subTest(form=form):
                given = settings | ({"form": form} if form else {})
                with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(given))), \
                        mock.patch.object(sys, "stdout", io.StringIO()) as out:  # fmt: skip
                    self.assertEqual(banner.main(), 0)
                self.assertEqual(json.loads(out.getvalue()), want(**settings))

    def test_every_line_fits_a_terminal_as_it_opens(self):
        """2026-12-14: the sq row made the banner 84 columns wide; a long text continues
        under its own column, and the rule spans what is drawn."""
        long = [
            {
                "name": "AI agents",
                "text": "the Slurm queue, who holds what, and what each partition pool has left",
            }
        ]
        out = banner.text("t", COMMANDS + long, LINKS, color=False).splitlines()
        self.assertLessEqual(max(map(len, out)), banner.COLUMNS, out)
        at = next(i for i, line in enumerate(out) if line.startswith("   AI agents"))
        self.assertTrue(out[at + 1].startswith(" " * (3 + len("AI agents") + 2)), out[at + 1])
        self.assertIn("left", out[at + 1])
        self.assertGreater(len(out[at + 1].split()), 1, "balanced: no word alone on the last line")
        self.assertEqual(len(out[2].strip()), max(len(line) for line in out) - 2)

    def test_a_link_is_one_line_however_long(self):
        """2026-12-15: beside a long name the AI agents link broke after its host, and
        neither line opened the page."""
        url = "https://organisation.example.io/organisation-cluster-docs/policy/ai-agents/"
        links = [{"name": "/sw/examples", "text": "worked job examples"}, {"name": "AI agents", "text": url}]
        out = banner.text("t", COMMANDS, links, color=False).splitlines()
        self.assertTrue(any(line.endswith(url) for line in out), out)

    def test_a_row_named_like_the_terminator_cannot_end_the_text(self):
        rows = [{"name": "BANNER", "text": "x"}, {"name": "y", "text": "BANNER"}]
        out = shown(banner.script("t", rows, LINKS, color=False))
        self.assertIn("https://example.org/docs/", out)


if __name__ == "__main__":
    unittest.main()
