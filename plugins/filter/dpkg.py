"""dpkg-query's ${db:Status-Abbrev} for Ansible: plugins/module_utils/dpkg_status.py,
the one reading of it, which the in-tree modules and scripts use directly.

    out.stdout_lines | dpkg_status                -> [{want, state, error, fields}, ...]
    out.stdout_lines | dpkg_packages('known')     -> packages installed or with files left (rc)
    out.stdout_lines | dpkg_packages('installed') -> packages installed
    out.stdout_lines | dpkg_packages('config-files') -> packages removed, configuration kept

The lines come from dpkg-query -W -f '${db:Status-Abbrev} ${binary:Package} ...\\n': the
first field after the status is the package.
"""

import sys
from pathlib import Path

from ansible.errors import AnsibleFilterError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "module_utils"))
import dpkg_status  # noqa: E402


def dpkg_status_entries(lines):
    return dpkg_status.entries(lines or [])


def dpkg_packages(lines, which):
    try:
        return dpkg_status.packages(lines or [], which)
    except ValueError as exc:
        raise AnsibleFilterError(str(exc)) from exc


class FilterModule:
    def filters(self):
        return {"dpkg_status": dpkg_status_entries, "dpkg_packages": dpkg_packages}
