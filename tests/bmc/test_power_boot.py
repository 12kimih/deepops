"""playbooks/utilities/power.yml's one-time boot device (roles/bmc_power bmc_power_boot):
set through the BMC before the power action, so a reset comes up there, and only when
asked for."""

import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import role_tasks  # noqa: E402

CHASSIS = "roles/bmc_power/tasks/chassis.yml"
TASKS = ["Require a BMC address and credentials", "Boot once from {{ bmc_power_boot }}",
         "Chassis power {{ bmc_power_action }}"]  # fmt: skip


class PowerBoot(unittest.TestCase):
    def run_tasks(self, **variables):
        """The calls the tasks make, one line each: ipmitool's arguments after -E, and
        the password it read on stdin."""
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "calls"
            fake = ["sh", "-c", f'IFS= read -r p; printf "%s|%s\\n" "$p" "$*" >> {log}', "ipmitool"]
            code, out = role_tasks.run(CHASSIS, TASKS, {
                "bmc_ipaddr": "192.0.2.1", "bmc_password": "pw", "bmc_power_action": "status",
                "bmc_power_boot": "", "bmc_power_boot_efi": True, "_bmc_power_ipmitool": fake,
                **variables,
            })  # fmt: skip
            return code, out, log.read_text().splitlines() if log.exists() else []

    def test_the_boot_device_is_set_before_the_power_action(self):
        code, out, calls = self.run_tasks(bmc_power_boot="bios", bmc_power_action="on")
        self.assertEqual(code, 0, out)
        self.assertEqual(calls, ["pw|chassis bootdev bios options=efiboot", "pw|chassis power on"])

    def test_a_legacy_host_is_asked_without_the_uefi_path(self):
        code, out, calls = self.run_tasks(bmc_power_boot="pxe", bmc_power_boot_efi=False)
        self.assertEqual(code, 0, out)
        self.assertEqual(calls[0], "pw|chassis bootdev pxe")

    def test_without_a_boot_device_the_boot_order_is_left_alone(self):
        code, out, calls = self.run_tasks()
        self.assertEqual(code, 0, out)
        self.assertEqual(calls, ["pw|chassis power status"])

    def test_an_unknown_boot_device_is_refused_before_any_call(self):
        code, out, calls = self.run_tasks(bmc_power_boot="usb")
        self.assertNotEqual(code, 0, out)
        self.assertEqual(calls, [])

    def test_ipmitool_reads_the_password_from_stdin_never_argv(self):
        argv = yaml.safe_load((ROOT / "roles/bmc_power/vars/main.yml").read_text())["_bmc_power_ipmitool"]
        self.assertIn("'-E'", argv)
        self.assertNotIn("bmc_password", argv)

    def test_a_boot_device_without_hostlist_is_refused(self):
        code, out = role_tasks.run("roles/bmc_power/tasks/main.yml", ["Require hostlist for a power action or a boot device"],
                                   {"bmc_power_action": "status", "bmc_power_boot": "bios"})  # fmt: skip
        self.assertNotEqual(code, 0, out)
        self.assertIn("needs -e hostlist", out)
        code, out = role_tasks.run("roles/bmc_power/tasks/main.yml", ["Require hostlist for a power action or a boot device"],
                                   {"bmc_power_action": "status", "bmc_power_boot": ""})  # fmt: skip
        self.assertEqual(code, 0, out)


if __name__ == "__main__":
    unittest.main()
