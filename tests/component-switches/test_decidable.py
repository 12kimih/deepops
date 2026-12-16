"""A component switch is decided from the config: a deploy (scripts/deepops/deploy.py)
and the monitoring's expected state (component_expected.py) never decrypt a secret, and a
switch they cannot decide leaves its component out of both without a word (slack_apps on
a vaulted token, 2026-12-16: never in a deploy's list, never alerted as undeployed)."""

import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
DEFAULTS = ROOT / "roles" / "deploy_defaults" / "defaults" / "main.yml"
SWITCH = re.compile(r"^[a-z]+_enable_[a-z0-9_]+$")
# What a site vaults (scripts/deepops/vault_set.py): its names end so.
SECRET = re.compile(r"\b[a-z0-9_]+_(token|password|secret|key|passphrase)\b")


class Switches(unittest.TestCase):
    def test_no_switch_reads_a_secret(self):
        switches = {k: v for k, v in yaml.safe_load(DEFAULTS.read_text()).items() if SWITCH.match(k)}
        self.assertGreater(len(switches), 50)
        found = {k: v for k, v in switches.items() if isinstance(v, str) and SECRET.search(v)}
        self.assertEqual(found, {}, "a switch is a literal or reads other settings, never a secret")

    def test_the_rule_sees_a_secret(self):
        self.assertRegex("{{ slack_manager_token | length > 0 }}", SECRET)
        self.assertNotRegex("{{ cluster_person_notices }}", SECRET)


if __name__ == "__main__":
    unittest.main()
