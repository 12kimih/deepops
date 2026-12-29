#!/usr/bin/env python3
"""deepops-upgrade, the full upgrade Slurm's RebootProgram runs in a rolling update, on
each family: what it asks of the package manager (stand-ins record it), that it gets a
PATH from the reboot program, and that both families install the two."""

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
        # Its lookup reads this file (roles/deepops_paths).
        "deepops_package_bounded": ["sh", "-c", (ROOT / "plugins/packages/bounded.sh").read_text()],
        "ansible_facts": {"os_family": family},
    }


def asked(family, *args, rc=0, mounts=0):
    """The package manager's command lines, and the program's exit status. MOUNTS: what the
    question whether every network mount answers exits with."""
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "log").touch()
        Path(tmp, "mounts-answer").write_text(f"#!/bin/sh\nexit {mounts}\n")
        Path(tmp, "mounts-answer").chmod(0o755)
        for tool in ("apt-get", "dpkg", "dnf"):
            Path(tmp, tool).write_text(f'#!/bin/sh\necho "{tool} $*" >> "{tmp}/log"\nexit {rc}\n')
            Path(tmp, tool).chmod(0o755)
        Path(tmp, "upgrade").write_text(
            render(
                TEMPLATE.read_text(), {**values(family), "_os_updates_mounts_command": f"{tmp}/mounts-answer"}
            )
            + "\n"
        )
        done = subprocess.run(["sh", f"{tmp}/upgrade", *args], timeout=bounds.CHILD, capture_output=True, check=False,
                              env={**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}"})  # fmt: skip
        return Path(tmp, "log").read_text().splitlines(), done.returncode


class Upgrade(unittest.TestCase):
    def test_the_rhel_family_upgrades_everything_from_fresh_metadata(self):
        """Its download first (plugins/packages/bounded.sh), then the upgrade from the cache."""
        dnf = f"dnf -y --comment={role_variables('os_updates')['deepops_package_mark']}=deepops-upgrade"
        self.assertEqual(
            asked("RedHat"), ([f"{dnf} --refresh upgrade --downloadonly", f"{dnf} upgrade -C"], 0)
        )
        self.assertEqual(
            asked("RedHat", "--refreshed")[0], [f"{dnf} upgrade --downloadonly", f"{dnf} upgrade -C"]
        )

    def test_ubuntu_refreshes_its_lists_unless_the_caller_did(self):
        lines, rc = asked("Debian")
        self.assertEqual((rc, len(lines)), (0, 4))
        self.assertTrue(lines[1].endswith(" update") and lines[2].endswith(" dist-upgrade --download-only"))
        self.assertTrue(lines[3].endswith(" dist-upgrade"))
        # A configuration file changed on the host stays, without a question, in the
        # upgrade and in what an interrupted one left.
        self.assertEqual(lines[0], "dpkg --force-confold --configure -a")
        self.assertIn(" -o Dpkg::Options::=--force-confold ", lines[3])
        lines, _ = asked("Debian", "--refreshed")
        self.assertFalse([x for x in lines if x.endswith(" update")])

    def test_no_package_changes_while_a_network_mount_hangs(self):
        """Not even an interrupted run's rest: its scripts restart systemd as well."""
        self.assertEqual([asked(family, mounts=1) for family in ("Debian", "RedHat")], [([], 1)] * 2)

    def test_a_failed_upgrade_is_the_program_s_failure(self):
        """deepops-reboot does not reboot after one."""
        self.assertEqual([asked(family, rc=1)[1] for family in ("Debian", "RedHat")], [1, 1])


class Reboot(unittest.TestCase):
    def rebooted(self, **booted):
        """What the rolling update's reboot of a node ran: the upgrade's environment (None:
        no upgrade) and what systemctl was asked. BOOTED: what else the node's settings are."""
        reason = role_variables("os_updates")["os_updates_rolling_reason"]
        with tempfile.TemporaryDirectory() as tmp:
            record = f"NodeName=n State=DOWN+REBOOT_ISSUED Reason={reason} 1 "
            for tool, does in {
                "hostname": "echo n",
                "scontrol": f"echo '{record}'",
                "logger": ":",
                "systemd-cat": 'shift 2; exec "$@"',
                "units-kept": ":",
                "upgrade": f'env > "{tmp}/env"',
                "systemctl": f'echo "$*" > "{tmp}/asked"',
            }.items():
                Path(tmp, tool).write_text(f"#!/bin/sh\n{does}\n")
                Path(tmp, tool).chmod(0o755)
            text = render(
                (TEMPLATE.parent / "deepops-reboot.j2").read_text(),
                {**values("Debian"), "units_kept_program": f"{tmp}/units-kept", "_os_updates_upgrade_command": f"{tmp}/upgrade", **booted},
            )  # fmt: skip
            text = text.replace("PATH=/usr/local/sbin:", f"PATH={tmp}:/usr/local/sbin:")
            Path(tmp, "reboot").write_text(text.replace("/bin/systemctl", f"{tmp}/systemctl") + "\n")
            done = subprocess.run(["/bin/sh", f"{tmp}/reboot"], timeout=bounds.CHILD, capture_output=True,
                                  check=False, env={"SLURM_NODE_NAME": "n"})  # fmt: skip
            self.assertEqual(done.returncode, 0, done.stderr)
            upgraded = Path(tmp, "env")
            return upgraded.read_text() if upgraded.exists() else None, Path(tmp, "asked").read_text()

    def test_the_upgrade_has_a_path_though_slurmd_gives_none(self):
        """slurmd starts RebootProgram with SLURM_NODE_NAME alone, and "dpkg: error: PATH is
        not set" ended every rolling update's upgrade on Ubuntu."""
        environment, asked_of_systemd = self.rebooted()
        self.assertRegex(environment, r"(?m)^PATH=.")
        self.assertEqual(asked_of_systemd, "reboot\n")

    def test_a_node_warewulf_boots_takes_its_image_and_upgrades_nothing(self):
        """Its root is memory: an upgrade there is gone at the reboot that follows it, and one
        that failed kept the node from that reboot and stopped the round."""
        self.assertEqual(self.rebooted(deepops_warewulf_booted=True), (None, "reboot\n"))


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
