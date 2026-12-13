"""plugins/filter/systemd.py services_installed: a service another unit only names is not
one the host has (2026-12-13: firewalld, which fail2ban's unit orders itself after)."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402

_systemd = in_tree.load("plugins/filter/systemd.py")


class ServicesInstalled(unittest.TestCase):
    def test_a_unit_only_named_by_another_is_left_out(self):
        services = {
            "ufw.service": {"name": "ufw.service", "state": "stopped", "status": "disabled"},
            "firewalld.service": {"name": "firewalld.service", "state": "stopped", "status": "not-found"},
            "old.service": {"name": "old.service", "state": "stopped", "status": "failed"},
            "sysv": {"name": "sysv", "state": "running", "source": "sysv"},
        }
        self.assertEqual(_systemd.services_installed(services), ["old.service", "sysv", "ufw.service"])

    def test_what_is_not_the_facts_is_refused(self):
        with self.assertRaises(_systemd.AnsibleFilterError):
            _systemd.services_installed(["ufw.service"])


if __name__ == "__main__":
    unittest.main()
