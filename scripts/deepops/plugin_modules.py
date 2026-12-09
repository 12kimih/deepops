"""The repository's Ansible plugin code, loaded for the tools and tests that run it
outside Ansible: the one way they do.

    load("plugins/filter/days.py")   a file's module, loaded by its path
    register_module_utils()          every plugins/module_utils file importable as
                                     ansible.module_utils.<name>, as Ansible ships them
                                     to a module (ansible.cfg module_utils)

A file is loaded by its path, never by putting its directory on sys.path: plugins/filter
holds files named like other packages' modules, and on sys.path one shadows them for
the rest of the process (tests/python-rules/test_filter_path). Standard library only.
"""

import importlib.util
import sys

from repo_files import ROOT, tracked


def load(rel, name=None):
    """The module of the file at REL (from the repository root), imported under NAME
    (its file name by default) and not entered in sys.modules."""
    path = ROOT / rel
    spec = importlib.util.spec_from_file_location(name or path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def register_module_utils():
    """Every plugins/module_utils file as ansible.module_utils.<name>: every module first,
    then each one run, so one that imports another (host_audit imports package_files)
    finds it whatever their order. Already registered ones are kept."""
    new = []
    for path in tracked("plugins/module_utils/*.py"):
        name = f"ansible.module_utils.{path.stem}"
        if name not in sys.modules:
            spec = importlib.util.spec_from_file_location(name, path)
            sys.modules[name] = importlib.util.module_from_spec(spec)
            new.append((name, spec))
    for name, spec in new:
        spec.loader.exec_module(sys.modules[name])
