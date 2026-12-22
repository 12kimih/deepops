"""scripts/docs/site/llms.py: the site map and the full text for AI agents."""

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sitekit  # noqa: E402
import llms  # noqa: E402
import urls  # noqa: E402


class LlmsTests(unittest.TestCase):
    def test_the_map_lists_every_page_of_the_navigation(self):
        with sitekit.site() as root:
            text = llms.llms(root)
            pages, project = llms.nav(root)
        self.assertTrue(text.startswith(f"# {project['site_name']}\n"))
        for _, page in pages:
            url = urls.page_url("https://docs.example.org/", "index.md", page)
            self.assertIn(f"]({url})", text, page)

    def test_the_summary_ends_at_the_sentence_not_at_a_word_in_da(self):
        text = "# 제목\n\n[기초](a.md)보다 **자세히**\n정리했습니다. 둘째 문장입니다.\n"
        self.assertEqual(llms.summary(text), ("제목", "기초보다 자세히 정리했습니다."))

    def test_the_full_text_is_self_contained(self):
        with sitekit.site() as root:
            text = llms.llms_full(root)
        self.assertNotIn("--8<--", text)
        self.assertNotIn("!!! ", text)
        self.assertIsNone(re.search(r"\]\((?!https?://|#)[^)]*\)", text), "relative link left")
        self.assertIn("`sbatch`", text, "snippets included")


if __name__ == "__main__":
    unittest.main()
