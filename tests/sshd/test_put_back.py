"""roles/sshd: when a configuration is refused, the drop-ins this run set aside go back where
they were, and nothing another role set aside in the same run does."""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import role_tasks  # noqa: E402
import yaml  # noqa: E402

ASIDE = [
    "Check the request",
    "Look for the files to set aside",
    "Set aside {{ host_baseline_set_aside_kind }}",
]


class PutBack(unittest.TestCase):
    def after(self, foreign):
        """What is where it was, of a drop-in moved, once the put-back ran with sshd's own FOREIGN."""
        with tempfile.TemporaryDirectory() as tmp:
            dropin = Path(tmp, "50-cloud.conf")
            dropin.write_text("UsePAM yes\n")
            back = role_tasks.tasks("roles/sshd/tasks/restore.yml", ["Put the drop-ins set aside back"])
            code, out = role_tasks.run(
                "roles/host_baseline/tasks/set_aside.yml", ASIDE,
                {"host_baseline_set_aside_paths": [str(dropin)], "host_baseline_set_aside_kind": "sshd",
                 "deepops_set_aside_dir": f"{tmp}/aside", "sshd_foreign": {"files": [{"path": p.format(tmp)} for p in foreign]},
                 "sshd_set_aside": yaml.safe_load((ROOT / "roles/sshd/vars/main.yml").read_text())["sshd_set_aside"]},
                more=back,
            )  # fmt: skip
            self.assertEqual(code, 0, out)
            return dropin.exists() and dropin.read_text() == "UsePAM yes\n"

    def test_its_own_goes_back(self):
        self.assertTrue(self.after(["{}/50-cloud.conf"]))

    def test_another_roles_stays_aside(self):
        self.assertFalse(self.after([]))


if __name__ == "__main__":
    unittest.main()
