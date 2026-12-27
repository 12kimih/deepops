"""enforcement_mode (plugins/filter/enforcement.py): a rule's mode setting, anything else a stop
naming the setting."""

import importlib.util
import unittest
from pathlib import Path

from ansible.errors import AnsibleFilterError

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "enforcement_filter", ROOT / "plugins" / "filter" / "enforcement.py"
)
f = importlib.util.module_from_spec(spec)
spec.loader.exec_module(f)


class EnforcementMode(unittest.TestCase):
    def test_settings(self):
        for value in ("enforce", "report", "off"):
            self.assertEqual(f.enforcement_mode(value), value)

    def test_anything_else_stops_the_deploy(self):
        with self.assertRaisesRegex(AnsibleFilterError, "scratch_space_purge is one of enforce, report, off"):
            f.enforcement_mode("yes please", "scratch_space_purge")
        with self.assertRaisesRegex(
            AnsibleFilterError, "purge is one of .*, not False .write .off. in quotes"
        ):
            f.enforcement_mode(False, "purge")  # an unquoted off


if __name__ == "__main__":
    unittest.main()
