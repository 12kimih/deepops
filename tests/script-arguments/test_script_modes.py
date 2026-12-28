"""A script a page or a skill runs by its path (./scripts/...) is executable: the monitoring
installer was not, so its guide's own line failed (found in a lab, 2026-12-28)."""

import os
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
from repo_files import tracked  # noqa: E402

RUN = re.compile(r"(?:^|[\s`])\./(scripts/[\w./-]+\.(?:sh|py))\b")


class Modes(unittest.TestCase):
    def test_every_script_run_by_its_path_is_executable(self):
        run = {}
        for page in tracked("*.md"):
            for script in RUN.findall(page.read_text()):
                run.setdefault(script, page.relative_to(ROOT).as_posix())
        self.assertGreater(len(run), 5)
        for script, page in sorted(run.items()):
            with self.subTest(script=script, page=page):
                self.assertTrue(os.access(ROOT / script, os.X_OK))


if __name__ == "__main__":
    unittest.main()
