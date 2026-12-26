"""A guard over many tasks is an include, not a block.

Ansible skips a block's tasks one by one, each on every host: a skipped task costs what a
light one does, some 0.6 s over 31 hosts. The removal of packages was a block of forty
tasks that eight plays of a deploy skipped on every host, three minutes and more, and
nearly half of a deploy's tasks were skipped ones (2026-12-26). An include_tasks under the
same guard is one skip.

Counted: the tasks a guarded block holds, at any depth. The guards that hold on every host
the play is for (a role's own switch, checked again) are listed with why.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import load, tracked  # noqa: E402

LIMIT = 14
PARTS = ("block", "rescue", "always")
# (file, the block's name): why its tasks run wherever the play does.
RUN = {
    ("roles/sshd/tasks/main.yml", "Manage the OpenSSH server's settings"): "on but where a site gives sshd up",
    ("roles/package_repos/tasks/repo.yml", "Add the repository"): "absent is rare: a repository taken back",
    ("roles/nvidia_power_limit/tasks/present.yml", "Configure the GPU power limit"): "every GPU node answers",
}  # fmt: skip


def size(tasks):
    return sum(
        size([x for part in PARTS for x in t.get(part) or []]) if "block" in t else 1 for t in tasks or []
    )


def guarded(tasks):
    for task in tasks or []:
        if "block" in task and "when" in task:
            yield task
        for part in PARTS:
            yield from guarded(task.get(part))


class SkippedBlocks(unittest.TestCase):
    def test_a_guard_over_many_tasks_is_an_include(self):
        found = {}
        for path in tracked("roles/*/tasks/*.yml"):
            for block in guarded(load(path)):
                if size(block["block"]) > LIMIT:
                    found[path.relative_to(ROOT).as_posix(), block.get("name")] = size(block["block"])
        self.assertEqual(
            {k: n for k, n in found.items() if k not in RUN},
            {},
            "put the block's tasks in a file and include it under the same `when`",
        )
        self.assertEqual(set(RUN) - set(found), set(), "stale entries")


if __name__ == "__main__":
    unittest.main()
