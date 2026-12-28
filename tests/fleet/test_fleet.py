"""fleet_drift (plugins/filter/fleet.py)."""

import importlib.util
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
import host_guard  # noqa: E402
from repo_scan import ansible_files, tracked  # noqa: E402

# A role's name as roles/ spells them: fail2ban, nvidia-k8s-gpu-device-plugin.
ROLE = r"[a-z0-9_-]+"

spec = importlib.util.spec_from_file_location("fleet", ROOT / "plugins" / "filter" / "fleet.py")
fleet = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fleet)


def state(
    kernel="6.8.0-149",
    packages=None,
    sysctl=None,
    loaded="",
    on_disk="",
    reboot="",
    machine_id="",
    hardware=None,
):
    return {
        "hardware": hardware or {},
        "kernel": kernel,
        "packages": packages or {},
        "sysctl": sysctl or {},
        "nvidia_loaded": loaded,
        "nvidia_on_disk": on_disk,
        "reboot_pending": reboot,
        "machine_id": machine_id,
    }


class FleetDrift(unittest.TestCase):
    def test_identical_hosts_have_no_drift(self):
        s = state(packages={"libc6": "2.39-0ubuntu8.6"}, sysctl={"kernel.x": "1"})
        self.assertEqual(fleet.fleet_drift({"a": s, "b": dict(s)}), [])

    def test_kernel_and_sysctl_differences_name_the_hosts(self):
        drift = fleet.fleet_drift(
            {
                "a": state(sysctl={"kernel.apparmor_restrict_unprivileged_userns": "1"}),
                "b": state(sysctl={"kernel.apparmor_restrict_unprivileged_userns": "1"}),
                "c": state("6.8.0-124", sysctl={"kernel.apparmor_restrict_unprivileged_userns": "0"}),
            }
        )
        self.assertIn("kernel: 6.8.0-149 on a,b; 6.8.0-124 on c", drift)
        self.assertIn("sysctl kernel.apparmor_restrict_unprivileged_userns: 1 on a,b; 0 on c", drift)

    def test_a_package_on_one_host_only_is_not_drift(self):
        drift = fleet.fleet_drift(
            {"a": state(packages={"mariadb-server": "1"}), "b": state(packages={"curl": "8"}), "c": state()}
        )
        self.assertEqual(drift, [])

    def test_a_shared_package_at_two_versions_is(self):
        drift = fleet.fleet_drift(
            {"a": state(packages={"curl": "8.5"}), "b": state(packages={"curl": "8.4"})}
        )
        self.assertEqual(drift, ["package curl: 8.4 on b; 8.5 on a"])

    def test_an_rpm_s_release_and_epoch_are_part_of_its_version(self):
        rpm = {"curl": [{"version": "7.76.1", "release": "29.el9", "epoch": None, "source": "rpm"}]}
        rebuilt = {"curl": [{"version": "7.76.1", "release": "31.el9", "epoch": None, "source": "rpm"}]}
        epoch = {"perl-libs": [{"version": "5.32.1", "release": "481.el9", "epoch": 4, "source": "rpm"}]}
        deb = {"curl": [{"version": "8.5.0-2ubuntu10.6", "arch": "amd64", "source": "apt"}]}
        self.assertEqual(fleet.fleet_package_versions(rpm), {"curl": "7.76.1-29.el9"})
        self.assertEqual(fleet.fleet_package_versions(epoch), {"perl-libs": "4:5.32.1-481.el9"})
        self.assertEqual(fleet.fleet_package_versions(deb), {"curl": "8.5.0-2ubuntu10.6"})
        drift = fleet.fleet_drift(
            {
                "a": state(packages=fleet.fleet_package_versions(rpm)),
                "b": state(packages=fleet.fleet_package_versions(rebuilt)),
            }
        )
        self.assertEqual(drift, ["package curl: 7.76.1-29.el9 on a; 7.76.1-31.el9 on b"])

    def test_a_driver_loaded_at_another_version_than_installed_is(self):
        drift = fleet.fleet_drift(
            {
                "a": state(loaded="580.95.05", on_disk="580.95.05"),
                "b": state(loaded="580.82.07", on_disk="580.95.05"),
                "ctl": state(),  # no GPU: no module, not drift
            }
        )
        self.assertEqual(
            drift,
            [
                "nvidia module loaded: 580.82.07 on b; 580.95.05 on a",
                "nvidia module on b: 580.82.07 loaded, 580.95.05 installed",
            ],
        )

    def test_a_module_installed_but_not_loaded_is_not_a_version_mismatch(self):
        self.assertEqual(fleet.fleet_drift({"a": state(on_disk="580.95.05"), "b": state()}), [])

    def test_a_pending_reboot_is_drift_even_on_level_packages(self):
        drift = fleet.fleet_drift({"a": state(reboot="linux-image-6.8.0-150-generic"), "b": state()})
        self.assertEqual(drift, ["reboot pending on a: linux-image-6.8.0-150-generic"])

    def test_hosts_sharing_a_machine_id_are_named(self):
        drift = fleet.fleet_drift(
            {"a": state(machine_id="1f"), "b": state(machine_id="1f"), "c": state(machine_id="2e")}
        )
        self.assertEqual(len(drift), 1)
        self.assertTrue(drift[0].startswith("machine-id shared by a,b:"), drift)

    def test_a_model_s_settings_are_compared_between_its_machines_alone(self):
        """A new node had its fans on another mode than its twins, and no NUMA nodes
        (2026-12-28): nothing on its disks says so."""
        read = fleet.fleet_hardware(["M1: fan mode\tfull", "M1: NUMA nodes\t2", "a warning"])
        self.assertEqual(read, {"M1: fan mode": "full", "M1: NUMA nodes": "2"})
        drift = fleet.fleet_drift(
            {
                "a": state(hardware=read),
                "b": state(hardware={**read, "M1: fan mode": "unread, no ipmitool"}),
                "c": state(hardware={"M2: fan mode": "optimal"}),
            }
        )
        self.assertEqual(drift, ["setting of M1: fan mode: full on a; unread, no ipmitool on b"])

    def test_a_component_the_twins_have_is_missing_on_the_new_one(self):
        """The BMC playbook, run by hand, had never run on a new node (2026-12-28)."""
        alike = {"model": "M1"}
        drift = fleet.fleet_drift(
            {
                "a": {**state(), **alike, "components": ["bmc", "docker"]},
                "b": {**state(), **alike, "components": ["bmc", "docker"]},
                "c": {**state(), **alike, "components": ["docker", "nfs"]},
                "d": {**state(), "model": "M2", "components": []},
                "e": {**state(), **alike, "components": ["bmc", "docker", "nfs"]},
            }
        )
        self.assertEqual(drift, ["component bmc of M1: on a,b,e, not on c"])

    def test_a_component_not_meant_for_a_host_is_not_missing_there(self):
        """A controller of the login nodes' model lacked five of theirs (2026-12-28)."""
        login = {**state(), "model": "M1", "components": ["bmc", "local_tmp"]}
        controller = {**state(), "model": "M1", "components": [], "unmeant": ["local_tmp"]}
        drift = fleet.fleet_drift({"l1": login, "l2": login, "c": controller})
        self.assertEqual(drift, ["component bmc of M1: on l1,l2, not on c"])

    def test_the_script_s_lines_are_what_the_filter_reads(self):
        """With stand-ins for what asks a machine: a check never does (tests/lib/host_guard.py)."""
        cards = "GPU X, Disabled, Enabled, 450.00 W, Enabled\\nGPU X, Disabled, Enabled, 300.00 W, Enabled\\n"
        answers = {"ipmitool": " 01\\n", "lspci": "ACSCtl: SrcValid-\\n", "nvidia-smi": cards}
        with tempfile.TemporaryDirectory() as directory:
            for name, answer in answers.items():
                program = Path(directory) / name
                program.write_text(f"#!/bin/sh\nprintf '{answer}'\n")
                program.chmod(0o755)
            done = subprocess.run(
                ["sh", str(ROOT / "roles/maintenance/files/hardware-settings.sh")],
                env={"PATH": f"{directory}:{host_guard.path('/usr/bin:/bin')}"},
                capture_output=True, text=True, timeout=bounds.CHILD, check=True,
            )  # fmt: skip
        read = fleet.fleet_hardware(done.stdout.splitlines())
        self.assertEqual(len(read), len(done.stdout.splitlines()), done.stdout)
        self.assertEqual(
            {k: v for k, v in read.items() if k.startswith("GPU X")},
            {
                "GPU X: ECC": "Disabled",
                "GPU X: ECC after a reboot": "Enabled",
                "GPU X: persistence": "Enabled",
                "GPU X: power limit": "300.00 W,450.00 W",
            },
        )
        self.assertLessEqual({v for k, v in read.items() if k.endswith(": fan mode")}, {"full"})


class SysctlOwners(unittest.TestCase):
    def test_each_compared_sysctl_names_the_playbook_whose_role_sets_it(self):
        # The comparison's failure tells the operator which playbook brings a differing
        # sysctl back; a name that went stale would send them to the wrong run.
        owners = yaml.safe_load((ROOT / "roles/maintenance/defaults/main.yml").read_text())[
            "maintenance_consistency_sysctls"
        ]
        self.assertIsInstance(owners, dict)
        for key, playbook in owners.items():
            with self.subTest(key=key):
                text = (ROOT / playbook).read_text()
                roles = set(re.findall(rf"(?:role|name): ({ROLE})", text))
                # and the roles those include (roles/apparmor_userns, from each that lets a
                # program create user namespaces)
                for role in list(roles):
                    for tasks in tracked(f"roles/{role}/tasks/*.yml"):
                        roles |= set(re.findall(rf"^\s+name: ({ROLE})$", tasks.read_text(), re.M))
                setters = [
                    p
                    for p in ansible_files()
                    if p.parent.name == "tasks" and re.search(rf"^\s+{re.escape(key)}:", p.read_text(), re.M)
                ]
                self.assertTrue(setters, f"no role sets {key}")
                self.assertTrue({p.parts[-3] for p in setters} & roles, f"{playbook} runs none of {setters}")

    def test_each_package_installed_from_a_release_file_names_its_playbook(self):
        # package-upgrade.yml cannot level a package no repository carries; its role's
        # playbook can, and the comparison's failure must say which.
        defaults = yaml.safe_load((ROOT / "roles/maintenance/defaults/main.yml").read_text())
        owners = defaults["maintenance_consistency_packages"]
        from_files = {
            p.relative_to(ROOT).parts[1]
            for p in ansible_files()
            if p.parent.name == "tasks" and re.search(r"^\s+deb: ", p.read_text(), re.M)
        }
        named = set()
        for playbook in set(owners.values()):
            text = (ROOT / playbook).read_text()
            named |= set(re.findall(rf"(?:role|name): ({ROLE})", text))
        # The CUDA keyring's .deb bootstraps the CUDA repository, which then carries it.
        levelled_by_their_repository = {"package_repos"}
        self.assertTrue(from_files, "no role installs a release file")
        self.assertEqual(
            from_files - named - levelled_by_their_repository,
            set(),
            "add the package and its playbook to maintenance_consistency_packages",
        )


if __name__ == "__main__":
    unittest.main()
