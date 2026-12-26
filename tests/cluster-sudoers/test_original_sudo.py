"""roles/cluster_sudoers runs the original sudo where the platform's own is sudo-rs and the
administrators come from a netgroup, which sudo-rs reads none of: before a rule is
written, and never on a platform with one sudo. Once no netgroup is set the
distribution's own choice is back, after the netgroup's rule went."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import platform_images  # noqa: E402
from ansible_yaml import condition, load, render, role_variables  # noqa: E402

TASKS = [t for t in load("roles/cluster_sudoers/tasks/main.yml") if "name" in t]
NAMES = [t["name"] for t in TASKS]
ORIGINAL, OWN = "Run the original sudo", "Run the distribution's own sudo"
RS = "Name: sudo\nStatus: auto\nBest: /usr/lib/cargo/bin/sudo\nValue: /usr/lib/cargo/bin/sudo\n"
WS = "Name: sudo\nStatus: manual\nBest: /usr/lib/cargo/bin/sudo\nValue: /usr/bin/sudo.ws\n"


class OriginalSudo(unittest.TestCase):
    def runs(self, platform, netgroup, state, **settings):
        """The commands a run gives on PLATFORM, `update-alternatives --query` saying STATE."""
        variables = {
            **role_variables("cluster_sudoers"),
            "ansible_facts": platform_images.PLATFORMS[platform]["facts"],
            "cluster_sudoers_netgroup": netgroup,
            "cluster_sudoers_provider": {"stdout_lines": state.splitlines()},
            **settings,
        }
        chosen = [t for t in TASKS if t["name"] in (ORIGINAL, OWN) and condition(t["when"], variables)]
        return [render(t["change_command"]["argv"], variables) for t in chosen]

    def test_a_netgroup_needs_the_original(self):
        to_original = ["update-alternatives", "--set", "sudo", "/usr/bin/sudo.ws"]
        self.assertEqual(self.runs("ubuntu-26.04", "admins", RS), [to_original])
        self.assertEqual(self.runs("ubuntu-26.04", "admins", WS), [], "already")
        self.assertEqual(self.runs("ubuntu-26.04", "", RS, cluster_sudoers_original_sudo=True), [to_original])

    def test_without_one_the_distributions_choice_stands(self):
        self.assertEqual(self.runs("ubuntu-26.04", "", RS), [])
        self.assertEqual(self.runs("ubuntu-26.04", "", WS), [["update-alternatives", "--auto", "sudo"]])

    def test_a_platform_with_one_sudo_is_left_alone(self):
        for platform in ("ubuntu-24.04", "rocky-9", "rocky-10"):
            for netgroup in ("admins", ""):
                self.assertEqual(self.runs(platform, netgroup, WS), [], platform)

    def test_no_rule_is_written_for_the_other_sudo(self):
        rule = NAMES.index("Keep the administrators' netgroup rule")
        gone = NAMES.index("Remove the administrator sudoers rule while cluster_sudoers_netgroup is empty")
        self.assertLess(NAMES.index(ORIGINAL), rule)
        self.assertLess(gone, NAMES.index(OWN))


if __name__ == "__main__":
    unittest.main()
