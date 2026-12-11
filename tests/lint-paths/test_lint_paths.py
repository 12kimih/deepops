"""scripts/deepops/lint_paths.py: check.sh --fast lints what the full check lints."""

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import lint_paths  # noqa: E402


class Excluded(unittest.TestCase):
    def test_a_tree_and_a_glob(self):
        patterns = ["roles/nvidia-dgx/", "roles/*/molecule/", "playbooks/old.yml"]
        for path, out in (
            ("roles/nvidia-dgx/tasks/main.yml", True),
            ("roles/nvidia-dgx-firmware/tasks/main.yml", False),
            ("roles/x/molecule/default/refuse.yml", True),
            ("roles/x/tasks/main.yml", False),
            ("playbooks/old.yml", True),
            ("playbooks/old.yml.bak", False),
        ):
            with self.subTest(path=path):
                self.assertEqual(lint_paths.excluded(path, patterns), out)

    def test_this_repository(self):
        given = "roles/storage_scale_client/molecule/default/refuse.yml\nroles/slurm/tasks/main.yml\n"
        done = subprocess.run(
            [sys.executable, str(ROOT / "scripts/deepops/lint_paths.py")],
            input=given,
            capture_output=True,
            text=True,
            errors="replace",
            check=True,
        )
        self.assertEqual(done.stdout, "roles/slurm/tasks/main.yml\n")


if __name__ == "__main__":
    unittest.main()
