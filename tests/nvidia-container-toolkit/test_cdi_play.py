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

The feature flags are one line of the package's environment file
(/etc/nvidia-container-toolkit/nvidia-cdi-refresh.env, where NVIDIA's documents set
them): a preview shows the line added to the package's text, and with CDI off a run
takes the line out and keeps the rest of the file.
"""

import json
import os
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

# The start of the file nvidia-container-toolkit-base 1.20.2-1 installs (Debian and RPM).
PACKAGE_ENV = """# This file can be used to override the configuration of the
#   nvidia-ctk cdi generate
# command invoked by the nvidia-cdi-refresh.service.
# NVIDIA_CTK_CDI_OUTPUT_FILE_PATH=/var/run/cdi/nvidia.yaml
"""

# The refresh service as systemd would show it, never this host's own: ran once since the
# boot, or not installed yet.
SYSTEMCTL = """#!/bin/sh
for word; do case $word in show | -P | --*) ;; *) break ;; esac; done
case $UNIT:$word in
  *:Type) echo oneshot ;;
  ran:ActiveState) echo inactive ;;
  ran:Result) echo success ;;
  ran:ExecMainStatus) echo 0 ;;
  ran:ExecMainStartTimestamp) echo Fri 2026-12-25 09:00:00.000000 UTC ;;
  ran:nvidia-cdi-refresh.*) printf 'LoadState=loaded\\nActiveState=inactive\\nUnitFileState=enabled\\nResult=success\\n' ;;
  none:nvidia-cdi-refresh.*) echo LoadState=not-found ;;
  *:is-enabled) echo enabled ;;
esac
"""


class Cdi(unittest.TestCase):
    def run_cdi(self, spec_present, cdi=True, check=True, env_text=None, unit="ran"):
        base = local_scratch.directory("toolkit-cdi")
        self.addCleanup(local_scratch.remove, base)
        spec = base / "cdi" / "nvidia.yaml"
        spec.parent.mkdir()
        if spec_present:
            spec.write_text("cdiVersion: 0.5.0\nkind: nvidia.com/gpu\ndevices: []\n")
        self.env_file = base / "nvidia-cdi-refresh.env"
        if env_text is not None:
            self.env_file.write_text(env_text)
        (base / "play.yml").write_text(PLAY)
        (base / "inventory").write_text(
            f"localhost ansible_connection=local nvidia_container_toolkit_cdi_spec={spec}\n"
        )
        extra = {
            "record": str(base / "record.json"),
            "nvidia_container_toolkit_cdi": cdi,
            "nvidia_container_toolkit_cdi_env": str(self.env_file),
            "nvidia_container_toolkit_package_hook": str(base / "90-cdi-refresh"),
        }
        fake = base / "bin" / "systemctl"
        fake.parent.mkdir()
        fake.write_text(SYSTEMCTL)
        fake.chmod(0o755)
        env = unrecorded.env(
            PATH=f"{fake.parent}:{os.environ['PATH']}", UNIT=unit,
            ANSIBLE_LOCALHOST_WARNING="false", ANSIBLE_DISPLAY_SKIPPED_HOSTS="true",
            ANSIBLE_LIBRARY=str(ROOT / "roles" / "component_record" / "library"),
        )  # fmt: skip
        done = subprocess.run(
            [str(Path(sys.executable).with_name("ansible-playbook")), "-i", str(base / "inventory"),
             str(base / "play.yml"), "-e", json.dumps(extra)] + (["--check", "--diff"] if check else []),
            cwd=ROOT, capture_output=True, text=True, env=env, timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
        out = done.stdout + done.stderr
        self.assertEqual(done.returncode, 0, out[-4000:])
        for play in ("SPEC1", "SPEC2"):
            said = re.search(rf"{play}=(.*)", out).group(1).strip().strip("'")
            self.assertEqual(said, json.dumps(str(spec)), f"{play}: the setting is no longer the path")
        record = json.loads((base / "record.json").read_text())["items"]
        return out, record, str(spec)

    def did(self, out, task):
        """What TASK did (ok, changed, skipping)."""
        start = re.search(rf"TASK \[nvidia_container_toolkit : {re.escape(task)}\]", out).end()
        return re.compile(r"^(ok|changed|skipping|fatal):", re.M).search(out, start).group(1)

    def generated(self, out):
        """What the task that makes a missing specification did."""
        return self.did(out, "Generate the CDI specification")

    def test_a_present_specification_stays_the_path_and_the_record_names_it(self):
        out, record, spec = self.run_cdi(spec_present=True)
        self.assertEqual(self.generated(out), "skipping")
        self.assertIn(f"file:{spec}", record)
        self.assertEqual(
            [i for i in record if re.match(r"(file|dir):", i) and not re.match(r"(file|dir):/", i)], []
        )

    def test_a_missing_specification_is_generated_and_stays_the_path(self):
        for unit in ("ran", "none"):
            with self.subTest(unit=unit):
                out, record, spec = self.run_cdi(spec_present=False, unit=unit)
                self.assertEqual(self.generated(out), "changed")
                self.assertIn(f"file:{spec}", record)

    def test_with_cdi_off_nothing_is_generated_and_the_path_stays(self):
        out, record, spec = self.run_cdi(spec_present=False, cdi=False, check=False)
        self.assertEqual(self.generated(out), "skipping")
        self.assertIn(f"file:{spec}", record)

    def test_the_flags_are_a_line_added_to_the_package_environment_file(self):
        out, record, _ = self.run_cdi(spec_present=True, env_text=PACKAGE_ENV)
        flags = "NVIDIA_CTK_CDI_GENERATE_FEATURE_FLAGS=no-additional-gids-for-device-nodes"
        self.assertEqual(self.did(out, "Give the specification's generation its feature flags"), "changed")
        self.assertIn(f"+{flags}", out)
        self.assertEqual(self.did(out, "Generate the CDI specification again with them"), "changed")
        self.assertIn(f"edit:{self.env_file}", record)
        self.assertEqual(self.env_file.read_text(), PACKAGE_ENV, "a preview changed the file")

    def test_with_cdi_off_the_flags_line_goes_and_the_package_text_stays(self):
        flags = "NVIDIA_CTK_CDI_GENERATE_FEATURE_FLAGS=no-additional-gids-for-device-nodes\n"
        out, record, _ = self.run_cdi(spec_present=True, cdi=False, check=False, env_text=PACKAGE_ENV + flags)
        self.assertEqual(self.did(out, "Give the specification's generation its feature flags"), "changed")
        self.assertEqual(self.env_file.read_text(), PACKAGE_ENV)
        self.assertNotIn(f"edit:{self.env_file}", record)


if __name__ == "__main__":
    unittest.main()
