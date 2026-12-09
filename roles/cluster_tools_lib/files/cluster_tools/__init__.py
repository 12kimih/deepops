"""Shared code for the cluster's own commands. Python 3.9+, standard library only.

Some modules are shared with deepops' Ansible modules and live in plugins/module_utils,
and one with the roster's filters in plugins/filter (logins, the rule of a login name):
the list _cluster_tools_lib_shared_modules (roles/cluster_tools_lib vars/main.yml). A
release ships each of them in this package beside its own. Run from the source tree,
the package finds those listed there, by that one list, and no other: a module of
plugins/module_utils the list leaves out fails to import here as it would on a host.
"""

import importlib.abc
import importlib.util
import os
import re
import sys

_HERE = os.path.dirname(os.path.realpath(__file__))
_ROLE = os.path.join(_HERE, "..", "..")
# One item of the list: "{{ role_path }}/../../plugins/<dir>/<name>.py".
_ITEM = re.compile(r'\s*-\s*"\{\{ role_path \}\}/(\.\./\.\./plugins/\w+/(\w+)\.py)"\s*')


def _shared_files():
    """{module name: its file in the source tree} of _cluster_tools_lib_shared_modules,
    those not shipped beside this file; {} in a release, which has no vars/main.yml."""
    try:
        with open(os.path.join(_ROLE, "vars", "main.yml")) as f:
            lines = f.read().splitlines()
    except OSError:
        return {}
    found, inside = {}, False
    for line in lines:
        if line.startswith("_cluster_tools_lib_shared_modules:"):
            inside = True
        elif inside and line[:1] not in ("", " ", "#"):  # the next variable
            break
        elif inside:
            item = _ITEM.fullmatch(line)
            if item and not os.path.isfile(os.path.join(_HERE, f"{item.group(2)}.py")):
                found[item.group(2)] = os.path.normpath(os.path.join(_ROLE, item.group(1)))
    return found


class _SourceTree(importlib.abc.MetaPathFinder):
    """Finds a listed shared module of this package (cluster_tools.<name>) in the source
    tree, after the package's own directory was searched."""

    def __init__(self, files):
        self.files = files

    def find_spec(self, fullname, path=None, target=None):
        package, _, name = fullname.rpartition(".")
        if package != __name__ or name not in self.files:
            return None
        if not any(os.path.realpath(p) == _HERE for p in path or ()):  # another copy of the package
            return None
        return importlib.util.spec_from_file_location(fullname, self.files[name])


_files = _shared_files()
if _files and not any(getattr(f, "files", None) == _files for f in sys.meta_path):
    sys.meta_path.append(_SourceTree(_files))
