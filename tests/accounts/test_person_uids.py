"""A person's UIDs are one range, people_uid_min to people_uid_max (roles/people_defaults):
node_user_policy (who is a person on a jobs-only host), egress_policy (whose traffic is
limited) and move-home-dirs (whose home moves) each wrote their own 1000 and 60000."""

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import render, role_defaults  # noqa: E402
from repo_scan import tracked  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
READERS = ("node_user_policy", "egress_policy", "move-home-dirs")


class OneRange(unittest.TestCase):
    def test_the_range_is_defined_once(self):
        people = role_defaults("people_defaults")
        self.assertEqual((people["people_uid_min"], people["people_uid_max"]), (1000, 60000))
        for role in READERS:
            defaults = role_defaults(role)
            self.assertIn("people_uid_min", defaults, f"{role} depends on people_defaults")
            own = (ROOT / "roles" / role / "defaults/main.yml").read_text()
            self.assertNotRegex(own, r"(?m)^[a-z_]*uid_(min|max):", role)
            self.assertNotRegex(own, r"(?m)^[^#]*\b(1000|60000)\b", role)

    def test_the_rosters_check_holds_the_same_range(self):
        """plugins/filter/people.py bounds a person's gid by UID_MIN and UID_MAX, its
        defaults when no range is passed (the people_check filter)."""
        import importlib.util

        spec = importlib.util.spec_from_file_location("people_filter", ROOT / "plugins/filter/people.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        people = role_defaults("people_defaults")
        self.assertEqual(
            (module.UID_MIN, module.UID_MAX), (people["people_uid_min"], people["people_uid_max"])
        )

    def test_egress_limits_the_range_a_site_sets(self):
        values = {**role_defaults("egress_policy"), "people_uid_min": 2000, "people_uid_max": 50000}
        self.assertEqual(
            render(values["egress_policy_restricted_uids"], values), ["2000-50000", "65536-4294967294"]
        )

    def test_node_user_policy_reads_it(self):
        for path in (
            "roles/node_user_policy/tasks/main.yml",
            "roles/node_user_policy/templates/user-manager-allowed.j2",
        ):
            text = (ROOT / path).read_text()
            self.assertIn("people_uid_min", text, path)
            self.assertIsNone(re.search(r"node_user_policy_people_uid", text), path)


# Readers of the range that need not name the service accounts, with why.
RANGE_ONLY = {
    "people_defaults": "defines the range",
    "retired_settings": "names the retired settings the range replaced",
    "host_evidence": "its program reads the service accounts from the site facts (cluster_tools.accounts)",
}
RENDERED = ("defaults", "vars", "tasks", "handlers", "templates")


class NoServiceIsAPerson(unittest.TestCase):
    """deepops' service accounts hold fixed numbers that may lie in the range (slurm's
    22078). 2026-12-15: node_user_policy's reserved-ports table read the range alone,
    dropped what slurmctld sent, and no client reached the controller; cluster-bot's
    forced commands were a person's processes on every jobs-only node."""

    def test_every_role_reading_the_range_leaves_the_services_out(self):
        missing = []
        for role in sorted({p.relative_to(ROOT).parts[1] for p in tracked("roles")}):
            text = "\n".join(
                f.read_text(errors="replace") for d in RENDERED for f in tracked(f"roles/{role}/{d}")
            )
            if re.search(r"\bpeople_uid_(min|max)\b", text) and role not in RANGE_ONLY:
                if "system_account_uids" not in text:
                    missing.append(role)
        self.assertEqual(missing, [], "read system_account_uids beside the range (roles/system_accounts)")

    def test_every_tool_reading_the_range_leaves_the_services_out(self):
        tools = ROOT / "roles/cluster_tools_lib/files/cluster_tools"
        missing = [
            f.name
            for f in tracked(str(tools.relative_to(ROOT) / "*.py"))
            if f.name != "accounts.py"
            and re.search(r"\buid_min\(\)", f.read_text())
            and not re.search(r"\b(service_uids|is_person|is_service)\b", f.read_text())
        ]
        self.assertEqual(missing, [], "use cluster_tools.accounts (service_uids, is_person)")


if __name__ == "__main__":
    unittest.main()
