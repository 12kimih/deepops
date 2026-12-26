"""A site that holds Slurm back keeps it in the whole deploy too, which every node image
runs: an image built meanwhile would have given its nodes a slurmd newer than their
slurmctld, and none would have joined at its next boot. What of the role needs neither a new
version nor a new slurm.conf comes all the same (2026-12-26: a held site's images and nodes
kept an epilog whose security fix was in the checkout), in place of the held part."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import condition, load  # noqa: E402

DEPLOY = load("playbooks/slurm-cluster.yml")


def imported(name):
    return next(p for p in DEPLOY if str(p.get("import_playbook", "")).endswith(f"/{name}"))


PLAY, JOBS = imported("slurm.yml"), imported("slurm-jobs.yml")


class HeldSlurm(unittest.TestCase):
    def test_the_whole_deploy_leaves_a_held_slurm_alone(self):
        self.assertFalse(condition(PLAY["when"], {"deepops_deploy_holds": {"slurm": "not now"}}))
        for holds in ({}, {"miniforge": "not now"}):
            self.assertTrue(condition(PLAY["when"], {"deepops_deploy_holds": holds}))

    def test_its_job_scripts_and_submit_policy_come_in_its_place(self):
        """One of the two, never both: without a hold nothing changes."""
        for holds, slurm, jobs in (
            ({}, True, False),
            ({"miniforge": "not now"}, True, False),
            ({"slurm": "not now"}, False, True),
            ({"slurm": "not now", "slurm_jobs": "nor this"}, False, False),
        ):
            with self.subTest(holds=holds):
                values = {"deepops_deploy_holds": holds}
                self.assertEqual(
                    (condition(PLAY["when"], values), condition(JOBS["when"], values)), (slurm, jobs)
                )
        self.assertEqual(DEPLOY.index(JOBS), DEPLOY.index(PLAY) + 1, "where Slurm's place is")

    def test_a_node_image_gets_them(self):
        """The image build runs the whole deploy on the image alone, by hostlist."""
        image = load("playbooks/provisioning/warewulf-image.yml")
        deploy = next(p for p in image if "import_playbook" in p)
        self.assertEqual(deploy["import_playbook"], "../slurm-cluster.yml")
        self.assertEqual(deploy["vars"], {"hostlist": "warewulf-image"})
        (play,) = load("playbooks/slurm-cluster/slurm-jobs.yml")
        self.assertEqual(play["hosts"], "{{ hostlist | default('slurm-cluster') }}")
        roles = [r["role"] for r in play["roles"]]
        self.assertEqual(
            roles, ["deploy_defaults", "slurm_jobs"], "deepops_deploy_holds first, for the import's when"
        )


if __name__ == "__main__":
    unittest.main()
