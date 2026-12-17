"""scripts/deepops/lint_paths.py: the parts of ansible-lint's work lint what one run lints."""

import collections
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import lint_paths  # noqa: E402
import repo_files  # noqa: E402

TOOL = str(ROOT / "scripts/deepops/lint_paths.py")
# What ansible-lint itself finds in the tree it stands in, run as a program: its
# configuration is the process's (the directory, the arguments).
FOUND = """
from ansiblelint import cli
from ansiblelint.utils import get_lintables
options = cli.get_config(["-q"])
print("\\n".join(str(x.path) for x in get_lintables(opts=options, args=options.lintables or None)))
"""


def named(arguments):
    """The files and roles a part's ARGUMENTS name."""
    return arguments[: arguments.index("--exclude")]


class Parts(unittest.TestCase):
    def run_tool(self, *args, given=""):
        done = subprocess.run(
            [sys.executable, TOOL, *args], input=given, capture_output=True, text=True, check=True
        )  # fmt: skip
        return [line.split("\t") for line in done.stdout.splitlines()]

    def test_the_excluded_trees_are_left_out(self):
        patterns = ["roles/nvidia-dgx/", "roles/*/molecule/", "playbooks/old.yml"]
        paths = [
            "roles/nvidia-dgx/tasks/main.yml",
            "roles/nvidia-dgx-firmware/tasks/main.yml",
            "roles/x/molecule/default/refuse.yml",
            "roles/x/tasks/main.yml",
            "playbooks/old.yml",
            "playbooks/old.yml.bak",
        ]
        self.assertEqual(lint_paths.linted(paths, patterns), [paths[1], paths[3], paths[5]])

    def test_a_role_a_playbook_and_a_top_directory_are_a_part_each(self):
        parts = lint_paths.parts(
            ["roles/a/tasks/main.yml", "roles/a/files/x.py", "roles/b/README.md", "playbooks/k/p.yml",
             "playbooks/q.yml", "docs/a/b.md", "docs/c.md", "README.md", "roles/requirements.yml"]
        )  # fmt: skip
        self.assertEqual(
            {name: named(arguments) for name, arguments in parts.items()},
            {
                "roles/a": ["roles/a", "roles/a/files/x.py", "roles/a/tasks/main.yml"],
                "roles/b": ["roles/b/README.md"],  # no role: nothing a role has
                "playbooks/k/p.yml": ["playbooks/k/p.yml"],
                "playbooks/q.yml": ["playbooks/q.yml"],
                "docs": ["docs/a/b.md", "docs/c.md"],
                "top files": ["README.md"],
                "roles": ["roles/requirements.yml"],
            },
        )
        self.assertTrue(all(a[-3:] == ["--exclude", "roles/", "playbooks/"] for a in parts.values()))

    def test_together_they_name_what_one_run_finds_each_once(self):
        tracked = {str(p.relative_to(ROOT)) for p in repo_files.tracked(root=ROOT)}
        found = subprocess.run(
            [sys.executable, "-c", FOUND], cwd=ROOT, capture_output=True, text=True, check=True,
            env={**os.environ, "PYTHONWARNINGS": "ignore"},
        ).stdout.splitlines()  # fmt: skip
        # One run also takes what git does not track; the parts judge the index.
        one_run = {p for p in found if p in tracked or (ROOT / p).is_dir()}
        ours = collections.Counter(p for part in self.run_tool("steps") for p in named(part[1:]))
        self.assertEqual(set(ours), one_run)
        self.assertEqual({p: n for p, n in ours.items() if n > 1}, {})

    def test_a_change_asks_for_the_parts_that_hold_it(self):
        given = "roles/storage_scale_client/molecule/default/refuse.yml\nroles/slurm/tasks/main.yml\n"
        parts = self.run_tool("steps", "--changed", given=given)
        self.assertEqual([p[0] for p in parts], ["roles/slurm"])
        whole = {p[0]: p for p in self.run_tool("steps")}
        self.assertEqual(parts[0], whole["roles/slurm"], "the hook's part is the full check's")


if __name__ == "__main__":
    unittest.main()
