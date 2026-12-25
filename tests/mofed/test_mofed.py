"""roles/mofed moves a host to the pinned DOCA release and never back, and
roles/nvidia-peer-memory knows DOCA-OFED by the package of its kernel modules: DOCA 3.6
has no ofed_info any more, so asking only that left nvidia-peermem unloaded."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import condition, load, render, role_defaults  # noqa: E402


def task(role, name):
    return next(t for t in load(f"roles/{role}/tasks/main.yml") if t["name"] == name)


class Install(unittest.TestCase):
    TASK = task("mofed", "Install DOCA-OFED")

    def state(self, stdout, rc=0):
        values = {**role_defaults("mofed"), "mofed_doca_version": "3.6.1",
                  "mofed_installed_version": {"rc": rc, "stdout": stdout}}  # fmt: skip
        values["_installed"] = render(self.TASK["vars"]["_installed"], values)
        return render(self.TASK["repo_package"]["state"], values)

    def test_an_older_release_is_upgraded_in_place(self):
        self.assertEqual(self.state("3.2.3-019000"), "latest")
        self.assertEqual(self.state("3.2.3"), "latest", "rpm's %{VERSION}")

    def test_the_pin_a_newer_one_and_none_are_only_required_present(self):
        for stdout, rc in (("3.6.1-016000", 0), ("3.7.0-000001", 0), ("", 0), ("", 1)):
            with self.subTest(stdout=stdout, rc=rc):
                self.assertEqual(self.state(stdout, rc), "present")


class PeerMemory(unittest.TestCase):
    LOAD = task("nvidia-peer-memory", "Load nvidia-peermem now and at boot")

    def loads(self, ofed_rc=2, doca="", load="auto", gpus=8):
        return condition(self.LOAD["when"], {
            "ansible_facts": {"ansible_local": {"gpus": {"count": gpus}}},
            "nvidia_peer_memory_load": load,
            "nvidia_peer_memory_ofed": {"rc": ofed_rc},
            "nvidia_peer_memory_doca": {"stdout": doca},
        })  # fmt: skip

    def test_auto_loads_it_with_either_ofed(self):
        self.assertTrue(self.loads(ofed_rc=0), "MLNX_OFED, or a DOCA that still had ofed_info")
        self.assertTrue(self.loads(doca="installed"), "DOCA-OFED 3.6")
        self.assertFalse(self.loads(), "the distribution's stack")
        self.assertFalse(self.loads(doca="config-files"), "removed, not purged")
        self.assertFalse(self.loads(doca="installed", gpus=0))

    def test_the_site_s_word_decides_otherwise(self):
        self.assertTrue(self.loads(load=True))
        self.assertFalse(self.loads(ofed_rc=0, doca="installed", load=False))


if __name__ == "__main__":
    unittest.main()
