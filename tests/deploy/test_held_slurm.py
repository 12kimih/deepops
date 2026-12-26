"""A site that holds Slurm back keeps it in the whole deploy too, which every node image
runs: an image built meanwhile would have given its nodes a slurmd newer than their
slurmctld, and none would have joined at its next boot."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import condition, load  # noqa: E402

PLAY = next(
    p for p in load("playbooks/slurm-cluster.yml") if str(p.get("import_playbook", "")).endswith("/slurm.yml")
)


class HeldSlurm(unittest.TestCase):
    def test_the_whole_deploy_leaves_a_held_slurm_alone(self):
        self.assertFalse(condition(PLAY["when"], {"deepops_deploy_holds": {"slurm": "not now"}}))
        for holds in ({}, {"miniforge": "not now"}):
            self.assertTrue(condition(PLAY["when"], {"deepops_deploy_holds": holds}))


if __name__ == "__main__":
    unittest.main()
