"""A refusal of roles/maintenance's require_drained says how to drain the node
(maintenance_drain_hint). A playbook a hint names is one that drains: the BMC's chassis
power hint said playbooks/utilities/reboot.yml drains and waits for the jobs, and that
playbook only refuses a node that is not drained."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/lib"))
from repo_scan import tracked  # noqa: E402

HINT = re.compile(r"^([ \t]*)maintenance_drain_hint: >-\n((?:\1[ \t]+\S.*\n)+)", re.M)
PLAYBOOK = re.compile(r"playbooks/[\w/.-]+\.yml")


def hints():
    for path in (p for p in tracked("roles/*/tasks/*.yml") if len(p.relative_to(ROOT).parts) == 4):
        for m in HINT.finditer(path.read_text()):
            yield path.relative_to(ROOT), " ".join(m.group(2).split())


def drains(playbook):
    """Whether PLAYBOOK runs roles/maintenance's drain step."""
    return re.search(r"maintenance_steps:[^\n]*'drain'", (ROOT / playbook).read_text()) is not None


class DrainHints(unittest.TestCase):
    def test_a_playbook_a_hint_names_drains(self):
        found = list(hints())
        self.assertGreaterEqual(len(found), 4, "the hints are found")
        for path, hint in found:
            for playbook in PLAYBOOK.findall(hint):
                with self.subTest(path=str(path), playbook=playbook):
                    self.assertTrue((ROOT / playbook).is_file(), hint)
                    self.assertTrue(drains(playbook), f"{path}: {hint}")


if __name__ == "__main__":
    unittest.main()
