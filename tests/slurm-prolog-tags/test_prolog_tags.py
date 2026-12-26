"""The prolog, the epilog and the task prolog are deployed as one set.

They share libraries, one layout of the users' directories and the task prolog's
shell, and a part of one counts on what a part of the other does. A tag that deployed
one without the other (the prolog parts with --tags prolog, the epilog parts with
--tags epilog) put a new prolog beside an old epilog. So every task of roles/slurm
that carries one of the two tags carries both, and so does what an include_role of it
applies to the included tasks; prolog_epilog.yml is the set, so all of its tasks do.
"""

import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
from repo_files import tracked  # noqa: E402

SET = {"prolog", "epilog"}
TASKS = ROOT / "roles" / "slurm" / "tasks"


def tags(value):
    return {value} if isinstance(value, str) else set(value or [])


def walk(tasks, inherited=frozenset()):
    """(task, its tags with its blocks', the tags an include_role applies) for each task."""
    for task in tasks or []:
        own = set(inherited) | tags(task.get("tags"))
        if "block" in task:
            for key in ("block", "rescue", "always"):
                yield from walk(task.get(key), own)
            continue
        include = task.get("ansible.builtin.include_role") or task.get("include_role")
        applied = tags(((include or {}).get("apply") or {}).get("tags")) if include else None
        yield task, own, applied


class PrologEpilogTags(unittest.TestCase):
    def test_either_tag_deploys_the_whole_set(self):
        files = [p for p in tracked("roles/slurm/tasks/*.yml")]
        self.assertTrue(files)
        half = []
        for path in files:
            for task, own, applied in walk(yaml.safe_load(path.read_text())):
                name = f"{path.name}: {task.get('name', '?')}"
                whole = path.name == "prolog_epilog.yml"
                if (own & SET or whole) and not SET <= own:
                    half.append(f"{name} has {sorted(own)}")
                if applied is not None and (applied & SET or whole) and not SET <= applied:
                    half.append(f"{name} applies {sorted(applied)}")
        self.assertEqual(half, [], "a task deploys half of the prolog/epilog set")

    def test_the_nodes_have_the_set_before_the_controller_its_policy(self):
        # A job of a policy that counts on a new part of the task prolog fails on a node
        # without it; a part an old policy does not ask for does nothing.
        files = [
            t.get("ansible.builtin.include_tasks") for t in yaml.safe_load((TASKS / "main.yml").read_text())
        ]
        self.assertLess(files.index("job_scripts.yml"), files.index("controller.yml"))
        self.assertIn("prolog_epilog.yml", (TASKS / "job_scripts.yml").read_text())

    def test_the_check_sees_a_half(self):
        tasks = [{"name": "x", "tags": ["prolog"]}, {"block": [{"name": "y"}], "tags": ["prolog", "epilog"]}]
        found = [(t["name"], sorted(own)) for t, own, _ in walk(tasks)]
        self.assertEqual(found, [("x", ["prolog"]), ("y", ["epilog", "prolog"])])


if __name__ == "__main__":
    unittest.main()
