"""Every apt-get run of deepops' own scripts carries deepops_apt_mark (roles/deepops_paths),
as the roles' do, so apt's history tells it from a person's (roles/host_drift): setup.sh's
install of the checks' tools read as a hand install on the head node (2026-12-09)."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import tracked  # noqa: E402

# A command line that runs apt-get as root (sudo, or setup.sh's as_sudo), not a message.
RUN = re.compile(r"^\s*(?:as_)?sudo\b.*\bapt-get\b")
MARKED = re.compile(r"APT_RUN|DeepOps::Run=")


class AptMarks(unittest.TestCase):
    def test_every_scripts_apt_run_is_marked(self):
        unmarked = [
            f"{path.relative_to(ROOT)}:{n}"
            for path in tracked("scripts")
            if path.suffix == ".sh"
            for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1)
            if RUN.search(line) and not MARKED.search(line)
        ]
        self.assertEqual(unmarked, [], 'run it as setup.sh does: "${APT_RUN[@]}"')

    def test_setup_reads_the_mark_where_the_roles_do(self):
        mark = re.search(
            r'^deepops_apt_mark: "(.*)"$', (ROOT / "roles/deepops_paths/defaults/main.yml").read_text(), re.M
        )
        self.assertIsNotNone(mark, "setup.sh reads this line")
        self.assertIn("roles/deepops_paths/defaults/main.yml", (ROOT / "scripts/setup.sh").read_text())


if __name__ == "__main__":
    unittest.main()
