#!/usr/bin/python
"""Install the cluster's commands on a host and claim them in its component record."""

DOCUMENTATION = r"""
module: cluster_commands
short_description: Write each command that differs and claim them all in the component record
description:
  - The host's half of plugins/action/cluster_commands.py, which renders each command and is
    what a task calls. A command whose text, owner, group and mode are right is not touched.
    A directory that is not there is made (/usr/local/libexec on a fresh host); one that is
    keeps its own owner and mode.
  - Each command is claimed by its own name (C(cluster_command:DEST)), whichever role installs
    it, so the hand-change report and stale_files know it for deepops' own.
  - Supports check mode and diff.
options:
  commands:
    description: Each command's C(dest) and C(content).
    type: list
    elements: dict
    required: true
  record:
    description: The component record (roles/component_record).
    type: path
    required: true
  owner:
    description: The commands' owner.
    type: str
  group:
    description: The commands' group.
    type: str
  mode:
    description: The commands' mode.
    type: str
    default: "0755"
"""

RETURN = r"""
installed:
  description: The commands whose text was written.
  type: list
  returned: always
written:
  description: Whether the record was written.
  type: bool
  returned: always
"""

import os

from ansible.module_utils import component_records, deepops_diff
from ansible.module_utils.basic import AnsibleModule


def text_of(path):
    """PATH's text, None where there is no file; a link is none (the file replaces it)."""
    if os.path.islink(path) or not os.path.lexists(path):
        return None
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def install(module, dest, content):
    """(whether CONTENT was written to DEST, whether anything of it changed, its diffs)."""
    before = text_of(dest)
    diffs = []
    if before != content:
        diffs.append(deepops_diff.text(dest, before or "", content))
        if module.check_mode:
            return True, True, diffs
        os.makedirs(os.path.dirname(dest), mode=0o755, exist_ok=True)
        # In the module's own directory, then moved: a caller never meets half a command.
        new = os.path.join(module.tmpdir, os.path.basename(dest))
        with open(new, "w", encoding="utf-8") as f:
            f.write(content)
        module.atomic_move(new, dest)
    attributes = {}
    wanted = module.load_file_common_arguments({**module.params, "path": dest})
    changed = module.set_fs_attributes_if_different(wanted, False, attributes)
    if changed and before == content:
        diffs.append({"before_header": dest, "after_header": dest,
                      **{when: "".join(f"{k}: {v}\n" for k, v in sorted(attributes.get(when, {}).items()))
                         for when in ("before", "after")}})  # fmt: skip
    return before != content, changed or before != content, diffs


def main():
    module = AnsibleModule(
        argument_spec={
            "commands": {"type": "list", "elements": "dict", "required": True},
            "record": {"type": "path", "required": True},
            "owner": {"type": "str"},
            "group": {"type": "str"},
            "mode": {"type": "str", "default": "0755"},
        },
        supports_check_mode=True,
    )
    p = module.params
    claims = {f"cluster_command:{c['dest']}": [f"file:{c['dest']}"] for c in p["commands"]}
    # Everything that can refuse the record comes before the first command is written.
    if silent := component_records.silent_shares([i for items in claims.values() for i in items]):
        module.fail_json(msg=f"{component_records.said(silent)}; nothing done")
    try:
        data = component_records.load(p["record"])
    except ValueError as e:
        module.fail_json(msg=f"{e}; nothing done")
    for name, items in claims.items():
        if why := component_records.refused(data, name, items):
            module.fail_json(msg=why)
    installed, changed, diffs = [], False, []
    for command in p["commands"]:
        wrote, other, diff = install(module, command["dest"], command["content"])
        installed += [command["dest"]] if wrote else []
        changed = changed or other
        diffs += diff
    record = component_records.claimed(data, claims)
    if component_records.bookkeeping(record) != component_records.bookkeeping(data):
        changed = True
        diffs.append(deepops_diff.text(p["record"], component_records.dump(data), component_records.dump(record)))  # fmt: skip
    written = record != data and not module.check_mode
    if written:
        component_records.write(p["record"], record)
    module.exit_json(changed=changed, installed=installed, written=written, diff=diffs)


if __name__ == "__main__":
    main()
