"""scripts/deepops/upstream.py reads every pin as its tools read it: a Python
requirement as pip does, a tag pattern's optional parts as absent numbers."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import repo_scan  # noqa: E402, F401  (puts scripts/deepops on the path)
import plugin_modules  # noqa: E402

upstream = plugin_modules.load("scripts/deepops/upstream.py", "upstream_under_test")


class PythonPins(unittest.TestCase):
    def test_a_pin_with_extras_is_its_package(self):
        """ara[server]==1.8.0 was left out: its pin was never compared with PyPI."""
        text = (
            '[project]\ndependencies = ["ara[server]==1.8.0", "ruamel.yaml==0.19.1", "loose>=1"]\n'
            '[dependency-groups]\ndev = ["molecule-plugins[docker] == 26.11.0", {include-group = "x"}]\n'
        )
        self.assertEqual(
            [(name, version) for name, version, *_ in upstream.python_pins(text)],
            [("ara", "1.8.0"), ("ruamel.yaml", "0.19.1"), ("molecule-plugins", "26.11.0")],
        )

    def test_the_repository_s_pins_are_all_read(self):
        names = {name for name, *_ in upstream.python_pins()}
        self.assertIn("ara", names)
        self.assertIn("ansible-core", names)


class Tags(unittest.TestCase):
    def test_an_optional_group_that_took_nothing_is_no_number(self):
        """v1.3 against v(\\d+)\\.(\\d+)(?:\\.(\\d+))? raised a TypeError on its None."""
        pattern = r"v(\d+)\.(\d+)(?:\.(\d+))?"
        self.assertEqual(upstream.newest_tag(["v1.2", "v1.3", "v1.2.9", "x"], pattern), "1.3")
        self.assertEqual(upstream.newest_tag(["v1.3", "v1.3.1"], pattern), "1.3.1")
        self.assertIsNone(upstream.newest_tag(["x"], pattern))


if __name__ == "__main__":
    unittest.main()
