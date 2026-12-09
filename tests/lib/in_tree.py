"""An in-tree Ansible module loaded as Ansible ships it, for the tests: with every file of
plugins/module_utils importable as ansible.module_utils.<name> (ansible.cfg module_utils).

    mod = in_tree.load("roles/stale_files/library/stale_files.py")   # its functions
    python3 tests/lib/in_tree.py <module.py> <args.json>             # run it as Ansible does

The registering is scripts/deepops/plugin_modules.py's, the one the tools use too
(slurm_snapshot runs the accounting module), so a new shared file needs no test edits.
"""

import runpy
import sys

import repo_scan  # noqa: F401  (puts scripts/deepops on sys.path)
import plugin_modules
from plugin_modules import register_module_utils


def load(rel, name=None):
    """The module at REL (from the repository root), imported under NAME (its file name)."""
    register_module_utils()
    return plugin_modules.load(rel, name)


if __name__ == "__main__":
    register_module_utils()
    module, sys.argv = sys.argv[1], sys.argv[1:]
    runpy.run_path(module, run_name="__main__")
