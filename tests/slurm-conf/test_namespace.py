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
from ansible_yaml import condition, load, same_name  # noqa: E402


def task(name, path="roles/slurm/tasks/compute.yml"):
    return next(t for t in load(path) if same_name(t.get("name"), name))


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
        block = task("Apply a changed namespace.yaml")
        restart = block["block"][0]
        self.assertEqual(restart["notify"], "Restart slurmd")
        self.assertEqual(block["when"], "slurm_namespace_pending | bool")
        steps = names("roles/slurm/tasks/compute.yml")
        self.assertLess(
            steps.index("Apply a changed namespace.yaml"), steps.index("Apply a pending slurmd restart")
        )
        self.assertLess(
            steps.index("Start slurmd"), steps.index("Record the namespace.yaml slurmd started with")
        )

    def test_each_node_compares_its_own_record(self):
        """Not the controller's fact of this run: a node left out of it (-l) applied the
        change never."""
        self.assertNotIn(
            "hostvars[groups['slurm-master']", (ROOT / "roles/slurm/tasks/compute.yml").read_text()
        )
        pending = task("Work out whether slurmd has yet to apply namespace.yaml")["set_fact"][
            "slurm_namespace_pending"
        ]

        def is_pending(rc, recorded, dirs):
            values = {"slurm_namespace_applied": {"rc": rc, "stdout": recorded + "\n"},
                      "slurm_namespace_wanted": "abc", "slurm_job_private_dirs": dirs}  # fmt: skip
            return condition(pending, values)

        self.assertFalse(is_pending(0, "abc", ["/tmp"]))
        self.assertTrue(is_pending(0, "old", ["/tmp"]))
        self.assertTrue(is_pending(0, "old", []), "private directories turned off")
        self.assertTrue(is_pending(1, "", ["/tmp"]), "no record: applied once")
        self.assertFalse(is_pending(1, "", []), "no record and nothing to apply")

    def test_only_a_node_without_jobs_restarts(self):
        free = task("Apply a changed namespace.yaml")["vars"]["_free"]

        def is_free(rc, line):
            return condition(free, {"slurm_namespace_node": {"rc": rc, "stdout": line}})

        self.assertTrue(is_free(0, "NodeName=n1 Arch=x86_64 State=IDLE ThreadsPerCore=2"))
        self.assertTrue(is_free(0, "NodeName=n1 State=IDLE+DRAIN Reason=ns"))
        self.assertTrue(is_free(0, "NodeName=n1 State=DOWN+DRAIN"))
        self.assertFalse(is_free(0, "NodeName=n1 State=MIXED"))
        self.assertFalse(is_free(0, "NodeName=n1 State=ALLOCATED+DRAIN"))
        self.assertFalse(is_free(0, "NodeName=n1 State=COMPLETING+DRAIN"))
        self.assertFalse(is_free(1, ""), "slurmctld did not say")

    def test_a_slurmd_that_does_not_run_starts_with_it(self):
        """A new node's: said to run jobs, its record was not written, and the next deploy
        restarted slurmd for the file it had started with (2026-12-26)."""
        block = task("Apply a changed namespace.yaml")

        def says(slurmd, free):
            starts = condition(block["vars"]["_starts"], {"slurm_namespace_slurmd": {"stdout": slurmd}})
            values = {"_free": free, "_starts": starts}
            restart, note, keeps = block["block"]
            noted = condition(note["set_fact"]["slurm_namespace_restarting"], values)
            return condition(restart["when"], values), noted, condition(keeps["when"], values)

        self.assertEqual(says("inactive", False), (False, True, False))
        self.assertEqual(says("unknown", False), (False, True, False))
        self.assertEqual(says("active", False), (False, False, True))
        self.assertEqual(says("active", True), (True, True, False))
        self.assertEqual(says("activating", False), (False, False, True))
        record = task("Record the namespace.yaml slurmd started with")
        self.assertIn("slurm_namespace_restarting", record["when"])


if __name__ == "__main__":
    unittest.main()
