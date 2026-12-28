"""roles/host_baseline tasks/built_modules.yml, run by Ansible against a mokutil that says what
the real one says (0.6.0 on Ubuntu 24.04, 0.7.2 on Ubuntu 26.04 and Rocky Linux 9 and 10, one text): modules DKMS builds are refused where Secure Boot would refuse them,
before the role that includes it touches a package."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402
from ansible_yaml import load, render, role_vars  # noqa: E402

VARS = {
    name: value
    for name, value in yaml.safe_load((ROOT / "roles/host_baseline/vars/main.yml").read_text()).items()
    if name.startswith("_host_baseline_mok")
}
UBUNTU, OWN = "/var/lib/shim-signed/mok/MOK.der", "/var/lib/dkms/mok.pub"


class Run(unittest.TestCase):
    def play(self, state, key="", distribution="Rocky", check=False):
        """(return code, output) with a mokutil whose --sb-state is STATE and --test-key KEY, each
        (stdout, stderr, exit code); None: no mokutil."""
        with tempfile.TemporaryDirectory() as d:
            if state:
                says = "\n".join(
                    f"{option}) printf '%s' '{out}'; printf '%s' '{err}' >&2; exit {code};;"
                    for option, (out, err, code) in (
                        ("--sb-state", state),
                        ("--test-key", key or ("", "", 9)),
                    )
                )
                fake = Path(d) / "mokutil"
                fake.write_text(f"#!/bin/sh\ncase $1 in\n{says}\nesac\nexit 9\n")
                fake.chmod(0o755)
            path = f"{d}:{os.environ['PATH']}" if state else d + ":" + self.without_mokutil(d)
            tasks = [
                {"set_fact": {"distribution": distribution, "cacheable": True}},
                {"include_tasks": str(ROOT / "roles/host_baseline/tasks/built_modules.yml")},
            ]  # fmt: skip
            play = [{"hosts": "localhost", "connection": "local", "gather_facts": False,
                     "environment": {"PATH": path}, "vars": {**VARS, "deepops_image_build": False, "host_baseline_built_modules": "the modules of a test"}, "tasks": tasks}]  # fmt: skip
            (Path(d) / "play.yml").write_text(yaml.safe_dump(play))
            env = unrecorded.env(ANSIBLE_LOCALHOST_WARNING="false", ANSIBLE_INVENTORY_UNPARSED_WARNING="false")  # fmt: skip
            done = subprocess.run(
                [str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,", str(Path(d) / "play.yml")]
                + (["--check"] if check else []),
                cwd=ROOT, capture_output=True, text=True, env=env, timeout=unrecorded.TIMEOUT)  # fmt: skip
        self.assertNotIn("changed: [", done.stdout)
        return done.returncode, " ".join((done.stdout + done.stderr).split())

    @staticmethod
    def without_mokutil(d):
        """A PATH of what the tasks need besides."""
        tools = Path(d) / "tools"
        tools.mkdir()
        for tool in ("sh", "cat"):
            (tools / tool).symlink_to(f"/bin/{tool}")
        return str(tools)

    ON = ("SecureBoot enabled\n", "", 0)

    def test_a_host_without_secure_boot_passes_without_a_word(self):
        for why, state in (
            ("no EFI variables", ("", "EFI variables are not supported on this system\n", 255)),
            ("not readable", ("", 'Failed to read "SecureBoot" variable: No such file or directory\n', 255)),
            ("off", ("SecureBoot disabled\n", "", 0)),
            ("no key of a platform", ("SecureBoot disabled\nPlatform is in Setup Mode\n", "", 0)),
            ("off in shim", ("SecureBoot enabled\nSecureBoot validation is disabled in shim\n", "", 0)),
            ("no mokutil", None),
        ):
            with self.subTest(why):
                code, out = self.play(state)
                self.assertEqual(code, 0, out)

    def test_what_it_says_counts_and_not_its_exit_code(self):
        """An enrolled key is 1 to Ubuntu's mokutil and 0 to Rocky Linux's, the other way round for
        one that is not (guests with Secure Boot, 2026-12-28)."""
        for code in (0, 1):
            for said in ("is already enrolled", "is already in db"):
                self.assertEqual(self.play(self.ON, (f"{OWN} {said}\n", "", code))[0], 0, (said, code))
            self.assertEqual(self.play(self.ON, (f"{OWN} is not enrolled\n", "", code))[0], 2, code)

    def test_a_key_that_is_not_enrolled_is_refused_with_the_steps(self):
        for distribution, key in (("Ubuntu", UBUNTU), ("Rocky", OWN)):
            for check in (False, True):
                with self.subTest(distribution, check=check):
                    code, out = self.play(self.ON, (f"{key} is not enrolled\n", "", 0), distribution, check)
                    self.assertEqual(code, 2, out)
                    self.assertIn(f"As root on the host: mokutil --import {key}, which asks", out)
                    self.assertIn("Enroll MOK, Continue, Yes", out)

    def test_a_key_not_made_yet_is_made_first(self):
        for distribution, key, make in (("Ubuntu", UBUNTU, "update-secureboot-policy --new-key"),
                                        ("Rocky", OWN, "dkms generate_mok, with the dkms package of EPEL")):  # fmt: skip
            code, out = self.play(self.ON, ("", f"Failed to open {key}\n", 255), distribution)
            self.assertEqual(code, 2, out)
            self.assertIn(f"on the host: make the key ({make}), mokutil --import {key}", out)

    def test_a_key_that_waits_for_the_console_needs_the_reboot_alone(self):
        code, out = self.play(self.ON, (f"{OWN} is already in the enrollment request\n", "", 1))
        self.assertEqual(code, 2, out)
        self.assertIn("As root on the host: reboot with the console at hand", out)


class Key(unittest.TestCase):
    def test_a_key_the_site_gave_dkms_is_the_one_asked_for(self):
        for conf, want in (("# mok_certificate=/var/lib/dkms/mok.pub\n", OWN), ("", OWN),
                           ('mok_signing_key=/x.key\nmok_certificate="/etc/keys/site.der"\n', "/etc/keys/site.der")):  # fmt: skip
            v = {**role_vars("host_baseline"), "host_baseline_dkms_conf": {"stdout": conf},
                 "ansible_facts": {"distribution": "Rocky"}}  # fmt: skip
            self.assertEqual(render("{{ _host_baseline_mok }}", v), want)


class Callers(unittest.TestCase):
    def test_the_roles_ask_before_they_touch_anything(self):
        for path in ("roles/mofed/tasks/main.yml", "roles/nvidia_driver/tasks/present.yml"):
            tasks = load(path)
            included = [(i, t["include_role"]) for i, t in enumerate(tasks) if "include_role" in t]
            at = next(i for i, role in included if role.get("tasks_from") == "built_modules")
            touches = [i for i, role in included if role["name"] in ("package_repos", "component_record")]
            touches += [i for i, t in enumerate(tasks) if "repo_package" in t or "include_tasks" in t]
            self.assertLess(at, min(touches), path)

    def test_the_driver_asks_where_dkms_builds_it(self):
        """Ubuntu's archive and a precompiled stream have the modules built and signed."""
        for family, facts, asks in (
            ("Debian", {"nvidia_driver_install_method": "nvidia_repo"}, True),
            ("Debian", {"nvidia_driver_install_method": "ubuntu_repo"}, False),
            ("RedHat", {"nvidia_driver_rhel_dkms": True}, True),
            ("RedHat", {"nvidia_driver_rhel_dkms": False}, False),
        ):
            v = {"nvidia_driver_install_method": "ubuntu_repo", **role_vars("nvidia_driver"), **facts,
                 "ansible_facts": {"os_family": family}}  # fmt: skip
            self.assertEqual(render("{{ _nvidia_driver_built_here | bool }}", v), asks, (family, facts))


if __name__ == "__main__":
    unittest.main()
