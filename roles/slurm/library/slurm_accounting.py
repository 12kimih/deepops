#!/usr/bin/python
"""Make the Slurm accounting database match a declared set of QoS, accounts and users."""

DOCUMENTATION = r"""
module: slurm_accounting
short_description: Converge Slurm QoS, accounts and user associations with sacctmgr
description:
  - Reads QoS, accounts and associations with sacctmgr, compares them with I(spec),
    and runs only the sacctmgr commands that close the difference. Supports check
    mode and diff mode.
  - Entities missing from I(spec) are reported in C(unmanaged) and left alone unless
    I(prune) is true.
options:
  spec:
    description:
      - "C(qos): name -> {priority, preempt, preempt_mode, grp_tres, max_tres_per_user,
        max_wall, usage_factor, flags, grace_time, preempt_exempt_time, description}.
        C(grace_time) is in seconds; C(preempt_exempt_time) a Slurm time (minimum run
        time before a job of the QoS can be preempted)."
      - "C(accounts): name -> {parent, fairshare, priority, qos, default_qos,
        description, organization, members}. C(fairshare) takes an integer or
        C(parent). C(members) lists user names, or {user, fairshare, priority, qos,
        default_qos} for a member that differs from the account; a member without
        C(qos) or C(default_qos) inherits the account's, as Slurm does."
      - "C(defaults): {account: {...}, member: {...}}, a policy stated once: each account
        but root (whose shares Slurm never uses) takes C(account)'s options (fairshare,
        priority, max_submit_jobs, organization) unless it sets its own, and each
        association C(member)'s (fairshare, priority, max_submit_jobs). QoS stay
        per account: members inherit them as Slurm does."
      - "C(users): name -> {accounts, default_account}. C(accounts) maps account ->
        member options (as in an account's C(members)), so membership can be given per
        user instead of per account, for example derived from a people roster. Both
        forms may be mixed; listing a user in the same account twice is an error.
        C(default_account) is needed for a user in several accounts."
    type: dict
    required: true
  cluster:
    description:
      - The cluster whose associations are read and written. Required: without one,
        sacctmgr reads the associations of every cluster in the database (an old name
        after a rename among them) but adds to the local one.
    type: str
    required: true
  prune:
    description: Delete QoS, accounts and associations that I(spec) does not list.
    type: bool
    default: false
  priority_weights:
    description:
      - "PriorityWeight* values from slurm.conf: {qos, assoc, fairshare, age}. With
        C(require_qos_tiers: true) in I(spec), the module fails when association
        priority, fairshare and age could lift a job past the next QoS tier."
    type: dict
  preempted_grace_time:
    description:
      - Seconds a preempted job gets to stop cleanly (SIGTERM, then SIGKILL), for each
        QoS another QoS in I(spec) preempts and that sets no C(grace_time). Pass
        slurm.conf's KillWait, so a preempted job gets the same time to stop as one
        reaching its time limit. Unset leaves those QoS at their own C(grace_time) (0).
    type: int
  priority_flags:
    description: PriorityFlags from slurm.conf (NO_NORMAL_QOS and NO_NORMAL_ASSOC matter).
    type: list
    elements: str
  accounting_storage_tres:
    description:
      - AccountingStorageTRES from slurm.conf. When given, a QoS limit on a GRES, license
        or burst buffer it does not track fails the run (slurmctld counts no such TRES,
        so the limit would hold nothing). With C(require_gres_totals: true) in I(spec),
        a QoS that limits a typed GRES (gres/gpu:<type>) must also limit the GRES in all
        (gres/gpu), at most the sum of its typed limits.
    type: list
    elements: str
  sacctmgr:
    description: Path of the sacctmgr binary.
    type: str
    default: sacctmgr
"""

import shlex

from ansible.module_utils import deepops_command, deepops_diff
from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.slurm_accounting_spec import (
    ROOT,
    desired_accounts,
    desired_qos,
    desired_users,
    fairshare,
    members,
    minutes,
    priority,
    seconds,
)

QOS_FIELDS = "name,priority,preempt,preemptmode,flags,grptres,maxtrespu,maxwall,usagefactor,gracetime,preemptexempttime,description"
ASSOC_FIELDS = "account,user,parentname,fairshare,priority,qos,defaultqos,maxsubmit"
ACCOUNT_FIELDS = "account,description,organization"
BUILTIN_QOS = {"normal"}


# --- parsing sacctmgr -nP output -------------------------------------------------


def rows(text, fields):
    names = fields.split(",")
    return [dict(zip(names, line.split("|"))) for line in text.splitlines() if line.strip()]


def tres(text):
    """'gres/gpu:a10=6,cpu=4' -> {'gres/gpu:a10': 6, 'cpu': 4}."""
    out = {}
    for item in filter(None, (text or "").split(",")):
        key, _, value = item.partition("=")
        out[key] = int(value) if value.lstrip("-").isdigit() else value
    return out


def names(text):
    return sorted(filter(None, (text or "").split(",")))


def current_qos(text):
    found = {}
    for r in rows(text, QOS_FIELDS):
        found[r["name"]] = {
            "priority": int(r["priority"] or 0),
            "preempt": names(r["preempt"]),
            "preempt_mode": (r["preemptmode"] or "cluster").lower(),
            "flags": names(r["flags"]),
            "grp_tres": tres(r["grptres"]),
            "max_tres_per_user": tres(r["maxtrespu"]),
            "max_wall": minutes(r["maxwall"]),
            "usage_factor": float(r["usagefactor"] or 1),
            "grace_time": seconds(r["gracetime"]) or 0,
            "preempt_exempt_time": seconds(r["preemptexempttime"]),
            "description": r["description"],
        }
    return found


def current_assocs(assoc_text, account_text):
    info = {r["account"]: r for r in rows(account_text, ACCOUNT_FIELDS)}
    accounts, users = {}, {}
    for r in rows(assoc_text, ASSOC_FIELDS):
        entry = {
            "fairshare": fairshare(r["fairshare"]),
            "priority": priority(r["priority"]),
            "qos": names(r["qos"]),
            "default_qos": r["defaultqos"] or None,
            "max_submit_jobs": priority(r["maxsubmit"]),
        }
        if r["user"]:
            users.setdefault(r["user"], {})[r["account"]] = entry
        else:
            meta = info.get(r["account"], {})
            accounts[r["account"]] = {
                **entry,
                "parent": r["parentname"] or None,
                "description": meta.get("description"),
                "organization": meta.get("organization"),
            }
    return accounts, users


# --- planning ----------------------------------------------------------------------


def fmt_tres(want, have):
    """grptres value that sets `want` and clears keys only `have` holds (-1 clears)."""
    merged = {**{k: -1 for k in have if k not in want}, **want}
    return ",".join(f"{k}={v}" for k, v in sorted(merged.items()))


def fmt_seconds(value):
    """Seconds -> a Slurm time; -1 clears it."""
    if value is None:
        return "-1"
    d, rem = divmod(value, 86400)
    return f"{d}-{rem // 3600:02d}:{rem % 3600 // 60:02d}:{rem % 60:02d}"


def fmt_minutes(value):
    if value is None:
        return "-1"
    d, rem = divmod(value, 1440)
    return f"{d}-{rem // 60:02d}:{rem % 60:02d}:00"


def same_text(want, have):
    """Slurm stores QoS and account descriptions lowercased, so compare without case."""
    return (want or "").casefold() == (have or "").casefold()


def qos_changes(want, have):
    sets = []
    if have is None or want["priority"] != have["priority"]:
        sets.append(f"priority={want['priority']}")
    if have is None or want["preempt"] != have["preempt"]:
        sets.append("preempt=" + ",".join(want["preempt"]))
    # A new QoS starts on the cluster's mode; set any other on creation, not a run later.
    if want["preempt_mode"] != (have or {}).get("preempt_mode", "cluster"):
        sets.append(f"preemptmode={want['preempt_mode']}")
    if have is None or want["flags"] != have["flags"]:
        sets.append("flags=" + (",".join(want["flags"]) if want["flags"] else "-1"))
    for key, field in (("grp_tres", "grptres"), ("max_tres_per_user", "maxtrespu")):
        before = (have or {}).get(key, {})
        if want[key] != before and (want[key] or before):
            sets.append(f"{field}={fmt_tres(want[key], before)}")
    if want["max_wall"] != (have or {}).get("max_wall"):
        sets.append(f"maxwall={fmt_minutes(want['max_wall'])}")
    if want["usage_factor"] != (have or {}).get("usage_factor", 1.0):
        sets.append(f"usagefactor={want['usage_factor']}")
    if want["grace_time"] != (have or {}).get("grace_time", 0):
        sets.append(f"gracetime={want['grace_time']}")
    if want["preempt_exempt_time"] != (have or {}).get("preempt_exempt_time"):
        sets.append(f"preemptexempttime={fmt_seconds(want['preempt_exempt_time'])}")
    if want["description"] is not None and not same_text(
        want["description"], (have or {}).get("description")
    ):
        sets.append(f"description={want['description']}")
    return sets


def assoc_sets(want, have, account_level):
    sets = []
    if want["fairshare"] != (have or {}).get("fairshare"):
        sets.append(f"fairshare={want['fairshare'] if want['fairshare'] is not None else -1}")
    if want["priority"] != (have or {}).get("priority"):
        sets.append(f"priority={want['priority'] if want['priority'] is not None else -1}")
    if want["qos"] is not None and want["qos"] != (have or {}).get("qos"):
        sets.append("qos=" + ",".join(want["qos"]))
    if want["max_submit_jobs"] != (have or {}).get("max_submit_jobs"):
        value = want["max_submit_jobs"]
        sets.append(f"maxsubmitjobs={value if value is not None else -1}")
    if want["default_qos"] is not None and want["default_qos"] != (have or {}).get("default_qos"):
        sets.append(f"defaultqos={want['default_qos']}")
    if account_level:
        for key in ("description", "organization"):
            if want[key] is not None and not same_text(want[key], (have or {}).get(key)):
                sets.append(f"{key}={want[key]}")
    return sets


def ordered_accounts(accounts):
    """Parents before children, so an account's parent exists when it is created."""
    done, order = set(), []

    def visit(name, path=()):
        if name in done or name not in accounts:
            return
        if name in path:
            raise ValueError(f"account parent loop: {' -> '.join(path + (name,))}")
        visit(accounts[name]["parent"], path + (name,))
        done.add(name)
        order.append(name)

    for name in sorted(accounts):
        visit(name)
    return order


def plan(spec, cur_qos, cur_accounts, cur_users, cluster, prune=False, revoke=(), preempted_grace_time=None):
    """The sacctmgr argument lists that make the database match spec, and what is unmanaged.
    The associations of the users in REVOKE that spec does not want are deleted even
    without PRUNE: people who left (people_former), whose access ends on the day."""
    where_cluster = [f"cluster={cluster}"]
    cmds = []
    want_qos = desired_qos(spec, preempted_grace_time)
    want_accounts = desired_accounts(spec)
    want_users = desired_users(spec, want_accounts, cur_accounts)

    undefined = {
        q
        for a in list(want_accounts.values())
        + [x for u in want_users.values() for x in u["associations"].values()]
        for q in (a["qos"] or []) + ([a["default_qos"]] if a["default_qos"] else [])
        if q not in want_qos and q not in cur_qos
    }
    undefined |= {p for q in want_qos.values() for p in q["preempt"] if p not in want_qos}
    if undefined:
        raise ValueError(f"QoS used but not defined: {', '.join(sorted(undefined))}")

    # QoS: create every new one first, so preempt lists can name each other.
    for name in sorted(want_qos):
        if name not in cur_qos:
            cmds.append(["add", "qos", name])
    for name in sorted(want_qos):
        sets = qos_changes(want_qos[name], cur_qos.get(name))
        if sets:
            cmds.append(["modify", "qos", "where", f"name={name}", "set", *sets])

    for name in ordered_accounts(want_accounts):
        want, have = want_accounts[name], cur_accounts.get(name)
        if name == ROOT:
            pass  # exists in every cluster; only its attributes below are converged
        elif have is None:
            cmds.append(["add", "account", name, f"parent={want['parent']}", *where_cluster])
        elif want["parent"] != have["parent"]:
            cmds.append(
                [
                    "modify",
                    "account",
                    "where",
                    f"name={name}",
                    *where_cluster,
                    "set",
                    f"parent={want['parent']}",
                ]
            )
        sets = assoc_sets(want, have, account_level=True)
        if sets:
            cmds.append(["modify", "account", "where", f"name={name}", *where_cluster, "set", *sets])

    for name in sorted(want_users):
        want, have = want_users[name], cur_users.get(name, {})
        for account in sorted(want["associations"]):
            if account not in have:
                cmds.append(["add", "user", name, f"account={account}", *where_cluster])
            sets = assoc_sets(want["associations"][account], have.get(account), account_level=False)
            if sets:
                cmds.append(
                    [
                        "modify",
                        "user",
                        "where",
                        f"name={name}",
                        f"account={account}",
                        *where_cluster,
                        "set",
                        *sets,
                    ]
                )
    # Resolved against the users' current default accounts in main(), once they are read.
    for name in sorted(want_users):
        if want_users[name]["default_account"]:
            cmds.append(("default", name, want_users[name]["default_account"]))

    unmanaged = {
        "qos": sorted(set(cur_qos) - set(want_qos) - BUILTIN_QOS),
        "accounts": sorted(set(cur_accounts) - set(want_accounts) - {ROOT}),
        "associations": sorted(
            f"{u}@{a}"
            for u, assocs in cur_users.items()
            for a in assocs
            if (u, a) != (ROOT, ROOT) and a not in want_users.get(u, {}).get("associations", {})
        ),
    }
    revoke = set(revoke)
    for item in unmanaged["associations"]:
        user, account = item.split("@")
        if prune or user in revoke:
            cmds.append(["delete", "user", "where", f"name={user}", f"account={account}", *where_cluster])
    unmanaged["associations"] = [i for i in unmanaged["associations"] if i.split("@")[0] not in revoke]
    if prune:
        # Children before parents: Slurm refuses to delete an account that still has some.
        doomed = set(unmanaged["accounts"])
        for name in [a for a in reversed(ordered_accounts(cur_accounts)) if a in doomed]:
            cmds.append(["delete", "account", "where", f"name={name}", *where_cluster])
        for name in unmanaged["qos"]:
            cmds.append(["delete", "qos", "where", f"name={name}"])
    return cmds, unmanaged


def priority_layout(spec, weights, flags):
    """QoS tier values and the most any job can add on top within a tier.

    Job priority adds weight x factor per term. With NO_NORMAL_QOS / NO_NORMAL_ASSOC the
    QoS and association factors are the raw priorities; otherwise they are normalised
    to the highest one (0..1). Fairshare and age factors are always 0..1.
    """
    qos = sorted({q["priority"] for q in desired_qos(spec).values()})
    w = {k: int(weights.get(k) or 0) for k in ("qos", "assoc", "fairshare", "age")}
    top_qos = max(qos) if qos and max(qos) else 1
    tiers = [p * w["qos"] if "NO_NORMAL_QOS" in flags else p / top_qos * w["qos"] for p in qos]
    accounts = desired_accounts(spec)
    assoc = [a["priority"] or 0 for a in accounts.values()]
    assoc += [opts.get("priority") or 0 for _, _, opts in members(spec)]
    top_assoc = max(assoc, default=0)
    assoc_max = top_assoc * w["assoc"] if "NO_NORMAL_ASSOC" in flags else (w["assoc"] if top_assoc else 0)
    return tiers, assoc_max + w["fairshare"] + w["age"]


def check_qos_tiers(spec, weights, flags):
    """An error when a QoS tier can be overtaken from the tier below, else None."""
    tiers, within = priority_layout(spec, weights, flags)
    gaps = [b - a for a, b in zip(tiers, tiers[1:])]
    if gaps and min(gaps) <= within:
        return (
            f"QoS tiers overlap: the smallest gap between tiers is {min(gaps):g}, but association "
            f"priority, fairshare and age can add up to {within:g} within a tier"
        )
    return None


# TRES slurmctld counts without AccountingStorageTRES naming them (slurm.conf(5): "By
# default Billing, CPU, Energy, Memory, Node, FS/Disk, Pages and VMem are tracked").
# The rest (gres/, license/, bb/, ...) counts only once named there.
DEFAULT_TRES = {"billing", "cpu", "energy", "mem", "node", "fs/disk", "pages", "vmem"}
LIMIT_KEYS = ("grp_tres", "max_tres_per_user")


def check_tres_limits(spec, tracked=None, totals=False):
    """The errors of the QoS limits in SPEC: with TRACKED (AccountingStorageTRES), a limit
    on a TRES slurmctld does not count; with TOTALS (require_gres_totals), a typed GRES
    limit without its GRES's total, or a total above the sum of the typed ones.

    A typed request counts into the untyped TRES as well, so a total limit holds every
    request; a typed limit holds only the requests that name the type (resource_limits:
    "if a user requests a generic gres, the type's limit will not be enforced")."""
    errors = []
    tracked = None if tracked is None else {t.strip().lower() for t in tracked if t.strip()}
    for name, q in sorted(desired_qos(spec).items()):
        for field in LIMIT_KEYS:
            limits = q[field]
            if tracked is not None:
                for key in sorted(limits):
                    if key.lower() not in DEFAULT_TRES | tracked:
                        errors.append(
                            f"qos {name}: {field} limits {key}, which AccountingStorageTRES does not "
                            "track: slurmctld counts none of it, so the limit holds nothing"
                        )
            if not totals:
                continue
            typed = {}
            for key, value in limits.items():
                if key.startswith("gres/") and ":" in key:
                    typed.setdefault(key.split(":", 1)[0], []).append(value)
            for gres, values in sorted(typed.items()):
                if gres not in limits:
                    errors.append(
                        f"qos {name}: {field} limits types of {gres} but not {gres} itself: a request "
                        f"naming no type counts against no typed limit; add {gres} (at most "
                        f"{sum(values)}, the sum of the typed ones)"
                    )
                elif limits[gres] > sum(values):
                    errors.append(
                        f"qos {name}: {field} {gres}={limits[gres]} is above the sum of its typed "
                        f"limits ({sum(values)}): requests naming no type could pass all of them"
                    )
    return errors


def still_running(cmd, output):
    """Whether sacctmgr refused to delete an association because jobs still run under
    it ("Job(s) active, cancel job(s) before remove"): a revoked user's jobs finish."""
    return cmd[:2] == ["delete", "user"] and "active" in output.lower() and "job" in output.lower()


# --- module ----------------------------------------------------------------------


def default_account(user, account, cluster):
    """The command that makes ACCOUNT the default of USER in CLUSTER alone: a database that
    holds another cluster (an old name of this one) refuses it for a person never in it there."""
    return [
        "modify",
        "user",
        "where",
        f"name={user}",
        f"cluster={cluster}",
        "set",
        f"defaultaccount={account}",
    ]


def main():
    module = AnsibleModule(
        argument_spec={
            "spec": {"type": "dict", "required": True},
            "cluster": {"type": "str", "required": True},
            "prune": {"type": "bool", "default": False},
            "revoke": {"type": "list", "elements": "str", "default": []},
            "sacctmgr": {"type": "str", "default": "sacctmgr"},
            "priority_weights": {"type": "dict", "default": {}},
            "priority_flags": {"type": "list", "elements": "str", "default": []},
            "preempted_grace_time": {"type": "int"},
            "accounting_storage_tres": {"type": "list", "elements": "str"},
        },
        supports_check_mode=True,
    )
    spec = module.params["spec"]
    if spec.get("require_qos_tiers"):
        error = check_qos_tiers(spec, module.params["priority_weights"], module.params["priority_flags"])
        if error:
            module.fail_json(msg=error)
    try:
        errors = check_tres_limits(
            spec, module.params["accounting_storage_tres"], bool(spec.get("require_gres_totals"))
        )
    except ValueError as exc:
        module.fail_json(msg=str(exc))
    if errors:
        module.fail_json(msg="; ".join(errors))
    sacctmgr, cluster = module.params["sacctmgr"], module.params["cluster"]

    def read(*args):
        rc, out, err = deepops_command.run(module, [sacctmgr, "-nP", *args])
        if rc != 0:
            module.fail_json(msg=f"sacctmgr {' '.join(args)} failed: {err.strip()}")
        return out

    where = [f"cluster={cluster}"]
    cur_qos = current_qos(read("show", "qos", f"format={QOS_FIELDS}"))
    cur_accounts, cur_users = current_assocs(
        # wopl: limits only where they are set, not propagated from parents; otherwise an
        # inherited max_submit_jobs or priority reads as the child's own and gets cleared.
        read("show", "assoc", *where, "wopl", f"format={ASSOC_FIELDS}"),
        read("show", "account", f"format={ACCOUNT_FIELDS}"),
    )
    default_accounts = {
        r["user"]: r["defaultaccount"]
        for r in rows(
            read("show", "user", "withassoc", "where", *where, "format=user,defaultaccount"),
            "user,defaultaccount",
        )
    }
    try:
        planned, unmanaged = plan(
            module.params["spec"],
            cur_qos,
            cur_accounts,
            cur_users,
            cluster,
            module.params["prune"],
            module.params["revoke"],
            module.params["preempted_grace_time"],
        )
    except ValueError as exc:
        module.fail_json(msg=str(exc))

    cmds = []
    for cmd in planned:
        if isinstance(cmd, tuple):  # ("default", user, account): only when it differs
            _, user, account = cmd
            if default_accounts.get(user) != account:
                cmds.append(default_account(user, account, cluster))
        else:
            cmds.append(cmd)

    lines = [shlex.join(["sacctmgr", "-i", *c]) for c in cmds]
    result = {"changed": bool(cmds), "commands": lines, "unmanaged": unmanaged}
    result["diff"] = deepops_diff.actions(lines) if cmds else {}
    if not module.check_mode:
        for cmd in cmds:
            rc, out, err = deepops_command.run(module, [sacctmgr, "-i", *cmd])
            if rc != 0 and "Nothing new added" not in (out + err) and "Nothing modified" not in (out + err):
                if still_running(cmd, out + err):  # the next run deletes it
                    module.warn(f"sacctmgr {' '.join(cmd)}: jobs still run under it; kept for now")
                    continue
                module.fail_json(msg=f"sacctmgr {' '.join(cmd)} failed: {(err or out).strip()}", **result)
    module.exit_json(**result)


if __name__ == "__main__":
    main()
