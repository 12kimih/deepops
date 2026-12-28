#!/usr/bin/python
"""Run textfile producers now and check what each left."""

DOCUMENTATION = r"""
module: textfile_producers
short_description: Run the oneshot services that write node_exporter textfiles
description:
  - Runs each producer that is on, waits for it, and fails when the run fails (with its
    journal) or leaves its textfile missing or empty (module_utils/textfile_producers.py).
    One whose unit has C(Wants=network-online.target) is only started, never waited for.
    A measurement is no change to the host, so it is never reported as one.
  - Under --check nothing runs.
options:
  producers:
    description: The producers, as the filter C(textfile_keep_producer) gives each.
    type: list
    elements: dict
    required: true
  directory:
    description: Where they write (C(node_exporter_prom_dir)).
    type: path
    required: true
  host:
    description: The host's name, for the warning about a producer not installed yet.
    type: str
    required: true
"""

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.textfile_producers import refresh


def main():
    module = AnsibleModule(
        argument_spec={
            "producers": {"type": "list", "elements": "dict", "required": True},
            "directory": {"type": "path", "required": True},
            "host": {"type": "str", "required": True},
        },
        supports_check_mode=True,
    )
    p = module.params
    module.exit_json(changed=False, ran=refresh(module, p["producers"], p["directory"], p["host"]))


if __name__ == "__main__":
    main()
