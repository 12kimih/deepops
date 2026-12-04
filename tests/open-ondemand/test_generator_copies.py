"""plugins/filter/open_ondemand.py: which copies beside a generated file go."""

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "open_ondemand_filter", ROOT / "plugins" / "filter" / "open_ondemand.py"
)
_filter = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_filter)
to_remove = _filter.open_ondemand_copies_to_remove

CONF = "/etc/apache2/sites-available/ood-portal.conf"
DEX = "/etc/ood/dex/config.yaml"


class Copies(unittest.TestCase):
    def test_the_newest_replaced_copy_of_each_file_stays(self):
        found = [
            CONF,
            f"{CONF}.20261123T101333",
            f"{CONF}.20261123T094539",
            f"{CONF}.20261123T105800",
            f"{CONF}.new",
            f"{CONF}.dpkg-dist",
            DEX,
            f"{DEX}.20261123T094539",
        ]
        self.assertEqual(
            to_remove(found, [CONF, DEX]),
            [f"{CONF}.20261123T094539", f"{CONF}.20261123T101333", f"{CONF}.dpkg-dist", f"{CONF}.new"],
        )

    def test_nothing_else_beside_the_file_is_named(self):
        found = [CONF, f"{CONF}.foreign-0123456789ab", f"{CONF}x.20261123T094539", f"{CONF}.2026"]
        self.assertEqual(to_remove(found, [CONF]), [])
        self.assertEqual(to_remove([f"{CONF}.20261123T094539"], [CONF], keep=0), [f"{CONF}.20261123T094539"])


if __name__ == "__main__":
    unittest.main()
