"""docs/README.md leads to every page of docs/, so none is written and then lost; and every
page keeps to plain punctuation, as the READMEs do (scripts/docs/readmes.py)."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts" / "deepops"), str(ROOT / "scripts" / "docs")]
import readmes  # noqa: E402
from repo_files import tracked  # noqa: E402

LINK = re.compile(r"\]\(([^)#\s]+\.md)")


class Index(unittest.TestCase):
    def test_every_page_is_listed(self):
        docs = ROOT / "docs"
        listed = {(docs / target).resolve() for target in LINK.findall((docs / "README.md").read_text())}
        pages = {p.resolve() for p in tracked("docs/*.md")} - {(docs / "README.md").resolve()}
        self.assertGreater(len(pages), 50, "the scan found nothing to check")
        self.assertEqual(
            sorted(str(p.relative_to(ROOT)) for p in pages - listed), [], "list it in docs/README.md"
        )

    def test_plain_punctuation(self):
        found = [
            f"{path.relative_to(ROOT)}:{number}: {name}"
            for path in tracked("*.md")
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
            for mark, name in readmes.BANNED.items()
            if mark in line
        ]
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
