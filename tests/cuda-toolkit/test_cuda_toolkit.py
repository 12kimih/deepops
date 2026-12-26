"""plugins/filter/cuda_toolkit.py, and the tables it reads in roles/cuda_toolkit_defaults
and roles/nvidia_versions."""

import importlib.util
import re
import sys
import unittest
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import render  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ct = load("cuda_toolkit", "plugins/filter/cuda_toolkit.py")
nv = load("nvidia", "plugins/filter/nvidia.py")
DEFAULTS = yaml.safe_load((ROOT / "roles/cuda_toolkit_defaults/defaults/main.yml").read_text())
VERSIONS = yaml.safe_load((ROOT / "roles/nvidia_versions/defaults/main.yml").read_text())
RELEASES = DEFAULTS["cuda_releases"]
GCC = DEFAULTS["cuda_toolkit_host_gcc"]
BRANCH = VERSIONS["nvidia_cuda_release_driver_branch"]
COMPAT = VERSIONS["nvidia_cuda_compat_driver_branches"]
PLATFORMS = yaml.safe_load((ROOT / "roles/cuda_toolkit_defaults/vars/main.yml").read_text())[
    "cuda_toolkit_platforms"
]


def ubuntu(release):
    """cuda_toolkit_platform on an Ubuntu release."""
    facts = {"ansible_facts": {"distribution_version": release}}
    return {k: render(v, facts) if isinstance(v, str) else v for k, v in PLATFORMS["Debian"].items()}


UBUNTU = ubuntu("24.04")


def rhel(major):
    """cuda_toolkit_platform on a RHEL release."""
    return {
        k: v.replace("{{ ansible_facts.distribution_major_version }}", major) if isinstance(v, str) else v
        for k, v in PLATFORMS["RedHat"].items()
    }


def offered(oldest="11.8", release="13.0", branch=580, platform=UBUNTU):
    return ct.cuda_toolkits_offered(RELEASES, oldest, release, branch, COMPAT, platform)


def minors(entries):
    return [ct.cuda_minor(e["version"]) for e in entries]


# A V100 and a TITAN V (Volta), an RTX 2080 Ti (Turing), an A40 (Ampere).
V100, TITAN_V, RTX_2080_TI, A40 = "0x1db4", "0x1d81", "0x1e07", "0x2235"
LAST = DEFAULTS["cuda_pre_turing_last_major"]


def served(*gpus, release="13.0", branch=580):
    return ct.cuda_toolkits_offered(
        RELEASES, "11.8", release, branch, COMPAT, UBUNTU, list(gpus), nv.nvidia_pre_turing(list(gpus)), LAST
    )


class OlderGpus(unittest.TestCase):
    def test_only_older_gpus_get_no_later_major(self):
        offered = served(TITAN_V)
        self.assertEqual(minors(offered)[-1], "12.9")
        self.assertEqual(ct.cuda_default_toolkit(offered), "12.9")
        self.assertFalse(any(e["skips_old_gpus"] for e in offered))

    def test_mixed_gpus_keep_the_later_major_and_default_to_the_last_for_all(self):
        offered = served(V100, RTX_2080_TI, V100)
        skipping = [m for m, e in zip(minors(offered), offered) if e["skips_old_gpus"]]
        self.assertEqual(skipping, [m for m in minors(offered) if ct._minor(m)[0] > LAST])
        self.assertIn("13.0", skipping)
        self.assertEqual(ct.cuda_default_toolkit(offered), "12.9")
        self.assertEqual(ct.cuda_default_toolkit(offered, "newest"), "12.9")

    def test_newer_gpus_alone_or_none_known_change_nothing(self):
        for gpus in ((A40, RTX_2080_TI), ()):
            with self.subTest(gpus=gpus):
                self.assertEqual(served(*gpus), [dict(e, skips_old_gpus=False) for e in offered()])
                self.assertEqual(ct.cuda_default_toolkit(served(*gpus)), "13.0")

    def test_the_bound_is_cuda_13s(self):
        # CUDA 13.0 removed offline compilation for Maxwell, Pascal and Volta.
        self.assertEqual(LAST, 12)


class Offered(unittest.TestCase):
    def test_every_minor_of_the_driver_major_from_the_oldest(self):
        offered = ct.cuda_toolkits_offered(RELEASES, "11.8", "13.0")
        self.assertEqual(minors(offered)[0], "11.8")
        self.assertEqual(minors(offered)[-1], ct.cuda_minor(RELEASES[-1]["version"]))
        newer = [m for m, e in zip(minors(offered), offered) if e["newer_than_driver"]]
        self.assertEqual(newer, [m for m in minors(offered) if ct._minor(m) > (13, 0)])

    def test_the_default_is_the_newest_the_driver_supports(self):
        self.assertEqual(ct.cuda_default_toolkit(ct.cuda_toolkits_offered(RELEASES, "11.8", "13.0")), "13.0")
        self.assertEqual(ct.cuda_default_toolkit(ct.cuda_toolkits_offered(RELEASES, "11.8", "13.5")), "13.5")
        # A minor never released (12.7) between: the newest at or below the driver's.
        self.assertEqual(ct.cuda_default_toolkit(ct.cuda_toolkits_offered(RELEASES, "11.8", "12.7")), "12.6")
        self.assertEqual(ct.cuda_default_toolkit(ct.cuda_toolkits_offered(RELEASES, "13.1", "13.0")), "")

    def test_a_later_major_is_not_offered(self):
        offered = ct.cuda_toolkits_offered(RELEASES, "11.8", "12.9")
        self.assertEqual(minors(offered)[-1], "12.9")
        self.assertFalse(any(e["newer_than_driver"] for e in offered))

    def test_the_default_moves_with_the_driver_branch(self):
        # R580, R595 and R620 (the current long-term and production branches).
        for branch, default in ((580, "13.0"), (595, "13.2"), (620, "13.5")):
            release = nv.cuda_release_for_driver(BRANCH, branch)
            with self.subTest(branch=branch):
                self.assertEqual(ct.cuda_default_toolkit(offered("11.8", release, branch)), default)

    def test_newer_toolkits_get_forward_compatibility_where_nvidia_supports_the_branch(self):
        on580 = {ct.cuda_minor(e["version"]): e for e in offered()}
        self.assertEqual(
            [m for m, e in on580.items() if e["compat"]], ["13.1", "13.2", "13.3", "13.4", "13.5"]
        )
        self.assertFalse(on580["13.0"]["compat"])
        # 585 is no branch NVIDIA lists: nothing is supported there.
        self.assertFalse(any(e["compat"] for e in offered(branch=585)))
        # On R595 (CUDA 13.2) 13.3 to 13.5 are newer; the matrix lists 595 for them.
        on595 = {ct.cuda_minor(e["version"]): e["compat"] for e in offered(release="13.2", branch=595)}
        self.assertEqual([m for m, c in on595.items() if c], ["13.3", "13.4", "13.5"])

    def test_the_rhel_family_offers_what_nvidia_ships_for_its_release(self):
        self.assertEqual(minors(offered(platform=rhel("10")))[0], "13.0")
        self.assertEqual(minors(offered(platform=rhel("9"))), minors(offered()))
        self.assertFalse(ct.cuda_shipped({"version": "12.9.1", "shipped": ["rhel9"]}, rhel("10")))
        self.assertTrue(ct.cuda_shipped({"version": "12.9.1", "shipped": []}, UBUNTU))

    def test_ubuntu_26_04_offers_what_nvidia_ships_for_it(self):
        # Older ones compile nothing there: glibc 2.43 declares names their headers define.
        self.assertEqual(minors(offered(release="13.5", branch=620, platform=ubuntu("26.04"))),
                         ["13.3", "13.4", "13.5"])  # fmt: skip
        self.assertEqual(minors(offered(release="13.5", branch=620))[0], "11.8")

    def test_ubuntu_26_04_builds_them_all_with_its_default_compiler(self):
        entries = offered(release="13.5", branch=620, platform=ubuntu("26.04"))
        chosen = ct.cuda_host_compilers(entries, GCC, 15, [11, 12, 13, 14, 16])
        self.assertEqual({(e["gcc"], e["gcc_package"]) for e in chosen}, {(15, "")})

    def test_each_platform_takes_the_compat_package_of_its_repository(self):
        for platform, suffix in (
            (UBUNTU, "_amd64.deb"),
            (rhel("9"), ".el9.x86_64.rpm"),
            (rhel("10"), ".el10.x86_64.rpm"),
        ):
            on580 = [e for e in offered(platform=platform) if e["compat"]]
            with self.subTest(suffix=suffix):
                self.assertEqual(minors(on580), ["13.1", "13.2", "13.3", "13.4", "13.5"])
                for e in on580:
                    self.assertTrue(e["compat_package"]["package"].endswith(suffix))

        # 12.3 (in NVIDIA's matrix for R535) has a package in RHEL 9's repository, none
        # in Ubuntu's.
        def on535(platform):
            entries = offered(oldest="12.0", release="12.2", branch=535, platform=platform)
            return {ct.cuda_minor(e["version"]): e["compat"] for e in entries}

        self.assertFalse(on535(UBUNTU)["12.3"])
        self.assertTrue(on535(rhel("9"))["12.3"])

    def test_the_default_policy(self):
        self.assertEqual(ct.cuda_default_toolkit(offered(), "driver"), "13.0")
        self.assertEqual(ct.cuda_default_toolkit(offered(), "newest"), "13.5")
        self.assertEqual(ct.cuda_default_toolkit(offered(branch=585), "newest"), "13.0")
        with self.assertRaises(Exception):
            ct.cuda_default_toolkit(offered(), "latest")


class HostCompilers(unittest.TestCase):
    NOBLE = [9, 10, 11, 12, 13, 14]  # apt-cache pkgnames g++- on Ubuntu 24.04

    def choose(self, default=13, available=NOBLE, oldest="11.8"):
        return {
            ct.cuda_minor(e["version"]): e
            for e in ct.cuda_host_compilers(offered(oldest), GCC, default, available)
        }

    def test_older_toolkits_get_the_newest_versioned_g_plus_plus_they_accept(self):
        out = self.choose()
        self.assertEqual(out["11.8"]["ccbin"], "/usr/bin/g++-11")
        self.assertEqual({out[m]["ccbin"] for m in ("12.0", "12.1", "12.2", "12.3")}, {"/usr/bin/g++-12"})
        self.assertEqual(out["12.4"]["ccbin"], "/usr/bin/g++")
        self.assertEqual(out["12.4"]["gcc"], 13)
        self.assertEqual(out["13.5"]["gcc_package"], "")

    def test_a_toolkit_without_a_compiler_says_why(self):
        out = self.choose(available=[13, 14])
        self.assertIsNone(out["11.8"]["gcc"])
        self.assertIn("accepts GCC up to 11", out["11.8"]["no_compiler"])
        self.assertEqual(out["12.4"]["no_compiler"], "")
        out = self.choose(oldest="11.0")
        self.assertIn("no row", out["11.0"]["no_compiler"])

    def test_a_newer_default_compiler_moves_more_toolkits_to_versioned_ones(self):
        out = self.choose(default=15, available=[12, 13, 14, 15])
        self.assertEqual(out["12.9"]["ccbin"], "/usr/bin/g++-14")
        self.assertEqual(out["13.0"]["ccbin"], "/usr/bin/g++")

    def test_every_module_names_its_compiler_by_path(self):
        # A GCC module (OpenHPC's gnu12 and newer) puts a g++ nvcc refuses first on PATH.
        out = self.choose(default=11, available=[])
        self.assertEqual({e["ccbin"] for e in out.values()}, {"/usr/bin/g++"})
        self.assertEqual({e["gcc_package"] for e in out.values()}, {""})

    def test_the_default_compiler_major_from_apt_or_dnf(self):
        show = "Package: g++\nVersion: 4:13.2.0-7ubuntu1\nDepends: g++-13\n"
        self.assertEqual(ct.cuda_gcc_major(show), 13)
        self.assertEqual(ct.cuda_gcc_major("Package: g++-13\nVersion: 13.3.0\n\n" + show), 13)
        self.assertEqual(ct.cuda_gcc_major("11.5.0"), 11)
        self.assertEqual(ct.cuda_gcc_major(""), "")
        self.assertEqual(ct.cuda_gcc_major("Package: clang-15\nVersion: 1:15.0.7\n"), "")


class Tables(unittest.TestCase):
    def test_every_catalog_minor_has_its_driver_branch(self):
        for release in RELEASES:
            minor = ct.cuda_minor(release["version"])
            with self.subTest(minor=minor):
                self.assertIn(minor, BRANCH)
                driver = re.match(r"cuda_[0-9.]+_([0-9]+)\.", release["runfile"])
                if driver:  # up to 13.3 the runfile carries the driver it bundles
                    self.assertEqual(int(driver.group(1)), BRANCH[minor])

    def test_every_catalog_minor_from_11_4_has_its_host_compiler(self):
        for release in RELEASES:
            minor = ct.cuda_minor(release["version"])
            if ct._minor(minor) >= (11, 4):
                with self.subTest(minor=minor):
                    self.assertIn(minor, GCC)

    def test_a_driver_branch_past_the_table_is_refused(self):
        newest = max(BRANCH.values())
        self.assertEqual(nv.cuda_release_for_driver(BRANCH, newest), max(BRANCH, key=ct._minor))
        with self.assertRaises(ValueError):
            nv.cuda_release_for_driver(BRANCH, newest + 5)

    def test_every_compat_release_in_the_matrix_has_its_package(self):
        def packaged(repo):
            return {ct.cuda_minor(r["version"]) for r in RELEASES if repo in (r.get("compat") or {})}

        # Ubuntu's repository directory the packages come from starts at 12.4: a toolkit
        # without one gets no compat libraries (cuda_toolkits_offered). RHEL 9's has
        # them all, RHEL 10's one for every release it ships.
        self.assertEqual(set(COMPAT) - packaged("ubuntu2404"), {"12.3"})
        self.assertEqual(set(COMPAT) - packaged("rhel9"), set())
        shipped10 = {ct.cuda_minor(r["version"]) for r in RELEASES if "rhel10" in r["shipped"]}
        self.assertEqual(packaged("rhel10"), shipped10)
        for r in RELEASES:
            for repo, package in (r.get("compat") or {}).items():
                with self.subTest(version=r["version"], repo=repo):
                    minor = ct.cuda_minor(r["version"]).replace(".", "-")
                    separator = "_" if repo == "ubuntu2404" else "-"
                    self.assertTrue(
                        package["package"].startswith(f"cuda-compat-{minor}{separator}{package['driver']}-")
                    )
                    self.assertRegex(package["checksum"], r"^sha256:[0-9a-f]{64}$")

    def test_the_modules_property_is_one_lmod_knows(self):
        paths = yaml.safe_load((ROOT / "roles/deepops_paths/defaults/main.yml").read_text())
        template = (ROOT / "roles/nvidia_cuda_toolkit/templates/cuda.lua.j2").read_text()
        for name, value in re.findall(r'add_property\("(\w+)", "(\w+)"\)', template):
            self.assertIn(value, paths["lmod_properties"].get(name, {}), name)


class Replaced(unittest.TestCase):
    TREE, MODS = "/opt/site/cuda", "/opt/site/modulefiles/cuda"

    def entries(self, *names):
        return [f"{self.TREE}/{n}" for n in names] + [f"{self.MODS}/{n}" for n in names]

    def test_a_served_minor_goes_and_its_patch_named_tree_too(self):
        out = ct.cuda_replaced_paths(
            [f"{self.TREE}/12.4", f"{self.TREE}/12.6.3", f"{self.MODS}/12.4.lua"],
            [self.TREE, self.MODS],
            ["12.4.1", "12.6.3"],
            "11.8",
        )
        self.assertEqual(
            sorted(out),
            sorted(
                [f"{self.TREE}/12.4", f"{self.TREE}/12.6.3", f"{self.MODS}/12.4.lua", self.TREE, self.MODS]
            ),
        )

    def test_a_minor_below_the_oldest_goes_without_a_replacement(self):
        out = ct.cuda_replaced_paths(self.entries("11.7", "11.8"), [self.TREE, self.MODS], ["11.8.0"], "11.8")
        self.assertIn(f"{self.TREE}/11.7", out)
        self.assertIn(f"{self.MODS}/11.7", out)

    def test_a_minor_no_module_serves_stays_with_its_directory(self):
        # 13.0 kept out (the driver, a missing compiler): its tree is the only one there is.
        out = ct.cuda_replaced_paths(self.entries("12.4", "13.0"), [self.TREE, self.MODS], ["12.4.1"], "11.8")
        self.assertEqual(sorted(out), sorted([f"{self.TREE}/12.4", f"{self.MODS}/12.4"]))

    def test_the_earlier_paths_answer_with_the_toolkit_of_their_minor(self):
        links = ct.cuda_tree_links(
            [{"tree": self.TREE + "/", "modules": self.MODS}], ["11.8.0", "12.4.1"], "/sw/cuda"
        )
        self.assertEqual(
            links,
            [
                {"path": f"{self.TREE}/11.8", "src": "/sw/cuda/11.8.0"},
                {"path": f"{self.TREE}/12.4", "src": "/sw/cuda/12.4.1"},
            ],
        )

    def test_anything_not_named_by_a_version_stays(self):
        out = ct.cuda_replaced_paths(
            self.entries("12.4") + [f"{self.MODS}/.version"], [self.TREE, self.MODS], ["12.4.1"], "11.8"
        )
        self.assertEqual(sorted(out), sorted([f"{self.TREE}/12.4", f"{self.MODS}/12.4", self.TREE]))


if __name__ == "__main__":
    unittest.main()
