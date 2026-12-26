#!/usr/bin/env python3
"""deepops-upgrade, the full upgrade Slurm's RebootProgram runs in a rolling update, on
each family: what it asks of the package manager (stand-ins record it), and that both
families install it with the reboot program slurm.conf names."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import bounds  # noqa: E402
from ansible_yaml import load, render, role_variables  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "roles/os_updates/templates/deepops-upgrade.j2"


def values(family):
    return {
        **role_variables("os_updates"),
        "ansible_managed": "Ansible managed",
        "ansible_facts": {"os_family": family},
    }


def asked(family, *args, rc=0):
    """The package manager's command lines, and the program's exit status."""
    with tempfile.TemporaryDirectory() as tmp:
        for tool in ("apt-get", "dpkg", "dnf"):
            Path(tmp, tool).write_text(f'#!/bin/sh\necho "{tool} $*" >> "{tmp}/log"\nexit {rc}\n')
            Path(tmp, tool).chmod(0o755)
        Path(tmp, "upgrade").write_text(render(TEMPLATE.read_text(), values(family)) + "\n")
        done = subprocess.run(["sh", f"{tmp}/upgrade", *args], timeout=bounds.CHILD, capture_output=True, check=False,
                              env={**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}"})  # fmt: skip
        return Path(tmp, "log").read_text().splitlines(), done.returncode


class Upgrade(unittest.TestCase):
    def test_the_rhel_family_upgrades_everything_from_fresh_metadata(self):
        mark = role_variables("os_updates")["deepops_package_mark"]
        self.assertEqual(asked("RedHat"), ([f"dnf -y --comment={mark}=deepops-upgrade --refresh upgrade"], 0))
        self.assertEqual(
            asked("RedHat", "--refreshed")[0], [f"dnf -y --comment={mark}=deepops-upgrade upgrade"]
        )

    def test_ubuntu_refreshes_its_lists_unless_the_caller_did(self):
        lines, rc = asked("Debian")
        self.assertEqual((rc, len(lines)), (0, 3))
        self.assertTrue(lines[1].endswith(" update") and lines[2].endswith(" dist-upgrade"))
        lines, _ = asked("Debian", "--refreshed")
        self.assertFalse([x for x in lines if x.endswith(" update")])

    def test_a_failed_upgrade_is_the_program_s_failure(self):
        """deepops-reboot does not reboot after one."""
        self.assertEqual([asked(family, rc=1)[1] for family in ("Debian", "RedHat")], [1, 1])


class Installed(unittest.TestCase):
    def test_both_families_install_it_and_record_it(self):
        """slurm.conf named a reboot program Rocky Linux's nodes did not have."""
        for family in ("debian", "redhat"):
            tasks = load(f"roles/os_updates/tasks/{family}.yml")
            self.assertIn("upgrade_command.yml", [t.get("include_tasks") for t in tasks], family)
        for family in ("Debian", "RedHat"):
            v = {**values(family), "os_updates_rocky_minor": "", "deepops_image_build": False}
            items = render("{{ os_updates_items }}", v)
            self.assertIn("file:" + v["os_updates_reboot_program"], items)
            self.assertIn("file:/usr/local/libexec/deepops-upgrade", items)


if __name__ == "__main__":
    unittest.main()
