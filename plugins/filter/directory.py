"""The LDAP directory a people roster declares (roles/ldap_server, docs/deepops/accounts.md).

    {{ people | directory_entries(suffix, groups=directory_groups,
                                  netgroups=directory_netgroups, readers=ldap_reader_passwords,
                                  shadow=getent_shadow, ends=people_login_ends,
                                  policy=ldap_server_password_policy,
                                  checker=ldap_server_password_checker) }}

gives {entries, secrets, passwords, prune, report} for library/ldap_tree.py (secrets
and passwords are the values never to log). The tree is RFC 2307,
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
                  password.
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
their branch is removed. People are never removed: an entry the roster does not know is
reported, so the roster gains it (status: left) instead.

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

Passwords: with SHADOW (getent_shadow of the account source, while NIS is the source of
truth) each active person the source holds gets that hash as {CRYPT} (none if it is
locked there); without it the directory owns passwords (users change them with passwd).
Left people's are always removed.
"""

import importlib.util
import sys
from pathlib import Path

UID_MIN = 1000
OUS = ("people", "groups", "netgroups", "services", "policies")
# The pwdPolicy attributes a policy may set (slapo-ppolicy(5), OpenLDAP 2.6); pwdAttribute
# is always userPassword, the only one the overlay accepts.
POLICY_ATTRIBUTES = (
    "pwdMinAge", "pwdMaxAge", "pwdInHistory", "pwdCheckQuality", "pwdMinLength", "pwdMaxLength",
    "pwdExpireWarning", "pwdGraceAuthnLimit", "pwdGraceExpiry", "pwdLockout", "pwdLockoutDuration",
    "pwdMaxFailure", "pwdFailureCountInterval", "pwdMustChange", "pwdAllowUserChange", "pwdSafeModify",
    "pwdMaxRecordedFailure", "pwdMinDelay", "pwdMaxDelay", "pwdMaxIdle",
)  # fmt: skip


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


def _usable(hash_):
    """A crypt(3) hash a bind can verify: not locked (!), not disabled (*), not empty."""
    return isinstance(hash_, str) and hash_.startswith("$")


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


def directory_entries(
    people,
    suffix,
    groups=(),
    netgroups=(),
    readers=None,
    home_root="/home",
    shell="/bin/bash",
    nologin="/usr/sbin/nologin",
    shadow=None,
    exclusive=True,
    ends=None,
    policy=None,
    checker="",
    allow_empty=(),
    host_password=(),
):
    from ansible.errors import AnsibleFilterError

    people = people or {}
    active = {n: p or {} for n, p in people.items() if (p or {}).get("status", "active") == "active"}
    problems, secrets = [], {}
    entries = [
        {"dn": f"ou={ou},{suffix}", "attributes": {"objectClass": ["organizationalUnit"], "ou": [ou]}}
        for ou in OUS
    ]
    unknown = sorted(set(policy or {}) - set(POLICY_ATTRIBUTES))
    if unknown:
        problems.append(f"password policy: not a pwdPolicy attribute: {', '.join(unknown)}")
    if checker and int((policy or {}).get("pwdCheckQuality", 0)) not in (1, 2):
        # slapo-ppolicy(5): the module "will be called to further check a new password if
        # pwdCheckQuality is set to one (1) or two (2)".
        problems.append("password policy: a check module runs only with pwdCheckQuality 1 or 2")
    for name, attrs, check in (("people", policy or {}, checker), ("services", {}, "")):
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
    own = {}  # a person's own group's GID -> its login
    for login, p in sorted(people.items()):
        p = p or {}
        gid = str(gid_of(p))
        if gid in own:
            problems.append(f"{login}: own group GID {gid} is also {own[gid]}'s")
        own.setdefault(gid, login)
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
        dn = _dn(f"uid={login}", "ou=people", suffix)
        if login in active:
            day = (ends or {}).get(login, "")
            attrs |= {
                "loginShell": [p.get("shell") or shell],
                "shadowExpire": [str(day)] if day != "" else [],
                "pwdEndTime": [_end_time(day)] if day != "" else [],
            }
            # Mirrored only where the source has the account: one it no longer holds (its
            # local copy retired, playbooks/utilities/retire-local-accounts.yml) keeps
            # the password the directory has; a locked one is locked here too.
            # HOST_PASSWORD's accounts have theirs in each host's files alone.
            if login in host_password:
                attrs["userPassword"] = []
            elif shadow is not None and login in shadow:
                hash_ = (shadow[login] or [""])[0]
                if _usable(hash_):
                    secrets[dn] = {"userPassword": [f"{{CRYPT}}{hash_}"]}
                else:
                    attrs["userPassword"] = []
        else:
            # Expiry stops every login SSSD checks (ldap_account_expire_policy shadow), SSH
            # keys too; no password, and the end time, stop every bind (Grafana's).
            attrs |= {"loginShell": [nologin], "shadowExpire": ["1"], "pwdEndTime": [_end_time(1)],
                      "userPassword": []}  # fmt: skip
        entries.append({"dn": dn, "attributes": attrs, "fixed": PERSON_FIXED})
        entries.append(
            {
                "dn": _dn(f"cn={login}", "ou=groups", suffix),
                "attributes": {"objectClass": ["posixGroup"], "cn": [login], "gidNumber": [gid]},
                "fixed": GROUP_FIXED,
            }
        )

    for g in groups or ():
        gid, members = str(g["gid"]), list(g.get("members") or [])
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
                "objectClass": ["posixGroup"],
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
    if problems:
        raise AnsibleFilterError("the directory cannot be built:\n  " + "\n  ".join(problems))
    return {
        "entries": entries,
        "secrets": secrets,
        "passwords": passwords,
        "prune": [f"ou={ou},{suffix}" for ou in OUS if ou != "people"],
        "report": [f"ou=people,{suffix}"],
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


def _ldap_value(value):
    """A policy value as LDAP writes it: booleans TRUE or FALSE, numbers as digits."""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    return str(value)


def ldap_reader_dn(name, suffix):
    """The DN a reader (sssd, grafana) binds as."""
    return _dn(f"cn={name}", "ou=services", suffix)


class FilterModule:
    def filters(self):
        return {
            "directory_entries": directory_entries,
            "directory_local_leftovers": directory_local_leftovers,
            "ldap_reader_dn": ldap_reader_dn,
            "ldap_policy_dn": ldap_policy_dn,
        }
