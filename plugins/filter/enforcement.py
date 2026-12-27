"""enforcement_mode: a rule's mode setting as its tool reads it (cluster_tools.enforcement).

    _scratch_space_mode: "{{ scratch_space_purge | enforcement_mode('scratch_space_purge') }}"

enforce, report or "off", quoted: YAML 1.1 reads an unquoted one as false. Anything else stops
the deploy with the setting's name. One implementation: cluster_tools.enforcement.mode.
"""

import sys
from pathlib import Path

from ansible.errors import AnsibleFilterError

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles" / "cluster_tools_lib" / "files"))
from cluster_tools import enforcement  # noqa: E402
from cluster_tools.config import ConfigError  # noqa: E402


def enforcement_mode(value, name="mode"):
    try:
        return enforcement.mode(value, name, allowed=enforcement.SETTINGS)
    except ConfigError as e:
        quoted = ' (write "off" in quotes)' if value is False else ""
        raise AnsibleFilterError(f"{e}{quoted}") from None


class FilterModule:
    def filters(self):
        return {"enforcement_mode": enforcement_mode}
