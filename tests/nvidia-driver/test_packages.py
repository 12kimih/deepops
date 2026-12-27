"""The packages roles/nvidia_driver installs from the Ubuntu archive: the full driver on
the precompiled modules by default, the compute-only set with nvidia_driver_headless."""

import fnmatch
import sys
import unittest
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import ROOT, condition, load, render, role_defaults  # noqa: E402
from repo_scan import ansible_files, role_var_files  # noqa: E402

ROLE = ROOT / "roles/nvidia_driver"
VARS = yaml.safe_load((ROLE / "vars/main.yml").read_text())
TASK = next(
    t for t in load("roles/nvidia_driver/tasks/ubuntu.yml") if t["name"].startswith("Determine the NVIDIA")
)


def packages(**settings):
    values = {
        **role_defaults("nvidia_driver"),
        **VARS,
        "nvidia_driver_branch": "580",
        **settings,
        "ansible_facts": {
            "os_family": "Debian",
            "distribution": "Ubuntu",
            "kernel": "6.8.0-149-generic",
            "packages": {"linux-generic": [{"version": "6.8.0.149.149"}]},
        },  # fmt: skip
    }
    # kernel_flavour (plugins/filter/kernel.py, its own tests) gives the flavour the host boots.
    values["_kernel_flavour"] = "generic"
    for name in ("_branch", "_flavoured"):
        values[name] = render(TASK["vars"][name], values)
    return render(TASK["set_fact"]["nvidia_driver_packages_resolved"], values)


# NVIDIA's own list for Ubuntu (Driver Installation Guide, "Removing the Driver").
NVIDIA_REMOVES = """cuda-compat libnvidia-cfg1 libnvidia-compute libnvidia-decode libnvidia-encode
libnvidia-extra libnvidia-fbc1 libnvidia-gl libnvidia-gpucomp libnvidia-nscq libnvsdm libxnvctrl
nvidia-dkms-open nvidia-driver nvidia-fabricmanager nvidia-firmware nvidia-headless-open
nvidia-headless-no-dkms-open nvidia-imex nvidia-kernel-common nvidia-kernel-source-open
nvidia-modprobe nvidia-open nvidia-persistenced nvidia-settings nvidia-xconfig""".split()


class OwnPackages(unittest.TestCase):
    def test_a_removal_takes_what_nvidias_guide_removes(self):
        owned = VARS["_nvidia_driver_packages"]["Debian"]
        # A name as the archive or NVIDIA's repository has it: the stem and a branch.
        left = [n for n in NVIDIA_REMOVES if not any(fnmatch.fnmatch(f"{n}-620", p) for p in owned)]
        self.assertEqual(left, [])

    def test_never_the_container_toolkit(self):
        for name in ("nvidia-container-toolkit", "nvidia-container-toolkit-base", "libnvidia-container1"):
            self.assertFalse(
                any(fnmatch.fnmatch(name, p) for p in VARS["_nvidia_driver_packages"]["Debian"]), name
            )

    def test_the_archive_pin_reaches_the_names_without_nvidia(self):
        pinned = VARS["nvidia_driver_archive_only"]
        for name in (
            "nvidia-open",
            "libnvidia-nscq",
            "libnvsdm",
            "nvlink5",
            "cuda-drivers-580",
            "libxnvctrl0",
        ):
            self.assertTrue(any(fnmatch.fnmatch(name, p) for p in pinned), name)
        # What other roles take from the same repository stays reachable.
        for name in ("cuda-toolkit-13-5", "cuda-driver-dev-13-5", "datacenter-gpu-manager-4-cuda13"):
            self.assertFalse(any(fnmatch.fnmatch(name, p) for p in pinned), name)


class HopperFirmware(unittest.TestCase):
    """R620 does not start a Hopper GPU of subrevision 3 with a VBIOS before 96.00.68.00."""

    def old(self, *versions):
        return render(VARS["nvidia_driver_hopper_vbios_old"], {**VARS, "nvidia_driver_vbios": {"stdout_lines": list(versions)}})  # fmt: skip

    def test_an_older_one_is_named(self):
        self.assertEqual(self.old("96.00.61.00.01", "96.00.89.00.01"), ["96.00.61.00.01"])

    def test_the_first_good_one_and_other_generations_pass(self):
        self.assertEqual(self.old("96.00.68.00.01", "92.00.45.00.03", "95.02.66.00.02"), [])

    def test_a_host_that_was_not_asked_has_none(self):
        self.assertEqual(render(VARS["nvidia_driver_hopper_vbios_old"], VARS), [])


class ArchivePackages(unittest.TestCase):
    def test_the_full_driver_on_precompiled_modules_by_default(self):
        # The modules package provides nvidia-dkms-580-server-open: nothing compiles.
        self.assertEqual(
            packages(), ["linux-modules-nvidia-580-server-open-generic", "nvidia-driver-580-server-open"]
        )

    def test_headless_keeps_compute_and_the_tools_only(self):
        self.assertEqual(
            packages(nvidia_driver_headless=True),
            [
                "linux-modules-nvidia-580-server-open-generic",
                "nvidia-headless-no-dkms-580-server-open",
                "nvidia-utils-580-server",
            ],  # fmt: skip
        )

    def test_the_flavours_follow_the_toggles(self):
        self.assertEqual(
            packages(nvidia_driver_kernel_modules="proprietary", nvidia_driver_server_branch=False),
            ["linux-modules-nvidia-580-generic", "nvidia-driver-580"],
        )

    def test_an_override_is_taken_as_written(self):
        self.assertEqual(packages(nvidia_driver_package="nvidia-driver-570-open"), ["nvidia-driver-570-open"])


class GraphicsDispatchers(unittest.TestCase):
    """glvnd's dispatchers and the Vulkan loader, by name wherever the driver renders: the
    driver packages do not depend on them, so a desktop's removal autoremoved them."""

    TASK = next(
        t
        for t in load("roles/nvidia_driver/tasks/present.yml")
        if t["name"].startswith("Install the graphics")
    )

    def installs(self, distribution="Ubuntu", family="Debian", **settings):
        values = {**role_defaults("nvidia_driver"), **VARS, "nvidia_driver_branch": "580", **settings,
                  "ansible_facts": {"os_family": family, "distribution": distribution}}  # fmt: skip
        if not condition(self.TASK["when"], values):
            return []
        return render(self.TASK["repo_package"]["name"], values)

    def test_the_full_driver_keeps_every_dispatcher_by_name(self):
        got = self.installs()
        for name in ("libegl1", "libgl1", "libglx0", "libopengl0", "libgles2", "libvulkan1", "libglvnd0"):
            self.assertIn(name, got)
        self.assertIn("vulkan-loader", self.installs("Rocky", "RedHat"))

    def test_the_headless_set_renders_nothing_and_takes_none(self):
        self.assertEqual(self.installs(nvidia_driver_headless=True), [])
        self.assertTrue(self.installs(nvidia_driver_headless=True, nvidia_driver_install_method="nvidia_repo"),
                        "NVIDIA's repository installs the full driver whatever headless says")  # fmt: skip

    def test_they_are_never_the_components_to_remove(self):
        owned = " ".join(VARS["_nvidia_driver_packages"]["Debian"])
        for name in VARS["_nvidia_driver_graphics_dispatchers"]["Debian"]:
            self.assertNotIn(name, owned)


class ArchivePin(unittest.TestCase):
    """The archive-only pin refuses the CUDA repository's NVIDIA packages; a version takes
    the first record matching it, in the files' name order, so the pin is read after every
    pin a role writes (package_repos: <repository>.pref), which hold their own packages.
    A repository is declared in a task's package_repos_repo or, one per family, in a role's
    vars (name, uris and pin together)."""

    def test_the_pin_is_read_after_every_repository_pin(self):
        pin = Path(VARS["nvidia_driver_archive_pin"])
        self.assertEqual(pin.parent, Path("/etc/apt/preferences.d"))
        names = set()

        def walk(node):
            if isinstance(node, dict):
                repo = node.get("package_repos_repo")
                if isinstance(repo, dict) and "pin" in repo:
                    names.add(repo["name"])
                if {"name", "uris", "pin"} <= node.keys():
                    names.add(node["name"])
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        for path in ansible_files() + role_var_files():
            walk(yaml.safe_load(path.read_text()))
        self.assertIn("nvidia-container-toolkit", names)
        for name in names:
            self.assertLess(f"{name}.pref", pin.name, name)


class NvidiaRepository(unittest.TestCase):
    def test_what_dkms_builds_with_is_installed_before_the_driver(self):
        # The driver's packages depend on neither, and apt 3 met dkms' "gcc | c-compiler"
        # with pcc, whose build fails.
        names = [t["name"] for t in load("roles/nvidia_driver/tasks/ubuntu.yml")]
        driver = names.index("Install the NVIDIA driver from the NVIDIA repo (Ubuntu, nvidia_repo)")
        for before in (
            "Install the headers of the kernel the host boots (Ubuntu, nvidia_repo)",
            "Install the compiler DKMS builds the modules with (Ubuntu, nvidia_repo)",
        ):
            self.assertLess(names.index(before), driver)

    def test_the_archive_s_prebuilt_modules_bring_no_compiler(self):
        for t in load("roles/nvidia_driver/tasks/ubuntu.yml"):
            if t["name"].startswith(("Install the headers", "Install the compiler")):
                for method, runs in (("ubuntu_repo", False), ("nvidia_repo", True)):
                    self.assertEqual(condition(t["when"], {"nvidia_driver_install_method": method}), runs)


if __name__ == "__main__":
    unittest.main()
