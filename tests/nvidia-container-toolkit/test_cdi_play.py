"""roles/nvidia_container_toolkit tasks/cdi.yml run by Ansible on localhost, then a
second play in the same run: the setting that names the CDI specification
(nvidia_container_toolkit_cdi_spec) is still its path after the role ran, in that play
and the next, and the component's record items name that file.

A register of the same name once replaced the path with the stat result for the rest of
the run: the record named "file:{'changed': ...}", the real specification became an
orphan of the record and was removed, and the next play stat-ed a dict. Rendering the
items with the role's vars alone never ran the stat, so only running the tasks sees it.

The specification's path is an inventory variable here, below a register's precedence,
as the role default is on a node (an extra var would hide the defect). The units are
the host's systemctl, read only: the runs that need them are --check runs, where
systemd_unit reports a unit not installed as a change.
"""

import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import local_scratch  # noqa: E402
import unrecorded  # noqa: E402

PLAY = """
- hosts: all
  gather_facts: true
  gather_subset: ['!all', '!min', distribution]
  tasks:
    - ansible.builtin.include_role:
        name: nvidia_container_toolkit
        tasks_from: cdi
        public: true
    - ansible.builtin.debug:
        msg: "SPEC1={{ nvidia_container_toolkit_cdi_spec | to_json }}"
    - name: Record the component's items
      component_record:
        path: "{{ record }}"
        name: nvidia_container_toolkit
        action: present
        items: "{{ nvidia_container_toolkit_items }}"
      check_mode: false

- hosts: all
  gather_facts: false
  roles:
    - role: nvidia_container_toolkit_defaults
  tasks:
    - ansible.builtin.debug:
        msg: "SPEC2={{ nvidia_container_toolkit_cdi_spec | to_json }}"
"""


class Cdi(unittest.TestCase):
    def run_cdi(self, spec_present, cdi=True, check=True):
        base = local_scratch.directory("toolkit-cdi")
        self.addCleanup(local_scratch.remove, base)
        spec = base / "cdi" / "nvidia.yaml"
        spec.parent.mkdir()
        if spec_present:
            spec.write_text("cdiVersion: 0.5.0\nkind: nvidia.com/gpu\ndevices: []\n")
        (base / "play.yml").write_text(PLAY)
        (base / "inventory").write_text(
            f"localhost ansible_connection=local nvidia_container_toolkit_cdi_spec={spec}\n"
        )
        extra = {
            "record": str(base / "record.json"),
            "nvidia_container_toolkit_cdi": cdi,
            "nvidia_container_toolkit_cdi_dropin": str(
                base / "nvidia-cdi-refresh.service.d" / "50-flags.conf"
            ),
            "nvidia_container_toolkit_apt_hook": str(base / "90-cdi-refresh"),
        }
        env = unrecorded.env(
            ANSIBLE_LOCALHOST_WARNING="false", ANSIBLE_DISPLAY_SKIPPED_HOSTS="true",
            ANSIBLE_LIBRARY=str(ROOT / "roles" / "component_record" / "library"),
        )  # fmt: skip
        done = subprocess.run(
            [str(Path(sys.executable).with_name("ansible-playbook")), "-i", str(base / "inventory"),
             str(base / "play.yml"), "-e", json.dumps(extra)] + (["--check"] if check else []),
            cwd=ROOT, capture_output=True, text=True, env=env, timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
        out = done.stdout + done.stderr
        self.assertEqual(done.returncode, 0, out[-4000:])
        for play in ("SPEC1", "SPEC2"):
            said = re.search(rf"{play}=(.*)", out).group(1).strip().strip("'")
            self.assertEqual(said, json.dumps(str(spec)), f"{play}: the setting is no longer the path")
        record = json.loads((base / "record.json").read_text())["items"]
        return out, record, str(spec)

    def generated(self, out):
        """What the task that makes a missing specification did."""
        m = re.search(
            r"TASK \[nvidia_container_toolkit : Generate the CDI specification\][^\n]*\n(\w+):", out
        )
        return m.group(1)

    def test_a_present_specification_stays_the_path_and_the_record_names_it(self):
        out, record, spec = self.run_cdi(spec_present=True)
        self.assertEqual(self.generated(out), "skipping")
        self.assertIn(f"file:{spec}", record)
        self.assertEqual(
            [i for i in record if re.match(r"(file|dir):", i) and not re.match(r"(file|dir):/", i)], []
        )

    def test_a_missing_specification_is_generated_and_stays_the_path(self):
        out, record, spec = self.run_cdi(spec_present=False)
        self.assertEqual(self.generated(out), "changed")
        self.assertIn(f"file:{spec}", record)

    def test_with_cdi_off_nothing_is_generated_and_the_path_stays(self):
        out, record, spec = self.run_cdi(spec_present=False, cdi=False, check=False)
        self.assertEqual(self.generated(out), "skipping")
        self.assertIn(f"file:{spec}", record)


if __name__ == "__main__":
    unittest.main()
