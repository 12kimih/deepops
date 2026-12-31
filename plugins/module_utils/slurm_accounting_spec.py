"""The accounting a spec declares, as Slurm resolves it: the one reading of a
slurm_accounting spec (roles/slurm library/slurm_accounting converges it; scripts/docs
site_facts states it to the users; scripts/deepops/slurm_snapshot drafts one; the
people roster's member options are checked with it), standard library only.

    FIELDS                                    every setting a spec states: its key,
                                              sacctmgr's name and column, its kind
    job_rules(spec)                           {qos: {kind of job: its longest time}}
    counted_gpus(spec)                        {qos: {GPU type: the license that counts it}}
    licenses(spec)                            the licenses the spec's own limits count by
    gpu_quotas(spec)                          {account: {qos: {GPU type: its GPUs at once}}}
    quotas_held_to(spec)                      the same for each account under one too
    desired_qos(spec, preempted_grace_time)   {qos: its settings}
    desired_accounts(spec)                    {account: its settings, parent root by default}
    desired_users(spec, accounts, current)    {user: {associations, default_account}}
    read(fields, row)                         sacctmgr -nP values -> the spec's values
    changes(fields, want, have)               the `set` arguments that make HAVE WANT
    draft(fields, values)                     values as read -> the spec's entries
    member_problems(options, where)           what is wrong with one member's options
    inherited(account, key, accounts, current) an account's value as Slurm resolves it
    submit_caps(spec)                         each association's cap on queued jobs
    limits_running(spec)                      whether anything caps what runs at once
    default_qos(spec)                         the QoS of a job nobody names one for
    default_qos_problems(spec)                who would submit with no QoS once `normal` goes
    user_name_problems(spec, preserve_case)   user names slurmdbd would merge or lower
"""

import math
import re
from typing import NamedTuple

# sizes, the one reading of a size (Slurm's form among the others): imported as Ansible's
# module packer names it, else loaded from its file beside this one (the filters, the
# docs and the bot's copy load this module by its file, with no package around it).
if __name__.startswith("ansible."):
    from ansible.module_utils import sizes
else:
    import importlib.util as _util
    from pathlib import Path as _Path

    _spec = _util.spec_from_file_location("deepops_sizes", _Path(__file__).resolve().with_name("sizes.py"))
    sizes = _util.module_from_spec(_spec)
    _spec.loader.exec_module(sizes)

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


def names(text):
    return sorted(filter(None, (text or "").split(",")))


def same_text(want, have):
    """Slurm stores QoS and account descriptions lowercased, and with each single quote
    made a backtick (26.05.6: "every member's gpu jobs" read back as "every member`s gpu
    jobs"), so compare them as stored."""
    return (want or "").casefold().replace("'", "`") == (have or "").casefold()


# --- the kinds of value ------------------------------------------------------------------
#
# sacctmgr(1) of the pinned release: every limit is cleared with -1 ("To clear an existing
# value, set a new value of -1"), a TRES limit one TRES at a time ("GrpTRES=cpu=-1"); a
# time limit is <min>, <min>:<sec>, <hr>:<min>:<sec>, <days>-<hr>:<min>:<sec> or
# <days>-<hr>, "recorded in minutes"; a memory TRES (mem, gres/gpumem, a burst buffer)
# is in MiB unless a K, M, G, T or P suffix says otherwise, and printed with the
# largest exact one (slurmdb_make_tres_string_from_simple). Preempt and QosLevel are
# cleared with an empty value ('').


def _whole(value):
    if isinstance(value, bool) or not isinstance(value, (int, str)) or not str(value).strip().isdigit():
        raise ValueError(f"{value!r} is not a whole number, 0 or more (leave the key out for none)")
    return int(value)


def _number(value):
    if isinstance(value, bool):
        raise ValueError(f"{value!r} is not a number")
    number = float(value)
    if number < 0 or math.isnan(number):
        raise ValueError(f"{value!r} is not a number, 0 or more (leave the key out for none)")
    return number


def _time(convert):
    def want(value):
        if isinstance(value, bool) or str(value).strip().startswith("-"):
            raise ValueError(f"{value!r} is not a Slurm time (MM, HH:MM:SS, D-HH:MM:SS)")
        try:
            return convert(value)
        except (TypeError, ValueError):
            raise ValueError(f"{value!r} is not a Slurm time (MM, HH:MM:SS, D-HH:MM:SS)") from None

    return want


def memory_tres(key):
    """Whether sacctmgr counts TRES KEY in MiB (and prints it with a unit)."""
    key = key.lower()
    return key in ("mem", "gres/gpumem") or key.startswith("bb/")


def _size(value):
    """A memory amount -> MiB, rounded up: a number of MiB, or one with a K, M, G, T, P or
    E suffix (sizes.FORMS slurm)."""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    try:
        if str(value).strip().lower() in sizes.NONE:
            raise ValueError
        return -(-sizes.parse(value, "slurm") // sizes.MiB)
    except ValueError:
        raise ValueError(
            f"{value!r} is not an amount of memory (MiB, or with a K, M, G, T or P suffix)"
        ) from None


def _size_text(mib):
    """MiB -> the largest exact unit, as sacctmgr prints it (32768 -> 32G)."""
    return sizes.text(mib * sizes.MiB, "MGTPE") if mib else "0M"


def _tres_value(key, value):
    return _size(value) if memory_tres(key) else _whole(value)


def tres(text):
    """'gres/gpu:a10=6,cpu=4,mem=32G' -> {'gres/gpu:a10': 6, 'cpu': 4, 'mem': 32768}.
    NONE is no limit (a count of INFINITE64); a value it cannot read is kept as text."""
    out = {}
    for item in filter(None, (text or "").split(",")):
        key, _, value = item.partition("=")
        if value.upper() == "NONE":
            continue
        try:
            out[key] = _tres_value(key, value)
        except ValueError:
            out[key] = value
    return out


def _tres_want(value):
    if not isinstance(value, dict):
        raise ValueError("a mapping of TRES -> limit ({gres/gpu: 8, cpu: 64, mem: 256G})")
    out = {}
    for key, limit in value.items():
        try:
            out[str(key)] = _tres_value(str(key), limit)
        except ValueError as e:
            raise ValueError(f"{key}: {e}") from None
    return out


def fmt_tres(want, have):
    """A TRES value that sets `want` and clears keys only `have` holds (-1 clears)."""
    want, have = want or {}, have or {}
    merged = {**{k: -1 for k in have if k not in want}, **want}
    return ",".join(f"{k}={v}" for k, v in sorted(merged.items()))


def _names_want(value):
    if isinstance(value, str) or not isinstance(value, (list, tuple)):
        raise ValueError("a list of names")
    return sorted(str(v) for v in value)


def _text_want(value):
    if isinstance(value, (dict, list)):
        raise ValueError("a text")
    return str(value)


def _shares_want(value):
    if str(value).lower() == "parent":
        return "parent"
    return _whole(value)


def _close(a, b):
    if a is None or b is None:
        return a is b
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-6)


class Kind:
    """How a field's value is read from sacctmgr, taken from a spec, given to `set`, and
    written back into a draft."""

    def __init__(self, name, read, want, arg, draft=lambda v: v, same=lambda a, b: a == b, tres=None):
        self.name, self.read, self.want, self.arg, self.draft, self.same = name, read, want, arg, draft, same
        # A TRES map ("max" a limit, "min" a minimum): its TRES must be ones slurmctld
        # counts (AccountingStorageTRES); a typed maximum needs its total (require_gres_totals).
        self.tres = tres

    def __repr__(self):
        return self.name


def _or_clear(fmt=str):
    return lambda want, _have: "-1" if want is None else fmt(want)


def _tres_draft(value):
    return {k: _size_text(v) if memory_tres(k) and isinstance(v, int) else v for k, v in value.items()}


COUNT = Kind("count", int, _whole, _or_clear())
TRES = Kind("TRES map", tres, _tres_want, fmt_tres, _tres_draft, tres="max")
MIN_TRES = Kind("TRES map (minimum)", tres, _tres_want, fmt_tres, _tres_draft, tres="min")
MINUTES = Kind("time (minutes)", minutes, _time(minutes), _or_clear(fmt_minutes), fmt_minutes)
TIME = Kind("time (seconds)", seconds, _time(seconds), _or_clear(fmt_seconds), fmt_seconds)
SECONDS = Kind("seconds", lambda t: seconds(t) or 0, _whole, _or_clear())
NUMBER = Kind("number", float, _number, _or_clear(), same=_close)
FLAGS = Kind(
    "flags",
    names,
    _names_want,
    lambda want, _have: ",".join(want) if want else "-1",
    list,
    lambda a, b: sorted(x.lower() for x in a or ()) == sorted(x.lower() for x in b or ()),
)
# An empty list and none are the same: no QoS (sacctmgr prints nothing for either).
NAMES = Kind(
    "names",
    names,
    _names_want,
    lambda want, _have: ",".join(want),
    list,
    lambda a, b: sorted(a or ()) == sorted(b or ()),
)
MODE = Kind("mode", lambda t: t.lower(), lambda v: _text_want(v).lower(), lambda want, _have: want)
NAME = Kind("name", str, _text_want, _or_clear())
TEXT = Kind("text", str, _text_want, lambda want, _have: want, same=same_text)
SHARES = Kind("shares", fairshare, _shares_want, _or_clear())


class Field(NamedTuple):
    key: str  # the spec's key
    name: str  # sacctmgr's option: in `modify ... set <name>=` and `show ... format=<name>`
    header: str  # the column `sacctmgr -P show` heads it with
    kind: Kind
    on: str  # QOS, ASSOC (an account's and a member's association) or ACCOUNT (its record)
    default: object = None  # what Slurm holds when it is not set (None: no limit)
    keep: bool = False  # left out of the spec: Slurm's value is left alone, not cleared
    needs: str = "limits"  # what slurm.conf must set for it to act (IDLE's key), "" for nothing


QOS, ASSOC, ACCOUNT = "qos", "association", "account"

# Every setting of a QoS, an association and an account the spec can state, as
# sacctmgr(1) of the pinned release names it (SPECIFICATIONS FOR QOS, GENERAL
# SPECIFICATIONS FOR ASSOCIATION BASED ENTITIES, SPECIFICATIONS FOR ACCOUNTS): the
# module reads, compares and sets each by this table, validates the spec by it,
# slurm_snapshot drafts and reports by it, and the docs list it
# (docs/slurm-cluster/accounting.md). A setting sacctmgr adds is one line here. A key
# is the option's long name in snake case (MaxTRESPU: MaxTRESPerUser, max_tres_per_user).
# sacctmgr takes an option name by prefix, first match first: each name below is one
# its option parser and its format parser both resolve to the option meant (MinPrioThresh:
# "MinPrioThreshold" is too long for the QoS parser's "MinPrioThresh").
FIELDS = (
    Field("priority", "Priority", "Priority", COUNT, QOS, 0, needs="qos_priority"),
    Field("preempt", "Preempt", "Preempt", NAMES, QOS, (), needs="preempt"),
    Field("preempt_mode", "PreemptMode", "PreemptMode", MODE, QOS, "cluster", needs="preempt"),
    Field("flags", "Flags", "Flags", FLAGS, QOS, (), needs=""),
    Field("grp_tres", "GrpTRES", "GrpTRES", TRES, QOS),
    Field("max_tres_per_user", "MaxTRESPU", "MaxTRESPU", TRES, QOS),
    Field("max_wall", "MaxWall", "MaxWall", MINUTES, QOS),
    Field("usage_factor", "UsageFactor", "UsageFactor", NUMBER, QOS, 1.0, needs=""),
    Field("grace_time", "GraceTime", "GraceTime", SECONDS, QOS, 0, needs="preempt"),
    Field("preempt_exempt_time", "PreemptExemptTime", "PreemptExemptTime", TIME, QOS, needs=""),
    Field("grp_jobs", "GrpJobs", "GrpJobs", COUNT, QOS),
    Field("grp_jobs_accrue", "GrpJobsAccrue", "GrpJobsAccrue", COUNT, QOS),
    Field("grp_submit_jobs", "GrpSubmitJobs", "GrpSubmit", COUNT, QOS),
    Field("grp_tres_mins", "GrpTRESMins", "GrpTRESMins", TRES, QOS),
    Field("grp_tres_run_mins", "GrpTRESRunMins", "GrpTRESRunMins", TRES, QOS),
    Field("grp_wall", "GrpWall", "GrpWall", MINUTES, QOS),
    Field("limit_factor", "LimitFactor", "LimitFactor", NUMBER, QOS),
    Field("max_jobs_accrue_per_account", "MaxJobsAccruePA", "MaxJobsAccruePA", COUNT, QOS),
    Field("max_jobs_accrue_per_user", "MaxJobsAccruePU", "MaxJobsAccruePU", COUNT, QOS),
    Field("max_jobs_per_account", "MaxJobsPA", "MaxJobsPA", COUNT, QOS),
    Field("max_jobs_per_user", "MaxJobsPU", "MaxJobsPU", COUNT, QOS),
    Field("max_submit_jobs_per_account", "MaxSubmitJobsPA", "MaxSubmitPA", COUNT, QOS),
    Field("max_submit_jobs_per_user", "MaxSubmitJobsPU", "MaxSubmitPU", COUNT, QOS),
    Field("max_tres_per_job", "MaxTRES", "MaxTRES", TRES, QOS),
    Field("max_tres_mins_per_job", "MaxTRESMins", "MaxTRESMins", TRES, QOS),
    Field("max_tres_per_account", "MaxTRESPA", "MaxTRESPA", TRES, QOS),
    Field("max_tres_per_node", "MaxTRESPerNode", "MaxTRESPerNode", TRES, QOS),
    Field("max_tres_run_mins_per_account", "MaxTRESRunMinsPA", "MaxTRESRunMinsPA", TRES, QOS),
    Field("max_tres_run_mins_per_user", "MaxTRESRunMinsPU", "MaxTRESRunMinsPU", TRES, QOS),
    Field("min_prio_threshold", "MinPrioThresh", "MinPrioThres", COUNT, QOS, needs=""),
    Field("min_tres_per_job", "MinTRES", "MinTRES", MIN_TRES, QOS),
    Field("usage_threshold", "UsageThreshold", "UsageThres", NUMBER, QOS, needs=""),
    Field("description", "Description", "Descr", TEXT, QOS, keep=True, needs=""),
    Field("fairshare", "Fairshare", "Share", SHARES, ASSOC, 1, needs="fairshare"),
    Field("priority", "Priority", "Priority", COUNT, ASSOC, needs="assoc_priority"),
    Field("qos", "QOS", "QOS", NAMES, ASSOC, keep=True, needs="qos"),
    Field("max_submit_jobs", "MaxSubmitJobs", "MaxSubmit", COUNT, ASSOC),
    Field("grp_jobs", "GrpJobs", "GrpJobs", COUNT, ASSOC),
    Field("grp_jobs_accrue", "GrpJobsAccrue", "GrpJobsAccrue", COUNT, ASSOC),
    Field("grp_submit_jobs", "GrpSubmitJobs", "GrpSubmit", COUNT, ASSOC),
    Field("grp_tres", "GrpTRES", "GrpTRES", TRES, ASSOC),
    Field("grp_tres_mins", "GrpTRESMins", "GrpTRESMins", TRES, ASSOC),
    Field("grp_tres_run_mins", "GrpTRESRunMins", "GrpTRESRunMins", TRES, ASSOC),
    Field("grp_wall", "GrpWall", "GrpWall", MINUTES, ASSOC),
    Field("max_jobs", "MaxJobs", "MaxJobs", COUNT, ASSOC),
    Field("max_jobs_accrue", "MaxJobsAccrue", "MaxJobsAccrue", COUNT, ASSOC),
    Field("max_tres_per_job", "MaxTRES", "MaxTRES", TRES, ASSOC),
    Field("max_tres_mins_per_job", "MaxTRESMins", "MaxTRESMins", TRES, ASSOC),
    Field("max_tres_per_node", "MaxTRESPerNode", "MaxTRESPerNode", TRES, ASSOC),
    Field("max_wall", "MaxWall", "MaxWall", MINUTES, ASSOC),
    Field("default_qos", "DefaultQOS", "Def QOS", NAME, ASSOC, keep=True, needs=""),
    Field("description", "Description", "Descr", TEXT, ACCOUNT, keep=True, needs=""),
    Field("organization", "Organization", "Org", TEXT, ACCOUNT, keep=True, needs=""),
)


# Why a setting whose Field.needs slurm.conf does not have does nothing (accounting.html
# "Limit Enforcement", qos.html "Configuration", priority_multifactor.html: the default
# weight of each factor is 0). slurm_accounting refuses a spec that sets one.
IDLE = {
    "limits": "AccountingStorageEnforce has no limits: slurmctld holds no job to any limit",
    "qos": "AccountingStorageEnforce has no qos: anybody may run in every QoS",
    "preempt": "PreemptType is not preempt/qos: no QoS preempts another",
    "qos_priority": "PriorityWeightQOS is 0: a job's QoS adds nothing to its priority",
    "assoc_priority": "PriorityWeightAssoc is 0: an association's priority adds nothing to a job's",
    "fairshare": "PriorityWeightFairshare is 0: shares add nothing to a job's priority",
}


# The settings of an association that, left out, are those of the nearest account above that
# the spec gives one (desired_accounts, desired_users).
INHERITED = ("qos", "default_qos")


def fields(on):
    return tuple(f for f in FIELDS if f.on == on)


def keys(*on):
    return {f.key for f in FIELDS if f.on in on}


# --- what Slurm has no setting for: a limit of one kind of job, or of one QoS in an account
#
# An account is a team and a QoS is a tier, the same for every team. Two limits then need
# more than sacctmgr has. A QoS holds jobs with GPUs and jobs without to one MaxWall, and an
# account's GrpTRES counts its jobs of every QoS, the preemptible ones too (acct_policy.c
# _adjust_limit_usage). So the spec says them in keys of its own, and here they become what
# Slurm counts: a license, which the submit policy (job_submit.lua) puts on the jobs meant
# and on no other, and a limit on it. Nobody else writes such a license or its limit.
#
#     qos.<name>.jobs: {cpu: {max_wall: 1-00:00:00, max_cpus_per_user: 128}, gpu: {...}}
#         the kinds of job the QoS takes and what holds each; without it, both alike
#     accounts.<name>.qos_gpus: {high: {<GPU type>: 8}}
#         the GPUs its jobs of that QoS (its sub-accounts' too) hold at once, by type
CPU, GPU = "cpu", "gpu"
JOB_KINDS = (CPU, GPU)
JOB_KEYS = {CPU: {"max_wall", "max_cpus_per_user"}, GPU: {"max_wall"}}
CPU_LICENSE = "cpu"  # one for each CPU a job without GPUs holds
# As many of each as no cluster has: the limits hold jobs back, never the licenses.
LICENSES_IN_ALL = 1000000
GPU_TYPE = re.compile(r"[a-z0-9][a-z0-9._-]*", re.IGNORECASE)


def gpu_license(qos, gpu_type):
    """The license each GPU of GPU_TYPE brings a job of QOS, where an account's are counted."""
    return f"{qos}_{gpu_type}"


def _job_limits(qos, q):
    """{kind: {max_wall: minutes or None, max_cpus_per_user: a count or None}} of the kinds of
    job the QoS takes, None where it says nothing of kinds."""
    given = q.get("jobs")
    if given is None:
        return None
    where = f"qos.{qos}.jobs"
    if not isinstance(given, dict) or not given or set(given) - set(JOB_KINDS):
        raise ValueError(
            f"{where}: a mapping of {' and '.join(JOB_KINDS)}, the kinds of job it takes ({DOC})"
        )
    out = {}
    for kind in JOB_KINDS:
        if kind not in given:
            continue
        limits = given[kind] or {}
        if not isinstance(limits, dict) or set(limits) - JOB_KEYS[kind]:
            raise ValueError(f"{where}.{kind}: a mapping of {', '.join(sorted(JOB_KEYS[kind]))} ({DOC})")
        wall, cpus = limits.get("max_wall"), limits.get("max_cpus_per_user")
        try:
            out[kind] = {
                "max_wall": None if wall is None else MINUTES.want(wall),
                "max_cpus_per_user": None if cpus is None else COUNT.want(cpus),
            }
        except ValueError as e:
            raise ValueError(f"{where}.{kind}: {e}") from None
    return out


def job_rules(spec):
    """{qos: {kind: {max_wall: its longest job in minutes, max_cpus_per_user}}}, None for no
    limit, of every QoS that says what kinds of job it takes (jobs): a kind left out may not run
    on it."""
    rules = {n: _job_limits(n, q or {}) for n, q in (spec.get("qos") or {}).items()}
    return {n: r for n, r in rules.items() if r is not None}


def _qos_as_slurm_has(name, q):
    """Q with its `jobs` as Slurm's own settings: the longest time any kind may have, and a
    limit on the license that counts the CPUs of jobs without GPUs."""
    kinds = _job_limits(name, q)
    out = {k: v for k, v in q.items() if k != "jobs"}
    if kinds is None:
        return out
    walls = [k["max_wall"] for k in kinds.values()]
    if "max_wall" in out:
        raise ValueError(
            f"qos.{name}: its longest time is each kind's (jobs) or its own (max_wall), not both"
        )
    if None not in walls:
        out["max_wall"] = fmt_minutes(max(walls))
    cpus = (kinds.get(CPU) or {}).get("max_cpus_per_user")
    if cpus is not None:
        limits, key = dict(out.get("max_tres_per_user") or {}), f"license/{CPU_LICENSE}"
        if key in limits:
            raise ValueError(f"qos.{name}.max_tres_per_user: {key} is jobs.cpu.max_cpus_per_user's")
        out["max_tres_per_user"] = {**limits, key: cpus}
    return out


def gpu_quotas(spec):
    """{account: {qos: {GPU type: the GPUs its jobs of that QoS hold at once}}} (qos_gpus)."""
    out, declared = {}, spec.get("qos") or {}
    for account, a in (spec.get("accounts") or {}).items():
        given = (a or {}).get("qos_gpus")
        if given is None:
            continue
        where = f"accounts.{account}.qos_gpus"
        if not isinstance(given, dict):
            raise ValueError(f"{where}: a mapping of QoS -> {{GPU type: GPUs}} ({DOC})")
        for qos, types in given.items():
            if qos not in declared:
                raise ValueError(f"{where}: {qos} is no QoS the file declares")
            if GPU not in (_job_limits(qos, declared[qos] or {}) or JOB_KINDS):
                raise ValueError(f"{where}: {qos} takes no job with GPUs (qos.{qos}.jobs)")
            if not isinstance(types, dict) or not all(GPU_TYPE.fullmatch(str(t)) for t in types):
                raise ValueError(f"{where}.{qos}: a mapping of GPU type -> GPUs")
            for gpu_type, count in types.items():
                try:
                    out.setdefault(account, {}).setdefault(qos, {})[str(gpu_type)] = COUNT.want(count)
                except ValueError as e:
                    raise ValueError(f"{where}.{qos}.{gpu_type}: {e}") from None
    return out


def quotas_held_to(spec):
    """{account: {qos: {GPU type: (GPUs at once, the account whose limit it is)}}}: gpu_quotas
    for the jobs of every account, which its own limits and those of each account over it hold;
    of two on one type, the smaller."""
    quotas, accounts, out = gpu_quotas(spec), spec.get("accounts") or {}, {}
    for account in accounts:
        holder, passed = account, set()
        while holder and holder not in passed:
            passed.add(holder)
            for qos, types in quotas.get(holder, {}).items():
                for gpu_type, count in types.items():
                    mine = out.setdefault(account, {}).setdefault(qos, {})
                    if gpu_type not in mine or count < mine[gpu_type][0]:
                        mine[gpu_type] = (count, holder)
            holder = (accounts.get(holder) or {}).get("parent")
    return out


def counted_gpus(spec):
    """{qos: {GPU type: the license each such GPU brings a job}} of every QoS whose GPUs an
    account is held to (qos_gpus)."""
    out = {}
    for tiers in gpu_quotas(spec).values():
        for qos, types in tiers.items():
            out.setdefault(qos, {}).update({t: gpu_license(qos, t) for t in types})
    return out


def counts_cpus(spec):
    """Whether a QoS of SPEC holds a person to a number of CPUs of jobs without GPUs."""
    limits = [_job_limits(n, q or {}) or {} for n, q in (spec.get("qos") or {}).items()]
    return any((k.get(CPU) or {}).get("max_cpus_per_user") is not None for k in limits)


def licenses(spec):
    """The licenses SPEC's own limits count by, which slurm.conf must declare (Licenses) and
    slurmctld track (AccountingStorageTRES)."""
    out = [CPU_LICENSE] if counts_cpus(spec) else []
    out += [name for types in counted_gpus(spec).values() for name in types.values()]
    if len(set(out)) != len(out):
        raise ValueError(f"two limits would count by one license: {', '.join(sorted(out))}")
    return out


def _account_as_slurm_has(name, a, quotas):
    """A with its `qos_gpus` as limits on the licenses that count those GPUs."""
    out = {k: v for k, v in a.items() if k != "qos_gpus"}
    counted = {
        f"license/{gpu_license(qos, t)}": n
        for qos, types in quotas.get(name, {}).items()
        for t, n in types.items()
    }
    if not counted:
        return out
    limits = dict(out.get("grp_tres") or {})
    if set(limits) & set(counted):
        raise ValueError(
            f"accounts.{name}.grp_tres: {', '.join(sorted(set(limits) & set(counted)))}: qos_gpus says it"
        )
    out["grp_tres"] = {**limits, **counted}
    return out


# Keys an entity takes besides its fields: an account's place and members, and in an
# account's members list, the member's name.
ACCOUNT_KEYS = keys(ASSOC, ACCOUNT) | {"parent", "members"}
MEMBER_KEYS = keys(ASSOC)
# The options C(defaults) may state for every account and for every association: all but
# QoS, which stay per account (members inherit them as Slurm does), and a description.
DEFAULTABLE = {
    "account": keys(ASSOC, ACCOUNT) - {"qos", "default_qos", "description"},
    "member": keys(ASSOC) - {"qos", "default_qos"},
}
DOC = "docs/slurm-cluster/accounting.md"


# The spec's own keys, and a user's under users.
TOP_KEYS = {"qos", "accounts", "defaults", "users", "require_qos_tiers", "require_gres_totals"}
USER_KEYS = {"accounts", "default_account"}

# The name of an account or a QoS, as sacctmgr keeps it as written (conformance/slurm.yml
# sacctmgr-entity-names): it lowers every name it is given (slurm_addto_char_list), splits
# one at a comma, turns a quote into a backtick, expands brackets as a host list, reads a
# word with "=" as an option and a bare Where or Set as its keyword; a QoS list entry
# with a leading + or - adds or removes. A name outside this is refused, never changed.
ENTITY_NAME = re.compile(r"[a-z0-9][a-z0-9._-]*")
ENTITY_KEYWORDS = ("where", "set")


def name_problem(name):
    """Why NAME cannot be an account's or a QoS's name, or "" when it can."""
    if not isinstance(name, str):
        return f"YAML read it as {type(name).__name__} ({name!r}), not a name: write it in quotes"
    if not ENTITY_NAME.fullmatch(name):
        return (
            "lowercase letters, digits, '.', '_' and '-', from a letter or digit (sacctmgr lowers a"
            " name, splits it at a comma and reads '=' as an option)"
        )
    if name in ENTITY_KEYWORDS:
        return f"sacctmgr reads {name} as its keyword"
    return ""


def _associations(spec):
    """(where, options) of every association SPEC states options for: an account's own, a
    member's in it, a user's in an account."""
    accounts, users = spec.get("accounts") or {}, spec.get("users") or {}
    for name, a in accounts.items():
        if isinstance(a, dict):
            yield f"accounts.{name}", a
            for m in a.get("members") or [] if isinstance(a.get("members"), list) else []:
                if isinstance(m, dict):
                    yield f"accounts.{name}.members", m
    for user, u in users.items() if isinstance(users, dict) else ():
        held = u.get("accounts") if isinstance(u, dict) else None
        for account, options in held.items() if isinstance(held, dict) else ():
            if isinstance(options, dict):
                yield f"users.{user}.accounts.{account}", options


def _references(spec):
    """(where, name) of every account and QoS name SPEC states: the QoS and accounts it
    declares, and each name it refers to (preempt, an association's qos and default_qos,
    parent, a user's accounts and default_account)."""
    qos, accounts = spec.get("qos") or {}, spec.get("accounts") or {}
    users = spec.get("users") or {}
    for kind, declared in (("qos", qos), ("accounts", accounts)):
        if not isinstance(declared, dict):
            raise ValueError(f"{kind}: a mapping of name -> its settings ({DOC})")
        for name in declared:
            yield kind, name

    def listed(where, value):
        if isinstance(value, (list, tuple)):
            for item in value:
                yield where, item
        elif value is not None:
            yield where, value

    for name, q in qos.items():
        if isinstance(q, dict):
            yield from listed(f"qos.{name}.preempt", preempts(qos, name))
    for where, options in _associations(spec):
        yield from listed(f"{where}.qos", options.get("qos"))
        yield from listed(f"{where}.default_qos", options.get("default_qos"))
    for name, a in accounts.items():
        if isinstance(a, dict):
            yield from listed(f"accounts.{name}.parent", a.get("parent"))
    for user, u in users.items() if isinstance(users, dict) else ():
        if isinstance(u, dict):
            yield from listed(f"users.{user}.default_account", u.get("default_account"))
            for account in u.get("accounts") if isinstance(u.get("accounts"), dict) else ():
                yield f"users.{user}.accounts", account


def check_top(spec):
    """A ValueError for a key the spec's top level, defaults or users do not take, and
    for an account or QoS name sacctmgr would not keep as written (name_problem)."""
    if not isinstance(spec, dict):
        raise ValueError(f"the spec: a mapping of qos, accounts, users and defaults ({DOC})")
    for where, given, allowed in (
        ("the spec", spec, TOP_KEYS),
        ("defaults", spec.get("defaults") or {}, set(DEFAULTABLE)),
        *((f"users.{u}", v or {}, USER_KEYS) for u, v in (spec.get("users") or {}).items()),
    ):
        unknown = sorted(set(given) - allowed, key=str)
        if unknown:
            raise ValueError(f"{where}: unknown key {', '.join(map(str, unknown))} (the keys: {DOC})")
    for where, name in _references(spec):
        why = name_problem(name)
        if why:
            raise ValueError(f"{where}: {name!r} is not an account or QoS name: {why}")


def _default(f):
    return list(f.default) if isinstance(f.default, tuple) else f.default


def read(entity_fields, row):
    """{key: value} of one sacctmgr -nP row (keyed by each field's name): Slurm's
    default where the column is empty."""
    out = {}
    for f in entity_fields:
        text = row.get(f.name)
        out[f.key] = _default(f) if text in (None, "") else f.kind.read(text)
    return out


def values(entity_fields, given, where, allowed):
    """{key: value} of GIVEN (one entity of the spec): Slurm's default where it sets none.
    A key not in ALLOWED or a value of the wrong kind is a ValueError naming WHERE."""
    unknown = sorted(set(given) - set(allowed), key=str)
    if unknown:
        raise ValueError(f"{where}: unknown key {', '.join(map(str, unknown))} (the keys: {DOC})")
    out = {}
    for f in entity_fields:
        value = given.get(f.key)
        try:
            out[f.key] = _default(f) if value is None else f.kind.want(value)
        except (TypeError, ValueError) as e:
            raise ValueError(f"{where}.{f.key}: {e}") from None
    return out


def changes(entity_fields, want, have):
    """The `set` arguments (key=value) that make HAVE (None: a new entity, which holds
    Slurm's defaults) WANT: a limit the spec no longer sets is cleared."""
    out = []
    for f in entity_fields:
        w = want[f.key]
        if f.keep and w is None:
            continue
        h = have.get(f.key, _default(f)) if have else _default(f)
        if not f.kind.same(w, h):
            out.append(f"{f.name.lower()}={f.kind.arg(w, h)}")
    return out


def draft(entity_fields, current, skip=()):
    """The spec's entries for CURRENT (values as read): each that differs from Slurm's
    default, in the spec's form."""
    out = {}
    for f in entity_fields:
        value = current.get(f.key)
        if f.key in skip or value is None or value in ("", [], {}) or f.kind.same(value, _default(f)):
            continue
        out[f.key] = f.kind.draft(value)
    return out


def member_problems(options, where):
    """What is wrong with one member's association options (an account's members entry,
    users.<name>.accounts.<account>, a person's accounts.<account> in people.yml)."""
    if options is None:
        return []
    if not isinstance(options, dict):
        return [f"{where}: a mapping of association options ({DOC})"]
    try:
        values(fields(ASSOC), options, where, MEMBER_KEYS)
    except ValueError as e:
        return [str(e)]
    return []


# What a QoS's preempt says for every other QoS declared: the emergency tier's, which a QoS
# added later is then below without anyone remembering its list.
EVERY_OTHER = "all"


def held_qos(spec):
    """The QoS an association of SPEC may use, and BUILTIN_QOS where root has no default: what
    a job may run on. A partition's own (its QOS=, a limit its jobs are held to) is none."""
    out = set() if ((spec.get("accounts") or {}).get(ROOT) or {}).get("default_qos") else {BUILTIN_QOS}
    for _, options in _associations(spec):
        given = options.get("qos")
        out |= set(given if isinstance(given, (list, tuple)) else [given]) | {options.get("default_qos")}
    return out - {None}


def preempts(declared, name, held=None):
    """The QoS that NAME of DECLARED preempts: its list, or for EVERY_OTHER each other one of
    HELD (held_qos(); without it, every other one declared)."""
    given = (declared.get(name) or {}).get("preempt")
    if given != EVERY_OTHER:
        return given
    return [q for q in declared if q != name and (not held or q in held)]


def desired_qos(spec, preempted_grace_time=None):
    """The declared QoS. A QoS another one preempts and that sets no grace_time takes
    preempted_grace_time (slurm.conf's KillWait, one value for every way a job is made
    to stop) when it is given."""
    declared = spec.get("qos") or {}
    held = held_qos(spec)
    declared = {
        n: {**_qos_as_slurm_has(n, q or {}), "preempt": preempts(declared, n, held)}
        for n, q in declared.items()
    }
    preempted = {p for q in declared.values() for p in ((q or {}).get("preempt") or [])}
    out = {}
    for name, q in declared.items():
        q = q or {}
        out[name] = values(fields(QOS), q, f"qos.{name}", keys(QOS))
        if q.get("grace_time") is None:
            given = name in preempted and preempted_grace_time is not None
            out[name]["grace_time"] = int(preempted_grace_time) if given else 0
    return out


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
    base, quotas = defaults(spec, "account"), gpu_quotas(spec)
    for name, a in (spec.get("accounts") or {}).items():
        a = _account_as_slurm_has(name, (a or {}) if name == ROOT else {**base, **(a or {})}, quotas)
        out[name] = {
            "parent": None if name == ROOT else a.get("parent", ROOT),
            **values(fields(ASSOC) + fields(ACCOUNT), a, f"accounts.{name}", ACCOUNT_KEYS),
        }
    # An account without its own QoS or default QoS has the nearest one's above it that the
    # spec gives one, as a member has its account's (desired_users): a list it was given
    # before and the spec no longer states does not stay. None above it: left as it is.
    resolved = {name: {key: inherited(name, key, out, {}) for key in INHERITED} for name in out}
    for name, own in resolved.items():
        out[name].update(own)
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


class Member(NamedTuple):
    """One association a spec declares: its user, account, options (the member defaults
    merged under its own) and where in the spec it is written (for messages)."""

    user: object  # a str, unless YAML read an unquoted name as something else
    account: str
    options: dict
    where: str


def members(spec):
    """A Member for every association the spec declares.

    From an account's members (a name or a dict) and from users.<name>.accounts.
    """
    base = defaults(spec, "member")
    for account, a in (spec.get("accounts") or {}).items():
        for m in (a or {}).get("members") or []:
            opts = dict(m) if isinstance(m, dict) else {"user": m}
            user = opts.pop("user")
            yield Member(user, account, {**base, **opts}, f"accounts.{account}.members.{user}")
    declared = spec.get("accounts") or {}
    for user, u in (spec.get("users") or {}).items():
        for account, opts in ((u or {}).get("accounts") or {}).items():
            if account not in declared:
                raise ValueError(f"users.{user}.accounts: account {account} is not declared")
            yield Member(user, account, {**base, **(opts or {})}, f"users.{user}.accounts.{account}")


def desired_users(spec, accounts, current_accounts):
    out = {}
    for user, account, opts, where in members(spec):
        assocs = out.setdefault(user, {"associations": {}})["associations"]
        if account in assocs:
            raise ValueError(f"{user} is listed twice in {account}")
        assoc = values(fields(ASSOC), opts, where, MEMBER_KEYS)
        # A member without its own QoS or default QoS has its account's, as Slurm resolves
        # them, declared: the module then sets what Slurm would show.
        if assoc["qos"] is None:
            assoc["qos"] = inherited(account, "qos", accounts, current_accounts) or []
        if assoc["default_qos"] is None:
            assoc["default_qos"] = inherited(account, "default_qos", accounts, current_accounts)
        assocs[account] = assoc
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


# The limits on what runs at once, of one person or shared with others (the rest cap one
# job, the queue or a sum over time): sacctmgr(1), the same words for a QoS and an account.
RUNNING_LIMITS = (
    "grp_jobs", "grp_tres", "max_jobs", "max_jobs_per_account", "max_jobs_per_user",
    "max_tres_per_account", "max_tres_per_user",
)  # fmt: skip


def limits_running(spec):
    """Whether a QoS, or an account or member but root's, caps the jobs or the resources
    held at once (RUNNING_LIMITS): without one a next job waits for free nodes alone."""
    accounts = desired_accounts(spec)
    rows = list(desired_qos(spec).values()) + [a for name, a in accounts.items() if name != ROOT]
    for user in desired_users(spec, accounts, {}).values():
        rows += [a for name, a in user["associations"].items() if name != ROOT]
    rows.append(defaults(spec, "member"))
    return any(row.get(key) not in (None, {}) for row in rows for key in RUNNING_LIMITS)


# The QoS slurmdbd makes at every start, and gives a new cluster's root, unless its
# DefaultQOS names another (accounting_storage_mysql.c _as_mysql_acct_check_tables, 26.05.6
# and 26.11.1). It is also what a job falls to that nothing else gives a QoS.
BUILTIN_QOS = "normal"


def default_qos(spec):
    """The QoS SPEC gives a job that names none and whose association has no default: that of
    the root account, as slurmctld takes it (assoc_mgr_get_default_qos_info). None where the
    spec leaves it to BUILTIN_QOS."""
    return (desired_accounts(spec).get(ROOT) or {}).get("default_qos")


def default_qos_problems(spec):
    """Why a job that names no QoS would be refused where SPEC does not declare BUILTIN_QOS,
    one message each: slurmctld takes the association's default QoS, its own or the nearest
    account's above it, up to root's, and refuses one the association may not use."""
    declared, accounts = desired_qos(spec), desired_accounts(spec)
    if not declared or BUILTIN_QOS in declared:
        return []
    if default_qos(spec) is None:
        return [
            f"the spec does not declare the QoS {BUILTIN_QOS}, Slurm's own, so accounts.root has to say what"
            f" root's jobs and a job without a QoS run on: root: {{qos: [...], default_qos: ...}} ({DOC})"
        ]
    problems = []
    named = [(f"account {n}", a, n) for n, a in accounts.items()]
    named += [
        (f"{user}@{account}", a, account)
        for user, u in desired_users(spec, accounts, {}).items()
        for account, a in u["associations"].items()
    ]
    for who, a, account in named:
        held = a["qos"] or inherited(account, "qos", accounts, {}) or []
        taken = a["default_qos"] or inherited(account, "default_qos", accounts, {})
        if taken not in held:
            problems.append(
                f"{who}: a job without a QoS would run on {taken}, which it may not use"
                f" (its QoS: {', '.join(held) or 'none'})"
            )
    return problems


def user_name_problems(spec, preserve_case):
    """Why the spec's user names cannot be Slurm users as they are, one message each.
    slurmdbd stores a user name in lower case unless its Parameters has PreserveCaseUser
    (sacctmgr(1) "user", slurmdbd.conf(5)): lowered, Ab names no login, its association
    gets no UID and its person's jobs are refused. Two names equal but for case are one
    user there either way."""
    problems, seen = [], {}
    for user in (m.user for m in members(spec)):
        if not isinstance(user, str):  # an unquoted no or 1e3 in the file: YAML's, not a name
            problems.append(f"{user!r} is not a user name: YAML read it as {type(user).__name__}; quote it")
            continue
        first = seen.setdefault(user.lower(), user)
        if first != user:
            problems.append(f"{first} and {user} differ only in case: one user in Slurm's accounting")
        elif not preserve_case and user != user.lower():
            problems.append(
                f"{user}: slurmdbd stores user names in lower case, and {user.lower()} is no login;"
                " set Parameters=PreserveCaseUser in slurmdbd.conf (slurm_dbd_conf)"
            )
    return list(dict.fromkeys(problems))
