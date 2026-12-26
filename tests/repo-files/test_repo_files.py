"""scripts/deepops/repo_files.py: every file git tracks, once."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts" / "deepops"), str(ROOT / "tests" / "lib")]
import bounds  # noqa: E402
import repo_files  # noqa: E402


class Tracked(unittest.TestCase):
    def test_a_file_in_conflict_is_there_once(self):
        # git names it once for each stage: a generator wrote each of its alerts three times.
        with tempfile.TemporaryDirectory() as tmp:

            def git(*words, **options):
                return subprocess.run(["git", "-C", tmp, *words], capture_output=True, text=True, check=True,
                                      timeout=bounds.CHILD, **options).stdout  # fmt: skip

            git("init", "-q")
            blobs = [git("hash-object", "-w", "--stdin", input=text).strip() for text in ("a", "b", "c")]
            stages = "".join(f"100644 {blob} {n}\trules.yml\n" for n, blob in enumerate(blobs, 1))
            git("update-index", "--index-info", input=stages + f"100644 {blobs[0]} 0\tother.yml\n")
            for name in ("rules.yml", "other.yml"):
                Path(tmp, name).touch()
            self.assertEqual([p.name for p in repo_files.tracked(root=Path(tmp))], ["other.yml", "rules.yml"])


if __name__ == "__main__":
    unittest.main()
