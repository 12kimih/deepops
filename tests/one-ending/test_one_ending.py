"""Every YAML file of the repository ends in .yml. Some ninety tools and tests choose their
files by that ending, and one that ended in .yaml was judged by none of them: the playbook
of the Network Operator, whose role then ran where the platforms table refuses it
(2026-12-28)."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
from repo_files import tracked  # noqa: E402

# Names another program looks for, and whose they are.
FIXED = {
    ".pre-commit-config.yaml": "pre-commit",
    ".pre-commit-hooks.yaml": "pre-commit",
    "namespace.yaml": "Slurm (namespace/linux)",
}


class OneEnding(unittest.TestCase):
    def test_every_yaml_file_ends_in_yml(self):
        ours = [
            path.relative_to(ROOT).as_posix()
            for path in tracked("*.yaml")
            if path.name not in FIXED and "kubeflow" not in path.parts
        ]
        self.assertEqual(ours, [])


if __name__ == "__main__":
    unittest.main()
