"""A task tagged always runs under any --tags; what it reads must not come from a task
that does not. The record of what sshd writes read the package's file list from an
untagged task: every run under a tag recorded none of the package's drop-ins
(2026-12-18)."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import tag_reach  # noqa: E402
from repo_scan import tracked  # noqa: E402


# (role, variable): who makes it before every run of the role.
MADE_BEFORE = {
    (
        "slurm",
        "slurm_installed_version",
    ): "playbooks/slurm-cluster/slurm.yml reads it first (tasks_from: version), always",
}


class Always(unittest.TestCase):
    def test_an_always_task_reads_nothing_only_skipped_tasks_make(self):
        roles = sorted({p.relative_to(ROOT).parts[1] for p in tracked("roles/*/tasks/*.yml")})
        self.assertGreater(len(roles), 100)
        found = [
            f"roles/{role}/tasks/{file}: {name} reads {var}, made by {maker} alone"
            for role in roles
            for file, name, var, maker in tag_reach.Role(role).unmade("always")
            if (role, var) not in MADE_BEFORE
        ]
        self.assertEqual(found, [], "tag the maker always too")

    def test_a_register_an_untagged_task_makes_is_found(self):
        role = tag_reach.Role("sshd")
        index = next(
            i for i, (_, t, _) in enumerate(role.tasks) if t.get("name") == "List the package's files"
        )
        self.assertTrue(role.tagged(index, "always"))
        self.assertIn("sshd_package_files", role.makes(role.tasks[index][1]))


if __name__ == "__main__":
    unittest.main()
