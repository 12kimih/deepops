"""roles/ldap_server/tasks/refused_passwords.yml: the refused passwords' cracklib
dictionary was built only when the list changed or .pwd was missing. A build that failed
after the list was copied left the list unchanged at the next run and the old (or
partial) dictionary in place, never built again."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import condition, load, same_name  # noqa: E402

TASKS = load("roles/ldap_server/tasks/refused_passwords.yml")
BUILD = next(t for t in TASKS if same_name(t.get("name"), "Build the dictionary"))
LOOK = next(t for t in TASKS if same_name(t.get("name"), "Look for the dictionary"))


def builds(changed=False, built=(200, 200, 200), listed=100):
    """Whether the build runs: BUILT the mtimes of .pwd, .pwi and .hwm (None: missing)."""
    stats = [{"stat": {"exists": True, "mtime": listed}}] + [
        {"stat": {"exists": False}} if mtime is None else {"stat": {"exists": True, "mtime": mtime}}
        for mtime in built
    ]
    variables = {
        "ldap_server_refused_passwords": "files/refused.txt",
        "ldap_server_refused_list": {"changed": changed},
        "ldap_server_refused_dict": {"results": stats},
        **BUILD["vars"],
    }
    return condition(BUILD["when"], variables)


class Dictionary(unittest.TestCase):
    def test_every_file_of_the_dictionary_is_looked_at(self):
        self.assertEqual(LOOK["loop"], "{{ ldap_server_refused_files }}")
        files = load("roles/ldap_server/vars/main.yml")["ldap_server_refused_files"]
        self.assertIn("['.txt', '.pwd', '.pwi', '.hwm']", files, "the list first, then the three")

    def test_a_current_dictionary_is_left(self):
        self.assertFalse(builds())

    def test_a_changed_list_builds(self):
        self.assertTrue(builds(changed=True))

    def test_a_missing_or_stale_file_builds_again(self):
        self.assertTrue(builds(built=(None, 200, 200)))
        self.assertTrue(builds(built=(200, 200, None)))
        self.assertTrue(builds(built=(50, 200, 200)), "older than the list: a failed build after the copy")

    def test_a_failed_build_leaves_the_old_files_older(self):
        command = BUILD["change_shell"]["cmd"]
        self.assertIn('cracklib-packer "$new"', command)
        self.assertIn('mv -f "$new.$ext"', command)
        self.assertIn("set -euo pipefail", command)


if __name__ == "__main__":
    unittest.main()
