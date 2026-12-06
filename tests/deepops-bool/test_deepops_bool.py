"""plugins/module_utils/deepops_bool.py reads a value as ansible-core's bool filter does,
the one reader of switches outside a template (components, textfile_keep, the docs)."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "plugins" / "module_utils"))
from deepops_bool import FALSE, TRUE, to_bool  # noqa: E402

from ansible.plugins.filter import core  # noqa: E402


class SameAsAnsible(unittest.TestCase):
    def test_the_words_are_the_filters(self):
        self.assertEqual((set(TRUE), set(FALSE)), (core._valid_bool_true, core._valid_bool_false))

    def test_each_value_reads_as_the_filter_reads_it(self):
        for value in (True, False, 1, 0, "Yes", "OFF", "1", "0", "y", "t", "enabled", "", None, 2, "2"):
            with self.subTest(value=value):
                self.assertEqual(to_bool(value), core.to_bool(value))

    def test_strict_refuses_what_the_filter_only_coerces(self):
        for value in ("y", "t", "enabled", "", None, 2):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "not a boolean"):
                to_bool(value, strict=True)
        self.assertTrue(to_bool("TRUE", strict=True))


if __name__ == "__main__":
    unittest.main()
