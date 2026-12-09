"""Shared code for the cluster's own commands. Python 3.9+, standard library only.

Some modules are shared with deepops' Ansible modules and live in plugins/module_utils,
and one with the roster's filters in plugins/filter (logins, the rule of a login name)
(roles/cluster_tools_lib vars _cluster_tools_lib_shared_modules): a release ships them
in this package beside its own; run from the source tree, the package finds them there.
"""

import os

_TREE = os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", "plugins")
_SHARED = os.path.join(_TREE, "module_utils")
if os.path.isfile(os.path.join(_SHARED, "host_audit.py")):
    __path__.append(os.path.normpath(_SHARED))
# Only the filter files the release ships, by name: the whole directory on the package's
# path would let a module import a filter no release carries.
_FILTER = os.path.join(_TREE, "filter", "logins.py")
if os.path.isfile(_FILTER) and not os.path.isfile(os.path.join(os.path.dirname(__file__), "logins.py")):
    import importlib.util
    import sys

    _spec = importlib.util.spec_from_file_location(f"{__name__}.logins", _FILTER)
    logins = sys.modules[_spec.name] = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(logins)
