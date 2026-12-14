"""Every action a workflow runs is pinned to a commit, its release named beside it.

A tag (v7) is a name its owner may move; a workflow that runs by it runs whatever the tag
points at that day, with the repository's token. GitHub's hardening guide pins each
third-party action to a full commit SHA. 2026-12-14 audit: deepops' own workflows ran by
tag while the docs sites' workflow (scripts/docs/site/workflow.yml) was pinned."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import tracked  # noqa: E402

USES = re.compile(r"^\s*(?:-\s+)?uses:\s*(\S+)(.*)$")
PINNED = re.compile(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}")
RELEASE = re.compile(r"\s+#\s+v\d+(?:\.\d+){0,2}\s*$")


def workflows():
    return tracked(".github/workflows/*.yml", "scripts/docs/site/workflow.yml")


class Pinned(unittest.TestCase):
    def test_every_action_runs_by_commit_with_its_release_named(self):
        found = []
        for path in workflows():
            for number, line in enumerate(path.read_text().splitlines(), 1):
                m = USES.match(line)
                if not m or m.group(1).startswith("./"):
                    continue
                if not PINNED.fullmatch(m.group(1)) or not RELEASE.fullmatch(m.group(2)):
                    found.append(f"{path.relative_to(ROOT)}:{number}: {m.group(1)}")
        self.assertEqual(found, [], "pin each to its release's commit: uses: owner/repo@SHA  # vX.Y.Z")


if __name__ == "__main__":
    unittest.main()
