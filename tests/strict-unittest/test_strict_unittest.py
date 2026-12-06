"""tests/lib/strict_unittest.py, the runner of every suite in scripts/check.sh: a run of
no tests fails as `python -m unittest` fails it (exit 5), a passing run passes."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402

STRICT = ROOT / "tests" / "lib" / "strict_unittest.py"


class Exit(unittest.TestCase):
    def run_in(self, source, *names):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "test_m.py").write_text(source)
            return subprocess.run([sys.executable, str(STRICT), "-q", *names], cwd=d,
                                  capture_output=True, text=True, timeout=bounds.CHILD)  # fmt: skip

    def test_no_tests_fails(self):
        run = self.run_in("import unittest\n", "test_m")
        self.assertEqual(run.returncode, 5, run.stderr)
        self.assertIn("no tests ran", run.stderr)

    def test_tests_that_pass_pass_and_one_that_fails_fails(self):
        ok = "import unittest\nclass T(unittest.TestCase):\n    def test_a(self): pass\n"
        self.assertEqual(self.run_in(ok, "test_m").returncode, 0)
        self.assertEqual(self.run_in(ok.replace("pass", "self.fail()"), "test_m").returncode, 1)


if __name__ == "__main__":
    unittest.main()
