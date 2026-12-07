"""roles/nfs: /etc/exports is rendered whole from nfs_exports, so an empty list stopped
every export under its clients (exportfs -ra), and the check after it passed, having
nothing to compare. The server refuses that, changing nothing, unless
nfs_exports_allow_empty says it is meant. The role's own tasks, on a scratch file."""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import role_tasks  # noqa: E402

TASKS = ["Read the current exports", "Refuse to remove every export"]
EXPORTS = "# /etc/exports: the access control list\n#\n/srv/home 10.0.0.0/16(rw,sync)\n\n/srv/data host(ro)\n"


class EmptyExports(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.exports = Path(tmp.name) / "exports"

    def run_guard(self, exports, allow=False):
        return role_tasks.run("roles/nfs/tasks/server.yml", TASKS,
                              {"nfs_exports": exports, "nfs_exports_allow_empty": allow},
                              replace={"/etc/exports": str(self.exports)})  # fmt: skip

    def test_an_empty_list_over_exports_is_refused_naming_them(self):
        self.exports.write_text(EXPORTS)
        code, out = self.run_guard([])
        self.assertNotEqual(code, 0, out)
        self.assertIn("/srv/home, /srv/data", out)
        self.assertIn("nfs_exports_allow_empty: true", out)

    def test_a_meant_empty_list_passes(self):
        self.exports.write_text(EXPORTS)
        code, out = self.run_guard([], allow=True)
        self.assertEqual(code, 0, out)

    def test_nothing_exported_or_no_file_passes(self):
        for text in ("# only comments\n\n", None):
            with self.subTest(text=text):
                if text is None:
                    self.exports.unlink(missing_ok=True)
                else:
                    self.exports.write_text(text)
                code, out = self.run_guard([])
                self.assertEqual(code, 0, out)

    def test_a_declared_list_passes(self):
        self.exports.write_text(EXPORTS)
        code, out = self.run_guard([{"path": "/srv/home", "options": "rw,sync"}])
        self.assertEqual(code, 0, out)


if __name__ == "__main__":
    unittest.main()
