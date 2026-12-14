"""plugins/filter/systemd.py systemd_mount_unit: the name systemd loads a mount unit
under, as `systemd-escape --path --suffix=mount` writes it (a unit under another name
is ignored for that mount point)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests" / "lib"))
import in_tree  # noqa: E402

systemd_mount_unit = in_tree.load("plugins/filter/systemd.py").systemd_mount_unit

# Each as systemd-escape 252 (Rocky Linux 9) writes it.
CASES = {
    "/": "-.mount",
    "/sw": "sw.mount",
    "/opt/ohpc/pub": "opt-ohpc-pub.mount",
    "/data/my-dir": "data-my\\x2ddir.mount",
    "/a.b/.hidden": "a.b-.hidden.mount",
    "/.x": "\\x2ex.mount",
    "/x y": "x\\x20y.mount",
    "//sw//x/": "sw-x.mount",
}


class MountUnit(unittest.TestCase):
    def test_as_systemd_escape_writes_it(self):
        for path, unit in CASES.items():
            with self.subTest(path=path):
                self.assertEqual(systemd_mount_unit(path), unit)

    def test_a_relative_or_unnormalized_path_is_refused(self):
        for path in ("sw", "/a/../b", "/a/./b"):
            with self.subTest(path=path), self.assertRaises(Exception):
                systemd_mount_unit(path)


if __name__ == "__main__":
    unittest.main()
