"""scripts/deepops/uncopied_constants.py: Ansible's copies of data leave out what cannot change."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# Run as programs: the change is the process's, and the fact cache's loading of it with
# ansible.cfg is what is judged.
UPSTREAM = """
import sys
sys.path.insert(0, "scripts/deepops")
import uncopied_constants
for cls in uncopied_constants.constants():
    print(cls.__name__, hasattr(cls, "__deepcopy__"))
"""
COPIES = """
import copy, sys
from ansible.inventory.manager import InventoryManager
from ansible.module_utils._internal._datatag import AnsibleTagHelper
from ansible.parsing.dataloader import DataLoader
from ansible.vars.manager import VariableManager
loader = DataLoader()
VariableManager(loader=loader, inventory=InventoryManager(loader=loader, sources=["localhost,"]))
first, second = loader.load_from_file(sys.argv[1]), loader.load_from_file(sys.argv[1])
assert first == second == {"a": ["x", 1, 2.5], "b": {"c": "y"}}, first
assert first is not second and first["a"] is not second["a"] and first["b"] is not second["b"]
assert first["a"][0] is second["a"][0] and first["b"]["c"] is second["b"]["c"]
tags = AnsibleTagHelper.tags
assert tags(first["a"]) == tags(second["a"]) and tags(first["a"]), tags(first["a"])
assert "doc.yml:1" in str(tags(first["a"][0])) or "line_num=1" in str(tags(first["a"][0])), tags(first["a"][0])
first["a"].append("mine")
first["b"]["c"] = "mine"
assert second == loader.load_from_file(sys.argv[1]) == {"a": ["x", 1, 2.5], "b": {"c": "y"}}
print("ok")
"""


class UncopiedConstants(unittest.TestCase):
    def run_python(self, code, *args, **env):
        done = subprocess.run(
            [sys.executable, "-c", code, *args], cwd=ROOT, capture_output=True, text=True,
            env={**os.environ, **env},
        )  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def test_upstream_still_copies_them(self):
        """One upstream no longer copies (True) needs no help: drop it from the module, and
        the module with the last."""
        lines = self.run_python(UPSTREAM).split("\n")[:-1]
        self.assertGreater(len(lines), 5)
        self.assertEqual([line for line in lines if not line.endswith(" False")], [])

    def test_a_file_read_again_shares_its_constants_and_nothing_that_can_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            doc = Path(tmp) / "doc.yml"
            doc.write_text("a: [x, 1, 2.5]\nb: {c: y}\n")
            out = self.run_python(
                COPIES,
                str(doc),
                ANSIBLE_CONFIG=str(ROOT / "ansible.cfg"),
                ANSIBLE_CACHE_PLUGIN_CONNECTION=tmp,
            )
        self.assertEqual(out, "ok\n")


if __name__ == "__main__":
    unittest.main()
