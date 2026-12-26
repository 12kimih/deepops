#!/usr/bin/python
"""Remove what a caller published before and no longer does, and record what it publishes."""

DOCUMENTATION = r"""
module: recorded_files
short_description: Keep a record of the names a caller published, and remove the ones it dropped
description:
  - The whole of roles/recorded_files on a host, in one call. As nine tasks, most of them
    with nothing to do, it took twelve seconds over 31 hosts each time (2026-12-27).
  - A name in the record or in C(retired) that is not in C(names) is removed from each of
    C(dirs), a directory of that name with what is in it. Nothing else in them is touched.
  - No name published, no record. Supports check mode and diff.
options:
  record:
    description: The file that holds the names, one a line.
    type: path
    required: true
  names:
    description: What the caller publishes now, bare names.
    type: list
    elements: str
    required: true
  dirs:
    description: The directories it publishes to.
    type: list
    elements: str
    required: true
  retired:
    description: Names published before there was a record.
    type: list
    elements: str
    default: []
  owner:
    description: The owner of the record and of its directory.
    type: str
  group:
    description: Their group.
    type: str
"""

RETURN = r"""
removed:
  description: The paths removed.
  type: list
  returned: always
"""

import os
import shutil

from ansible.module_utils import deepops_diff
from ansible.module_utils.basic import AnsibleModule


def bare(name):
    """Whether NAME is a file's name alone."""
    return bool(name) and "/" not in name and name not in (".", "..")


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return ""


def attributes(module, path, mode):
    """PATH given the owner, group and MODE it is to have: whether anything changed."""
    wanted = module.load_file_common_arguments({**module.params, "path": path, "mode": mode})
    return module.set_fs_attributes_if_different(wanted, False)


def main():
    module = AnsibleModule(
        argument_spec={
            "record": {"type": "path", "required": True},
            "names": {"type": "list", "elements": "str", "required": True},
            "dirs": {"type": "list", "elements": "str", "required": True},
            "retired": {"type": "list", "elements": "str", "default": []},
            "owner": {"type": "str"},
            "group": {"type": "str"},
        },
        supports_check_mode=True,
    )
    p, record = module.params, module.params["record"]
    before = read(record)
    earlier = [*before.split(), *p["retired"]]
    odd = [n for n in [*p["names"], *earlier] if not bare(n)]
    if not record.startswith("/") or not all(d.startswith("/") for d in p["dirs"]) or odd:
        module.fail_json(
            msg="recorded_files needs an absolute record path and directories, and bare file names"
            + (f", not {', '.join(map(repr, odd))}" if odd else "")
        )
    dropped = [n for n in dict.fromkeys(earlier) if n not in p["names"]]
    gone = [path for n in dropped for d in p["dirs"] if os.path.lexists(path := os.path.join(d, n))]
    after = "".join(f"{n}\n" for n in sorted(set(p["names"])))
    diff, changed = [], bool(gone)
    if gone:
        diff.append(deepops_diff.actions(f"remove {path}" for path in gone))
    if before != after or bool(after) != os.path.lexists(record):
        changed = True
        diff.append(deepops_diff.text(record, before, after))
    if not module.check_mode:
        # The record last: a removal that fails leaves the name in it for the next run.
        for path in gone:
            shutil.rmtree(path) if os.path.isdir(path) and not os.path.islink(path) else os.unlink(path)
        if after:
            os.makedirs(os.path.dirname(record), mode=0o755, exist_ok=True)
            changed = attributes(module, os.path.dirname(record), "0755") or changed
            if before != after or not os.path.lexists(record):
                new = os.path.join(module.tmpdir, "names")
                with open(new, "w", encoding="utf-8") as f:
                    f.write(after)
                module.atomic_move(new, record)
        elif os.path.lexists(record):
            os.unlink(record)
    if after and os.path.lexists(record):
        changed = attributes(module, record, "0644") or changed
    module.exit_json(changed=changed, removed=gone, diff=diff)


if __name__ == "__main__":
    main()
