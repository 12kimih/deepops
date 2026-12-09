"""The accounting a spec declares, as Slurm resolves it: the one reading of a
slurm_accounting spec (roles/slurm library/slurm_accounting converges it; scripts/docs
site_facts states it to the users), standard library only.

    desired_qos(spec, preempted_grace_time)   {qos: its settings}
    desired_accounts(spec)                    {account: its settings, parent root by default}
    desired_users(spec, accounts, current)    {user: {associations, default_account}}
    inherited(account, key, accounts, current) an account's value as Slurm resolves it
    submit_caps(spec)                         each association's cap on queued jobs
"""

# Slurm's top account: it can be declared to set its attributes and members, but it is
# never created, deleted or re-parented.
ROOT = "root"


def seconds(value):
    """Slurm time -> seconds, or None for none. Slurm's forms: MM, MM:SS, HH:MM:SS, and
    with days D-HH, D-HH:MM, D-HH:MM:SS (after a day count the first field is hours)."""
    if value in (None, "", "UNLIMITED", "INFINITE", -1):
        return None
    value = str(value)
    days, _, rest = value.rpartition("-") if "-" in value else ("0", "", value)
    parts = [int(p) for p in rest.split(":")]
    if days != "0" or "-" in value:
        h, m, s = (parts + [0, 0])[:3]
    elif len(parts) == 1:
        h, m, s = 0, parts[0], 0
    elif len(parts) == 2:
        h, m, s = 0, parts[0], parts[1]
    else:
        h, m, s = parts
    return int(days or 0) * 86400 + h * 3600 + m * 60 + s


def minutes(value):
    """Slurm time -> minutes, or None for no limit. Seconds round up, as a limit is never
    shortened."""
    total = seconds(value)
    return None if total is None else -(-total // 60)


def fairshare(value):
    if value in (None, ""):
        return None
    return "parent" if str(value).lower() == "parent" else int(value)


def priority(value):
    return None if value in (None, "", -1) else int(value)


def desired_qos(spec, preempted_grace_time=None):
    """The declared QoS. A QoS another one preempts and that sets no grace_time takes
    preempted_grace_time (slurm.conf's KillWait, one value for every way a job is made
    to stop) when it is given."""
    declared = spec.get("qos") or {}
    preempted = {p for q in declared.values() for p in ((q or {}).get("preempt") or [])}
    out = {}
    for name, q in declared.items():
        q = q or {}
        grace = q.get("grace_time")
        if grace is None:
            grace = preempted_grace_time if name in preempted and preempted_grace_time is not None else 0
        out[name] = {
            "priority": int(q.get("priority", 0)),
            "preempt": sorted(q.get("preempt") or []),
            "preempt_mode": str(q.get("preempt_mode", "cluster")).lower(),
            "flags": sorted(q.get("flags") or []),
            "grp_tres": {k: int(v) for k, v in (q.get("grp_tres") or {}).items()},
            "max_tres_per_user": {k: int(v) for k, v in (q.get("max_tres_per_user") or {}).items()},
            "max_wall": minutes(q.get("max_wall")),
            "usage_factor": float(q.get("usage_factor", 1)),
            "grace_time": int(grace),
            "preempt_exempt_time": seconds(q.get("preempt_exempt_time")),
            "description": q.get("description"),
        }
    return out


# The options C(defaults) may state for every account and for every association.
DEFAULTABLE = {
    "account": {"fairshare", "priority", "max_submit_jobs", "organization"},
    "member": {"fairshare", "priority", "max_submit_jobs"},
}


def defaults(spec, kind):
    """spec.defaults.<kind>, checked against what may be defaulted."""
    given = dict(((spec.get("defaults") or {}).get(kind)) or {})
    unknown = sorted(set(given) - DEFAULTABLE[kind])
    if unknown:
        raise ValueError(
            f"defaults.{kind}: {', '.join(unknown)} cannot be defaulted ({', '.join(sorted(DEFAULTABLE[kind]))} can)"
        )
    return given


def desired_accounts(spec):
    out = {}
    base = defaults(spec, "account")
    for name, a in (spec.get("accounts") or {}).items():
        a = (a or {}) if name == ROOT else {**base, **(a or {})}
        out[name] = {
            "parent": None if name == ROOT else a.get("parent", ROOT),
            "fairshare": fairshare(a.get("fairshare", 1)),
            "priority": priority(a.get("priority")),
            "qos": sorted(a["qos"]) if "qos" in a else None,
            "default_qos": a.get("default_qos"),
            "max_submit_jobs": priority(a.get("max_submit_jobs")),
            "description": a.get("description"),
            "organization": a.get("organization"),
        }
    return out


def inherited(account, key, accounts, current_accounts):
    """An account's value of key as Slurm resolves it: its own, else its parent's."""
    seen = set()
    while account and account not in seen:
        seen.add(account)
        a = accounts.get(account)
        if a is None:
            return (current_accounts.get(account) or {}).get(key)
        if a[key] is not None:
            return a[key]
        account = a["parent"]
    return None


def members(spec):
    """(user, account, options) for every association the spec declares.

    From an account's members (a name or a dict) and from users.<name>.accounts.
    """
    base = defaults(spec, "member")
    for account, a in (spec.get("accounts") or {}).items():
        for m in (a or {}).get("members") or []:
            opts = {"user": m} if isinstance(m, str) else dict(m)
            yield opts.pop("user"), account, {**base, **opts}
    declared = spec.get("accounts") or {}
    for user, u in (spec.get("users") or {}).items():
        for account, opts in ((u or {}).get("accounts") or {}).items():
            if account not in declared:
                raise ValueError(f"users.{user}.accounts: account {account} is not declared")
            yield user, account, {**base, **(opts or {})}


def desired_users(spec, accounts, current_accounts):
    out = {}
    for user, account, opts in members(spec):
        assocs = out.setdefault(user, {"associations": {}})["associations"]
        if account in assocs:
            raise ValueError(f"{user} is listed twice in {account}")
        assocs[account] = {
            "fairshare": fairshare(opts.get("fairshare", 1)),
            "priority": priority(opts.get("priority")),
            "qos": sorted(opts["qos"])
            if "qos" in opts
            else inherited(account, "qos", accounts, current_accounts) or [],
            "default_qos": opts.get("default_qos")
            or inherited(account, "default_qos", accounts, current_accounts),
            "max_submit_jobs": priority(opts.get("max_submit_jobs")),
        }
    overrides = spec.get("users") or {}
    for user in set(overrides) - set(out):
        raise ValueError(f"users.{user} is not a member of any account")
    for user, u in out.items():
        default = (overrides.get(user) or {}).get("default_account")
        if default is None and len(u["associations"]) > 1:
            raise ValueError(
                f"{user} is in {', '.join(sorted(u['associations']))}: set users.{user}.default_account"
            )
        if default is not None and default not in u["associations"]:
            raise ValueError(f"users.{user}.default_account {default} is not one of its accounts")
        u["default_account"] = default or next(iter(u["associations"]))
    return out


def submit_caps(spec):
    """{(account, user or None): the cap on queued and running jobs (None: none)} as Slurm
    applies MaxSubmitJobs: a member's own, else its account's or the nearest parent's.
    The entry with user None is what a member the spec does not list gets there (the
    roster's people, added at deploy time), defaults.member's cap over the account's."""
    accounts = desired_accounts(spec)
    member = priority(defaults(spec, "member").get("max_submit_jobs"))
    out = {}
    for name in accounts:
        if name != ROOT:
            out[(name, None)] = (
                member if member is not None else inherited(name, "max_submit_jobs", accounts, {})
            )
    for user, u in desired_users(spec, accounts, {}).items():
        for account, a in u["associations"].items():
            own = a["max_submit_jobs"]
            out[(account, user)] = (
                own if own is not None else inherited(account, "max_submit_jobs", accounts, {})
            )
    return out
