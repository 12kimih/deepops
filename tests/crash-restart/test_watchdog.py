"""roles/crash_restart: which hosts get the unit that loads the BMC's watchdog. A node image
had none (what its nodes have is not seen where it is built), so a node booted from one had
the watchdog from its deploy to its next boot alone. The unit asks each host as it boots."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import condition, load, render, role_variables  # noqa: E402

BLOCK = next(t for t in load("roles/crash_restart/tasks/main.yml") if "block" in t)
TASKS = {t["name"]: t for t in BLOCK["block"]}
INSTALL = TASKS["Install the unit that loads the BMC's watchdog where there is no other"]
ENABLE = TASKS["Load it now and at every boot"]


def installed(chipset=False, bmc=True, image=False, container=False, watchdog="5min"):
    """Whether the unit is written and enabled on such a host."""
    variables = {
        **role_variables("crash_restart"),
        **role_variables("deepops_paths"),
        "inventory_hostname": "node01",
        "groups": {},
        "ansible_connection": "community.general.chroot" if image else "ssh",
        "ansible_facts": {"virtualization_type": "docker" if container else "NA"},
        "crash_restart_watchdog": watchdog,
        # In an image the look at the devices is skipped.
        "crash_restart_devices": {
            "results": [{"skipped": True}] * 2 if image else [{"stat": {"exists": e}} for e in (chipset, bmc)]
        },
    }
    variables["_wanted"] = render(BLOCK["vars"]["_wanted"], variables)
    asked = condition(BLOCK["when"], variables)
    got = [asked and condition(task["when"], variables) for task in (INSTALL, ENABLE)]
    assert got[0] == got[1]
    return got[0]


class Unit(unittest.TestCase):
    def test_a_host_whose_bmc_alone_has_a_watchdog(self):
        self.assertTrue(installed())
        self.assertFalse(installed(chipset=True))
        self.assertFalse(installed(bmc=False))
        self.assertFalse(installed(watchdog="off"))

    def test_a_node_image_has_it_whatever_built_it(self):
        self.assertTrue(installed(image=True))
        self.assertTrue(installed(image=True, container=True), "a build server that is a container")
        self.assertFalse(installed(image=True, watchdog="off"))

    def test_a_container_has_none(self):
        self.assertFalse(installed(container=True))

    def test_the_unit_asks_the_host_as_it_boots(self):
        unit = (ROOT / "roles/crash_restart/templates/crash-restart-watchdog.service.j2").read_text()
        for line in ("ConditionPathExists=/dev/ipmi0", "ConditionPathExists=!/dev/watchdog0"):
            self.assertIn(line, unit.splitlines())


if __name__ == "__main__":
    unittest.main()
