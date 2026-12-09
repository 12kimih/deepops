"""No code puts plugins/filter on sys.path, and no module shadows the standard library.

The directory holds Ansible filter files named like other packages' modules (accounts.py,
people.py): on sys.path they shadow them for everything the process imports afterwards.
It once also held secrets.py, so `secrets.token_hex` vanished in a test that loaded the
roster filter (2026-11-22, again 2026-12-10 through people.py adding its own directory).
A filter file is loaded on its own with tests/lib/in_tree.load("plugins/filter/<name>.py"),
a filter loads a sibling by its path, and Ansible loads each as a plugin.

A module that a directory on sys.path makes importable by its bare name (any .py file
not inside a package) must not take a standard library module's name either: whichever
directory comes first wins, for the whole process.
"""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import tracked  # noqa: E402

ON_PATH = re.compile(r"sys\.path\.(insert|append)\([^)]*plugins[\"'/ ,]+[^)]*filter")
# In plugins/filter itself: its own directory, whatever the spelling (Path(__file__).parent).
OWN_DIR = re.compile(r"sys\.path\.(insert|append)\(.*__file__.*\.parent\)\)")


class FilterPath(unittest.TestCase):
    def test_no_code_puts_the_filter_directory_on_sys_path(self):
        found = [
            f"{path.relative_to(ROOT)}:{n}"
            for path in tracked("**/*.py")
            if path != Path(__file__).resolve()
            for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1)
            if ON_PATH.search(line)
        ]
        self.assertEqual(found, [], 'load the file with in_tree.load("plugins/filter/<name>.py")')

    def test_no_filter_puts_its_own_directory_on_sys_path(self):
        found = [
            f"{path.relative_to(ROOT)}:{n}"
            for path in tracked("plugins/filter/*.py")
            for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1)
            if OWN_DIR.search(line)
        ]
        self.assertEqual(found, [], "load a sibling filter from its path (people.py _sibling)")

    def test_no_bare_module_takes_a_standard_library_name(self):
        std = set(sys.stdlib_module_names)
        found = [
            str(path.relative_to(ROOT))
            for path in tracked("**/*.py")
            if path.stem in std
            and not (path.parent / "__init__.py").exists()
            and "submodules" not in path.relative_to(ROOT).parts
        ]
        self.assertEqual(found, [], "rename the module: on sys.path it hides the standard library's")


if __name__ == "__main__":
    unittest.main()
