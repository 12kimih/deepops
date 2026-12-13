"""scripts/deepops/test_scope.py: the commit hook's check runs the test files a change
can reach, all of them when the change touches what every test stands on."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
import test_scope  # noqa: E402

TESTS = {
    "tests/locks/test_locks.py": "import deploy_lock\n",
    "tests/roles/test_registry.py": 'ROLE = ROOT / "roles" / "standalone-container-registry"\n',
    "tests/docs/test_pages.py": 'PAGE = "docs/deepops/ansible.md"\n',
    "tests/other/test_other.py": "print('nothing of those')\n",
    "tests/other/test_more.py": "print('suite mate')\n",
    "scripts/validation/tests/test_pins.py": 'for path in tracked("roles/*/defaults/main.yml"):\n',
    "scripts/validation/tests/test_mate.py": "print('suite mate')\n",
    "tests/pages/test_every_page.py": "PAGES = 'guides/**/*.md'\n",
}


class Scope(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for rel, text in TESTS.items():
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text(text)
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)

    def scope(self, *changed):
        return test_scope.scope(list(changed), self.root)

    def test_a_change_reaches_the_tests_that_name_it(self):
        self.assertEqual(self.scope("scripts/deepops/deploy_lock.py"), ["tests/locks/test_locks.py"])
        self.assertEqual(
            self.scope("roles/standalone-container-registry/tasks/main.yml"), ["tests/roles/test_registry.py"]
        )
        self.assertEqual(self.scope("docs/deepops/ansible.md"), ["tests/docs/test_pages.py"])
        # A changed test file, and the files of its suite.
        self.assertEqual(
            self.scope("tests/other/test_other.py"), ["tests/other/test_more.py", "tests/other/test_other.py"]
        )

    def test_a_path_pattern_in_a_test_reaches_what_it_matches(self):
        """A test of every role's defaults names none of them: its pattern does, and the
        commit hook missed it until the full check failed at push."""
        self.assertEqual(self.scope("roles/x/defaults/main.yml"), ["scripts/validation/tests/test_pins.py"])
        self.assertEqual(self.scope("roles/x/defaults/other.yml"), [])  # * stays in one directory
        self.assertEqual(
            self.scope("guides/a/b/page.md"), ["tests/pages/test_every_page.py"]
        )  # **/ spans them
        self.assertEqual(self.scope("guides/page.md"), ["tests/pages/test_every_page.py"])

    def test_the_validation_tests_are_a_suite_too(self):
        self.assertEqual(
            self.scope("scripts/validation/tests/test_mate.py"),
            ["scripts/validation/tests/test_mate.py", "scripts/validation/tests/test_pins.py"],
        )

    def test_what_every_test_stands_on_reaches_them_all(self):
        for path in ("tests/lib/fake_slack.py", "scripts/check.sh", "uv.lock", "ansible.cfg"):
            self.assertIsNone(self.scope("docs/x.md", path), path)

    def test_a_change_no_test_names_runs_none(self):
        self.assertEqual(self.scope("docs/deepops/other.md"), [])
        self.assertEqual(self.scope(), [])
        self.assertEqual(self.scope("roles/x/tasks/main.yml"), [])  # "main" is no word of a test

    def test_the_command_prints_the_files_or_all(self):
        run = subprocess.run(
            [sys.executable, str(ROOT / "scripts/deepops/test_scope.py"), "--root", str(self.root)],
            input="uv.lock\n", capture_output=True, text=True, timeout=bounds.CHILD,
        )  # fmt: skip
        self.assertEqual(run.stdout.strip(), "ALL")


if __name__ == "__main__":
    unittest.main()
