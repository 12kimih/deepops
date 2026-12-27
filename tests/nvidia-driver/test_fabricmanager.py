"""Fabric Manager where the host has NVSwitches, of any generation: those the driver lists,
and the fourth's (HGX B100, B200, B300), which only a Mellanox bridge's vital product data
tells of and which need NVIDIA's NVLink Subnet Manager beside it (Fabric Manager User Guide,
"Systems Using Fourth-Generation NVSwitches or Later")."""

import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
from ansible_yaml import load, render, role_variables  # noqa: E402

BRIDGES = "/sys/bus/pci/drivers/mlx5_core"


def host(family="RedHat", **gpus):
    facts = {"os_family": family, "ansible_local": {"gpus": gpus}}
    return {**role_variables("nvidia_driver"), "ansible_facts": facts}


class On(unittest.TestCase):
    def on(self, **gpus):
        values = host(**gpus)
        return [render("{{ " + name + " | bool }}", values)
                for name in ("nvidia_driver_fabricmanager", "nvidia_driver_nvlink_bridges")]  # fmt: skip

    def test_by_what_the_host_has(self):
        self.assertEqual(self.on(), [False, False])  # facts from before the count of bridges
        self.assertEqual(self.on(nvswitches=0, nvlink_bridges=0), [False, False])
        self.assertEqual(self.on(nvswitches=4), [True, False])
        self.assertEqual(self.on(nvswitches=0, nvlink_bridges=2), [True, True])

    def test_the_subnet_manager_and_what_it_reads_with(self):
        name = "{{ nvidia_driver_nvlsm_packages }}"
        self.assertEqual(render(name, host("Debian")), ["nvlsm", "libibumad3", "infiniband-diags"])
        self.assertEqual(render(name, host()), ["nvlsm", "libibumad", "infiniband-diags"])

    def test_they_are_there_before_the_service_starts(self):
        names = [t["name"] for t in load("roles/nvidia_driver/tasks/present.yml")]
        self.assertLess(names.index("Give Fabric Manager what the fourth generation's NVSwitches need"),
                        names.index("Start NVIDIA Fabric Manager"))  # fmt: skip


class Condition(unittest.TestCase):
    """The unit's own check, run: 0 starts Fabric Manager, anything else leaves it out."""

    def starts(self, files):
        with tempfile.TemporaryDirectory() as top:
            for rel, text in files.items():
                path = Path(top, rel)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
            values = {
                **host(),
                "ansible_managed": "x",
                "nvidia_driver_fabricmanager_nvswitches": f"{top}/devices",
            }
            unit = render(
                (ROOT / "roles/nvidia_driver/templates/fabricmanager-nvswitch.conf.j2").read_text(), values
            )
            self.assertIn(BRIDGES, unit)
            line = next(ln for ln in unit.splitlines() if ln.startswith("ExecCondition="))
            argv = shlex.split(line.split("=", 1)[1].replace(BRIDGES, top))
            return subprocess.run(argv, capture_output=True, timeout=bounds.CHILD).returncode == 0

    def test_each_generation_and_none(self):
        self.assertFalse(self.starts({}))
        self.assertTrue(self.starts({"devices/0000:c1:00.0": ""}))
        self.assertTrue(self.starts({"0000:05:00.0/vpd": "ConnectX-7\0SW_MNG\0"}))
        self.assertFalse(self.starts({"0000:05:00.0/vpd": "ConnectX-7\0"}))


if __name__ == "__main__":
    unittest.main()
