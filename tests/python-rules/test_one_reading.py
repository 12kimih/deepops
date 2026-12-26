"""Each of these is read in one place, and the tools and tests use that one: a second
reading drifted from the first before (a Prometheus duration three times, the platforms'
pending roles three times, module_utils registered twice).

  a Prometheus duration          plugins/filter/alertmanager.py duration
  module_utils as Ansible ships  scripts/deepops/plugin_modules.py register_module_utils
  the roles a platform holds     plugins/filter/platforms.py platform_pending (the tools
  pending                        through scripts/deepops/platforms.py ported)
  a size's units                 plugins/module_utils/sizes.py (cluster_tools.sizes on a
                                 host, the size_bytes filter for the roles)
  the files a pattern names      cluster_tools.files matching, listed: glob takes a
                                 directory it cannot read for an empty one (enroot's own
                                 reading of its configuration alone does too)
"""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import tracked  # noqa: E402

RULES = (
    # (what, a line that reads it, the files looked in, where it may be, what to use)
    ("a Prometheus duration", re.compile(r"ms\|\[smhdwy\]"), "**/*.py", {"plugins/filter/alertmanager.py"},
     "plugins/filter/alertmanager.py duration"),
    ("module_utils registered", re.compile(r"ansible\.module_utils\.\{"), "**/*.py",
     {"scripts/deepops/plugin_modules.py"}, "scripts/deepops/plugin_modules.py register_module_utils"),
    ("a size's units", re.compile(r"""\[KMGT|["'][KMGT]["']: ?(1 ?<<|1024|2 ?\*\*)"""), "**/*.py",
     {"plugins/module_utils/sizes.py", "tests/config-lint/test_sizes.py"}, "plugins/module_utils/sizes.py"),
    ("a size read in a role", re.compile(r"human_to_bytes"), "roles/**/*", set(),
     "the size_bytes filter (plugins/filter/byte_sizes.py)"),
    ("a platform's pending roles", re.compile(r"""\[["']pending["']\]|get\(["']pending["']\)"""),
     "scripts/deepops/*.py", set(), "scripts/deepops/platforms.py ported"),
    ("the files a pattern names", re.compile(r"""glob\.glob\(|\.r?glob\(f?["']"""), "roles/cluster_tools_lib/files/**/*.py",
     {"roles/cluster_tools_lib/files/cluster_tools/container_conf.py"}, "cluster_tools.files matching or listed"),
)  # fmt: skip


class OneReading(unittest.TestCase):
    def test_each_is_read_in_its_one_place(self):
        for what, pattern, files, allowed, use in RULES:
            with self.subTest(what=what):
                found = [
                    f"{path.relative_to(ROOT)}:{n}"
                    for path in tracked(files)
                    if str(path.relative_to(ROOT)) not in allowed and path != Path(__file__).resolve()
                    for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1)
                    if pattern.search(line)
                ]
                self.assertEqual(found, [], f"{what}: use {use}")


if __name__ == "__main__":
    unittest.main()
