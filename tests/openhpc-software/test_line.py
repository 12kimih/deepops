"""OpenHPC's line moves as one: the tree's host and every node image upgrade the
installed *-ohpc packages with the same task (roles/openhpc_software/tasks/line.yml), a
running node never (its tree is another host's mount). The images had kept pmix-ohpc's
first build while the tree moved on (2026-12-20)."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import condition, load  # noqa: E402

MAIN = load("roles/openhpc_software/tasks/main.yml")
PRESENT = load("roles/openhpc_software/tasks/present.yml")
LINE = load("roles/openhpc_software/tasks/line.yml")
DEFAULTS = load("roles/openhpc_software/defaults/main.yml")


def includes(tasks):
    return [
        t for t in tasks if "line.yml" in (t.get("include_tasks"), t.get("ansible.builtin.include_tasks"))
    ]


def runs(task, **facts):
    return condition(task["when"], {**DEFAULTS, **facts})


class Line(unittest.TestCase):
    def test_one_upgrade_task_for_the_tree_and_the_images(self):
        (upgrade,) = LINE
        self.assertEqual(upgrade["repo_package"]["name"], "*-ohpc")
        self.assertEqual(upgrade["repo_package"]["exclude"], "{{ openhpc_software_held }}")
        self.assertEqual(len(includes(PRESENT)), 1, "the tree's host")
        self.assertNotIn("*-ohpc", str(PRESENT), "no copy of it")

    def test_an_image_upgrades_and_a_running_node_does_not(self):
        (image,) = includes(MAIN)
        self.assertTrue(runs(image, deepops_image_build=True, openhpc_software_state="absent"))
        self.assertFalse(runs(image, deepops_image_build=False, openhpc_software_state="absent"))
        self.assertFalse(runs(image, deepops_image_build=True, openhpc_software_state="present"),
                         "the tree's host runs it in present.yml")  # fmt: skip


if __name__ == "__main__":
    unittest.main()
