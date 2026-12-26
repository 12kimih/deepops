#!/usr/bin/python
"""Look at the cluster_tools package a host runs, and whether its record holds it."""

DOCUMENTATION = r"""
module: cluster_tools_live
short_description: Each file of the live package with its digest, and whether the package is claimed
description:
  - What roles/cluster_tools_lib decides by before it writes anything (tasks/live.yml), in one
    look. Changes nothing.
options:
  package:
    description: The live package's directory, a link to its release.
    type: path
    required: true
  record:
    description: The component record (roles/component_record).
    type: path
    required: true
  name:
    description: Whose claim is looked for.
    type: str
    required: true
  items:
    description: What it claims, as KIND:ID.
    type: list
    elements: str
    required: true
"""

RETURN = r"""
modules:
  description: C(DIGEST  FILE) of each file, by its name in the package, or in the bot's program
    beside it (C(../cluster_bot/FILE)); none where there is no package.
  type: list
  returned: always
claimed:
  description: Whether the record gives C(name) exactly C(items). A record that is not there or
    cannot be read claims nothing, and the claim then says why.
  type: bool
  returned: always
"""

import glob
import hashlib
import os

from ansible.module_utils import component_records
from ansible.module_utils.basic import AnsibleModule


def files(package):
    """The package's lines, as sha256sum prints them."""
    if not os.path.exists(os.path.join(package, "__init__.py")):
        return []
    release, found = os.path.realpath(package), []
    for part in ("", "../cluster_bot/"):
        for path in sorted(glob.glob(os.path.join(release, part, "*.py"))):
            with open(path, "rb") as f:
                found.append(f"{hashlib.sha256(f.read()).hexdigest()}  {part}{os.path.basename(path)}")
    return found


def main():
    module = AnsibleModule(
        argument_spec={
            "package": {"type": "path", "required": True},
            "record": {"type": "path", "required": True},
            "name": {"type": "str", "required": True},
            "items": {"type": "list", "elements": "str", "required": True},
        },
        supports_check_mode=True,
    )
    p = module.params
    try:
        held = component_records.load(p["record"])["items"]
    except (OSError, ValueError):
        held = {}
    claimed = {item for item, names in held.items() if p["name"] in names} == set(p["items"])
    module.exit_json(changed=False, modules=files(p["package"]), claimed=claimed)


if __name__ == "__main__":
    main()
