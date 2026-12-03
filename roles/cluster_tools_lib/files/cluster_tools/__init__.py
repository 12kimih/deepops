"""Shared code for the cluster's own commands. Python 3.9+, standard library only.

Some modules are shared with deepops' Ansible modules and live in plugins/module_utils
(roles/cluster_tools_lib vars _cluster_tools_lib_shared_modules): a release ships them
in this package beside its own; run from the source tree, the package finds them there.
"""

import os

_SHARED = os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", "plugins", "module_utils")
if os.path.isfile(os.path.join(_SHARED, "host_audit.py")):
    __path__.append(os.path.normpath(_SHARED))
