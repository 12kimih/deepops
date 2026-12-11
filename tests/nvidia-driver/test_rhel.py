"""What roles/nvidia_driver installs on Rocky Linux, after NVIDIA's Driver Installation
Guide (conformance/nvidia_driver.yml): a module stream on Rocky 9, a version lock on
Rocky 10, DKMS against the matched development package of the kernel the host boots
(built for it by name, an image's own in a node image), and Fabric Manager by platform
and branch."""

import re
import sys
import unittest
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import ROOT, condition, load, render, role_defaults  # noqa: E402

VARS = yaml.safe_load((ROOT / "roles/nvidia_driver/vars/main.yml").read_text())
TASKS = load("roles/nvidia_driver/tasks/redhat.yml")


def values(major="9", kernel="5.14.0-611.5.1.el9_7.x86_64", arch="x86_64", **settings):
    return {
        **role_defaults("nvidia_driver"),
        **VARS,
        "nvidia_driver_branch": "580",
        "deepops_kernel": kernel,  # roles/deepops_paths kernel
        **settings,
        "ansible_facts": {
            "os_family": "RedHat",
            "distribution": "Rocky",
            "distribution_major_version": major,
            "kernel": kernel,
            "architecture": arch,
        },  # fmt: skip
    }


def var(name, **kwargs):
    return render("{{ " + name + " }}", values(**kwargs))


def task(name):
    for item in TASKS:
        for t in [item] + item.get("block", []):
            if t["name"] == name:
                return t
    raise KeyError(name)


class Streams(unittest.TestCase):
    def test_rocky_9_selects_the_branch_by_its_module_stream(self):
        self.assertTrue(var("nvidia_driver_rhel_module_streams"))
        self.assertEqual(var("nvidia_driver_rhel_stream"), "nvidia-driver:580-open")
        self.assertEqual(var("nvidia_driver_rhel_target"), "nvidia-open")
        self.assertEqual(var("nvidia_driver_rhel_stream", nvidia_driver_kernel_modules="proprietary"),
                         "nvidia-driver:580-dkms")  # fmt: skip
        self.assertEqual(
            var("nvidia_driver_rhel_target", nvidia_driver_kernel_modules="proprietary"), "cuda-drivers"
        )

    def test_rocky_10_has_no_streams_and_locks_instead(self):
        self.assertFalse(var("nvidia_driver_rhel_module_streams", major="10"))
        lock = task("Lock the driver packages to the branch (Rocky 10)")
        self.assertTrue(condition(lock["when"], values(major="10")))
        self.assertFalse(condition(lock["when"], values()))
        stream = task("Select the driver branch's module stream (Rocky 9)")
        self.assertFalse(condition(stream["when"], values(major="10")))

    def test_the_lock_names_the_role_s_packages_beside_nvidia_s_selector(self):
        # libnvsdm and cuda-drivers carry no "nvidia": the selector alone left them unlocked.
        self.assertEqual(
            var("nvidia_driver_rhel_lock_selectors", major="10", nvidia_driver_fabricmanager=True),
            ["*nvidia*580*", "nvidia-open-580.*", "nvidia-fabricmanager-580.*", "libnvidia-nscq-580.*",
             "libnvsdm-580.*", "nvidia-imex-580.*"],
        )  # fmt: skip


class Dkms(unittest.TestCase):
    def test_the_module_is_installed_for_the_booted_kernel_by_name(self):
        install = task("Build and install the NVIDIA module for the kernel the host boots (RHEL family)")
        image = "5.14.0-611.55.1.el9_7.x86_64"
        # In an image: added by the package, built for the server's kernel at most.
        lines = [
            "nvidia/620.70.06, 5.14.0-427.24.1.el9_4.x86_64, x86_64: installed",
            "nvidia/620.70.10: added",
        ]
        scope = {
            **values(kernel=image),
            **install["vars"],
            "nvidia_driver_dkms_status": {"stdout_lines": lines},
        }
        self.assertTrue(condition(install["when"], scope))
        self.assertEqual(
            render(" ".join(install["change_command"]["argv"]), scope),
            f"dkms install nvidia/620.70.10 -k {image}",
        )

    def test_dkms_needs_epel_and_the_running_kernel_s_development_package(self):
        self.assertTrue(var("nvidia_driver_rhel_dkms"))
        self.assertTrue(var("nvidia_driver_rhel_dkms", major="10"))
        self.assertEqual(
            var("nvidia_driver_rhel_kernel_devel"), "kernel-devel-matched-5.14.0-611.5.1.el9_7.x86_64"
        )

    def test_the_64k_kernel_takes_its_own_package(self):
        self.assertEqual(
            var("nvidia_driver_rhel_kernel_devel", major="10", arch="aarch64",
                kernel="6.12.0-124.8.1.el10_1.aarch64+64k"),
            "kernel-64k-devel-matched-6.12.0-124.8.1.el10_1.aarch64",
        )  # fmt: skip

    def test_a_precompiled_stream_needs_neither(self):
        self.assertFalse(var("nvidia_driver_rhel_dkms", nvidia_driver_rhel_module_stream="nvidia-driver:580"))
        for name in ("Add EPEL and CodeReady Builder, which DKMS comes from",
                     "Install the headers and development packages of the kernel the host boots (RHEL family)"):  # fmt: skip
            self.assertFalse(
                condition(task(name)["when"], values(nvidia_driver_rhel_module_stream="nvidia-driver:580"))
            )

    def test_the_driver_install_brings_no_kernel(self):
        install = task("Install the NVIDIA driver (RHEL family)")["repo_package"]
        refuse = render(install["refuse"], values())
        self.assertEqual(refuse, [r"kernel(-\w+)?-core$"])
        for name in ("kernel-core", "kernel-64k-core", "kernel-rt-core"):
            self.assertTrue(re.match(refuse[0], name), name)
        for name in ("kernel-devel-matched", "kernel-headers", "kernel-core-devel"):
            self.assertFalse(re.match(refuse[0], name), name)


class FabricManager(unittest.TestCase):
    def test_by_platform_and_branch(self):
        self.assertEqual(var("nvidia_driver_rhel_fabricmanager_packages"), ["@nvidia-driver:580-open/fm"])
        self.assertEqual(
            var("nvidia_driver_rhel_fabricmanager_packages", nvidia_driver_branch="620", arch="aarch64"),
            ["nvidia-fabricmanager-direct", "libnvidia-nscq", "nvidia-imex-direct"],
        )
        self.assertEqual(
            var("nvidia_driver_rhel_fabricmanager_packages", nvidia_driver_branch="620"),
            ["nvidia-fabricmanager-direct", "libnvidia-nscq", "nvidia-imex-direct", "libnvsdm"],
        )
        self.assertEqual(
            var("nvidia_driver_rhel_fabricmanager_packages", major="10"),
            ["nvidia-fabricmanager", "libnvidia-nscq", "libnvsdm", "nvidia-imex"],
        )


if __name__ == "__main__":
    unittest.main()
