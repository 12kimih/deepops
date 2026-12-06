"""scripts/deepops/conformance.py: the gate passes a tree whose records match its code,
and fails on a moved pin, a missing record, a dead anchor, an unnamed capability
default, a conforming requirement the code does not meet (the enroot +caps case), a
deviation a user command needs, and an open requirement past its date."""

import datetime
import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/deepops"))
spec = importlib.util.spec_from_file_location("conformance", ROOT / "scripts/deepops/conformance.py")
conformance = importlib.util.module_from_spec(spec)
spec.loader.exec_module(conformance)

TODAY = datetime.date(2026, 12, 6)

REGISTRY = """\
---
deepops_component_registry:
  app:
    rules: []
deepops_managed_roles: {}
"""

DEFAULTS = """\
---
# upstream: git https://example.org/app v(\\d+)\\.(\\d+)\\.(\\d+)
app_version: "1.2.3"
# The companion package: "lets users import images" (install guide).
app_install_extra: true
app_packages: [app, app-tools]
app_force_rebuild: false
"""

TASKS = """\
---
- name: Install the app
  ansible.builtin.debug:
    msg: "{{ app_packages }}"
"""

META = """\
---
galaxy_info:
  platforms:
    - name: Ubuntu
      versions: [noble]
"""

RECORD = """\
---
upstreams:
  - name: app
    pin: roles/app/defaults/main.yml#app_version
    scheme: semver
    version: "1.2.3"
    roles: [app]
    release_notes: https://example.org/app/releases/tag/v1.2.3
    documents:
      - {url: https://example.org/app/v1.2.3/install.md, title: Install, read: 2026-12-06}
    requirements:
      - id: extra
        text: The extra package lets unprivileged users import images.
        source: https://example.org/app/v1.2.3/install.md#packages
        code: [roles/app/defaults/main.yml#app_install_extra]
        expect: {app_install_extra: true}
        verdict: conforms
      - id: packages
        text: Install app and app-tools.
        source: https://example.org/app/v1.2.3/install.md
        code: [roles/app/defaults/main.yml#app_packages, roles/app/tasks/main.yml#Install the app]
        expect: {app_packages: {contains: [app, app-tools]}}
        verdict: conforms
    assumptions:
      - id: service
        kind: service
        text: The package runs app.service.
        source: "observed: dpkg -L app"
    commands:
      - {command: "app import IMAGE", needs: [extra]}
    own_settings:
      app_force_rebuild: rebuilds deepops' own package; no upstream capability.
"""

DISTRO = """\
  - name: tool (Ubuntu package)
    pin: roles/app/meta/main.yml#galaxy_info.platforms
    scheme: distro
    version: [Ubuntu noble]
    release_notes: https://example.org/tool/changelog
    audit: pending
    reason: written later
"""


class Gate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.write("roles/deploy_defaults/vars/main.yml", REGISTRY)
        self.write("roles/app/defaults/main.yml", DEFAULTS)
        self.write("roles/app/tasks/main.yml", TASKS)
        self.write("roles/app/meta/main.yml", META)
        self.write("conformance/app.yml", RECORD)
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def edit(self, rel, old, new):
        path = self.root / rel
        text = path.read_text()
        self.assertIn(old, text)
        path.write_text(text.replace(old, new))

    def problems(self, today=TODAY):
        subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)
        return conformance.check(self.root, today)[0]

    def assertFails(self, needle, today=TODAY):
        problems = self.problems(today)
        self.assertTrue(any(needle in p for p in problems), f"{needle!r} not in {problems}")
        return problems

    def test_a_tree_whose_records_match_passes(self):
        self.assertEqual(self.problems(), [])

    def test_a_feature_release_needs_the_record_refreshed(self):
        self.edit("roles/app/defaults/main.yml", '"1.2.3"', '"1.3.0"')
        problems = self.assertFails("the pin moved 1.2.3 -> 1.3.0")
        text = "\n".join(problems)
        self.assertIn("a feature release", text)
        self.assertIn("https://example.org/app/v1.3.0/install.md", text)  # what to re-read, for 1.3.0
        self.assertIn("https://example.org/app/releases/tag/v1.3.0", text)  # the release notes

    def test_a_patch_release_needs_its_release_notes_acknowledged(self):
        self.edit("roles/app/defaults/main.yml", '"1.2.3"', '"1.2.4"')
        self.assertFails("a patch release")
        self.edit(
            "conformance/app.yml",
            "    documents:",
            "    patches:\n      - {version: 1.2.4, notes: https://example.org/n, read: 2026-12-07}\n    documents:",
        )
        self.assertEqual(self.problems(), [])

    def test_a_patch_entry_cannot_cover_a_feature_release(self):
        self.edit("roles/app/defaults/main.yml", '"1.2.3"', '"1.3.0"')
        self.edit(
            "conformance/app.yml",
            "    documents:",
            "    patches:\n      - {version: 1.3.0, notes: https://example.org/n, read: 2026-12-07}\n    documents:",
        )
        self.assertFails("is not a patch release of 1.2.3")

    def test_a_pin_without_a_record_fails(self):
        (self.root / "conformance/app.yml").unlink()
        self.assertFails("app_version 1.2.3: no conformance record pins it")

    def test_an_image_pin_without_a_record_fails(self):
        digest = "0" * 64
        self.edit(
            "roles/app/defaults/main.yml",
            "app_force",
            f'app_image: "repo/app:v2.0.1@sha256:{digest}"\napp_force',
        )
        self.assertFails("repo/app:v2.0.1: no conformance record pins it")

    def test_a_renamed_task_breaks_its_anchor(self):
        self.edit("roles/app/tasks/main.yml", "Install the app", "Install app")
        self.assertFails("dead anchor roles/app/tasks/main.yml#Install the app")

    def test_a_removed_variable_breaks_its_anchor(self):
        self.edit("conformance/app.yml", "app_install_extra]", "app_install_extras]")
        self.assertFails("dead anchor roles/app/defaults/main.yml#app_install_extras")

    def test_an_unnamed_capability_default_fails(self):
        self.edit("roles/app/defaults/main.yml", "app_force", "app_enable_fast: true\napp_force")
        self.assertFails("app_enable_fast switches what the role installs or enables")
        self.edit("roles/app/defaults/main.yml", "app_enable_fast: true\n", "app_plugins: [x]\n")
        self.assertFails("app_plugins switches what the role installs or enables")

    def test_the_enroot_case_a_default_that_omits_the_package_users_need(self):
        # The companion package switched off with a comment that contradicts the guide:
        # the requirement transcribed from the guide does not hold for the code.
        self.edit("roles/app/defaults/main.yml", "app_install_extra: true", "app_install_extra: false")
        self.assertFails("expects app_install_extra true, the code has false")
        # Called a deviation instead: the user command that needs it refuses that.
        self.edit(
            "conformance/app.yml",
            "        verdict: conforms\n      - id: packages",
            "        verdict: deviates\n        reason: not needed\n      - id: packages",
        )
        self.assertFails("users need extra, which deviates")
        # Left out of the record altogether: the switch is named by nothing.
        self.edit(
            "conformance/app.yml",
            "        code: [roles/app/defaults/main.yml#app_install_extra]\n        expect: {app_install_extra: true}\n",
            "        code: []\n",
        )
        self.assertFails("app_install_extra switches what the role installs or enables")

    def test_a_package_list_missing_a_documented_package_fails(self):
        self.edit("roles/app/defaults/main.yml", "[app, app-tools]", "[app]")
        self.assertFails('expects app_packages {"contains": ["app", "app-tools"]}')

    def test_a_package_map_per_os_family_is_checked_per_family(self):
        holds = conformance.holds
        value = {"Debian": ["podman", "uidmap", "crun"], "RedHat": ["podman"]}
        self.assertTrue(holds(value, {"contains": {"Debian": ["uidmap", "podman"]}}))
        self.assertFalse(holds(value, {"contains": {"Debian": ["slirp4netns"]}}))
        self.assertFalse(
            holds(value, {"contains": {"Debian": ["podman"]}, "excludes": {"RedHat": ["podman"]}})
        )
        self.assertFalse(holds(value, {"contains": {"Suse": ["podman"]}}))

    def test_a_conforming_requirement_on_a_switch_must_say_the_value(self):
        self.edit("conformance/app.yml", "        expect: {app_install_extra: true}\n", "")
        self.assertFails("conforms on app_install_extra: say the value")

    def test_a_package_switch_cannot_be_called_deepops_own(self):
        self.edit(
            "conformance/app.yml",
            "      app_force_rebuild:",
            "      app_install_extra: ours\n      app_force_rebuild:",
        )
        self.assertFails("own_settings.app_install_extra: a package or install switch is upstream's")

    def test_an_open_requirement_passes_until_its_date(self):
        self.edit("roles/app/defaults/main.yml", "app_install_extra: true", "app_install_extra: false")
        self.edit(
            "conformance/app.yml",
            "        verdict: conforms\n      - id: packages",
            "        verdict: open\n        finding: report X1\n        until: 2027-01-05\n      - id: packages",
        )
        self.assertEqual(self.problems(), [])
        recs = conformance.records(conformance.Tree(self.root))
        self.assertEqual([q["id"] for _, _, q in conformance.open_items(recs)], ["extra"])
        self.assertFails("open past its date 2027-01-05", today=datetime.date(2027, 1, 6))

    def test_an_open_requirement_needs_a_finding_and_a_date(self):
        self.edit(
            "conformance/app.yml",
            "        verdict: conforms\n      - id: packages",
            "        verdict: open\n      - id: packages",
        )
        self.assertFails("open needs finding")

    def test_a_requirement_cites_a_document_read(self):
        self.edit("conformance/app.yml", "install.md#packages", "other.md")
        self.assertFails("source must be one of the documents' URLs")

    def test_a_pending_record_tracks_the_version_only(self):
        self.write(
            "conformance/app.yml",
            RECORD.split("    roles:")[0]
            + "    release_notes: https://x\n    audit: pending\n    reason: later\n",
        )
        self.assertEqual(self.problems(), [])  # no capability rule without an audit
        self.edit("roles/app/defaults/main.yml", '"1.2.3"', '"2.0.0"')
        self.assertFails("this is the moment to write them")

    def test_a_distro_record_fails_on_a_new_platform(self):
        self.write("conformance/app.yml", RECORD + DISTRO)
        self.assertEqual(self.problems(), [])
        self.edit("roles/app/meta/main.yml", "[noble]", "[noble, resolute]")
        self.assertFails("now names Ubuntu resolute")

    def test_a_distro_record_reads_a_mapping_of_releases(self):
        self.edit("roles/app/defaults/main.yml", "app_force", 'app_images:\n  "24.04": x\napp_force')
        self.write(
            "conformance/app.yml",
            RECORD
            + DISTRO.replace(
                "roles/app/meta/main.yml#galaxy_info.platforms", "roles/app/defaults/main.yml#app_images"
            ).replace("[Ubuntu noble]", '["24.04"]'),
        )
        self.assertEqual(self.problems(), [])
        self.edit("roles/app/defaults/main.yml", '  "24.04": x\n', '  "24.04": x\n  "26.04": y\n')
        self.assertFails("now names 26.04")

    def test_bump_names_the_user_path_steps_of_the_registry(self):
        self.edit(
            "roles/deploy_defaults/vars/main.yml", "    rules: []", "    rules: []\n    user: [app_import]"
        )
        reg, managed = conformance.registry(self.root)
        self.assertEqual(conformance.user_steps(reg, managed, "app"), ["app_import"])
        self.assertEqual(conformance.user_steps(reg, managed, "other"), [])

    def test_a_record_file_names_a_registry_component(self):
        self.write("conformance/nothing.yml", "---\nupstreams: []\n")
        self.assertFails("nothing is no component of the registry and no role")


class Versions(unittest.TestCase):
    def test_bump_kinds(self):
        kind = conformance.bump_kind
        self.assertEqual(kind("semver", "4.2.1", "4.2.2"), "patch")
        self.assertEqual(kind("semver", "1.20.2-1", "1.20.2-2"), "patch")
        self.assertEqual(kind("semver", "4.2.1", "4.3.0"), "feature")
        self.assertEqual(kind("semver", "2.1.0", "3.0.0"), "feature")
        self.assertEqual(kind("calendar", "26.05.6", "26.05.7"), "patch")
        self.assertEqual(kind("calendar", "26.05.6", "26.11.0"), "feature")
        self.assertEqual(kind("calendar", "26.11-py3", "26.12-py3"), "feature")
        self.assertEqual(kind("paired", "4.7.0-4.9.0-distroless", "4.7.1-4.9.2-distroless"), "patch")
        self.assertEqual(kind("paired", "4.7.0-4.9.0-distroless", "4.8.0-4.9.0-distroless"), "feature")
        self.assertEqual(kind("branch", "580", "590"), "feature")
        self.assertEqual(kind("semver", "1.2.3", "1.2.3"), "same")

    def test_derived_urls(self):
        derive = conformance.derive
        self.assertEqual(
            derive("https://raw.githubusercontent.com/NVIDIA/enroot/v4.2.1/doc/x.md", "4.2.1", "4.3.0"),
            "https://raw.githubusercontent.com/NVIDIA/enroot/v4.3.0/doc/x.md",
        )
        self.assertEqual(
            derive("https://slurm.schedmd.com/archive/slurm-26.05-latest/x.html", "26.05.6", "26.11.1"),
            "https://slurm.schedmd.com/archive/slurm-26.11-latest/x.html",
        )
        self.assertIsNone(derive("https://docs.example.org/latest/x.html", "1.2.3", "1.3.0"))


if __name__ == "__main__":
    unittest.main()
