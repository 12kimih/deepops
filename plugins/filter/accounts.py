"""Local accounts with fixed IDs (roles/local_accounts): their one validation.

    local_accounts:           # name -> declaration
      slurm:
        uid: 22078            # required
        gid: 22078            # default: uid; the account's own group, named like it
        home: /local/slurm    # optional
        shell: /bin/bash      # default: the role's local_accounts_shell
        comment: Slurm        # optional
        system: true          # default: true
        create_home: true     # default: true
        groups: [cluster-metrics]  # optional: groups it is also a member of, each one
                              # of GROUPS (roles/system_accounts system_groups)

local_accounts_check returns the declarations with every default filled in, or fails
listing every problem: a bad name, a missing or non-integer ID, an unknown key, a group
GROUPS does not declare, or an ID two accounts share. accounts_disjoint fails when two
sets of accounts share a UID or GID (the people roster against the service accounts and
their groups). cluster_sudoers_group_plan is what
roles/cluster_sudoers changes in each administrators' local group. qos_in_order is the
one order a site's QoS are shown in.
"""

import importlib.util
from pathlib import Path

# plugins/filter/logins.py, the one rule of a login name, loaded from its file: this
# directory on sys.path would shadow other modules of the same name (tests/python-rules).
_spec = importlib.util.spec_from_file_location("logins", Path(__file__).resolve().parent / "logins.py")
logins = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(logins)

KEYS = {"uid", "gid", "home", "shell", "comment", "system", "create_home", "groups"}


def _id(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def check(accounts, groups=None):
    """Problems in a local_accounts mapping, as a list of messages; empty means valid.
    GROUPS ({name: {gid}}) are the groups an account may also be a member of."""
    if not isinstance(accounts, dict):
        return ["local_accounts must be a mapping of name -> {uid, ...}"]
    problems, uids, gids = [], {}, {}
    for name, a in accounts.items():
        why = logins.problem(name)
        if why:
            problems.append(f"{name}: not a valid account name: {why}")
        if not isinstance(a, dict):
            problems.append(f"{name}: must be a mapping")
            continue
        problems += [f"{name}.{key}: unknown key" for key in sorted(set(a) - KEYS)]
        member = a.get("groups", [])
        if not isinstance(member, list):
            problems.append(f"{name}.groups: must be a list of group names")
        else:
            problems += [
                f"{name}.groups: {g} is not a declared group" for g in member if g not in (groups or {})
            ]
        uid, gid = a.get("uid"), a.get("gid", a.get("uid"))
        for key, value, seen in (("uid", uid, uids), ("gid", gid, gids)):
            if not _id(value):
                problems.append(f"{name}.{key}: must be a non-negative integer")
            elif value in seen:
                problems.append(f"{name}.{key}: {value} is also {seen[value]}'s")
            else:
                seen[value] = name
    return problems


def _fail(message, problems):
    from ansible.errors import AnsibleFilterError

    raise AnsibleFilterError(message + ":\n  " + "\n  ".join(problems))


def local_accounts_check(accounts, shell="/usr/sbin/nologin", groups=None):
    """The declarations with defaults filled in, or an error listing every problem."""
    problems = check(accounts, groups)
    if problems:
        _fail("invalid local_accounts", problems)
    return {
        name: {"gid": a["uid"], "shell": shell, "system": True, "create_home": True, "groups": [], **a}
        for name, a in accounts.items()
    }


def accounts_lacking(accounts, getent_passwd, getent_group):
    """What a host (its getent facts) has not of ACCOUNTS (local_accounts_check's result):
    an account without its own entry or group by its name, one missing from a group it
    joins as "NAME in GROUP"; [] when it has all of them."""
    lacks = []
    for name, account in sorted((accounts or {}).items()):
        if name not in (getent_passwd or {}) or name not in (getent_group or {}):
            lacks.append(name)
            continue
        for group in account.get("groups") or []:
            entry = (getent_group or {}).get(group) or ["", "", ""]
            if name not in (entry[2] or "").split(","):
                lacks.append(f"{name} in {group}")
    return lacks


def overlap(first, second):
    """What two mappings of accounts share: a name, or an ID (UID or GID, the group's ID
    defaulting to the UID). Either one would make two accounts one."""

    def ids(accounts):
        return {n: {a["uid"], a.get("gid", a["uid"])} for n, a in (accounts or {}).items()}

    found = [f"{name} is the name of both" for name in sorted(set(first or {}) & set(second or {}))]
    for name, mine in ids(first).items():
        for other, theirs in ids(second).items():
            found += [f"{name} and {other} both use ID {i}" for i in sorted(mine & theirs)]
    return found


def accounts_disjoint(first, second, groups=None):
    """FIRST unchanged, or an error when it shares a name, UID or GID with SECOND or with
    GROUPS ({name: {gid}})."""
    problems = overlap(first, second)
    problems += overlap(first, {g: {"uid": v["gid"]} for g, v in (groups or {}).items()})
    if problems:
        _fail("accounts share a name or an ID", problems)
    return first


def cluster_sudoers_group_plan(groups, getent_group, accounts, members, people):
    """[{group, have, want}] for each of GROUPS whose members change: the administrators
    (MEMBERS) with an account here (among ACCOUNTS, the logins the host resolves, local
    or the directory's) are in it, one already there stays while the directory does not
    answer, and everyone else the roster names (PEOPLE) is out; a member the roster does
    not name (a system account, one a package added) stays. GETENT_GROUP is ansible's getent group facts ({name:
    [password, gid, "a,b"]}); each list sorted, so a run is exact and a rerun changes
    nothing."""
    roster = set(people or []) | set(members or [])
    out = []
    for group in groups or []:
        entry = (getent_group or {}).get(group) or ["", "", ""]
        have = sorted(m for m in (entry[2] or "").split(",") if m)
        admins = {m for m in members or [] if m in (accounts or []) or m in have}
        want = sorted({m for m in have if m not in roster} | admins)
        if have != want:
            out.append({"group": group, "have": have, "want": want})
    return out


def passwd_facts(lines):
    """LINES of `getent passwd` as ansible's getent passwd facts: {name: [password, uid,
    ...]}. For what one command asks of every source at once: the getent module keeps no
    name it finds nowhere apart from an error."""
    rows = [str(line).split(":") for line in lines or [] if ":" in str(line)]
    return {row[0]: row[1:] for row in rows}


def local_people(getent_passwd, uid_min, uid_max, services=()):
    """The accounts (GETENT_PASSWD, as ansible's getent passwd facts: {name: [password,
    uid, ...]}) whose UID is a person's, from UID_MIN to UID_MAX (login.defs UID_MIN and
    UID_MAX) and none of SERVICES (deepops' service accounts, system_account_uids, whose
    numbers may lie in that range): every person, roster or none; root and the system's
    accounts are below."""
    found = []
    for name, entry in (getent_passwd or {}).items():
        try:
            uid = int((entry or [None, None])[1])
        except (TypeError, ValueError):
            continue
        if int(uid_min) <= uid <= int(uid_max) and uid not in {int(u) for u in services}:
            found.append(name)
    return sorted(found)


def with_site_numbers(declared, numbers, setting, keys):
    """DECLARED ({name: {uid, ...}}) with the site's NUMBERS ({name: {uid, gid}}), the value
    of SETTING: only of what is declared, and only KEYS (any other would add a
    half-declared account, or change more than its IDs). Refused where it is read, so no
    play needs a task to check it."""
    from ansible.errors import AnsibleFilterError

    unknown = sorted(set(numbers or {}) - set(declared))
    other = sorted({k for entry in (numbers or {}).values() for k in entry} - set(keys))
    if unknown or other:
        raise AnsibleFilterError(
            f"{setting} gives numbers ({', '.join(keys)}) to what roles/system_accounts declares, and nothing "
            f"else: undeclared {', '.join(unknown) or 'none'}; other keys {', '.join(other) or 'none'}"
        )
    return {name: {**entry, **(numbers or {}).get(name, {})} for name, entry in declared.items()}


def qos_in_order(qos, partitions=(), by="priority"):
    """The names of QOS (an accounting file's qos: {name: {priority, ...}}, Slurm's own
    priority 0 where none is given) in the order every list shows them. BY priority: the
    highest first, those of one priority in the order the file lists them. BY partitions:
    first those the first of PARTITIONS (slurm_partitions) takes, then those the next one
    adds, and so on, each of these by priority; a QoS no partition takes comes last."""
    from ansible.errors import AnsibleFilterError

    if by not in ("priority", "partitions"):
        raise AnsibleFilterError(f"slurm_qos_order must be priority or partitions, not {by!r}")

    def takes(partition, name):
        listed = next((v for k, v in partition.items() if str(k).lower() == "allowqos"), None)
        names = listed if isinstance(listed, list) else str(listed or "").split(",")
        names = {str(n).strip() for n in names if str(n).strip()}
        return not names or "ALL" in {n.upper() for n in names} or name in names

    def key(name):
        first = 0
        if by == "partitions":
            first = next((i for i, p in enumerate(partitions) if takes(p, name)), len(partitions))
        return (first, -int((qos[name] or {}).get("priority") or 0))

    return sorted(qos, key=key)


class FilterModule:
    def filters(self):
        return {
            "qos_in_order": qos_in_order,
            "cluster_sudoers_group_plan": cluster_sudoers_group_plan,
            "accounts_lacking": accounts_lacking,
            "local_people": local_people,
            "passwd_facts": passwd_facts,
            "local_accounts_check": local_accounts_check,
            "accounts_disjoint": accounts_disjoint,
            "with_site_numbers": with_site_numbers,
        }
