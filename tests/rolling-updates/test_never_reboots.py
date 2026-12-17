"""roles/rolling_updates: no round reboots a controller or an NFS server, by default and by
a refusal. An NFS server that is also a compute node was in the default round: every
host's hard mounts would have waited for its reboot."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import unrecorded  # noqa: E402
from ansible_yaml import load  # noqa: E402

BIN = Path(sys.executable).parent
ROLE = ROOT / "roles" / "rolling_updates"
INVENTORY = "[slurm-master]\nm1\n[slurm-nfs]\nm1\nn2\n[slurm-node]\nm1\nn1\nn2\nn3\n"


class Round(unittest.TestCase):
    def run_play(self, *args):
        """The role's own refusal, with its defaults, then the nodes it would write."""
        refusal = load("roles/rolling_updates/tasks/present.yml")[0]
        self.assertIn("assert", refusal)
        default = load("roles/rolling_updates/defaults/main.yml")["rolling_updates_nodes"]
        never = load("roles/rolling_updates/vars/main.yml")["_rolling_updates_never"]
        paths = load("roles/slurm_paths/defaults/main.yml")  # the host's Slurm cluster
        cluster = {k: paths[k] for k in ("slurm_clusters", "slurm_cluster_hosts")}
        play = [{"hosts": "m1", "connection": "local", "gather_facts": False,
                 "vars": {**cluster, "rolling_updates_nodes": default, "_rolling_updates_never": never},
                 "tasks": [refusal, {"debug": {"msg": "nodes={{ rolling_updates_nodes | join(',') }}."}}]}]  # fmt: skip
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "inventory").write_text(INVENTORY)
            Path(tmp, "play.yml").write_text(yaml.safe_dump(play))
            return subprocess.run(
                [str(BIN / "ansible-playbook"), "-i", f"{tmp}/inventory", *args, f"{tmp}/play.yml"],
                env=unrecorded.env(ANSIBLE_CONFIG=str(ROOT / "ansible.cfg")),
                capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
            )  # fmt: skip

    def test_the_default_round_is_the_compute_nodes_nothing_else_waits_for(self):
        run = self.run_play()
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("nodes=n1,n3.", run.stdout)

    def test_a_round_naming_one_is_refused(self):
        run = self.run_play("-e", '{"rolling_updates_nodes": ["n1", "n2"]}')
        self.assertEqual(run.returncode, 2, run.stdout + run.stderr)
        self.assertIn(
            "rolling_updates_nodes names n2, a controller or an NFS server", " ".join(run.stdout.split())
        )


if __name__ == "__main__":
    unittest.main()
