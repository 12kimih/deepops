"""scripts/validation/role_defaults.py reads a role default as Ansible does, for every
plain scalar the roles define, so a validator's default is the deploy's value."""

import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts" / "validation"))
from role_defaults import role_default, role_list_mapping  # noqa: E402

sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import tracked  # noqa: E402


class RoleDefaultTest(unittest.TestCase):
    def test_every_plain_scalar_reads_as_yaml_does(self):
        checked = 0
        for path in tracked("roles/*/defaults/main.yml"):
            role = path.parts[-3]
            for name, value in (yaml.safe_load(path.read_text()) or {}).items():
                # Single-token strings: what a validator reads (an image, a path, a name).
                if isinstance(value, str) and value and not any(c in value for c in " #'\"{"):
                    with self.subTest(role=role, name=name):
                        self.assertEqual(role_default(role, name), value)
                    checked += 1
        self.assertGreater(checked, 200)

    def test_the_validators_images(self):
        for name in ("ngc_ready_cuda_container", "validation_python_container"):
            self.assertRegex(role_default("deploy_defaults", name), r"@sha256:[0-9a-f]{64}$")

    def test_a_missing_name_is_an_error(self):
        with self.assertRaises(KeyError):
            role_default("deploy_defaults", "no_such_default")

    def test_every_mapping_of_flow_lists_reads_as_yaml_does_or_is_refused(self):
        read = 0
        for path in tracked("roles/*/vars/main.yml") + tracked("roles/*/defaults/main.yml"):
            role, part = path.parts[-3], path.parts[-2]
            for name, value in (yaml.safe_load(path.read_text()) or {}).items():
                if isinstance(value, dict) and value and all(isinstance(v, list) for v in value.values()):
                    with self.subTest(role=role, name=name):
                        try:
                            got = role_list_mapping(role, name, part)
                        except KeyError:
                            continue
                        self.assertEqual(got, value)
                        read += 1
        self.assertGreater(read, 0)
        self.assertEqual(
            role_list_mapping("enroot", "enroot_helper_capabilities", "vars"),
            yaml.safe_load((ROOT / "roles/enroot/vars/main.yml").read_text())["enroot_helper_capabilities"],
        )


# Run on cluster and login nodes, by ordinary users, with the system's python3: no PyYAML
# there (role_defaults.py is their reader of a role's settings). validate_monitoring
# runs from the deepops checkout's .venv.
ON_NODES_EXEMPT = {"validate_monitoring.py"}


class StandardLibraryOnly(unittest.TestCase):
    def test_no_validator_on_the_nodes_imports_pyyaml(self):
        import re

        found = [
            p.name
            for p in tracked("scripts/validation/validate_*.py")
            if p.name not in ON_NODES_EXEMPT
            and re.search(r"^\s*(import yaml|from yaml )", p.read_text(), re.M)
        ]
        self.assertEqual(found, [], "read a role's settings with role_defaults.py")


if __name__ == "__main__":
    unittest.main()
