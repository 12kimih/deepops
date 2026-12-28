"""scripts/check.sh, push.sh and land.py say what they take, and refuse what they do not
know before they start anything: an argument check.sh did not know ran the whole check."""

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402

COMMANDS = {
    "check.sh": ["bash", str(ROOT / "scripts/check.sh")],
    "push.sh": ["bash", str(ROOT / "scripts/push.sh")],
    "land.py": [sys.executable, str(ROOT / "scripts/deepops/land.py")],
}


def run(name, *args):
    return subprocess.run(
        [*COMMANDS[name], *args], capture_output=True, text=True, cwd=ROOT, timeout=bounds.CHILD
    )


class Arguments(unittest.TestCase):
    def test_help_is_the_usage(self):
        for name in COMMANDS:
            for option in ("-h", "--help"):
                with self.subTest(name=name, option=option):
                    done = run(name, option)
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.assertIn("--check" if name != "check.sh" else "--fast", done.stdout)

    def test_an_unknown_argument_is_refused_with_the_usage(self):
        for name, args in (
            ("check.sh", ["--quick"]),
            ("check.sh", ["--fast", "roles/slurm"]),
            ("push.sh", ["--force"]),
            ("push.sh", ["--check", "main"]),
            ("land.py", ["--quick"]),
        ):
            with self.subTest(name=name, args=args):
                done = run(name, *args)
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                self.assertIn(args[-1] if name != "land.py" else "--quick", done.stderr)
                self.assertIn(name, done.stderr)


if __name__ == "__main__":
    unittest.main()
