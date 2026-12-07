"""roles/nis_server: an empty directory_netgroups renders the /etc/netgroup this role
wrote empty, removing every netgroup (the administrators' sudo one too). Refused while
the file holds netgroups, changing nothing, unless directory_netgroups_allow_empty says
it is meant; a hand-written file stays untouched. The role's own tasks, on a scratch
file."""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import role_tasks  # noqa: E402

TASKS = [
    "Check whether /etc/netgroup was written by this role",
    "Read the netgroups this role published",
    "Refuse to remove every netgroup",
]
OURS = (
    "# Written by roles/nis_server (directory_netgroups).\n#\n\nadmins (,alice,) (,bob,)\n\nusers (,carol,)\n"
)


class EmptyNetgroups(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "netgroup"

    def run_guard(self, netgroups, allow=False):
        return role_tasks.run("roles/nis_server/tasks/present.yml", TASKS,
                              {"directory_netgroups": netgroups, "directory_netgroups_allow_empty": allow},
                              replace={"/etc/netgroup": str(self.file)})  # fmt: skip

    def test_emptying_published_netgroups_is_refused_naming_them(self):
        self.file.write_text(OURS)
        code, out = self.run_guard([])
        self.assertNotEqual(code, 0, out)
        self.assertIn("admins, users", out)
        self.assertIn("directory_netgroups_allow_empty: true", out)
        self.assertEqual(self.file.read_text(), OURS)

    def test_a_meant_empty_list_passes(self):
        self.file.write_text(OURS)
        code, out = self.run_guard([], allow=True)
        self.assertEqual(code, 0, out)

    def test_an_already_empty_file_a_hand_written_one_or_none_passes(self):
        for text in ("# Written by roles/nis_server (directory_netgroups).\n#\n", "admins (,alice,)\n", None):
            with self.subTest(text=text):
                if text is None:
                    self.file.unlink(missing_ok=True)
                else:
                    self.file.write_text(text)
                code, out = self.run_guard([])
                self.assertEqual(code, 0, out)

    def test_a_declared_list_skips_the_check(self):
        self.file.write_text(OURS)
        code, out = self.run_guard([{"name": "admins", "users": ["alice"]}])
        self.assertEqual(code, 0, out)
        self.assertIn("skipped=3", out)


if __name__ == "__main__":
    unittest.main()
