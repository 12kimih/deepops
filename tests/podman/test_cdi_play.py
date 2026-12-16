"""roles/podman tasks/cdi.yml run by Ansible on localhost, against a specification and a
stand-in for the toolkit's CLI in a directory of the test's own: where the NVIDIA
Container Toolkit or a GPU is not, nothing is checked; where it is, a specification a job's
rootless podman can use passes and each way it cannot is refused, naming why. The file
once read a name nothing defined and failed on every host it ran on.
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
import controller_platform  # noqa: E402

PLAY = """
- hosts: localhost
  connection: local
  gather_facts: false
  tasks:
    - ansible.builtin.include_role:
        name: podman
        tasks_from: cdi
        public: true
    - ansible.builtin.debug:
        msg: "SPEC={{ podman_cdi_spec }}"
"""
GOOD = """---
cdiVersion: 0.5.0
kind: nvidia.com/gpu
devices:
  - name: "0"
  - name: all
containerEdits: {}
"""


@controller_platform.ported("podman")
class Cdi(unittest.TestCase):
    def run_cdi(self, spec=GOOD, mode=0o644, toolkit=True, check=False, spec_path=True, gpu=True):
        base = local_scratch.directory("podman-cdi")
        self.addCleanup(local_scratch.remove, base)
        (base / "play.yml").write_text(PLAY)
        ctk = base / "nvidia-ctk"
        if toolkit:
            ctk.write_text("#!/bin/sh\n")
        extra = {"nvidia_container_toolkit_ctk": str(ctk), "deepops_without_gpu": not gpu}
        if spec_path:
            extra["podman_cdi_spec"] = str(base / "nvidia.yaml")
        if spec is not None:
            (base / "nvidia.yaml").write_text(spec)
            (base / "nvidia.yaml").chmod(mode)
        done = subprocess.run(
            [str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,", str(base / "play.yml"),
             "-e", json.dumps(extra)] + (["--check"] if check else []),
            cwd=ROOT, capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
            env=unrecorded.env(ANSIBLE_LOCALHOST_WARNING="false", ANSIBLE_INVENTORY_UNPARSED_WARNING="false"),
        )  # fmt: skip
        return done, done.stdout + done.stderr

    def assert_passes(self, done, out):
        self.assertEqual(done.returncode, 0, out[-3000:])

    def assert_refused(self, done, out, reason):
        self.assertNotEqual(done.returncode, 0, out[-3000:])
        self.assertIn("cannot give a job's rootless podman its GPUs", out)
        self.assertIn(reason, " ".join(out.split()))

    def test_no_toolkit_checks_nothing(self):
        done, out = self.run_cdi(spec=None, toolkit=False)
        self.assert_passes(done, out)

    def test_the_specification_defaults_to_the_toolkits(self):
        done, out = self.run_cdi(spec=None, toolkit=False, spec_path=False)
        self.assert_passes(done, out)
        self.assertEqual(re.search(r"SPEC=(\S+)", out).group(1), "/var/run/cdi/nvidia.yaml")

    def test_a_usable_specification_passes(self):
        for check in (False, True):
            with self.subTest(check=check):
                self.assert_passes(*self.run_cdi(check=check))

    def test_a_missing_specification_is_refused(self):
        self.assert_refused(*self.run_cdi(spec=None), "it is missing")

    def test_a_host_without_a_gpu_needs_none(self):
        # A node image every node boots holds the toolkit; its CPU nodes' refresh is skipped.
        self.assert_passes(*self.run_cdi(spec=None, gpu=False))

    def test_one_not_readable_by_every_user_is_refused(self):
        self.assert_refused(*self.run_cdi(mode=0o640), "it is not readable by every user")

    def test_another_kind_is_refused(self):
        spec = GOOD.replace("nvidia.com/gpu", "example.com/fpga")
        self.assert_refused(*self.run_cdi(spec=spec), "kind example.com/fpga, devices 0,all")

    def test_no_all_device_is_refused(self):
        spec = GOOD.replace("  - name: all\n", "")
        self.assert_refused(*self.run_cdi(spec=spec), "kind nvidia.com/gpu, devices 0,")

    def test_a_newer_cdi_version_is_refused(self):
        spec = GOOD.replace("0.5.0", "0.7.0")
        self.assert_refused(*self.run_cdi(spec=spec), "CDI version 0.7.0 (this podman reads at most 0.6.0)")

    def test_additional_gids_are_refused(self):
        spec = GOOD.replace("containerEdits: {}", "containerEdits:\n  additionalGids: [44]")
        self.assert_refused(*self.run_cdi(spec=spec), "and no additionalGids field")

    def test_check_mode_refuses_nothing(self):
        # A preview reads, but the toolkit's refresh may still be about to write it.
        self.assert_passes(*self.run_cdi(spec=None, check=True))


if __name__ == "__main__":
    unittest.main()
