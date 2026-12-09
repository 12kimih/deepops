"""blocks.plain: an export of the pages (the agent rules, llms-full.txt, the Slack
notices) drops the generated blocks' markers and nothing else. Its pattern took the line
end after every END marker, so an inline value at the end of a line glued the next line
onto it: a list item of the agent rules, the item after the rule on jobs leaving their
GPUs idle in a notice posted to Slack, and the blank line after each block (2026-11-27)."""

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sitekit  # noqa: E402
import agent_rules  # noqa: E402
import blocks  # noqa: E402
import llms  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "deepops"))
import repo_files  # noqa: E402

# A list item joined onto the text before it: words, two spaces or more, then "- ".
GLUED = re.compile(r"\S {2,}- \S")


def expected(text):
    """TEXT's lines, a line holding only a marker gone, every other line without markers."""
    lines = [line for line in text.split("\n") if not blocks.MARKER_LINE.match(line + "\n")]
    return blocks.MARKERS.sub("", "\n".join(lines))


class Plain(unittest.TestCase):
    def test_an_inline_value_at_a_line_end_keeps_the_line_end(self):
        page = "- a <!-- BEGIN GENERATED: x -->v<!-- END GENERATED: x -->\n- b\n"
        self.assertEqual(blocks.plain(page), "- a v\n- b\n")

    def test_a_block_goes_with_its_marker_lines_and_the_blank_line_after_stays(self):
        page = "a\n  <!-- BEGIN GENERATED: x -->\n  v\n  <!-- END GENERATED: x -->\n\nb\n"
        self.assertEqual(blocks.plain(page), "a\n  v\n\nb\n")

    def test_every_page_keeps_every_line(self):
        with sitekit.site() as root:
            pages = repo_files.tracked("docs/*.md", "snippets/*.md", "slack/*.md", root=root)
            self.assertGreater(len(pages), 5)
            for page in pages:
                text = page.read_text()
                self.assertEqual(blocks.plain(text), expected(text), page)

    def test_the_exports_join_no_list_item_onto_a_line(self):
        with sitekit.site() as root:
            for name, text in (
                ("agents/AGENTS.md", agent_rules.export(root)),
                ("llms-full.txt", llms.llms_full(root)),
            ):
                glued = [line for line in text.splitlines() if GLUED.search(line) and "|" not in line]
                self.assertEqual(glued, [], name)


if __name__ == "__main__":
    unittest.main()
