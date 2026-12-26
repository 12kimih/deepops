"""roles/stale_files tasks/components.yml: a component whose role left the repository leaves
the host whose record still holds it, by that record alone."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts/deepops"), str(ROOT / "tests/lib")]
import local_scratch  # noqa: E402
import unrecorded  # noqa: E402
import yaml_load  # noqa: E402

PLAY = """
- hosts: localhost
  connection: local
  gather_facts: false
  tasks:
    - ansible.builtin.include_role: {name: stale_files, tasks_from: components}
"""
GONE = yaml_load.load((ROOT / "roles/stale_files/defaults/main.yml").read_text())["stale_files_components"]


class Components(unittest.TestCase):
    def test_none_of_them_is_a_component_still(self):
        registry = yaml_load.load((ROOT / "roles/deploy_defaults/vars/main.yml").read_text())
        self.assertTrue(GONE)
        self.assertEqual(set(GONE) & set(registry["deepops_component_registry"]), set())

    def test_what_the_record_holds_for_it_goes_and_a_shared_file_stays(self):
        base = local_scratch.directory("stale-components")
        self.addCleanup(local_scratch.remove, base)
        (base / "play.yml").write_text(PLAY)
        for name in ("own", "shared"):
            (base / name).write_text(name)
        record = base / "record.fact"
        held = {"state": "present", "version": "2.0.0"}
        record.write_text(json.dumps({
            "components": {GONE[0]: held, "other": held},
            "items": {f"file:{base}/own": [GONE[0]], f"file:{base}/shared": [GONE[0], "other"]},
        }))  # fmt: skip

        def run():
            done = subprocess.run(
                ["ansible-playbook", "-i", "localhost,", str(base / "play.yml"),
                 "-e", json.dumps({"component_record_path": str(record)})],
                cwd=ROOT, capture_output=True, text=True, env=unrecorded.env(), timeout=unrecorded.TIMEOUT,
            )  # fmt: skip
            self.assertEqual(done.returncode, 0, done.stdout[-3000:] + done.stderr[-2000:])
            return int(done.stdout.rsplit("changed=", 1)[1].split()[0])

        self.assertGreater(run(), 0)
        self.assertEqual([os.path.exists(base / n) for n in ("own", "shared")], [False, True])
        now = json.loads(record.read_text())
        self.assertEqual(
            (list(now["components"]), now["items"]), (["other"], {f"file:{base}/shared": ["other"]})
        )
        self.assertEqual(run(), 0, "a host that holds none of them: nothing")


if __name__ == "__main__":
    unittest.main()
