"""Pyxis only where enroot runs: roles/slurm tasks/plugstack.yml and roles/enroot
tasks/absent.yml run by Ansible on localhost, in a directory of the test's own.

Pyxis's job epilog runs `enroot list` at every job's end, and one that cannot run it
drains the node. So the plugstack entry is written where enroot runs, taken out where it
does not, and enroot is not removed while the entry is there. Where enroot runs, what is
written is what the template alone gives."""

import json
import subprocess
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import local_scratch  # noqa: E402
import unrecorded  # noqa: E402
import controller_platform  # noqa: E402

ENTRY = (
    "required /usr/lib/x86_64-linux-gnu/slurm/spank_pyxis.so runtime_path=/run/pyxis execute_entrypoint=0 "
    "container_scope=job sbatch_support=1 use_enroot_load=1\n"
)
PLAY = """
- hosts: localhost
  connection: local
  gather_facts: false
  tasks:
    - ansible.builtin.include_role: {name: ROLE, tasks_from: TASKS}
"""


class PyxisNeedsEnroot(unittest.TestCase):
    def setUp(self):
        self.base = local_scratch.directory("pyxis-enroot")
        self.addCleanup(local_scratch.remove, self.base)
        self.entry = self.base / "slurm/plugstack.conf.d/pyxis.conf"
        (self.base / "slurm").mkdir()
        (self.base / "bin").mkdir()

    def enroot(self, text):
        (self.base / "bin/enroot").write_text(text)
        (self.base / "bin/enroot").chmod(0o755)

    def play(self, role="slurm", tasks="plugstack", wanted=True):
        (self.base / "play.yml").write_text(PLAY.replace("ROLE", role).replace("TASKS", tasks))
        settings = {
            "slurm_config_dir": str(self.base / "slurm"), "slurm_pyxis_wanted": wanted, "is_controller": False,
            # No handler acts here: this host may run Slurm.
            "is_compute": False, "slurm_plugin_dir": "/usr/lib/x86_64-linux-gnu/slurm",
            "facts_ready": True,
            # The tools package (the role's dependency) counts as settled: this host's is not touched.
            "cluster_tools_lib_published": True,
        }  # fmt: skip
        # Only the stand-in: the command module looks in the sbin directories besides PATH,
        # and this host may have enroot in /usr/bin.
        env = unrecorded.env(PATH=f"{self.base / 'bin'}:{unrecorded.env()['PATH']}")
        done = subprocess.run(
            [str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,",
             str(self.base / "play.yml"), "-e", json.dumps(settings)],
            cwd=ROOT, capture_output=True, text=True, env=env, timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
        return done.returncode, done.stdout + done.stderr

    def test_the_entry_is_the_templates_where_enroot_runs(self):
        self.enroot("#!/bin/sh\n[ \"$1 $ENROOT_DATA_PATH\" = 'version /' ]\n")
        rc, out = self.play()
        self.assertEqual(rc, 0, out[-3000:])
        self.assertEqual(self.entry.read_text(), ENTRY)
        rc, out = self.play()
        self.assertIn("changed=0", out)
        self.enroot("#!/bin/sh\necho broken >&2\nexit 1\n")
        rc, out = self.play()
        self.assertEqual(rc, 0, out[-3000:])
        self.assertFalse(self.entry.exists())
        self.assertIn("Pyxis is not configured on localhost", " ".join(out.split()))

    @controller_platform.ported("enroot")
    def test_enroot_is_not_removed_from_under_the_entry(self):
        self.entry.parent.mkdir()
        self.entry.write_text(ENTRY)
        rc, out = self.play("enroot", "absent")
        self.assertNotEqual(rc, 0)
        self.assertIn("Nothing was removed", " ".join(out.split()))
        self.assertNotIn("Remove what this component installed", out)

    def test_a_deploy_installs_enroot_before_slurm_loads_pyxis(self):
        plays = [
            p.get("import_playbook")
            for p in yaml.safe_load((ROOT / "playbooks/slurm-cluster.yml").read_text())
        ]
        order = [plays.index(p) for p in ("container/nvidia-container-toolkit.yml", "container/enroot.yml",
                                          "slurm-cluster/slurm.yml", "container/pyxis.yml")]  # fmt: skip
        self.assertEqual(order, sorted(order))


if __name__ == "__main__":
    unittest.main()
