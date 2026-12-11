"""playbooks/slurm-cluster/slurm-cluster-rename.yml on a cluster with a backup
controller: only slurm-master[0]'s slurmctld was stopped, so the backup took over the
shared state under the old name; and a failure after the queue check (the backup, the
accounting step, the stop) left every partition drained."""

import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import render  # noqa: E402

PLAYBOOK = ROOT / "playbooks/slurm-cluster/slurm-cluster-rename.yml"
PLAYS = yaml.safe_load(PLAYBOOK.read_text())
RENAME = next(p for p in PLAYS if p["hosts"] == "slurm-master[0]")
GUARDED = next(t for t in RENAME["tasks"] if "rescue" in t)


def names(tasks):
    return [t.get("name") for t in tasks]


class Rename(unittest.TestCase):
    def test_every_controller_is_stopped_the_backups_first(self):
        stop = next(t for t in GUARDED["block"] if t.get("name") == "Stop slurmctld on every controller")
        self.assertEqual(stop["systemd_unit"], {"name": "slurmctld", "state": "stopped"})
        self.assertEqual(stop["delegate_to"], "{{ item }}")
        groups = {"slurm-master": ["ctl1", "ctl2", "ctl3"]}
        self.assertEqual(render(stop["loop"], {"groups": groups}), ["ctl3", "ctl2", "ctl1"])
        outside = [t for t in RENAME["tasks"] if t is not GUARDED and "systemd_unit" in t]
        self.assertEqual(outside, [], "no controller is stopped outside the guarded block")

    def test_any_failure_before_the_rename_restores_the_partitions(self):
        self.assertEqual(
            names(GUARDED["block"]),
            [
                "Drain every partition",
                "List the jobs in the queue",
                "Require an empty queue",
                "Back up the controller now",
                "Add the new cluster to accounting",
                "Stop slurmctld on every controller",
                "Set the old clustername file aside",
            ],
        )
        self.assertEqual(
            names(GUARDED["rescue"]),
            [
                "Start slurmctld again on every controller",
                "Put each partition back as it was",
                "Stop the rename",
            ],
        )
        start = GUARDED["rescue"][0]
        self.assertEqual(start["systemd_unit"]["state"], "started")
        self.assertEqual(start["loop"], "{{ groups | machines('slurm-master') }}")
        restore = GUARDED["rescue"][1]
        self.assertGreater(restore["retries"], 0, "a controller just started answers after loading its state")


if __name__ == "__main__":
    unittest.main()
