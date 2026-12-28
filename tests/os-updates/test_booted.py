"""A host Warewulf boots runs what its image holds: no unattended upgrade and no refresh
of the package lists on it, in its image and running alike (deepops_warewulf_booted). A
run on a running node had chosen by deepops_image_build, an image build's own, and turned
dnf-automatic on there: each node upgraded in memory on its own day, unlike the others
and its image, until its next boot (2026-12-20). The image takes the security fixes at
each build instead, never the held-back stacks."""

import sys
import unittest
from fnmatch import fnmatchcase
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load, render, role_defaults  # noqa: E402

DEFAULTS = role_defaults("os_updates_defaults")
TASKS = load("roles/os_updates/tasks/main.yml")
REDHAT = load("roles/os_updates/tasks/redhat.yml")


def host(name, connection="ssh", nodes=("n1",)):
    return {
        **DEFAULTS,
        **load("roles/os_updates/defaults/main.yml"),
        **load("roles/os_updates/vars/main.yml"),
        "inventory_hostname": name,
        "ansible_connection": connection,
        "groups": {"warewulf-node": list(nodes)},
        "ansible_facts": {"os_family": "RedHat"},
    }


def named(tasks, name):
    return next(t for t in tasks if t.get("name") == name)


class Booted(unittest.TestCase):
    def test_a_running_node_is_off_like_its_image(self):
        self.assertEqual(render("{{ os_updates_policy }}", host("n1")), "off")
        self.assertEqual(render("{{ os_updates_policy }}", host("image", "community.general.chroot")), "off")
        self.assertEqual(render("{{ os_updates_policy }}", host("hub")), "security")

    def test_a_running_node_keeps_the_list_refresh_masked_like_its_image(self):
        masked = named(TASKS, "Keep the package manager's own refresh off where Warewulf boots the host")
        units = masked["vars"]["host_baseline_masked_units"]
        self.assertTrue(render(units, host("n1")))
        self.assertTrue(render(units, host("image", "community.general.chroot")))
        self.assertFalse(render(units, host("hub")))

    def test_a_running_node_has_the_records_units_alone_like_its_image(self):
        units = "{{ _os_updates_metrics_units }}"
        alone = ["publish.service", "components.service"]
        self.assertEqual(render(units, host("n1")), alone)
        self.assertEqual(render(units, host("image", "community.general.chroot")), alone)
        self.assertEqual(render(units, host("hub")), [*alone, "service", "timer"])

    def test_the_image_takes_the_security_fixes_and_never_the_held_back_stacks(self):
        task = named(REDHAT, "Upgrade the image's packages with the security fixes")
        image = host("image", "community.general.chroot") | {"deepops_package_bounded": ["bounded"]}
        argv = render(task["change_command"]["argv"], image)
        self.assertEqual(argv.pop(0), "bounded")
        self.assertEqual(argv[0], "dnf")
        self.assertEqual(argv[2:5], ["-y", "upgrade", "--security"])
        excluded = [a.removeprefix("--exclude=") for a in argv[5:]]
        held = list(load("roles/os_updates/defaults/main.yml")["os_updates_held_back"])
        self.assertEqual(excluded, held)
        for package in ("kernel-core", "slurm-slurmd", "nvidia-driver", "glibc", "docker-ce"):
            self.assertTrue(any(fnmatchcase(package, g) for g in excluded), package)
        self.assertIn("deepops_image_build | bool", task["when"])


if __name__ == "__main__":
    unittest.main()
