#!/usr/bin/env python3
"""A namespace.yaml change (roles/slurm controller.yml, compute.yml). namespace.yaml(5),
26.05: slurmd applies it only at a restart ("scontrol reconfigure is not sufficient"),
and a change "can be disruptive to jobs already running on the node". So the controller
refuses one while any compute node takes or runs jobs, and the nodes restart slurmd for
it once it is written."""

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(os.environ.get("DEEPOPS_TEST_ROOT", Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load, same_name  # noqa: E402


def names(path):
    return [t.get("name") for t in load(path)]


class Namespace(unittest.TestCase):
    def test_a_change_is_refused_before_it_is_written(self):
        steps = names("roles/slurm/tasks/controller.yml")
        work = steps.index("Work out whether this run changes namespace.yaml")
        refuse = steps.index("Refuse a namespace.yaml change while nodes take or run jobs")
        self.assertLess(work, refuse)
        for write in ("Configure namespace.yaml", "Remove namespace.yaml"):
            self.assertLess(refuse, steps.index(write), write)

    def test_the_refusal_reads_what_slurmctld_held_before_the_run(self):
        task = next(t for t in load("roles/slurm/tasks/controller.yml")
                    if same_name(t.get("name"), "Refuse a namespace.yaml change while nodes take or run jobs"))  # fmt: skip
        self.assertIn("slurm_effective_before", str(task["vars"]))
        self.assertIn("not slurm_namespace_undrained_ok | bool", task["when"])

    def test_the_nodes_restart_slurmd_for_it(self):
        task = next(t for t in load("roles/slurm/tasks/compute.yml")
                    if same_name(t.get("name"), "Restart slurmd for a changed namespace.yaml"))  # fmt: skip
        self.assertEqual(task["notify"], "Restart slurmd")
        self.assertIn("slurm_namespace_changed", task["when"])
        steps = names("roles/slurm/tasks/compute.yml")
        self.assertLess(
            steps.index("Restart slurmd for a changed namespace.yaml"),
            steps.index("Apply a pending slurmd restart"),
        )


if __name__ == "__main__":
    unittest.main()
