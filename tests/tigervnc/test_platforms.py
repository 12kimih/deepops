"""roles/tigervnc on each distribution family it serves: the project's package and Ubuntu's
desktop on Ubuntu, the distribution's own package and GNOME's X11 session on the RHEL
family, and a record that names what each installs."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load, render, role_defaults  # noqa: E402

DEFAULTS = role_defaults("tigervnc")
VARS = load("roles/tigervnc/vars/main.yml")
APP = {"repo": {"name": "browser"}, "packages": ["browser-stable"]}


def shown(name, family, **site):
    facts = {"os_family": family, "architecture": "x86_64"}
    given = {**DEFAULTS, **VARS, "ansible_facts": facts, "tigervnc_displays": {"alice": 1}, **site}
    return render("{{ " + name + " }}", given)


class Platforms(unittest.TestCase):
    def test_ubuntu_runs_the_projects_package_and_its_own_desktop(self):
        self.assertEqual(shown("tigervnc_packages", "Debian"), ["tigervncserver"])
        self.assertEqual(shown("tigervnc_desktop_packages", "Debian"), ["ubuntu-session", "gnome-terminal"])
        self.assertEqual(shown("tigervnc_options.session", "Debian"), "ubuntu")
        self.assertEqual(shown("_tigervnc_record_version", "Debian"), DEFAULTS["tigervnc_version"])

    def test_the_rhel_family_runs_the_distributions(self):
        self.assertEqual(shown("tigervnc_packages", "RedHat"), ["tigervnc-server"])
        self.assertEqual(
            shown("tigervnc_desktop_packages", "RedHat"), ["gnome-session-xsession", "gnome-terminal"]
        )
        self.assertEqual(shown("tigervnc_options.session", "RedHat"), "gnome")
        self.assertEqual(shown("_tigervnc_record_version", "RedHat"), "")

    def test_the_record_names_what_each_installs(self):
        for family, package, repo in (
            ("Debian", "tigervncserver", "/etc/apt/sources.list.d/browser.sources"),
            ("RedHat", "tigervnc-server", "/etc/yum.repos.d/browser.repo"),
        ):
            with self.subTest(family):
                items = shown("tigervnc_items", family, tigervnc_desktop_apps=[APP])
                for item in (f"package:{package}", f"file:{repo}", "package:browser-stable",
                             "unit:vncserver@:1.service"):  # fmt: skip
                    self.assertIn(item, items)
        self.assertNotIn("/etc/apt", str(shown("tigervnc_items", "RedHat", tigervnc_desktop_apps=[APP])))


if __name__ == "__main__":
    unittest.main()
