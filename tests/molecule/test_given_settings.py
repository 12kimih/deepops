"""What a scenario gives as a variable of the inventory or of a play is what its roles read. A
role's own vars/main.yml, and those of the roles it depends on, win over both ("Understanding
variable precedence", 15 over 3 to 12): log_search's scenario gave the component map, a role it
depends on computes it from the inventory's groups, and from the day the role asked it the
scenario tested another host than it said (2026-12-28)."""

import re
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import role_vars  # noqa: E402
from repo_scan import tracked  # noqa: E402

ROLE = re.compile(r"(?m)^\s*(?:- )?(?:role|name): [\"']?([\w-]+)[\"']?\s*$")


def parsed(text):
    """TEXT as YAML, molecule's ${VAR} placeholders taken as text."""
    return yaml.safe_load(re.sub(r"\$\{[^}]*\}", "x", text))


def of_inventory(node):
    """The names the inventory of a molecule.yml sets: group_vars, host_vars, a group's vars and
    a host's own."""
    if not isinstance(node, dict):
        return set()
    found = set()
    for key, value in node.items():
        if key in ("group_vars", "host_vars") or (key == "hosts" and "all" not in (value or {})):
            found |= {name for settings in (value or {}).values() for name in settings or {}}
        elif key == "vars":
            found |= set(value or {})
        else:
            found |= of_inventory(value)
    return found


def given(files):
    """The settings a scenario of FILES ({name: text}) gives by its inventory and its plays."""
    provisioner = (parsed(files.get("molecule.yml", "")) or {}).get("provisioner") or {}
    found = of_inventory({"inventory": (provisioner.get("inventory") or {})})
    for name, text in files.items():
        plays = parsed(text) if name != "molecule.yml" else None
        for play in plays if isinstance(plays, list) else []:
            if isinstance(play, dict) and "hosts" in play:
                found |= set(play.get("vars") or {})
    return found


def overruled(role, files):
    """The settings of those that ROLE, or another role the scenario runs, has in its vars."""
    named = {role} | {n for text in files.values() for n in ROLE.findall(text)}
    fixed = {name for r in named if (ROOT / "roles" / r / "meta").is_dir() for name in role_vars(r)}
    return sorted(given(files) & fixed)


class Given(unittest.TestCase):
    def test_no_scenario_gives_what_a_role_overrules(self):
        scenarios = {}
        for path in tracked("roles/*/molecule/*/*.yml"):
            scenarios.setdefault(path.parent, {})[path.name] = path.read_text()
        self.assertGreater(len(scenarios), 80)
        wrong = {
            f"{path.parts[-3]}/{path.name}": names
            for path, files in sorted(scenarios.items())
            if (names := overruled(path.parts[-3], files))
        }
        self.assertEqual(wrong, {}, "say it by the settings and groups the role computes it from")

    def test_each_way_to_give_one_is_seen(self):
        for inventory in (
            "group_vars: {all: {deepops_components: {}}}",
            "host_vars: {h: {deepops_components: {}}}",
            "hosts: {all: {vars: {deepops_components: {}}}}",
            "hosts: {all: {children: {g: {hosts: {'${INSTANCE}-x': {deepops_components: {}}}}}}}",
        ):
            with self.subTest(inventory=inventory):
                files = {"molecule.yml": f"provisioner: {{inventory: {{{inventory}}}}}"}
                self.assertEqual(overruled("log_search", files), ["deepops_components"])
        play = {"converge.yml": "- hosts: all\n  vars: {deepops_components: {}, log_search_password: x}\n"}
        self.assertEqual(overruled("log_search", play), ["deepops_components"])
        self.assertEqual(overruled("log_search", {"converge.yml": "- hosts: all\n  tasks: []\n"}), [])


if __name__ == "__main__":
    unittest.main()
