"""roles/nfs: an exported directory that nfs_shared_dirs names too (a sticky scratch, 1777)
keeps its mode through a run. It was set to 0755 and then back each time: a moment in which
nobody could write there, and a run that always changed something."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import role_tasks  # noqa: E402

TASK = "Ensure export path exists"


class SharedExport(unittest.TestCase):
    def modes(self, shared):
        """The modes of a 1777 export and a plain one after the first task alone."""
        with tempfile.TemporaryDirectory() as tmp:
            scratch, plain = Path(tmp, "scratch"), Path(tmp, "plain")
            scratch.mkdir()
            scratch.chmod(0o1777)
            code, out = role_tasks.run(
                "roles/nfs/tasks/server.yml",
                [TASK],
                {
                    "nfs_exports": [{"path": str(scratch)}, {"path": str(plain)}],
                    "nfs_shared_dirs": [{"path": f"{scratch}{end}", "mode": "1777"} for end in shared],
                },
            )
            self.assertEqual(code, 0, out)
            return [oct(os.stat(p).st_mode & 0o7777) for p in (scratch, plain)]

    def test_a_shared_exports_mode_is_never_taken_away(self):
        self.assertEqual(self.modes([""]), ["0o1777", "0o755"])
        self.assertEqual(self.modes(["/"]), ["0o1777", "0o755"], "a trailing slash is the same directory")

    def test_any_other_export_is_0755(self):
        self.assertEqual(self.modes([]), ["0o755", "0o755"])


if __name__ == "__main__":
    unittest.main()
