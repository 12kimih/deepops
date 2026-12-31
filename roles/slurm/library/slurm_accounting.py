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
    I(prune) is true, but for three kinds that go whatever I(prune) says, so a person
    or a team taken out leaves nothing: an association of a user the spec states (in
    I(spec) or I(revoke)) that the spec does not list, an account the spec does not
    list that is left with no association below it, and a user or account record
    that holds no association on any cluster.
options:
  spec:
    description:
      - "Every QoS, association and account setting sacctmgr(1) has is a key of the
        spec: the table FIELDS in module_utils/slurm_accounting_spec.py, listed with
        sacctmgr's name, unit and default in docs/slurm-cluster/accounting.md. A key the
        table does not hold, or a value of the wrong kind, fails the run. A limit left
        out of the spec is cleared (sacctmgr's -1). A description or an organization left
        out is left as it is. An account's QoS or default QoS left out is the nearest
        account's above it that the spec gives one, and left as it is where none has one."
      - "C(qos): name -> its settings (priority, preempt, preempt_mode, flags, grp_tres,
        max_tres_per_job, max_tres_per_user, max_submit_jobs_per_user, min_tres_per_job,
        max_wall, grace_time, description, ...). C(grace_time) is in seconds; times are
        Slurm times; a TRES map is TRES -> count ({gres/gpu: 8, mem: 256G})."
      - "C(accounts): name -> {parent, members, and the association and account
        settings: fairshare, priority, qos, default_qos, max_jobs, max_submit_jobs,
        grp_tres, ..., description, organization}. C(fairshare) takes an integer or
        C(parent). C(members) lists user names, or {user, and association settings} for
        a member that differs from the account; a member without C(qos) or
        C(default_qos) inherits the account's, as Slurm does."
      - "C(defaults): {account: {...}, member: {...}}, a policy stated once: each account
        but root (whose shares Slurm never uses) takes C(account)'s settings unless it
        sets its own, and each association C(member)'s. Any association setting may be
        defaulted (and organization for accounts) but QoS, which stay per account:
        members inherit them as Slurm does."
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
    description:
      - "Delete QoS, accounts and associations that I(spec) does not list. The QoS are the
        whole database's: one goes last, and only once nothing of any cluster that runs has
        it: no association, no partition (its own QoS, which no association holds and no job
        names) and no job that waits or runs; until then it is kept, and why is said
        (C(kept)). Jobs that ended keep its name in sacct. I(spec) has to say what a
        job without a QoS runs on then: the root account's C(default_qos), where it does not
        declare C(normal), Slurm's own."
    type: bool
    default: false
  removal_limit:
    description:
      - The share of this cluster's associations and accounts one run may remove (and
        always at least five): a plan that removes more fails before it runs anything,
        in check mode too. A spec that lost its users asks for exactly that.
    type: float
    default: 0.25
  new_qos_only:
    description:
      - Only create the QoS of I(spec) that the database lacks, with Slurm's defaults,
        and change nothing else. slurmctld refuses to start on a slurm.conf whose
        partitions name a QoS the database does not hold (AllowQOS, QOS), so the role
        runs this before it restarts slurmctld on a new configuration, and the whole
        converge after. Additions only: a restart that fails and puts the previous
        configuration back finds every QoS and association it used as they were.
    type: bool
    default: false
  priority_weights:
    description:
      - "PriorityWeight* values from slurm.conf: {qos, assoc, fairshare, age}. With
        C(require_qos_tiers: true) in I(spec), the module fails when association
        priority, fairshare and age could lift a job past the next QoS tier."
    type: dict
  clusters:
    description:
      - The names of the clusters the site has. Any other the database holds is reported
        (C(unmanaged)), and its associations keep no QoS alive while no controller of it is
        registered. Unset, no cluster is judged.
    type: list
    elements: str
  retired_clusters:
    description:
      - "Clusters to delete from the database, with their associations: names of old ones
        (a cluster renamed). Refused for one of I(clusters) or one whose controller is
        registered. The jobs it ran stay in the database (C(sacct -M name))."
    type: list
    elements: str
    default: []
  conf_qos:
    description:
      - The QoS slurm.conf names (its partitions' QOS, AllowQos and DenyQos). One that
        I(spec) does not declare fails the run, since slurmctld does not start on a
        QoS the database lacks.
    type: list
    elements: str
    default: []
  revoke:
    description:
      - Users whose associations here all go, those I(spec) does not list: people who
        left or are past their end (the people_former filter).
    type: list
    elements: str
    default: []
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
      - AccountingStorageTRES from slurm.conf. When given, a TRES limit (of a QoS, an
        account or a member) on a GRES, license or burst buffer it does not track fails
        the run (slurmctld counts no such TRES, so the limit would hold nothing). With
        C(require_gres_totals: true) in I(spec), a TRES maximum on a typed GRES
        (gres/gpu:<type>) must come with one on the GRES in all (gres/gpu), at most the
        sum of its typed limits.
    type: list
    elements: str
  enforce:
    description:
      - AccountingStorageEnforce from slurm.conf. When given, a setting I(spec) makes that
        slurm.conf leaves without effect fails the run (a limit without C(limits), an
        association's QoS without C(qos), a QoS that preempts without
        PreemptType=preempt/qos, a priority or a share whose PriorityWeight is 0).
    type: list
    elements: str
  preempt_type:
    description: PreemptType from slurm.conf, for I(enforce)'s check.
    type: str
    default: ""
  preserve_case_user:
    description:
      - Whether slurmdbd.conf's Parameters has PreserveCaseUser. Without it slurmdbd stores
        user names in lower case, so a user name with an upper case letter fails the run
        (lowered, it names no login). Two names equal but for case always do.
    type: bool
    default: false
  sacctmgr:
    description: Path of the sacctmgr binary.
    type: str
    default: sacctmgr
"""

import re
import shlex
import traceback
from pathlib import Path
from typing import NamedTuple

from ansible.module_utils import deepops_command, deepops_diff
from ansible.module_utils import slurm_accounting_spec as acct_spec
from ansible.module_utils.slurm_accounting_spec import (
    ACCOUNT,
    ASSOC,
    QOS,
    ROOT,
    default_qos_problems,
    desired_accounts,
    desired_qos,
    desired_users,
    fields,
    members,
    user_name_problems,
)
from ansible.module_utils.basic import AnsibleModule

# What is read, in the order sacctmgr -nP prints it: every field of the table
# (slurm_accounting_spec.FIELDS), by the name `set` takes too.
QOS_FIELDS = ",".join(["name"] + [f.name for f in fields(QOS)])
ASSOC_FIELDS = ",".join(["account", "user", "parentname"] + [f.name for f in fields(ASSOC)])
ACCOUNT_FIELDS = ",".join(["account"] + [f.name for f in fields(ACCOUNT)])
EVERYWHERE_FIELDS = "cluster,account,user,qos,defaultqos"
# The states of a job that is not over (squeue --states).
UNFINISHED = "PENDING,RUNNING,SUSPENDED,COMPLETING,CONFIGURING,REQUEUED"


# --- parsing sacctmgr -nP output -------------------------------------------------


def rows(text, columns):
    names = columns.split(",")
    return [dict(zip(names, line.split("|"))) for line in text.splitlines() if line.strip()]


def current_qos(text):
    return {r["name"]: acct_spec.read(fields(QOS), r) for r in rows(text, QOS_FIELDS)}


def current_assocs(assoc_text, account_text):
    info = {r["account"]: r for r in rows(account_text, ACCOUNT_FIELDS)}
    accounts, users = {}, {}
    for r in rows(assoc_text, ASSOC_FIELDS):
        entry = acct_spec.read(fields(ASSOC), r)
        if r["user"]:
            users.setdefault(r["user"], {})[r["account"]] = entry
        else:
            accounts[r["account"]] = {
                **entry,
                "parent": r["parentname"] or None,
                **acct_spec.read(fields(ACCOUNT), info.get(r["account"], {})),
            }
    return accounts, users


# --- planning ----------------------------------------------------------------------


def qos_changes(want, have):
    return acct_spec.changes(fields(QOS), want, have)


def assoc_sets(want, have, account_level):
    return acct_spec.changes(fields(ASSOC) + (fields(ACCOUNT) if account_level else ()), want, have)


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


class DefaultAccount(NamedTuple):
    """A step of plan(): USER's default account is to be ACCOUNT. Which command it takes,
    if any, depends on the default the user has now (commands)."""

    user: str
    account: str


def plan(spec, cur_qos, cur_accounts, cur_users, cluster, prune=False, revoke=(), preempted_grace_time=None,
         elsewhere=None, orphans=None, removal_limit=None):  # fmt: skip
    """The sacctmgr argument lists that make the database match spec, and what is unmanaged.
    The associations of the users in REVOKE that spec does not want are deleted even
    without PRUNE: people who left (people_former), whose access ends on the day; so are
    those spec does not list of a user it lists, an unlisted account left with nothing
    below it, and the records of ORPHANS (assoc_scope: none of their own anywhere). An
    account goes with its record unless ELSEWHERE (assoc_scope) says it has associations
    on another cluster; without ELSEWHERE, on this cluster alone. A default account is a
    DefaultAccount, resolved by commands() once the users' current defaults are read.
    With REMOVAL_LIMIT (a share), a plan that deletes more associations and accounts than
    check_removals allows is refused."""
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
    # root's own association, which every cluster has though no spec need list it: the root
    # account's QoS and default, before the account takes them (Slurm refuses an account a
    # default that an association below it with a QoS list of its own may not use).
    own, of_root = cur_users.get(ROOT, {}).get(ROOT), want_accounts.get(ROOT)
    if own and of_root and ROOT not in want_users.get(ROOT, {}).get("associations", {}):
        want = {**own, **{k: of_root[k] for k in ("qos", "default_qos") if of_root[k] is not None}}
        sets = assoc_sets(want, own, account_level=False)
        if sets:
            cmds.append(
                ["modify", "user", "where", "name=root", "account=root", *where_cluster, "set", *sets]
            )
    # Resolved against the users' current default accounts in main(), once they are read.
    for name in sorted(want_users):
        if want_users[name]["default_account"]:
            cmds.append(DefaultAccount(name, want_users[name]["default_account"]))

    unmanaged = {
        "qos": sorted(set(cur_qos) - set(want_qos)),
        "accounts": sorted(set(cur_accounts) - set(want_accounts) - {ROOT}),
        "associations": sorted(
            f"{u}@{a}"
            for u, assocs in cur_users.items()
            for a in assocs
            if (u, a) != (ROOT, ROOT) and a not in want_users.get(u, {}).get("associations", {})
        ),
    }
    # The users whose every association the spec states: those it lists and those it
    # revokes. An association of theirs it does not list goes whatever prune says: an
    # account taken from a person in the roster ends at the deploy.
    managed = set(want_users) | set(revoke)
    # The QoS go last, by themselves (qos_holders): they are every cluster's.
    going = {}
    for item in unmanaged["associations"]:
        user, account = item.split("@")
        if prune or user in managed:
            going.setdefault(user, []).append(account)
    for user, accounts in sorted(going.items()):
        # Slurm will not remove a user's default account while the user stays ("You can
        # not remove the default account of a user"): one who leaves every account here
        # goes as a whole, on this cluster. sacctmgr then removes the user's record too
        # where no association is left on any cluster (user_functions.c, "Remove user if
        # no associations left").
        if user not in want_users and set(accounts) == set(cur_users.get(user, {})):
            cmds.append(["delete", "user", "where", f"name={user}", *where_cluster])
            continue
        for account in accounts:
            cmds.append(["delete", "user", "where", f"name={user}", f"account={account}", *where_cluster])
    unmanaged["associations"] = [i for i in unmanaged["associations"] if i.split("@")[0] not in managed]

    # Account settings last, children before parents, once every member below has its
    # own and the departing ones are gone: Slurm checks an association's default QoS
    # against every one below it that inherits it ("These associations don't have access
    # to their default qos"), so an account's new default waits for the members that set
    # their own QoS, and for the removal of those leaving it. A member that inherits gets
    # the account's list and default in the account's one command.
    for name in reversed(ordered_accounts(want_accounts)):
        sets = assoc_sets(want_accounts[name], cur_accounts.get(name), account_level=True)
        if sets:
            cmds.append(["modify", "account", "where", f"name={name}", *where_cluster, "set", *sets])
    # Children before parents: Slurm refuses to delete an account that still has some.
    doomed = emptied_accounts(unmanaged["accounts"], cur_accounts, cur_users, going, prune)
    for name in [a for a in reversed(ordered_accounts(cur_accounts)) if a in doomed]:
        cmds.append(delete_account(name, cluster, elsewhere is None or name in elsewhere["accounts"]))
    unmanaged["accounts"] = [a for a in unmanaged["accounts"] if a not in doomed]
    check_removals(going, doomed, cur_accounts, cur_users, removal_limit)
    # Records that hold no association on any cluster: what an account's removal with
    # its members leaves of a user, and a removal on one cluster of an account.
    orphans = orphans or {}
    for name in sorted(set(orphans.get("accounts", ())) - set(want_accounts) - {ROOT}):
        cmds.append(["delete", "account", "where", f"name={name}"])
    for name in sorted(set(orphans.get("users", ())) - set(want_users) - {ROOT}):
        cmds.append(["delete", "user", "where", f"name={name}"])
    return cmds, unmanaged


def delete_qos(name):
    return ["delete", "qos", "where", f"name={name}"]


def qos_holders(names, everywhere, live, but=()):
    """{QoS: [who, ...]} of NAMES that associations still hold, of EVERYWHERE ([{cluster,
    account, user, qos, defaultqos}]) on the clusters LIVE (lower case) alone: slurmdbd
    takes a deleted QoS out of every association of every cluster without a word, and one
    left with none has its jobs refused. BUT: clusters that this run is about to
    converge."""
    held = {}
    for r in everywhere:
        if r["cluster"].lower() not in live or r["cluster"].lower() in but:
            continue
        for name in {*acct_spec.names(r["qos"]), r["defaultqos"]} & set(names):
            who = f"{r['user'] or 'account'} {'in ' if r['user'] else ''}{r['account']}"
            held.setdefault(name, []).append(f"{who} on cluster {r['cluster']}")
    return held


def retired(names, registered, declared):
    """The commands that delete the clusters NAMES, those the database has: REGISTERED
    {name: its controller's address, "" where none is registered}, DECLARED the site's."""
    cmds = []
    for name in sorted(names):
        if name.lower() in {c.lower() for c in declared}:
            raise ValueError(f"cluster {name} is one of the site's: it cannot be retired")
        if registered.get(name.lower()):
            raise ValueError(
                f"cluster {name} has a controller registered ({registered[name.lower()]}): stop it first"
            )
        if name.lower() in registered:
            cmds.append(["delete", "cluster", "where", f"name={name}"])
    return cmds


# The most a run removes whatever its share: a few people leaving a small cluster at once.
REMOVAL_FLOOR = 5


def check_removals(going, doomed, cur_accounts, cur_users, limit):
    """Refuse a plan that removes more than LIMIT (a share) of this cluster's associations
    and accounts, and more than REMOVAL_FLOOR: the users' associations of GOING ({user:
    [account]}) and the accounts of DOOMED. A spec that lost its users or accounts (a
    filter given the wrong input once returned no users, and a run with prune removed every
    association) asks for exactly that, and nothing else checks it."""
    if limit is None:
        return
    removed = sum(len(a) for a in going.values()) + len(doomed)
    held = sum(len(a) for u, a in cur_users.items() if u != ROOT) + len(set(cur_accounts) - {ROOT})
    if removed > max(REMOVAL_FLOOR, limit * held):
        named = sorted(f"{u}@{a}" for u, accounts in going.items() for a in accounts) + sorted(doomed)
        raise ValueError(
            f"this run would remove {removed} of the {held} associations and accounts here, more"
            f" than the removal limit ({limit:.0%}, at least {REMOVAL_FLOOR}) allows: "
            f"{', '.join(named[:10])}{' ...' if len(named) > 10 else ''}. A spec that lost its users"
            " (slurm_accounting_users) or accounts asks for this; read it with --check --diff, and"
            " if the removal is meant, run once with -e slurm_accounting_removal_limit=1"
        )


def emptied_accounts(unlisted, cur_accounts, cur_users, going, prune):
    """The accounts of UNLISTED (those here the spec does not list) to delete: all of them
    with PRUNE, else each left with no member once the associations of GOING ({user:
    [account]}) are deleted, and no sub-account that stays."""
    if prune:
        return set(unlisted)
    gone = {(u, a) for u, accounts in going.items() for a in accounts}
    held = {a for u, assocs in cur_users.items() for a in assocs if (u, a) not in gone}
    doomed = set(unlisted) - held
    while True:
        kept = {
            a for a in doomed if any(v["parent"] == a and c not in doomed for c, v in cur_accounts.items())
        }
        if not kept:
            return doomed
        doomed -= kept


def delete_account(name, cluster, elsewhere):
    """The command that deletes account NAME here: in CLUSTER alone where it has
    associations ELSEWHERE, else its record too. With a cluster sacctmgr deletes the
    associations alone and keeps the account's record (account_functions.c: a cluster is
    an association condition, so slurmdb_associations_remove)."""
    if elsewhere:
        return ["delete", "account", "where", f"name={name}", f"cluster={cluster}"]
    return ["delete", "account", "where", f"name={name}"]


def assoc_scope(every, account_text, user_text, cluster):
    """(elsewhere, orphans) from the associations of every cluster (EVERY, rows of
    EVERYWHERE_FIELDS), the account records and the user records: the accounts
    and users with associations on another cluster than CLUSTER, and the records that
    hold no association anywhere. {"accounts": set, "users": set} each."""
    other = [r for r in every if r["cluster"].lower() != cluster.lower()]
    elsewhere = {"accounts": {r["account"] for r in other}, "users": {r["user"] for r in other if r["user"]}}
    orphans = {
        "accounts": {r["account"] for r in rows(account_text, ACCOUNT_FIELDS)}
        - {r["account"] for r in every},
        "users": {r["user"] for r in rows(user_text, "user")} - {r["user"] for r in every if r["user"]},
    }
    return elsewhere, orphans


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
    assoc += [m.options.get("priority") or 0 for m in members(spec)]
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
# default Billing, CPU, Energy, Memory, Node, FS/Disk, Pages, Pids, and VMem are tracked").
# The rest (gres/, license/, bb/, ...) counts only once named there.
DEFAULT_TRES = {"billing", "cpu", "energy", "mem", "node", "fs/disk", "pages", "pids", "vmem"}


def entities(spec):
    """(who, what it is, its settings) of every QoS, account and member's association SPEC
    declares."""
    accounts = desired_accounts(spec)
    out = [(f"qos {n}", QOS, q) for n, q in sorted(desired_qos(spec).items())]
    out += [(f"account {n}", ASSOC, a) for n, a in sorted(accounts.items())]
    out += [
        (f"{user}@{account}", ASSOC, a)
        for user, u in sorted(desired_users(spec, accounts, {}).items())
        for account, a in sorted(u["associations"].items())
    ]
    return out


def tres_limits(spec):
    """(who, field key, kind, {TRES: value}) of every TRES map SPEC sets."""
    for who, on, entity in entities(spec):
        for f in fields(on):
            if f.kind.tres and entity[f.key]:
                yield who, f.key, f.kind.tres, entity[f.key]


def check_tres_limits(spec, tracked=None, totals=False):
    """The errors of the TRES limits in SPEC: with TRACKED (AccountingStorageTRES), a limit
    on a TRES slurmctld does not count; with TOTALS (require_gres_totals), a typed GRES
    maximum without its GRES's total, or a total above the sum of the typed ones.

    A typed request counts into the untyped TRES as well, so a total limit holds every
    request; a typed limit holds only the requests that name the type (resource_limits:
    "if a user requests a generic gres, the type's limit will not be enforced")."""
    errors = []
    tracked = None if tracked is None else {t.strip().lower() for t in tracked if t.strip()}
    for who, field, bound, limits in tres_limits(spec):
        if tracked is not None:
            for key in sorted(limits):
                if key.lower() not in DEFAULT_TRES | tracked:
                    errors.append(
                        f"{who}: {field} limits {key}, which AccountingStorageTRES does not "
                        "track: slurmctld counts none of it, so the limit holds nothing"
                    )
        if not totals or bound != "max":
            continue
        typed = {}
        for key, value in limits.items():
            if key.startswith("gres/") and ":" in key:
                typed.setdefault(key.split(":", 1)[0], []).append(value)
        for gres, values in sorted(typed.items()):
            if gres not in limits:
                errors.append(
                    f"{who}: {field} limits types of {gres} but not {gres} itself: a request "
                    f"naming no type counts against no typed limit; add {gres} (at most "
                    f"{sum(values)}, the sum of the typed ones)"
                )
            elif limits[gres] > sum(values):
                errors.append(
                    f"{who}: {field} {gres}={limits[gres]} is above the sum of its typed "
                    f"limits ({sum(values)}): requests naming no type could pass all of them"
                )
    return errors


def check_effect(spec, enforce, preempt_type="", weights=None):
    """The errors of what SPEC sets and slurm.conf leaves without effect (Field.needs, IDLE):
    one line for each reason, with who sets what. ENFORCE is AccountingStorageEnforce,
    None: not given, not checked. `safe` implies limits, `all` every one of them
    (slurm.conf(5)); the order of the QoS counts under preempt/qos as well, which takes the
    jobs of the lowest first (preempt.html "Preemption Design and Operation"). A list of
    every declared QoS keeps nobody from one, so it needs nothing."""
    if enforce is None:
        return []
    enforce = {e.strip().lower() for e in enforce}
    weights = {k: int(v or 0) for k, v in (weights or {}).items()}
    by_qos = (preempt_type or "").strip().lower().removeprefix("preempt/") == "qos"
    has = {
        "limits": bool(enforce & {"limits", "safe", "all"}),
        "qos": bool(enforce & {"qos", "all"}),
        "preempt": by_qos,
        "qos_priority": by_qos or bool(weights.get("qos")),
        "assoc_priority": bool(weights.get("assoc")),
        "fairshare": bool(weights.get("fairshare")),
    }
    every = set(desired_qos(spec))
    idle = {}
    for who, on, entity in entities(spec):
        for f in fields(on):
            value = entity.get(f.key)
            if not f.needs or has[f.needs] or value in (None, f.default, (), [], {}):
                continue
            if f.needs != "qos" or not every <= set(value):
                idle.setdefault(f.needs, []).append(f"{who} {f.key}")
    return [
        f"{acct_spec.IDLE[need]}, and the accounting file sets {', '.join(who[:5])}"
        + (f" and {len(who) - 5} more" if len(who) > 5 else "")
        for need, who in idle.items()
    ]


def check_conf_qos(spec, conf_qos):
    """The errors of the QoS slurm.conf names (CONF_QOS) that SPEC does not declare."""
    unknown = sorted(set(conf_qos) - set(desired_qos(spec)) - {"ALL"})
    if not unknown:
        return []
    return [
        f"slurm.conf names the QoS {', '.join(unknown)}, which the spec does not declare: slurmctld does"
        " not start on a partition whose QoS the database lacks"
    ]


def already_so(output):
    """Whether sacctmgr failed only because nothing was left to do: clusters of one database may
    be converged at the same time, and another one's run did it between this one's reading and
    its command."""
    return any(f"Nothing {done}" in output for done in ("new added", "modified", "deleted"))


def still_running(cmd, output):
    """Whether sacctmgr refused to delete an association or a QoS because jobs still run
    under it ("Job(s) active, cancel job(s) before remove"): a revoked user's jobs finish.
    It goes by the records, so one whose end never reached slurmdbd counts too."""
    kinds = (["delete", "user"], ["delete", "qos"])
    return cmd[:2] in kinds and "active" in output.lower() and "job" in output.lower()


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


def new_qos(cmds):
    """Of the planned commands, those creating a QoS (new_qos_only)."""
    return [c for c in cmds if c[:2] == ["add", "qos"]]


def commands(planned, default_accounts, cluster):
    """PLANNED (plan's steps) as sacctmgr argument lists: a DefaultAccount only where the
    user's current default (DEFAULT_ACCOUNTS, {user: account}) differs, in CLUSTER, the
    one plan was given."""
    out = []
    for step in planned:
        if isinstance(step, DefaultAccount):
            if default_accounts.get(step.user) != step.account:
                out.append(default_account(step.user, step.account, cluster))
        else:
            out.append(step)
    return out


def main():
    module = AnsibleModule(
        argument_spec={
            "spec": {"type": "dict", "required": True},
            "cluster": {"type": "str", "required": True},
            "prune": {"type": "bool", "default": False},
            "new_qos_only": {"type": "bool", "default": False},
            "revoke": {"type": "list", "elements": "str", "default": []},
            "sacctmgr": {"type": "str", "default": "sacctmgr"},
            "priority_weights": {"type": "dict", "default": {}},
            "priority_flags": {"type": "list", "elements": "str", "default": []},
            "preempted_grace_time": {"type": "int"},
            "accounting_storage_tres": {"type": "list", "elements": "str"},
            "enforce": {"type": "list", "elements": "str"},
            "preempt_type": {"type": "str", "default": ""},
            "preserve_case_user": {"type": "bool", "default": False},
            "removal_limit": {"type": "float", "default": 0.25},
            "clusters": {"type": "list", "elements": "str"},
            "retired_clusters": {"type": "list", "elements": "str", "default": []},
            "conf_qos": {"type": "list", "elements": "str", "default": []},
        },
        supports_check_mode=True,
    )
    try:
        converge(module)
    except Exception as exc:  # a module failure with its message, never a bare traceback
        module.fail_json(msg=f"{type(exc).__name__}: {exc}", exception=traceback.format_exc())


def converge(module):
    spec = module.params["spec"]
    try:
        acct_spec.check_top(spec)
        if spec.get("require_qos_tiers"):
            error = check_qos_tiers(spec, module.params["priority_weights"], module.params["priority_flags"])
            if error:
                module.fail_json(msg=error)
        errors = check_tres_limits(
            spec, module.params["accounting_storage_tres"], bool(spec.get("require_gres_totals"))
        )
        errors += check_conf_qos(spec, module.params["conf_qos"])
        errors += check_effect(
            spec, module.params["enforce"], module.params["preempt_type"], module.params["priority_weights"]
        )
        if module.params["prune"]:
            errors += default_qos_problems(spec)
    except ValueError as exc:
        module.fail_json(msg=str(exc))
    if errors:
        module.fail_json(msg="; ".join(errors))
    try:
        errors = user_name_problems(spec, module.params["preserve_case_user"])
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
    account_text = read("show", "account", f"format={ACCOUNT_FIELDS}")
    cur_accounts, cur_users = current_assocs(
        # wopl: limits only where they are set, not propagated from parents; otherwise an
        # inherited max_submit_jobs or priority reads as the child's own and gets cleared.
        read("show", "assoc", *where, "wopl", f"format={ASSOC_FIELDS}"),
        account_text,
    )
    # Every cluster's associations (no cluster= reads them all) and every user's record.
    everywhere = read("show", "assoc", f"format={EVERYWHERE_FIELDS}")
    registered = {
        r["cluster"].lower(): r["controlhost"]
        for r in rows(read("show", "cluster", "format=cluster,controlhost"), "cluster,controlhost")
    }
    try:
        retiring = retired(
            module.params["retired_clusters"], registered, module.params["clusters"] or [cluster]
        )
    except ValueError as exc:
        module.fail_json(msg=str(exc))
    # What a retired cluster holds is as good as gone: its accounts and users go with it.
    gone = {n.lower() for n in module.params["retired_clusters"]}
    staying = [r for r in rows(everywhere, EVERYWHERE_FIELDS) if r["cluster"].lower() not in gone]
    elsewhere, orphans = assoc_scope(staying, account_text, read("show", "user", "format=user"), cluster)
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
            elsewhere,
            orphans,
            # Additions only: new_qos_only runs nothing the plan removes.
            None if module.params["new_qos_only"] else module.params["removal_limit"],
        )
    except ValueError as exc:
        module.fail_json(msg=str(exc))

    cmds = retiring + commands(planned, default_accounts, cluster)
    leaving = unmanaged["qos"] if module.params["prune"] else []
    if module.params["new_qos_only"]:
        cmds, leaving = new_qos(cmds), []
    # The clusters whose associations count: the site's, and any with a controller.
    declared = {c.lower() for c in module.params["clusters"] or registered}
    live = {c for c in registered if c in declared or registered[c]}
    if module.params["clusters"]:
        unmanaged["clusters"] = sorted(set(registered) - declared - gone)

    def held(text, but=()):
        """{QoS of LEAVING: why it stays}: who holds it, else what of a cluster needs it."""
        why = {
            name: f"held by {', '.join(who[:3])}{' ...' if len(who) > 3 else ''}"
            for name, who in qos_holders(leaving, rows(text, EVERYWHERE_FIELDS), live, but).items()
        }
        return {**clusters_need(module, [n for n in leaving if n not in why], cluster, registered), **why}

    # As this run leaves this cluster: every association here has a QoS of the spec's.
    kept = held(everywhere, but={cluster.lower()}) if leaving else {}
    lines = [
        shlex.join(["sacctmgr", "-i", *c]) for c in cmds + [delete_qos(n) for n in leaving if n not in kept]
    ]
    lines += [f"kept for now: QoS {name}, {why}" for name, why in sorted(kept.items())]
    result = {"changed": bool(cmds or set(leaving) - set(kept)), "commands": lines, "unmanaged": unmanaged}
    result["kept"] = kept
    result["diff"] = deepops_diff.actions(lines) if lines else {}

    def apply(cmd):
        rc, out, err = deepops_command.run(module, [sacctmgr, "-i", *cmd])
        if rc != 0 and not already_so(out + err):
            if still_running(cmd, out + err):  # the next run deletes it
                module.warn(
                    f"sacctmgr {' '.join(cmd)}: kept for now, accounting has jobs of it that have not ended. "
                    "Where squeue shows none, `sacctmgr show runawayjobs` lists and ends their records."
                )
                return
            module.fail_json(msg=f"sacctmgr {' '.join(cmd)} failed: {(err or out).strip()}", **result)

    if not module.check_mode:
        for cmd in cmds:
            apply(cmd)
        if leaving:
            # Read again: clusters of one database may be converged at the same time, and the
            # one that comes last finds what all of them let go.
            result["kept"] = kept = held(read("show", "assoc", f"format={EVERYWHERE_FIELDS}"))
            for name in leaving:
                if name not in kept:
                    apply(delete_qos(name))
            for name, why in sorted(kept.items()):
                module.warn(f"QoS {name} is not in the spec and stays for now: {why}")
    module.exit_json(**result)


# A QoS in `scontrol -o show partition` and `show reservation`: the partition's own, and those
# either takes or refuses (a reservation's with a leading "-").
NAMED_QOS = re.compile(r"(?:^|\s)(?:QoS|AllowQos|DenyQos)=(\S+)", re.IGNORECASE)


def in_use(names, records, queue):
    """{QoS of NAMES: why a cluster cannot lose it}, of its partitions and
    reservations (RECORDS, `scontrol -o show`) and its QUEUE (`squeue -o "%q %A"`). A partition's own QoS is held by no
    association and no job names it, and slurmctld does not start without it."""
    out = {}
    for line in records.splitlines():
        named = {q.lstrip("-").lower() for found in NAMED_QOS.findall(line) for q in found.split(",")}
        for q in sorted(named & set(names)):
            out.setdefault(q, f"named by {line.split()[0].replace('Name=', ' ').lower()}")
    jobs = {}
    for line in queue.splitlines():
        qos, _, job = line.partition(" ")
        jobs.setdefault(qos, []).append(job)
    for q in names:
        if q in jobs:
            more = " ..." if len(jobs[q]) > 3 else ""
            out.setdefault(q, f"used by the jobs {', '.join(jobs[q][:3])}{more}")
    return out


def clusters_need(module, names, cluster, registered):
    """{QoS of NAMES: why it stays} (in_use) over CLUSTER and every other cluster with a
    controller (REGISTERED). slurmdbd refuses to delete a QoS while its own records have a
    job on it that is not over, but knows nothing of partitions, nor of a job that is held or
    whose dependency is not met. One cluster that does not answer keeps them all."""
    out, sacctmgr = {}, module.params["sacctmgr"]

    def ask(tool, *args):
        path = str(Path(sacctmgr).with_name(tool)) if "/" in sacctmgr else tool
        rc, text, err = deepops_command.run(module, [path, *args])
        if rc != 0:
            raise LookupError((err or text).strip())
        return text

    for name in sorted({cluster.lower(), *(c for c in registered if registered[c])}) if names else ():
        where = [] if name == cluster.lower() else ["-M", name]
        try:
            records = ask("scontrol", *where, "--all", "--oneliner", "show", "partition")
            records += "\n" + ask("scontrol", *where, "--all", "--oneliner", "show", "reservation")
            queue = ask("squeue", *where, "--all", "--noheader", f"--states={UNFINISHED}", "--format=%q %A")
        except LookupError as exc:
            return {q: out.get(q, f"cluster {name} does not answer: {exc}") for q in names}
        for q, why in in_use(names, records, queue).items():
            out.setdefault(q, f"{why} on cluster {name}")
    return out


if __name__ == "__main__":
    main()
