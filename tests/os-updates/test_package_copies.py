"""roles/os_updates starts package-copies after every run of the host's package manager, on
each family by that manager's own hook, and never where Warewulf boots the host: its
packages change in its image."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load, same_name  # noqa: E402

START = "systemctl start --no-block package-copies.service"


def task(path, name):
    found = [t for t in load(path) if same_name(t.get("name"), name)]
    assert len(found) == 1, name
    return found[0]


class Hooks(unittest.TestCase):
    def hook(self, name, family):
        found = task("roles/os_updates/tasks/package_copies.yml", name)
        self.assertEqual(found["when"], f'ansible_facts.os_family == "{family}"')
        return found["copy"]

    def test_dpkg_starts_it_and_never_waits_or_fails_for_it(self):
        hook = self.hook("Remove the copies after each dpkg run", "Debian")
        line = re.search(r'DPkg::Post-Invoke \{ "(.+)"; \};', hook["content"])[1]
        self.assertTrue(line.startswith(START))
        self.assertTrue(line.endswith("|| true"), "a host without systemd still installs packages")

    def test_dnf_starts_it_after_a_transaction_of_any_package(self):
        hook = self.hook("Remove the copies after each dnf transaction", "RedHat")
        self.assertRegex(hook["dest"], r"^/etc/dnf/plugins/post-transaction-actions\.d/.+\.action$")
        lines = [x for x in hook["content"].splitlines() if not x.startswith("#")]
        self.assertEqual(lines, [f"*:any:{START}"])

    def test_the_rhel_family_has_the_plugin_before_the_hook_and_neither_where_an_image_is_booted(self):
        tasks = load("roles/os_updates/tasks/redhat.yml")
        names = [t["name"] for t in tasks]
        plugin, clean = (
            names.index(n)
            for n in ("Install dnf's post-transaction actions", "Clean up after each package run")
        )
        self.assertLess(plugin, clean)
        for at in (plugin, clean):
            self.assertEqual(tasks[at]["when"], "not deepops_warewulf_booted | bool")


if __name__ == "__main__":
    unittest.main()
