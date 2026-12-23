"""deepops is public and site-agnostic: a line says what the code does and why, never
which site decided it or when. A note like "(owner 2026-12-14)" is a site's history in
every clone; 2026-12-15 found 561 such lines, and each day's work added more, because
nothing refused one. The site keeps its decisions in its own config repository.
"""

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from repo_scan import ROOT, tracked  # noqa: E402

# "owner" then a date or "decision", or the owner asking for a thing, on one line or wrapped onto the next behind a comment marker.
SEP = r"(?:[ \t]*\n[ \t]*(?:#+|//|\*|--|;)?[ \t]*|[ \t]+)"
OWNER_DATE = re.compile(
    rf"\bowner,?{SEP}(?:on{SEP})?20\d\d-\d\d-\d\d|\bowner{SEP}decision\b|\bthe{SEP}owner{SEP}(?:asked|decided){SEP}(?:for|on|that)\b",
    re.I,
)
# This file names the pattern it refuses.
SELF = Path(__file__).resolve()


def findings(text):
    """(line number, line) of each owner-and-date note in TEXT."""
    return [
        (text.count("\n", 0, m.start()) + 1, text[m.start() : m.end()].splitlines()[0])
        for m in OWNER_DATE.finditer(text)
    ]


class NoSiteHistory(unittest.TestCase):
    def test_the_pattern_finds_the_forms_seen(self):
        for text in (
            "x (owner 2026-12-14).",
            "# a rule (the ladder,\n# owner 2026-12-14), more",
            "Owner 2026-12-01: the weekly summary",
            "(owner, 2026-11-29)",
            "only by DM (owner decision 12)",
            "(the owner asked for\n    # it, after the pages' word)",
        ):
            self.assertTrue(findings(text), text)
        self.assertFalse(findings("the file's owner, 0644 and root"))

    def test_no_tracked_file_names_a_site_decision_and_its_date(self):
        found, scanned = [], 0
        for path in tracked("*", ":!submodules", ":!roles/galaxy"):
            if path.resolve() == SELF:
                continue
            try:
                text = path.read_text()
            except (UnicodeDecodeError, OSError, IsADirectoryError):
                continue
            scanned += 1
            found += [f"{path.relative_to(ROOT)}:{n}: {line.strip()}" for n, line in findings(text)]
        self.assertGreater(scanned, 1000, "the scan saw the repository")
        self.assertEqual(found, [], "say what the code does and why; the site's config keeps who and when")


if __name__ == "__main__":
    unittest.main()
