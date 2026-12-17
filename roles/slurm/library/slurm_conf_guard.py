#!/usr/bin/python
"""Hold a Slurm configuration change to what its files say."""

DOCUMENTATION = r"""
module: slurm_conf_guard
short_description: Read what slurmctld holds before a configuration change and refuse a change that did more than its files say
description:
  - With C(state=snapshot), returns C(effective), what the running slurmctld holds, namely
    its settings (C(scontrol show config)), each node's configured fields and state, each
    partition, the jobs it knows, and how many associations the accounting database
    holds. Read-only. Where no slurmctld answers (a first install), C(effective) is
    empty and there is nothing to hold a change to.
  - With C(state=verify), reads the same again until it has been as the files say for
    I(calm) seconds (slurmctld asks every node again after a restart, and a node's
    registration is what places it out of service), and after I(settle) seconds FAILS,
    listing each, on a setting, node field or partition field that differs and that
    I(declared) (the differences between the files before and after,
    C(slurm_conf_diff)) does not explain; on a node that was in service and is not; and
    on a job slurmctld knew and no longer does, unless the accounting database has it as
    ended. It changes nothing; the tasks of roles/slurm controller_restart.yml put the
    previous files back.
  - With C(state=accounting), reads the accounting database's associations until they
    are those of the snapshot, and after I(settle) seconds FAILS when they are other ones
    (another or an emptied database) or slurmdbd no longer answers. Run right after
    slurmdbd comes back on a changed slurmdbd.conf, before the role adds any account or
    user; the tasks of roles/slurm controller.yml put the previous slurmdbd.conf back.
  - Changes nothing in any state; every task that runs it sets check_mode false or
    skips it under --check, so it does not declare check mode support.
options:
  state: {description: snapshot, verify or accounting., type: str, required: true, choices: [snapshot, verify, accounting]}
  before: {description: "C(effective) of the snapshot (verify, accounting).", type: dict, default: {}}
  declared: {description: "The files' differences, C(slurm_conf_diff) entries (verify).", type: list, elements: dict, default: []}
  pending: {description: "Nodes not judged in or out of service (verify): those whose own lines the files change, before they fetch the files.", type: list, elements: str, default: []}
  accepted: {description: "Listed settings (C(scontrol show config) keys) allowed to differ unexplained (verify).", type: list, elements: str, default: []}
  settle: {description: Seconds within which what slurmctld or slurmdbd holds must come to be as the files say (verify, accounting)., type: int, default: 120}
  calm: {description: Seconds it must stay so before the change passes (verify)., type: int, default: 15}
  bin: {description: The directory of scontrol, sacct and sacctmgr., type: path, default: /usr/bin}
"""

import hashlib
import json
import os
import time

from ansible.module_utils import deepops_command, slurm_effective
from ansible.module_utils.basic import AnsibleModule

# What the accounting database says of a job that ended in the ordinary way.
ENDED_WELL = ("COMPLETED", "CANCELLED", "FAILED", "TIMEOUT", "OUT_OF_MEMORY", "DEADLINE", "PREEMPTED")


def tool(module, name):
    return os.path.join(module.params["bin"], name)


def listing(module, what):
    rc, out, err = deepops_command.run(
        module, [tool(module, "scontrol"), "--json", "show", what], timeout=120
    )
    if rc != 0:
        module.fail_json(msg=f"scontrol --json show {what} failed ({rc}): {err.strip()}")
    try:
        return json.loads(out)
    except ValueError as e:
        module.fail_json(msg=f"scontrol --json show {what}: not JSON ({e})")


def effective(module):
    """What slurmctld holds now, or {} where none answers."""
    rc, _out, _err = deepops_command.run(module, [tool(module, "scontrol"), "ping"], timeout=60)
    if rc != 0:
        return {}
    rc, out, err = deepops_command.run(module, [tool(module, "scontrol"), "show", "config"], timeout=120)
    if rc != 0:
        module.fail_json(msg=f"scontrol show config failed ({rc}): {err.strip()}")
    settings = slurm_effective.config(out)
    return {
        "version": settings.pop("slurm_version", ""),
        "config": settings,
        "associations": associations(module),
        "nodes": slurm_effective.records(listing(module, "nodes"), "nodes"),
        "partitions": slurm_effective.records(listing(module, "partitions"), "partitions"),
        "jobs": slurm_effective.jobs(listing(module, "jobs")),
    }


def associations(module):
    """The accounting database's associations as [how many, a digest of them], or [] where
    slurmdbd does not answer: another database, or an emptied one, has other ones."""
    argv = [tool(module, "sacctmgr"), "-nP", "show", "association", "format=cluster,account,user,partition"]
    rc, out, _err = deepops_command.run(module, argv, timeout=120)
    if rc != 0:
        return []
    lines = sorted(x for x in out.splitlines() if x)
    return [len(lines), hashlib.sha256("\n".join(lines).encode()).hexdigest()[:16]]


def lost(module, jobs):
    """Of JOBS (ids slurmctld no longer lists), those the accounting database does not
    have as ended in the ordinary way, as lines."""
    if not jobs:
        return []
    argv = [tool(module, "sacct"), "-X", "-n", "-P", "-o", "JobIDRaw,State", "-j", ",".join(jobs)]
    rc, out, err = deepops_command.run(module, argv, timeout=120)
    if rc != 0:
        return [f"jobs {', '.join(jobs)}: no longer known to slurmctld, and sacct failed ({err.strip()})"]
    said = dict(line.split("|", 1) for line in out.splitlines() if "|" in line)
    out = []
    for job in jobs:
        state = said.get(job, "").split(" ", 1)[0]
        if state not in ENDED_WELL:
            out.append(f"job {job}: no longer known to slurmctld; accounting says {state or 'nothing'}")
    return out


def problems(module, before, after):
    return (
        slurm_effective.undeclared(before, after, module.params["declared"], module.params["accepted"])
        + slurm_effective.unwell(before, after, module.params["pending"])
        + lost(module, slurm_effective.missing(before, after))
    )


def verify(module):
    """Reads until what slurmctld holds has been as the files say for CALM seconds, or
    SETTLE seconds have passed: after a restart it asks every node again, and a node's
    registration is what places it out of service or fills in what it reports, so one
    clean reading at once proves little and one unclean reading nothing."""
    before = module.params["before"]
    if not before:
        module.exit_json(changed=False, problems=[], pending=[])
    deadline = time.monotonic() + module.params["settle"]
    calm, clean_since = min(module.params["calm"], module.params["settle"]), None
    while True:
        after = effective(module)
        found = (
            problems(module, before, after)
            if after
            else ["slurmctld answered before the change and does not now"]
        )
        waiting = bool(after) and slurm_effective.unsettled(before, after)
        now = time.monotonic()
        clean_since = (clean_since or now) if not found and not waiting else None
        if (clean_since is not None and now - clean_since >= calm) or now >= deadline:
            break
        time.sleep(5)
    if found:
        module.fail_json(
            msg=(
                "The change did more than its files say, or cost a node or a job: "
                + "; ".join(found)
                + ". What the files said would differ: "
                + ("; ".join(f"{d['where']}: {d['key']}" for d in module.params["declared"]) or "nothing")
                + "."
            ),
            problems=found,
            pending=slurm_effective.in_service(before, module.params["pending"]),
        )
    # The pending nodes it did not judge that were in service (also on failure): what the
    # role returns to service once they register as configured (tasks/nodes_reregistered.yml).
    module.exit_json(
        changed=False, problems=[], pending=slurm_effective.in_service(before, module.params["pending"])
    )


def accounting(module):
    """Reads the associations until they are the snapshot's, or SETTLE seconds have
    passed: slurmdbd listens before every request it serves is answered."""
    before = module.params["before"]
    deadline = time.monotonic() + module.params["settle"]
    while True:
        found = slurm_effective.accounting(before, {"associations": associations(module)})
        if not found or time.monotonic() >= deadline:
            break
        time.sleep(5)
    if found:
        module.fail_json(
            msg="The accounting database is not the one it was before: " + "; ".join(found),
            problems=found,
        )
    module.exit_json(changed=False, problems=[])


def main():
    module = AnsibleModule(
        argument_spec={
            "state": {"type": "str", "required": True, "choices": ["snapshot", "verify", "accounting"]},
            "before": {"type": "dict", "default": {}},
            "declared": {"type": "list", "elements": "dict", "default": []},
            "accepted": {"type": "list", "elements": "str", "default": []},
            "settle": {"type": "int", "default": 120},
            "pending": {"type": "list", "elements": "str", "default": []},
            "calm": {"type": "int", "default": 15},
            "bin": {"type": "path", "default": "/usr/bin"},
        },
    )
    if module.params["state"] == "snapshot":
        module.exit_json(changed=False, effective=effective(module))
    if module.params["state"] == "accounting":
        accounting(module)
    verify(module)


if __name__ == "__main__":
    main()
