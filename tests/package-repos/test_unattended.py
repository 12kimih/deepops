#!/usr/bin/env python3
"""What a role's own repository gives the hosts' unattended upgrade (roles/package_repos
`unattended`): nginx's, within its pinned branch, and only where the hosts run one; and the
RHEL family's step that takes it (roles/os_updates deepops-vendor-upgrade)."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
from ansible_yaml import load, render, role_variables  # noqa: E402

FACTS = {
    "Debian": {"os_family": "Debian", "distribution": "Ubuntu"},
    "RedHat": {"os_family": "RedHat", "distribution": "Rocky", "distribution_major_version": "9"},
}
LIST, APT = "/etc/deepops/unattended/nginx", "/etc/apt/apt.conf.d/52deepops-unattended-upgrades-nginx"


def values(family, **own):
    return {
        **role_variables("package_repos"), **role_variables("nginx"), "ansible_facts": FACTS[family],
        "deepops_image_build": False, "deepops_warewulf_booted": False, "package_repos_state": "present", **own,
    }  # fmt: skip


def nginx(family, **own):
    v = values(family, **own)
    return {**v, "package_repos_r": render("{{ nginx_repo }}", v)}


def given(family, **own):
    return render("{{ package_repos_unattended }}", nginx(family, **own))


class Given(unittest.TestCase):
    def test_nginx_is_taken_on_both_families_by_its_packages_names(self):
        self.assertEqual(given("RedHat"), {LIST: "nginx\nnginx-module-*\n"})
        files = given("Debian")
        self.assertEqual(files[LIST], "nginx\nnginx-module-*\n")
        self.assertIn('"origin=nginx,codename=${distro_codename}";', files[APT])
        self.assertLess("52deepops-unattended-upgrades", Path(APT).name, "read after the list that clears")

    def test_a_host_without_an_unattended_upgrade_is_given_nothing(self):
        for own in (
            {"os_updates_policy": "off"},
            {"os_updates_policy": "unmanaged"},
            {"package_repos_state": "absent"},
        ):
            with self.subTest(own):
                self.assertEqual(given("Debian", **own), {})
        image = {"deepops_image_build": True, "os_updates_policy": "off"}
        self.assertEqual(list(given("RedHat", **image)), [LIST], "a node image's own upgrade")
        self.assertEqual(given("RedHat", **image, os_updates_image_policy="off"), {})

    def test_another_repository_gives_nothing_unless_it_says_so(self):
        for family in FACTS:
            v = values(family, package_repos_r={"name": "tools", "uris": "https://apt.example.com"})
            self.assertEqual(render("{{ package_repos_unattended }}", v), {})

    def test_whoever_gives_pins_its_branch(self):
        v = nginx("RedHat")
        repo, branch = v["package_repos_r"], v["nginx_branch"]
        self.assertEqual(repo["includepkgs"], [f"nginx-{branch}.*", f"nginx-module-*-{branch}.*"])
        self.assertEqual(
            repo["pin"],
            {"pin": f"version {branch}.*", "priority": 900, "packages": ["nginx", "nginx-module-*"]},
        )

    def test_what_it_writes_is_recorded_and_the_rest_removed(self):
        [write] = [t for t in load("roles/package_repos/tasks/unattended.yml") if "copy" in t]
        self.assertEqual(write["loop"], "{{ package_repos_unattended | dict2items }}")
        self.assertIn("package_repos_unattended", (ROOT / "roles/package_repos/tasks/claim.yml").read_text())


class Step(unittest.TestCase):
    """deepops-vendor-upgrade with an rpm of three packages and a dnf that says its arguments."""

    def run_it(self, globs):
        with tempfile.TemporaryDirectory() as d:
            bin_, lists = Path(d, "bin"), Path(d, "lists")
            bin_.mkdir()
            lists.mkdir()
            for i, text in enumerate(globs):
                (lists / str(i)).write_text(text)
            stubs = {
                "rpm": 'for n in nginx nginx-module-acme bash; do case $n in $4) echo "$n" ;; esac; done\n',
                "dnf": f'printf "%s\\n" "$@" >> {d}/said\n',
            }
            for name, body in stubs.items():
                (bin_ / name).write_text("#!/bin/sh\n" + body)
                (bin_ / name).chmod(0o755)
            v = {
                **role_variables("os_updates"), "ansible_managed": "Ansible managed", "ansible_facts": FACTS["RedHat"],
                "deepops_warewulf_booted": False, "os_updates_unattended_dir": str(lists), "deepops_package_mark": "DeepOps::Run",
                "deepops_package_bounded": ["sh", "-c", 'shift; "$@"', "bounded", "1800"],
                "deepops_package_download_limit": 1800,
            }  # fmt: skip
            script = Path(d, "script")
            script.write_text(
                render((ROOT / "roles/os_updates/templates/deepops-vendor-upgrade.j2").read_text(), v)
            )
            env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}"}
            done = subprocess.run(
                ["sh", str(script)], env=env, capture_output=True, text=True, timeout=bounds.CHILD
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            said = Path(d, "said")
            return said.read_text().splitlines() if said.exists() else []

    def test_the_installed_ones_are_upgraded_and_nothing_held(self):
        said = self.run_it(["nginx\nnginx-module-*\n"])
        self.assertEqual(said[-3:], ["upgrade", "nginx", "nginx-module-acme"])
        [held] = [a for a in said if a.startswith("--exclude=")]
        self.assertIn("MariaDB-*", held)
        self.assertIn("--comment=DeepOps::Run=os_updates", said)

    def test_with_nothing_given_or_none_installed_dnf_is_not_asked(self):
        self.assertEqual(self.run_it([]), [])
        self.assertEqual(self.run_it(["httpd\n"]), [])


if __name__ == "__main__":
    unittest.main()
