#!/usr/bin/python
"""What a deploy's first play asks of a host before anything changes there."""

DOCUMENTATION = r"""
module: host_look
short_description: Read who holds some ports, an account's number and what a reserve leaves
description:
  - For roles/preflight. Reads only, --check too - who listens on each of I(ports)
    (module_utils/port_listeners.py), the UID of I(account) as the host resolves it, and
    whether keeping I(reserve_cpus) and I(reserve_memory) for the system would leave people
    less than their share of it (module_utils/host_reserve.py, the rule login-reserve sets
    them by).
options:
  ports:
    description: TCP ports.
    type: list
    elements: int
    default: []
  account:
    description: A login name.
    type: str
    required: true
  reserve_cpus:
    description: Logical CPUs to keep, in whole cores; 0 none.
    type: int
    default: 0
  reserve_memory:
    description: Bytes of memory to keep; 0 none.
    type: int
    default: 0
"""

RETURN = r"""
ports:
  description: Each port somebody listens on, with its holders ({pid, uid, unit, label, container}).
  type: dict
account_uid:
  description: The account's UID; null where the host has none of the name.
  type: int
reserve_too_much:
  description: Whether the reserve leaves people less than their share.
  type: bool
"""

import pwd

from ansible.module_utils import deepops_command, host_reserve, port_listeners
from ansible.module_utils.basic import AnsibleModule

PROC = "/proc"


def holders(run, port):
    found = port_listeners.holders_of(PROC, port_listeners.listening_inodes(PROC, port))
    paths = {pid: port_listeners.cgroup(PROC, pid) for pid in found}
    held = [
        dict(
            port_listeners.describe(PROC, pid, path, ""),
            container=bool(port_listeners.SCOPE.search(path)),
        )
        for pid, path in paths.items()
    ]
    return port_listeners.name_socket_units(held, port, run)


def main():
    module = AnsibleModule(
        argument_spec={
            "ports": {"type": "list", "elements": "int", "default": []},
            "account": {"type": "str", "required": True},
            "reserve_cpus": {"type": "int", "default": 0},
            "reserve_memory": {"type": "int", "default": 0},
        },
        supports_check_mode=True,
    )
    p = module.params
    held = {
        str(port): holders(lambda argv: deepops_command.run(module, argv, timeout=60), port)
        for port in p["ports"]
    }
    try:
        uid = pwd.getpwnam(p["account"]).pw_uid
    except KeyError:
        uid = None
    kept, left = host_reserve.plan(host_reserve.cores(), p["reserve_cpus"])
    total = host_reserve.mem_total()
    module.exit_json(
        changed=False,
        ports={port: who for port, who in held.items() if who},
        account_uid=uid,
        cpus=len(kept) + len(left),
        kept_cpus=len(kept),
        memory=total,
        reserve_memory=p["reserve_memory"],
        reserve_too_much=host_reserve.too_much(kept, left, p["reserve_memory"], total),
    )


if __name__ == "__main__":
    main()
