"""The LDAP directory a people roster declares (roles/ldap_server, docs/deepops/accounts.md).

    {{ people | directory_entries(suffix, groups=directory_groups,
                                  netgroups=directory_netgroups, readers=ldap_reader_passwords,
                                  ends=people_login_ends,
                                  policy=ldap_server_password_policy,
                                  checker=ldap_server_password_checker) }}

gives {entries, passwords, prune, report, remove} for library/ldap_tree.py (passwords are
the values never to log). The tree is RFC 2307,
what NIS served, one to one:

    ou=people     uid=<login>: inetOrgPerson, posixAccount, shadowAccount; the roster
                  UID, their own group's GID (people_gid: their gid, else the UID),
                  home, shell. Someone leaving expires on the day ENDS
                  gives (login: shadow day, people_login_ends: their last day plus the
                  grace period), twice: shadowExpire, which SSSD checks, and pwdEndTime
                  at 00:00 UTC that day, past which the server itself refuses every bind
                  (slapo-ppolicy(5)), so a client that checks nothing (Grafana)
                  is covered too. Someone who has left keeps the entry (the UID stays
                  reserved), expired (shadowExpire 1, pwdEndTime 1970-01-02), nologin, no
                  password. A purged person's entry and own group go (remove, each by
                  name); their numbers stay taken in the roster.
    ou=groups     cn=<login>: the person's own group (people_gid); cn=<name>: each
                  cluster group with its pinned GID and memberUid.
    ou=netgroups  cn=<name>: nisNetgroup with (,user,) triples.
    ou=services   cn=<reader>: the read-only accounts SSSD and Grafana search with, under
                  the services policy.
    ou=policies   cn=people: the password policy of people (POLICY, pwdPolicy attributes,
                  the overlay's default; with CHECKER, the check module's configuration,
                  its pwdCheckModuleArg, the module run on each new password);
                  cn=services: the readers', with none of its checks, so failed binds
                  against a reader's name never lock out every host's lookups.

Groups, netgroups, readers and policies are the whole declaration: anything else under
their branch is removed. People are removed only once purged (status: purged): an entry
the roster does not know is reported, so the roster gains it (status: left) instead.

An empty declaration would remove every entry of its kind: an empty roster every
per-user group, no cluster groups (GROUPS) every cluster group, no NETGROUPS every
netgroup, no READERS every reader. Each such branch is in refuse_prune with the reason,
and ldap_tree refuses, before any change, a prune that would delete anything there.
ALLOW_EMPTY names the declarations whose emptiness is meant ("groups", "netgroups"): an
empty roster or reader list is never meant while the server runs.

A person's uidNumber and gidNumber, and their own group's gidNumber, are never changed
in place: each such entry carries `fixed`, and ldap_tree refuses, before any change, a
declaration that would renumber one (the files on shared storage keep the old number,
which would become whoever's takes it next). roles/local_accounts refuses the same.

Passwords are the directory's own (users change them with passwd), or while MIRRORED the
account source's, which cluster_tools.shadow_mirror alone puts there (for the logins
directory_mirrored gives): no hash passes here. Left people's are always removed.

SERVER names the server the tree is for: "openldap" (slapd with the ppolicy overlay, the
above) or "389ds" (389 Directory Server, the RHEL family's). The tree is the same; what
differs is what each server's schema and password policy take:

    policies      a 389 password policy entry (objectClass passwordPolicy, an
                  ldapSubEntry, as dsconf localpwp makes it) with POLICY mapped onto 389's
                  password* attributes (DIRSRV_POLICY); a pwdPolicy attribute 389 has no
                  equivalent for is refused. CHECKER is then the path of the cracklib
                  dictionary of refused passwords (passwordDictCheck, passwordDictPath).
    people        each points at the people policy (pwdpolicysubentry, a user policy:
                  389 has no default policy but the global one, which the readers would
                  share). 389 has no pwdEndTime: someone who has left, or whose end day
                  is TODAY or before (a shadow day; today's, UTC, when not given), gets
                  nsAccountLock, which makes the server refuse every bind of theirs; an
                  end day still to come is shadowExpire's alone until a run on or after it.
    groups        groupOfNames with posixGroup: 389's posixGroup is auxiliary (its
                  10rfc2307compat schema), so the entry takes the structural class
                  dsidm gives a POSIX group.
"""

import importlib.util
import sys
from pathlib import Path


UID_MIN = 1000
OUS = ("people", "groups", "netgroups", "services", "policies")
SERVERS = ("openldap", "389ds")
# The pwdPolicy attributes a policy may set (slapo-ppolicy(5), OpenLDAP 2.6); pwdAttribute
# is always userPassword, the only one the overlay accepts.
POLICY_ATTRIBUTES = (
    "pwdMinAge", "pwdMaxAge", "pwdInHistory", "pwdCheckQuality", "pwdMinLength", "pwdMaxLength",
    "pwdExpireWarning", "pwdGraceAuthnLimit", "pwdGraceExpiry", "pwdLockout", "pwdLockoutDuration",
    "pwdMaxFailure", "pwdFailureCountInterval", "pwdMustChange", "pwdAllowUserChange", "pwdSafeModify",
    "pwdMaxRecordedFailure", "pwdMinDelay", "pwdMaxDelay", "pwdMaxIdle",
)  # fmt: skip


def _on(value):
    """A pwdPolicy boolean (a YAML boolean, or LDAP's TRUE/FALSE) as 389's on or off."""
    return "on" if value is True or str(value).upper() in ("TRUE", "ON", "1") else "off"


def _positive(name, low=1, high=None):
    """A check that a value is an integer in [LOW, HIGH]: the problem, or ""."""

    def check(value):
        if isinstance(value, bool) or not str(value).lstrip("-").isdigit():
            return f"{name} takes a number, not {value!r}"
        if int(value) < low or (high is not None and int(value) > high):
            return (
                f"{name} is {low} to {high} on 389 Directory Server"
                if high
                else f"{name} is {low} or more on 389 Directory Server"
            )
        return ""

    return check


# The largest duration 389 takes (a 32-bit count of seconds, RHDS 13 cn=config).
NEVER = 2147483647

# A pwdPolicy attribute (slapo-ppolicy(5)) as 389 Directory Server's password policy
# attributes (RHDS 13, cn=config: password*): name -> (check, {389 attribute: value(v)}).
# A duration of 0 that ppolicy reads as "never" is 389's switch off.
DIRSRV_POLICY = {
    "pwdLockout": (None, {"passwordLockout": _on}),
    # ppolicy's 0 counts no failures, so locks no one: passwordLockout off (_dirsrv_policy).
    "pwdMaxFailure": (
        _positive("pwdMaxFailure", 0),
        {"passwordMaxFailure": lambda v: str(v) if int(v) else None},
    ),
    # "When to reset the failed login counter in seconds", 1 to 2147483647: ppolicy's 0
    # (never forget a failure) as the longest, about 68 years.
    "pwdFailureCountInterval": (
        _positive("pwdFailureCountInterval", 0, NEVER),
        {"passwordResetFailureCount": lambda v: str(v) if int(v) else str(NEVER)},
    ),
    # 0 waits for an operator: passwordUnlock off ("locked indefinitely").
    "pwdLockoutDuration": (
        _positive("pwdLockoutDuration", 0, NEVER),
        {
            "passwordUnlock": lambda v: _on(int(v) > 0),
            "passwordLockoutDuration": lambda v: str(v) if int(v) else None,
        },
    ),
    # Syntax checking, which refuses a pre-hashed password from anyone but the Directory
    # Manager (nsslapd-allow-hashed-passwords off) as pwdCheckQuality 2 does; its
    # character categories off (passwordMinCategories 0), as ppolicy has none.
    "pwdCheckQuality": (
        _positive("pwdCheckQuality", 0, 2),
        {
            "passwordCheckSyntax": lambda v: _on(int(v) > 0),
            "passwordMinCategories": lambda v: "0" if int(v) else None,
        },
    ),
    "pwdMinLength": (_positive("pwdMinLength", 2, 512), {"passwordMinLength": str}),
    "pwdMinAge": (_positive("pwdMinAge", 0), {"passwordMinAge": str}),
    "pwdMaxAge": (
        _positive("pwdMaxAge", 0),
        {"passwordExp": lambda v: _on(int(v) > 0), "passwordMaxAge": lambda v: str(v) if int(v) else None},
    ),
    "pwdInHistory": (
        _positive("pwdInHistory", 0, 24),
        {
            "passwordHistory": lambda v: _on(int(v) > 0),
            "passwordInHistory": lambda v: str(v) if int(v) else None,
        },
    ),
    "pwdExpireWarning": (_positive("pwdExpireWarning"), {"passwordWarning": str}),
    "pwdGraceAuthnLimit": (_positive("pwdGraceAuthnLimit", 0), {"passwordGraceLimit": str}),
    "pwdMustChange": (None, {"passwordMustChange": _on}),
    "pwdAllowUserChange": (None, {"passwordChange": _on}),
}
# The 389 attributes a people policy may hold: every one is declared, so one the policy no
# longer sets is removed.
DIRSRV_POLICY_ATTRIBUTES = sorted(
    {a for _, out in DIRSRV_POLICY.values() for a in out} | {"passwordDictCheck", "passwordDictPath"}
)


def _dirsrv_policy(policy, dictionary=""):
    """(389 passwordPolicy attributes, problems) for POLICY (pwdPolicy attributes) and the
    refused passwords' cracklib DICTIONARY (its path prefix, or "")."""
    attrs, problems = {a: [] for a in DIRSRV_POLICY_ATTRIBUTES}, []
    for name, value in sorted((policy or {}).items()):
        if name not in DIRSRV_POLICY:
            if name in POLICY_ATTRIBUTES:
                problems.append(f"password policy: {name} has no equivalent in 389 Directory Server")
            continue
        check, out = DIRSRV_POLICY[name]
        why = check(value) if check else ""
        if why:
            problems.append(f"password policy: {why}")
            continue
        for attr, make in out.items():
            made = make(value)
            attrs[attr] = [made] if made is not None else []
    # What ppolicy does with an attribute left out, where 389's default differs (its
    # libglobs.c, pwpolicy_init_defaults): no limit of failures locks no one (389: 3);
    # failures are never forgotten (389: after 600 s) and a lockout lasts until an
    # operator ends it (389: 3600 s); no minimum length (389: 8; 2 is its least).
    if attrs["passwordLockout"] == ["on"]:
        if not attrs["passwordMaxFailure"]:
            attrs["passwordLockout"] = ["off"]
        if "pwdFailureCountInterval" not in (policy or {}):
            attrs["passwordResetFailureCount"] = [str(NEVER)]
        if "pwdLockoutDuration" not in (policy or {}):
            attrs["passwordUnlock"] = ["off"]
    if attrs["passwordCheckSyntax"] == ["on"] and not attrs["passwordMinLength"]:
        attrs["passwordMinLength"] = ["2"]
    if dictionary:
        attrs |= {"passwordDictCheck": ["on"], "passwordDictPath": [dictionary]}
    return attrs, problems


def _today():
    """Today as a shadow day (days since 1970-01-01, UTC)."""
    import datetime

    return (datetime.datetime.now(datetime.timezone.utc).date() - datetime.date(1970, 1, 1)).days


def _people():
    """plugins/filter/people.py, loaded from its file beside this one (on sys.path this
    directory would shadow other modules, tests/python-rules): people_gid, the one
    reading of a person's own group."""
    key = "deepops_directory_people"
    if key not in sys.modules:
        spec = importlib.util.spec_from_file_location(key, Path(__file__).resolve().parent / "people.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[key] = module
        spec.loader.exec_module(module)
    return sys.modules[key]


# What a declaration may never change on an entry the directory has (ldap_tree's fixed).
PERSON_FIXED = ["uidNumber", "gidNumber"]
GROUP_FIXED = ["gidNumber"]


def _dn(rdn, branch, suffix):
    return f"{rdn},{branch},{suffix}"


def _end_time(day):
    """pwdEndTime (GeneralizedTime, UTC) for a shadow day: 00:00 UTC of that day, when
    shadow(5) and SSSD count the account expired; "" for no end."""
    import datetime

    if day == "":
        return ""
    return (datetime.date(1970, 1, 1) + datetime.timedelta(days=int(day))).strftime("%Y%m%d000000Z")


def ldap_policy_dn(name, suffix):
    """The DN of a password policy (people, services)."""
    return _dn(f"cn={name}", "ou=policies", suffix)


def _active(people):
    """{login: entry} of the PEOPLE who have not left."""
    return {n: p or {} for n, p in (people or {}).items() if (p or {}).get("status", "active") == "active"}


def directory_mirrored(people, host_password=()):
    """The logins of PEOPLE with a password in the directory: the active ones but
    HOST_PASSWORD's, whose password is in each host's files alone. While the account
    source's /etc/shadow is where passwords come from, theirs is what follows it
    (cluster_tools.shadow_mirror)."""
    return sorted(set(_active(people)) - set(host_password))


def directory_entries(
    people,
    suffix,
    groups=(),
    netgroups=(),
    readers=None,
    home_root="/home",
    shell="/bin/bash",
    nologin="/usr/sbin/nologin",
    exclusive=True,
    ends=None,
    policy=None,
    checker="",
    allow_empty=(),
    host_password=(),
    server="openldap",
    today=None,
    hosts=None,
):
    from ansible.errors import AnsibleFilterError

    if server not in SERVERS:
        raise AnsibleFilterError(f"directory_entries: server is one of {', '.join(SERVERS)}, not {server!r}")
    dirsrv = server == "389ds"
    today = _today() if today is None else int(today)
    people = people or {}
    active = _active(people)
    own_password = directory_mirrored(people, host_password)
    problems = []
    entries = [
        {"dn": f"ou={ou},{suffix}", "attributes": {"objectClass": ["organizationalUnit"], "ou": [ou]}}
        for ou in OUS
    ]
    unknown = sorted(set(policy or {}) - set(POLICY_ATTRIBUTES))
    if unknown:
        problems.append(f"password policy: not a pwdPolicy attribute: {', '.join(unknown)}")
    if checker and str((policy or {}).get("pwdCheckQuality", 0)) not in ("1", "2"):
        # slapo-ppolicy(5): the module "will be called to further check a new password if
        # pwdCheckQuality is set to one (1) or two (2)"; 389's dictionary check is one of
        # its syntax checks (passwordCheckSyntax), which pwdCheckQuality 1 or 2 turns on.
        problems.append("password policy: refused passwords are checked only with pwdCheckQuality 1 or 2")
    for name, attrs, check in (("people", policy or {}, checker), ("services", {}, "")):
        if dirsrv:
            mapped, why = _dirsrv_policy(attrs, check)
            problems += why
            entries.append(
                {
                    "dn": ldap_policy_dn(name, suffix),
                    # What dsconf localpwp makes a policy entry of (lib389 PwPolicyEntry).
                    "attributes": {
                        "objectClass": ["top", "ldapSubEntry", "passwordPolicy"],
                        "cn": [name],
                        **mapped,
                    },
                }
            )
            continue
        entries.append(
            {
                "dn": ldap_policy_dn(name, suffix),
                "attributes": {
                    # slapo-ppolicy(5) suggests namedPolicy, from namedobject.schema, which
                    # Ubuntu's slapd does not load; organizationalRole, from core, also
                    # names it by cn.
                    "objectClass": ["organizationalRole", "pwdPolicy"]
                    + (["pwdPolicyChecker"] if check else []),
                    "cn": [name],
                    "pwdAttribute": ["userPassword"],
                    **{a: [_ldap_value(attrs[a])] if a in attrs else [] for a in POLICY_ATTRIBUTES},
                    "pwdUseCheckModule": ["TRUE"] if check else [],
                    "pwdCheckModuleArg": [check] if check else [],
                },
            }
        )
    gid_of = _people().people_gid
    group_classes = ["groupOfNames", "posixGroup"] if dirsrv else ["posixGroup"]
    own = {}  # a person's own group's GID -> its login
    remove = []  # the entries of the people purged
    for login, p in sorted(people.items()):
        p = p or {}
        gid = str(gid_of(p))
        if gid in own:
            problems.append(f"{login}: own group GID {gid} is also {own[gid]}'s")
        own.setdefault(gid, login)  # a purged person's too: their GID is no one else's
        if p.get("status") == "purged":
            # Both by name: the groups' prune may be refused (an empty declaration), and
            # a purged person's own group is no cluster group the refusal guards.
            remove += [_dn(f"uid={login}", "ou=people", suffix), _dn(f"cn={login}", "ou=groups", suffix)]
            continue
        name = p.get("name") or login
        attrs = {
            "objectClass": ["inetOrgPerson", "posixAccount", "shadowAccount"],
            "uid": [login],
            "cn": [name],
            "sn": [login],
            "uidNumber": [str(p["uid"])],
            "gidNumber": [gid],
            "homeDirectory": [f"{home_root}/{login}"],
            # gecos is IA5 (ASCII) in RFC 2307; SSSD falls back to cn without it.
            "gecos": [name] if name.isascii() else [],
        }
        # The hosts they may log in to (the roster's hosts), which each host's SSSD asks for
        # (roles/sssd_client ldap_access_filter); no attribute: every host. inetOrgPerson has
        # no host, which extensibleObject, in both servers, allows.
        own_hosts = p.get("hosts") or []
        unknown = sorted(set(own_hosts) - set(own_hosts if hosts is None else hosts))
        if unknown:
            problems.append(f"{login}: hosts names {', '.join(unknown)}, no host of the inventory")
        attrs["host"] = sorted(own_hosts)
        if own_hosts:
            attrs["objectClass"].append("extensibleObject")
        dn = _dn(f"uid={login}", "ou=people", suffix)
        if dirsrv:
            attrs["pwdPolicySubentry"] = [ldap_policy_dn("people", suffix)]
        if login in active:
            day = (ends or {}).get(login, "")
            attrs |= {
                "loginShell": [p.get("shell") or shell],
                "shadowExpire": [str(day)] if day != "" else [],
            }
            if dirsrv:
                attrs["nsAccountLock"] = ["true"] if day != "" and int(day) <= today else []
            else:
                attrs["pwdEndTime"] = [_end_time(day)] if day != "" else []
            # HOST_PASSWORD's accounts have theirs in each host's files alone.
            if login not in own_password:
                attrs["userPassword"] = []
        else:
            # Expiry stops every login SSSD checks (ldap_account_expire_policy shadow), SSH
            # keys too; no password, and the end time, stop every bind (Grafana's).
            attrs |= {"loginShell": [nologin], "shadowExpire": ["1"], "userPassword": []}
            attrs |= {"nsAccountLock": ["true"]} if dirsrv else {"pwdEndTime": [_end_time(1)]}
        entries.append({"dn": dn, "attributes": attrs, "fixed": PERSON_FIXED})
        entries.append(
            {
                "dn": _dn(f"cn={login}", "ou=groups", suffix),
                "attributes": {"objectClass": group_classes, "cn": [login], "gidNumber": [gid]},
                "fixed": GROUP_FIXED,
            }
        )

    shared = {}  # a cluster group's GID -> its name
    for g in groups or ():
        gid, members = str(g["gid"]), list(g.get("members") or [])
        if gid in shared:
            problems.append(
                f"group {g['name']}: gid {gid} is also {shared[gid]}'s, whose members would be its own"
            )
        shared.setdefault(gid, g["name"])
        if g["name"] in people:
            problems.append(f"group {g['name']}: a person's login, whose per-user group it would replace")
        if gid in own:
            problems.append(f"group {g['name']}: gid {gid} is {own[gid]}'s own group's")
        if int(gid) < UID_MIN:
            problems.append(f"group {g['name']}: gid {gid} is below {UID_MIN}, the OS's own range")
        unknown = sorted(set(members) - set(active))
        if unknown:
            problems.append(f"group {g['name']}: members not active in the roster: {', '.join(unknown)}")
        entry = {
            "dn": _dn(f"cn={g['name']}", "ou=groups", suffix),
            "attributes": {
                "objectClass": group_classes,
                "cn": [g["name"]],
                "gidNumber": [gid],
                "memberUid": sorted(members),
            },
        }
        if not exclusive:
            # Members are only added; one taken off the list keeps the membership.
            entry["merge"] = ["memberUid"]
        entries.append(entry)

    for ng in netgroups or ():
        users = sorted(ng.get("users") or [])
        unknown = sorted(set(users) - set(active))
        if unknown:
            problems.append(f"netgroup {ng['name']}: users not active in the roster: {', '.join(unknown)}")
        entries.append(
            {
                "dn": _dn(f"cn={ng['name']}", "ou=netgroups", suffix),
                "attributes": {
                    "objectClass": ["nisNetgroup"],
                    "cn": [ng["name"]],
                    "nisNetgroupTriple": [f"(,{u},)" for u in users],
                },
            }
        )

    passwords = {}
    for name, secret in sorted((readers or {}).items()):
        if not str(secret or "").strip():
            # Left out, its entry would be pruned as undeclared: every bind of that
            # reader (SSSD on every node) fails. A reader that should go leaves the list.
            problems.append(f"reader {name}: an empty password (its file is empty)")
            continue
        dn = _dn(f"cn={name}", "ou=services", suffix)
        entries.append(
            {
                "dn": dn,
                "attributes": {
                    "objectClass": ["organizationalRole", "simpleSecurityObject"],
                    "cn": [name],
                    "pwdPolicySubentry": [ldap_policy_dn("services", suffix)],
                },
            }
        )
        passwords[dn] = secret

    unknown = sorted(set(allow_empty or ()) - set(EMPTY_ALLOWED))
    if unknown:
        problems.append(f"allow_empty: not one of {', '.join(EMPTY_ALLOWED)}: {', '.join(unknown)}")
    # A name in a DN matches without regard to case (cn and uid are caseIgnoreMatch, RFC 4519
    # 2.3, 2.39), unlike a Linux name: a group GID 2000 called LAB and the own group of the
    # person lab are one entry, which would hold whichever was written last.
    by_dn = {}
    for entry in entries:
        by_dn.setdefault(entry["dn"].lower(), []).append(entry["dn"])
    problems += [
        f"{' and '.join(sorted(dns))}: one entry to a directory, which does not tell upper from"
        " lower case: give one of them another name"
        for dns in by_dn.values()
        if len(set(dns)) > 1
    ]
    # Two declarations of one name (a group of directory_groups and a project's): each run
    # would write one over the other, and whose members it has would be the last one's.
    problems += [f"{dns[0]}: declared {len(dns)} times" for dns in by_dn.values() if len(dns) > len(set(dns))]
    if problems:
        raise AnsibleFilterError("the directory cannot be built:\n  " + "\n  ".join(problems))
    return {
        "entries": entries,
        "passwords": passwords,
        "prune": [f"ou={ou},{suffix}" for ou in OUS if ou != "people"],
        "report": [f"ou=people,{suffix}"],
        "remove": remove,
        "refuse_prune": _refuse_prune(suffix, people, groups, netgroups, passwords, set(allow_empty or ())),
    }


# The declarations an empty list of may remove every entry of its kind, when named.
EMPTY_ALLOWED = ("groups", "netgroups")


def _refuse_prune(suffix, people, groups, netgroups, readers, allowed):
    """{branch DN: why} for each branch an empty declaration would empty."""
    why = {}
    if not people:
        why.setdefault("groups", []).append("the roster (people) is empty")
    if not groups and "groups" not in allowed:
        why.setdefault("groups", []).append(
            "no cluster groups are declared (directory_groups_all); set directory_groups_allow_empty: true"
            " to remove every one"
        )
    if not netgroups and "netgroups" not in allowed:
        why.setdefault("netgroups", []).append(
            "no netgroups are declared (directory_netgroups); set directory_netgroups_allow_empty: true"
            " to remove every one"
        )
    if not readers:
        why.setdefault("services", []).append("no readers are declared (ldap_readers)")
    return {f"ou={ou},{suffix}": "; ".join(reasons) for ou, reasons in why.items()}


def directory_local_leftovers(people, groups, local_passwd, local_group, sss_passwd, sss_group, keep=()):
    """The roster's accounts and the cluster groups a host still has in its local files
    although the directory serves them with the same number (playbooks/utilities/
    retire-local-accounts.yml): {users, groups, mismatched}. LOCAL_* are getent facts
    (service files), SSS_* the lines `getent -s sss` printed. A name with another number
    in the directory is mismatched, never retired; KEEP names stay."""

    def numbers(lines):
        return {f[0]: f[2] for f in (line.split(":") for line in lines or ()) if len(f) > 2}

    sp, sg = numbers(sss_passwd), numbers(sss_group)
    keep = set(keep or ())
    users = [n for n in sorted(people or {}) if n in local_passwd and n not in keep]
    names = sorted(set(people or {}) | {g["name"] for g in groups or ()})
    local_groups = [n for n in names if n in local_group and n not in keep]
    return {
        "users": [n for n in users if sp.get(n) == str(local_passwd[n][1])],
        "groups": [n for n in local_groups if sg.get(n) == str(local_group[n][1])],
        "mismatched": sorted(
            [n for n in users if n in sp and sp[n] != str(local_passwd[n][1])]
            + [n for n in local_groups if n in sg and sg[n] != str(local_group[n][1])]
        ),
    }


def directory_lost_memberships(users, local_group, sss_group):
    """The memberships retiring USERS' local accounts would end: {group: [users]}. userdel
    takes a user out of every group of the host's files, so a membership lives on only
    where the directory has it too. LOCAL_GROUP is the getent fact (service files),
    SSS_GROUP the lines `getent -s sss group` printed; a group counts as the directory's
    by its number, which is what files and jobs carry."""
    served = {}
    for f in (line.split(":") for line in sss_group or ()):
        if len(f) > 3:
            served.setdefault(f[2], set()).update(f[3].split(","))
    lost = {}
    for name, (_, gid, *rest) in sorted((local_group or {}).items()):
        members = set((rest[0] if rest else "").split(",")) & set(users or ())
        gone = sorted(members - served.get(str(gid), set()))
        if gone:
            lost[name] = gone
    return lost


def _ldap_value(value):
    """A policy value as LDAP writes it: booleans TRUE or FALSE, numbers as digits."""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    return str(value)


def ldap_reader_dn(name, suffix):
    """The DN a reader (sssd, grafana) binds as."""
    return _dn(f"cn={name}", "ou=services", suffix)


def _aci(target, attributes, name, permissions, who):
    return f'{target}(targetattr = "{" || ".join(attributes)}")(version 3.0; acl "deepops: {name}"; allow ({permissions}) (userdn = "ldap:///{who}");)'


# The branches whose entries every signed-in user reads (ou=services is the readers' own).
READ_BRANCHES = ("people", "groups", "netgroups", "policies")


def ldap_dirsrv_acis(suffix, attributes):
    """389 Directory Server's access to the tree, as aci values for the top entry:
    signed-in users (ldap:///all) read ATTRIBUTES under each branch of READ_BRANCHES, and
    the top entry's own; a reader reads its own entry; everyone may write their own
    userPassword. Nothing else is granted, and 389 grants nothing an ACI does not."""
    read = "read, search, compare"
    return (
        [_aci('(targetfilter = "(objectClass=dcObject)")', ["dc", "o", "objectClass"], "signed-in users read the top entry", read, "all")]
        + [_aci(f'(target = "ldap:///ou={ou},{suffix}")', attributes, f"signed-in users read ou={ou}", read, "all")
           for ou in READ_BRANCHES]
        + [_aci(f'(target = "ldap:///ou=services,{suffix}")', ["objectClass", "cn", "pwdPolicySubentry"],
                "a reader reads its own entry", read, "self"),
           _aci("", ["userPassword"], "everyone changes their own password", "write", "self")]
    )  # fmt: skip


INDEX_TYPES = ("eq", "pres", "sub", "approx")


def ldap_dirsrv_indexes(indexes, backend_dn):
    """ldap_server_indexes (slapd's olcDbIndex lines, "cn,uid eq") as 389 Directory
    Server's index entries under BACKEND_DN for ldap_tree: each attribute gains the listed
    types (merged: 389's default indexes keep the types they have), and a new index entry
    is made as dsconf backend index add makes one (nsIndex, nsSystemIndex false)."""
    from ansible.errors import AnsibleFilterError

    types = {}
    for line in indexes or ():
        attrs, _, kinds = str(line).strip().partition(" ")
        kinds = [k.strip() for k in kinds.split(",") if k.strip()] or ["eq"]
        unknown = sorted(set(kinds) - set(INDEX_TYPES))
        if unknown or not attrs:
            raise AnsibleFilterError(
                f"ldap_dirsrv_indexes: {line!r} is not 'ATTR[,ATTR] TYPE[,TYPE]' of {', '.join(INDEX_TYPES)}"
            )
        for attr in attrs.split(","):
            have = types.setdefault(attr.strip(), [])
            have += [k for k in kinds if k not in have]
    return [
        {
            "dn": f"cn={attr},cn=index,{backend_dn}",
            "attributes": {"nsIndexType": kinds},
            "merge": ["nsIndexType"],
            "initial": {"objectClass": ["top", "nsIndex"], "cn": [attr], "nsSystemIndex": ["false"]},
        }
        for attr, kinds in types.items()
    ]


def ldap_server_ids(hosts):
    """{host: its olcServerID} of the directory's servers: a number of 1 to 4095 by the
    host's inventory name, so it stays whatever servers join or leave. slapd tells the
    servers' changes apart by it (slapd-config(5), olcServerID): two that share one take
    the other's changes for their own and never read them, with nothing said. So a name
    that gives the number another has is refused."""
    import hashlib

    from ansible.errors import AnsibleFilterError

    ids, of = {}, {}
    for host in sorted(set(hosts or [])):
        number = int(hashlib.md5(host.encode(), usedforsecurity=False).hexdigest()[:8], 16) % 4095 + 1
        if number in of:
            raise AnsibleFilterError(
                f"the directory servers {of[number]} and {host} get one server ID ({number}) from their"
                " inventory names, and would not replicate to each other: make another host the second"
                " server, or give one of them another inventory name"
            )
        ids[host], of[number] = number, host
    return ids


class FilterModule:
    def filters(self):
        return {
            "directory_entries": directory_entries,
            "directory_mirrored": directory_mirrored,
            "directory_local_leftovers": directory_local_leftovers,
            "directory_lost_memberships": directory_lost_memberships,
            "ldap_server_ids": ldap_server_ids,
            "ldap_reader_dn": ldap_reader_dn,
            "ldap_policy_dn": ldap_policy_dn,
            "ldap_dirsrv_acis": ldap_dirsrv_acis,
            "ldap_dirsrv_indexes": ldap_dirsrv_indexes,
        }
