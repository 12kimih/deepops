"""scripts/deepops/conformance.py: the gate passes a tree whose records match its code,
and fails on a moved pin, a missing record, a dead anchor, an unnamed capability
default, a conforming requirement the code does not meet (the enroot +caps case), a
deviation a user command needs, an open requirement past its date in a component the
change touches (a warning in any other), and a parked component a config switches on."""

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

PLATFORMS = """\
---
deepops_platforms:
  ubuntu-24.04: {name: Ubuntu 24.04, facts: {distribution: Ubuntu}, image: x, pending: []}
  ubuntu-26.04: {name: Ubuntu 26.04, facts: {distribution: Ubuntu}, image: x, pending: [app]}
  rocky-9: {name: Rocky Linux 9, facts: {distribution: Rocky}, image: x, pending: all}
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

DEADLINES = """\
---
due:
  user: 2026-12-31
  risk: 2026-12-31
  other: 2027-01-05
"""

OPEN = "        verdict: open\n        finding: report X1\n      - id: packages"

DISTRO = """\
  - name: tool (Ubuntu package)
    pin: roles/platforms/vars/main.yml#deepops_platforms
    scheme: distro
    version: [ubuntu-24.04]
    roles: [app]
    release_notes: https://example.org/tool/changelog
    audit: pending
    reason: written later
"""


ENGINE = """\
---
upstreams:
  - name: engine
    pin: submodules/engine/meta.yml#version
    scheme: semver
    version: "2.1.0"
    release_notes: https://example.org/engine/releases
    documents:
      - {url: https://example.org/engine/install, title: Install, read: 2026-12-01}
    requirements:
      - id: named
        text: It is called engine.
        source: https://example.org/engine/install
        code: [submodules/engine/meta.yml#name]
        verdict: conforms
"""


class Gate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.write("roles/deploy_defaults/vars/main.yml", REGISTRY)
        self.write("roles/app/defaults/main.yml", DEFAULTS)
        self.write("roles/app/tasks/main.yml", TASKS)
        self.write("roles/platforms/vars/main.yml", PLATFORMS)
        self.write("conformance/app.yml", RECORD)
        self.write("conformance/deadlines.yml", DEADLINES)
        self.write("config.example/inventory", "")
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

    def result(self, today=TODAY, changed=frozenset()):
        subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)
        return conformance.check(self.root, today, changed=changed, configs=[self.root / "config.example"])

    def problems(self, today=TODAY, changed=frozenset()):
        return self.result(today, changed)[0]

    def assertFails(self, needle, today=TODAY, changed=frozenset()):
        problems = self.problems(today, changed)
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
        self.assertFalse(holds(value, {"contains": ["podman"]}), "a list names no family")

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

    def test_an_own_setting_is_a_switch_of_the_roles_defaults(self):
        self.edit(
            "conformance/app.yml",
            "      app_force_rebuild:",
            "      app_version: ours\n      app_force_rebuild:",
        )
        self.assertFails("own_settings.app_version: not a switch in the defaults of app")

    def test_a_switch_derived_from_other_settings_is_a_switch(self):
        self.edit(
            "roles/app/defaults/main.yml",
            "app_force_rebuild: false",
            "app_force_rebuild: \"{{ inventory_hostname in groups['app'] }}\"",
        )
        self.assertEqual(self.problems(), [])

    def open_extra(self, how=""):
        """The requirement extra, one a user command needs, made open (HOW: more keys)."""
        self.edit("roles/app/defaults/main.yml", "app_install_extra: true", "app_install_extra: false")
        self.edit(
            "conformance/app.yml",
            "        verdict: conforms\n      - id: packages",
            OPEN.replace("X1\n", f"X1\n{how}"),
        )

    def test_an_open_requirement_passes_until_its_classs_date(self):
        self.open_extra()
        self.assertEqual(self.result(), ([], [], [], []))
        recs = conformance.records(conformance.Tree(self.root))
        self.assertEqual([q["id"] for _, _, q in conformance.open_items(recs)], ["extra"])
        # A user command needs it: the user class's date, not other's.
        self.assertFails("open past its date 2026-12-31", today=datetime.date(2027, 1, 1), changed=None)

    def test_an_items_own_date_counts_only_when_earlier_than_its_classs(self):
        self.open_extra("        until: 2026-12-10\n")
        self.assertFails("open past its date 2026-12-10", today=datetime.date(2026, 12, 11), changed=None)
        self.edit("conformance/app.yml", "until: 2026-12-10", "until: 2027-02-01")
        self.assertFails("open past its date 2026-12-31", today=datetime.date(2027, 1, 1), changed=None)

    def test_an_until_yaml_reads_as_a_timestamp_is_its_day(self):
        """A datetime beside the deadlines' dates raised a TypeError past every check."""
        self.open_extra("        until: 2026-12-10 10:00:00\n")
        self.assertFails("open past its date 2026-12-10", today=datetime.date(2026, 12, 11), changed=None)
        self.edit("conformance/app.yml", "until: 2026-12-10 10:00:00", "until: soon")
        self.assertFails("extra: until and looked are dates (YYYY-MM-DD)")

    def test_past_its_date_it_fails_a_change_that_touches_its_component(self):
        self.open_extra()
        late = datetime.date(2027, 1, 6)
        for files in ({"roles/app/tasks/main.yml"}, {"conformance/app.yml"}, {"roles/app/defaults/main.yml"}):
            problems = self.assertFails(
                "open past its date 2026-12-31 (report X1), and this change touches app", late, files
            )
            self.assertEqual(len(problems), 1)
        problems, _, warnings, _ = self.result(late, {"roles/other/tasks/main.yml", "docs/x.md"})
        self.assertEqual(problems, [])
        self.assertEqual(
            warnings, ["conformance/app.yml: app: extra: open past its date 2026-12-31 (report X1)"]
        )

    def test_a_risk_and_an_other_item_have_their_classs_dates(self):
        self.edit(
            "conformance/app.yml",
            '    commands:\n      - {command: "app import IMAGE", needs: [extra]}\n',
            "",
        )
        self.open_extra("        class: risk\n")
        self.assertEqual(self.result(datetime.date(2026, 12, 31))[2], [])
        self.assertIn("2026-12-31", self.result(datetime.date(2027, 1, 1))[2][0])
        self.edit("conformance/app.yml", "        class: risk\n", "")
        self.assertEqual(self.result(datetime.date(2027, 1, 5))[2], [])
        self.assertIn("2027-01-05", self.result(datetime.date(2027, 1, 6))[2][0])

    def test_a_class_is_risk_or_other_and_only_on_an_open_item(self):
        self.open_extra("        class: user\n")
        self.assertFails("class is risk or other")
        self.edit("conformance/app.yml", "        class: user\n", "")
        self.edit(
            "conformance/app.yml",
            "        verdict: conforms\n    assumptions",
            "        verdict: conforms\n        until: 2027-01-01\n    assumptions",
        )
        self.assertFails("packages: class, until and looked belong to an open requirement")

    def test_an_open_requirement_needs_a_finding_and_the_deadlines_a_date_per_class(self):
        self.edit(
            "conformance/app.yml",
            "        verdict: conforms\n      - id: packages",
            "        verdict: open\n      - id: packages",
        )
        self.assertFails("open needs finding")
        self.edit("conformance/deadlines.yml", "  risk: 2026-12-31\n", "")
        self.assertFails("conformance/deadlines.yml: due names one date for each of user, risk, other")

    def park(self, switch=""):
        self.write(
            "roles/deploy_defaults/vars/main.yml",
            REGISTRY.replace("    rules: []", '    rules:\n      - {switch: "{{ app_enable }}", group: all}'),
        )
        self.write("roles/deploy_defaults/defaults/main.yml", "---\napp_enable: false\n")
        self.edit(
            "conformance/app.yml",
            "---\nupstreams:",
            f"---\nparked:\n  reason: no site uses it\n{switch}upstreams:",
        )

    def test_a_parked_component_has_no_dates_and_is_named_in_the_summary(self):
        self.park()
        self.open_extra()
        problems, _, warnings, summary = self.result(datetime.date(2028, 1, 1), changed=None)
        self.assertEqual((problems, warnings), ([], []))
        self.assertEqual(summary, ["parked: app, 1 open (no site uses it; un-parked when {{ app_enable }})"])

    def test_a_parked_component_a_config_switches_on_fails(self):
        self.park()
        self.write("config.example/group_vars/all.yml", "---\napp_enable: true\n")
        self.assertFails("app is parked, but config.example switches it on (@all: {{ app_enable }})")
        self.write("config.example/inventory", "[all]\nnode1\n")
        self.assertFails("config.example switches it on (node1: {{ app_enable }})")
        self.write("config.example/group_vars/all.yml", '---\napp_enable: "on"\n')  # Ansible's bool: on
        self.assertFails("config.example switches it on (node1: {{ app_enable }})")

    def test_a_parked_registry_component_takes_the_registrys_switch(self):
        self.park('  switch: "{{ other }}"\n')
        self.assertFails("parked: switch is the registry's rules for app: leave it out")

    def test_a_parked_role_without_a_registry_switch_uses_its_own(self):
        self.edit(
            "conformance/app.yml",
            "---\nupstreams:",
            '---\nparked:\n  reason: "off"\n  switch: "{{ app_realm | length > 0 }}"\nupstreams:',
        )
        self.write("roles/deploy_defaults/defaults/main.yml", '---\napp_realm: ""\n')
        self.assertEqual(
            self.result()[3], ["parked: app, 0 open (off; un-parked when {{ app_realm | length > 0 }})"]
        )
        self.write("config.example/group_vars/all.yml", "---\napp_realm: EXAMPLE.ORG\n")
        self.assertFails("app is parked, but config.example switches it on")

    def altered(self, rel, text, commit=False):
        """The problems of a change that leaves TEXT in REL, against the tree as it was."""
        before = {f: (self.root / f).read_text() for f in ("conformance/app.yml", rel)}
        self.write(rel, text)
        subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)
        changed = {f for f, was in before.items() if (self.root / f).read_text() != was}
        dirs = [self.root / "config.example"]
        return conformance.check(self.root, TODAY, changed=changed, configs=dirs, old=before.get)[0]

    def test_a_change_of_what_an_open_requirement_names_judges_it(self):
        self.open_extra()
        defaults = "roles/app/defaults/main.yml"
        text = (self.root / defaults).read_text()
        line = next(ln for ln in text.splitlines() if ln.startswith("app_install_extra:"))
        mended = text.replace(line, f"# the reason, written at last\n{line}")
        problems = self.altered(defaults, mended)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("extra: this change alters roles/app/defaults/main.yml#app_install_extra", problems[0])
        # Another place of the same file is not its business.
        self.write(defaults, text)
        self.assertEqual(self.altered(defaults, text + "\napp_other: 1  # new\n"), [])

    def test_judged_or_looked_at_in_the_same_change_it_passes(self):
        self.open_extra()
        old = {"conformance/app.yml": (self.root / "conformance/app.yml").read_text(), "roles/app/defaults/main.yml": DEFAULTS.replace("app_install_extra", "# before\napp_install_extra")}  # fmt: skip
        changed = set(old)
        self.edit(
            "conformance/app.yml",
            "        finding: report X1\n",
            "        finding: report X1\n        looked: 2026-12-07\n",
        )
        subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)
        dirs = [self.root / "config.example"]
        got = conformance.check(self.root, TODAY, changed=changed, configs=dirs, old=old.get)
        self.assertEqual(got[0], [])

    def test_an_open_requirement_names_a_place(self):
        self.open_extra()
        self.edit("conformance/app.yml", "code: [roles/app/defaults/main.yml#app_install_extra]", "code: [roles/app/tasks/main.yml]")  # fmt: skip
        self.assertFails("extra: open, and its code names the whole of roles/app/tasks/main.yml")

    def test_a_place_is_the_block_with_its_comment(self):
        text = "a: 1\n# why\nb:\n  - x\n\n  - y\nc: 2\n- name: Do it\n  when: b\n- name: Next\n"
        self.assertEqual(conformance.place(text, "b"), ["# why\nb:\n  - x\n\n  - y"])
        self.assertEqual(conformance.place(text, "Do it"), ["- name: Do it\n  when: b"])
        self.assertEqual(conformance.place("one\ntwo words\n", "two"), ["two words"])
        self.assertEqual(conformance.place(text, "gone"), [])

    def test_the_change_is_read_against_the_merge_base(self):
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.org"]
        subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)
        subprocess.run([*git, "commit", "-qm", "base"], cwd=self.root, check=True)
        self.assertIsNone(conformance.changed_files(self.root, base="origin/main"))  # no such ref
        subprocess.run(["git", "branch", "base"], cwd=self.root, check=True)
        self.write("roles/app/tasks/main.yml", TASKS + "# changed\n")
        subprocess.run([*git, "commit", "-qam", "change"], cwd=self.root, check=True)
        self.write("docs/new.md", "untracked\n")
        self.write("conformance/app.yml", RECORD + "# unstaged\n")
        self.assertEqual(
            conformance.changed_files(self.root, base="base"),
            {"roles/app/tasks/main.yml", "docs/new.md", "conformance/app.yml"},
        )
        before = conformance.text_before(self.root, base="base")
        self.assertEqual(before("roles/app/tasks/main.yml"), TASKS)
        self.assertIsNone(before("docs/new.md"))
        self.assertIsNone(conformance.text_before(self.root, base="origin/main"))

    def test_what_no_role_installs_names_what_runs_it(self):
        self.write("scripts/tool.sh", 'install app "${app_version}"\n')
        self.edit("conformance/app.yml", "    roles: [app]\n", "")
        self.assertFails("needs roles")
        self.edit(
            "conformance/app.yml", "    documents:\n", "    used_by: [scripts/tool.sh]\n    documents:\n"
        )
        self.assertFalse([p for p in self.problems() if "needs roles" in p or "used_by" in p])
        self.edit("conformance/app.yml", "used_by: [scripts/tool.sh]", "used_by: [scripts/gone.sh]")
        self.assertFails("used_by: scripts/gone.sh: no such tracked file")
        self.edit("conformance/app.yml", "used_by: [scripts/gone.sh]", "used_by: [scripts/tool.sh]")
        self.write("scripts/tool.sh", "install something else\n")
        self.assertFails("scripts/tool.sh does not read app_version")

    def test_a_requirement_cites_a_document_read(self):
        self.edit("conformance/app.yml", "install.md#packages", "other.md")
        self.assertFails("source must be one of the documents' URLs")

    def test_a_document_was_read_or_its_site_refused_it(self):
        self.edit("conformance/app.yml", "read: 2026-12-06", "refused: 2026-12-28")
        self.assertEqual(self.problems(), [])
        self.edit("conformance/app.yml", "refused: 2026-12-28", "read: 2026-12-06, refused: 2026-12-28")
        self.assertFails("needs read, or refused")
        self.edit("conformance/app.yml", ", read: 2026-12-06, refused: 2026-12-28", "")
        self.assertFails("needs read, or refused")

    def test_what_to_read_again_names_the_pages_a_person_must_read(self):
        page = {"url": "https://example.org/g", "title": "Guide", "refused": "2026-12-28"}
        said = "\n".join(conformance.reread({"version": "1.2", "documents": [page]}, "1.3"))
        self.assertIn("refuses automated reads (2026-12-28): for a person to read", said)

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
        # Ported to 26.04: the record must be read for it.
        self.edit("roles/platforms/vars/main.yml", "pending: [app]", "pending: []")
        self.assertFails("now names ubuntu-26.04")

    def test_a_distro_record_may_be_read_for_a_platform_before_the_role_is_ported(self):
        ahead = DISTRO.replace("[ubuntu-24.04]", "[ubuntu-24.04, ubuntu-26.04]")
        self.write("conformance/app.yml", RECORD + ahead)
        self.assertEqual(self.problems(), [])
        # Only one the table knows.
        self.write("conformance/app.yml", RECORD + ahead.replace("ubuntu-26.04", "ubuntu-22.04"))
        self.assertFails("no longer names ubuntu-22.04")

    def test_a_distro_record_names_its_packages_and_their_upstream_together(self):
        named = DISTRO.replace(
            "    roles: [app]\n",
            "    roles: [app]\n    packages: {ubuntu-24.04: tool}\n"
            "    upstream: 'git https://example.org/tool v(\\d+)\\.(\\d+)'\n",
        )
        self.write("conformance/app.yml", RECORD + named)
        self.assertEqual(self.problems(), [])
        self.write("conformance/app.yml", RECORD + named.replace("ubuntu-24.04: tool", "rocky-9: tool"))
        self.assertFails("packages names a package for each of the record's platforms")
        self.write("conformance/app.yml", RECORD + named.replace("'git https", "'manual https"))
        self.assertFails("upstream is a git or pypi source")
        self.write("conformance/app.yml", RECORD + named.replace("    packages: {ubuntu-24.04: tool}\n", ""))
        self.assertFails("packages and upstream go together")

    def test_a_distro_record_reads_a_mapping_of_releases(self):
        self.edit("roles/app/defaults/main.yml", "app_force", 'app_images:\n  "24.04": x\napp_force')
        self.write(
            "conformance/app.yml",
            RECORD
            + DISTRO.replace(
                "roles/platforms/vars/main.yml#deepops_platforms", "roles/app/defaults/main.yml#app_images"
            ).replace("[ubuntu-24.04]", '["24.04"]'),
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
        self.assertFails("nothing is no component of the registry, no role and no submodule")

    def with_submodule(self, version="2.1.0", checked_out=True):
        """A record of the submodule submodules/engine, whose own file names its release."""
        self.write("conformance/engine.yml", ENGINE)
        subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)
        link = "160000," + "1" * 40 + ",submodules/engine"
        subprocess.run(["git", "update-index", "--add", "--cacheinfo", link], cwd=self.root, check=True)
        (self.root / "submodules/engine").mkdir(parents=True)
        if checked_out:
            # A checkout of its own: what git add -A sees here is a commit of another repository.
            self.write("submodules/engine/meta.yml", f"name: engine\nversion: {version}\n")
            for argv in (
                ["init", "-q"],
                ["add", "-A"],
                ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"],
            ):
                subprocess.run(["git", *argv], cwd=self.root / "submodules/engine", check=True)

    def test_a_submodule_is_a_component_and_holds_its_pin(self):
        self.with_submodule()
        self.assertEqual(self.problems(), [])

    def test_a_submodule_that_moved_needs_its_record_refreshed(self):
        self.with_submodule(version="2.2.0")
        self.assertFails("engine")

    def test_a_pin_or_an_anchor_the_submodule_lacks_is_named(self):
        self.with_submodule()
        self.edit(
            "conformance/engine.yml", "[submodules/engine/meta.yml#name]", "[submodules/engine/gone.yml]"
        )
        self.assertFails("submodules/engine/gone.yml: no such file in the submodule")

    def test_a_submodule_not_checked_out_is_said(self):
        self.with_submodule(checked_out=False)
        tree = conformance.Tree(self.root)
        self.assertIn("not checked out", tree.missing("submodules/engine/meta.yml"))

    def test_a_moved_submodule_touches_its_component(self):
        self.with_submodule()
        tree = conformance.Tree(self.root)
        records = conformance.records(tree)["engine"]
        self.assertEqual(
            conformance.touched(tree, "engine", records, {"submodules/engine"}), "submodules/engine"
        )
        self.assertIsNone(conformance.touched(tree, "engine", records, {"submodules/other"}))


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
