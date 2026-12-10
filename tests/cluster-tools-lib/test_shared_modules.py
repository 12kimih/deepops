"""From the source tree, cluster_tools finds the shared modules a release ships beside
its own (roles/cluster_tools_lib vars/main.yml _cluster_tools_lib_shared_modules) and
no other: a module importing one the list leaves out fails here, as it would on a host.
Before, the package's path took all of plugins/module_utils."""

import importlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
import cluster_tools  # noqa: E402

sys.path.insert(0, str(ROOT / "tests/lib"))
from repo_scan import tracked  # noqa: E402

LISTED = {
    Path(item).stem: (ROOT / "roles/cluster_tools_lib" / item.split("}}/", 1)[1]).resolve()
    for item in yaml.safe_load((ROOT / "roles/cluster_tools_lib/vars/main.yml").read_text())[
        "_cluster_tools_lib_shared_modules"
    ]
}


class SharedModules(unittest.TestCase):
    def test_each_listed_module_is_its_file_in_the_tree(self):
        self.assertIn("host_audit", LISTED)
        for name, path in sorted(LISTED.items()):
            with self.subTest(module=name):
                module = importlib.import_module(f"cluster_tools.{name}")
                self.assertEqual(Path(module.__file__).resolve(), path)

    def test_a_module_the_list_leaves_out_is_not_found(self):
        unlisted = sorted(
            p.stem
            for p in tracked("plugins/module_utils/*.py")
            if p.parent == ROOT / "plugins/module_utils" and p.stem not in LISTED
        )
        self.assertIn("deepops_bool", unlisted)
        for name in unlisted:
            with self.subTest(module=name), self.assertRaises(ModuleNotFoundError):
                importlib.import_module(f"cluster_tools.{name}")
        self.assertEqual(cluster_tools.__path__, [str(Path(cluster_tools.__file__).parent)])

    def test_a_copy_away_from_the_role_finds_only_what_it_holds(self):
        """A release holds no source tree to reach into: what it does not ship is missing."""
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copytree(Path(cluster_tools.__file__).parent, Path(tmp) / "cluster_tools")
            code = f"import sys; sys.path.insert(0, {tmp!r}); import cluster_tools.host_audit"
            done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
        self.assertIn("ModuleNotFoundError", done.stderr)


if __name__ == "__main__":
    unittest.main()
