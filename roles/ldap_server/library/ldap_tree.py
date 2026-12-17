#!/usr/bin/python
"""Make LDAP entries match a declaration, over ldapi as root (SASL EXTERNAL)."""

DOCUMENTATION = r"""
module: ldap_tree
short_description: Declare LDAP entries and their attributes; add, modify and prune to match
description:
  - Each entry in I(entries) is added when missing; each attribute it lists is made exactly
    the listed values (an empty list removes the attribute); attributes it does not list
    are left alone. One modify per entry, so values slapd checks together (a TLS
    certificate and its key) change together.
  - An attribute in an entry's C(merge) list only gains values, never loses one: the
    missing ones are added (an LDAP add, which cn=config needs for olcModuleLoad, whose
    values it cannot delete). A value matches one slapd numbered ({1}ppolicy).
  - Operational attributes an entry lists (pwdEndTime) are read and set like the others.
  - An entry's C(initial) attributes are set only when the entry is added, never compared
    afterwards: what a configuration entry the server may already hold must have to be
    made (an index's objectClass and nsSystemIndex).
  - LDAP subentries (objectClass ldapSubEntry, 389 Directory Server's password policies)
    are read, and pruned, like any entry: every search asks for them too.
  - An attribute in an entry's C(fixed) list is never changed on an entry the directory
    has: a value there other than the declared one fails the run before any change,
    naming each such entry (a person's uidNumber and gidNumber, which the files on shared
    storage carry). Setting one the entry lacks is no change of it.
  - Under each DN in I(prune), children no entry declares are deleted; under each DN in
    I(report) they are only returned (C(undeclared)).
  - Each DN in I(remove) is deleted where it exists (a person purged from the roster),
    never reported as undeclared.
  - I(refuse_prune) maps a DN of I(prune) to a reason: a prune that would delete any child
    there fails the run before any change, naming the reason and the children.
  - I(secrets) maps a DN to attributes whose values are secret (password hashes): they
    join that entry's attributes, kept out of every log. I(passwords) maps a DN to its
    password, checked with a bind and set with the password modify operation when the
    bind fails, so the server hashes it (olcPasswordHash). A new entry with a password
    gets an unusable one until then.
  - Works on cn=config as on data. Supports check mode; values are never returned.
  - Needs python3-ldap on the host.
options:
  uri:
    type: str
    default: ldapi:///
  entries:
    type: list
    elements: dict
    default: []
  secrets:
    type: dict
    default: {}
  prune:
    type: list
    elements: str
    default: []
  report:
    type: list
    elements: str
    default: []
  remove:
    type: list
    elements: str
    default: []
  refuse_prune:
    type: dict
    default: {}
  passwords:
    type: dict
    default: {}
"""

RETURN = r"""
added:
  description: DNs added.
  type: list
modified:
  description: DN -> the attribute names changed.
  type: dict
deleted:
  description: DNs deleted (pruned).
  type: list
passwords_set:
  description: DNs whose password was set.
  type: list
no_password:
  description: The entries marked C(password_due) that hold no password; whoever they are cannot log in with one.
  returned: always
  type: list
undeclared:
  description: Children of a I(report) DN that no entry declares.
  type: list
"""

import re

from ansible.module_utils import deepops_diff
from ansible.module_utils.basic import AnsibleModule, missing_required_lib

try:
    import ldap
    import ldap.modlist
    import ldap.sasl

    HAS_LDAP = True
except ImportError:
    HAS_LDAP = False

# An unusable password for a new entry whose password is set right after (no crypt
# hash is "*"), so it never exists without one or with a guessable one.
UNUSABLE = "{CRYPT}*"


def norm(dn):
    """A DN for comparison: lowercase, no spaces around separators."""
    return ",".join("+".join(f"{a.lower()}={v.lower()}" for a, v, _ in rdn) for rdn in ldap.dn.str2dn(dn))


def depth(dn):
    return len(ldap.dn.str2dn(dn))


ORDERED = re.compile(r"^\{\d+\}")
# Every entry, LDAP subentries too: 389 Directory Server returns an ldapSubEntry only to a
# filter that names its objectClass; a server without that class matches the first term.
EVERY = "(|(objectClass=*)(objectClass=ldapSubEntry))"


# An entry is of its classes' superiors too, up to top (RFC 4512 2.4.1), declared or not:
# 389 Directory Server writes them into the entry, OpenLDAP keeps what was sent.
SUPERIORS = {"inetorgperson": ("organizationalperson", "person"), "organizationalperson": ("person",)}


def classes(values):
    """The object classes VALUES say, lowercase, without those the others imply."""
    said = {str(v).lower() for v in values}
    return said - {"top"} - {s for v in said for s in SUPERIORS.get(v, ())}


def changes(current, attributes, merge=()):
    """[(op, name, values)]: what makes CURRENT ({lower name: [str]}) the declared
    ATTRIBUTES; op is "replace" (the values, or none to remove it) or, for a merged
    attribute, "add" (only the missing values). A pure function, for the tests."""
    out = []
    for name, values in attributes.items():
        values = [str(v) for v in values]
        have = current.get(name.lower(), [])
        if name in merge:
            known = set(have) | {ORDERED.sub("", v) for v in have}
            missing = [v for v in values if v not in known]
            if missing:
                out.append(("add", name, missing))
            continue
        said = classes if name.lower() == "objectclass" else set
        if said(have) != said(values):
            out.append(("replace", name, values))
    return out


def new_entry(attributes, initial=None, password=False):
    """The attributes an entry is added with: the declared ATTRIBUTES that have values and
    its INITIAL ones, with an unusable password when PASSWORD (one set right after) and
    none is declared. A pure function, for the tests."""
    add = {k: [str(v) for v in vs] for k, vs in {**(initial or {}), **attributes}.items() if vs}
    if password and "userPassword" not in add:
        add["userPassword"] = [UNUSABLE]
    return add


def renumbered(current, attributes, fixed=()):
    """[(name, have, want)] for each FIXED attribute that CURRENT ({lower name: [str]},
    an entry the directory has) holds with other values than ATTRIBUTES declares. One
    the entry lacks is not renumbered. A pure function, for the tests."""
    out = []
    for name in fixed:
        have = sorted(current.get(name.lower(), []))
        want = sorted(str(v) for v in attributes.get(name, []))
        if have and have != want:
            out.append((name, ", ".join(have), ", ".join(want) or "none"))
    return out


def renumber_refusal(entries, read):
    """The message refusing ENTRIES (the declaration) that would renumber an entry the
    directory has (READ(dn, names): its attributes, or None), or "" when none would."""
    found = []
    for entry in entries:
        if entry.get("fixed"):
            current = read(entry["dn"], list(entry["fixed"])) or {}
            found += [
                f"{entry['dn']}: {name} is {have} here and {want} in the declaration"
                for name, have, want in renumbered(current, entry.get("attributes") or {}, entry["fixed"])
            ]
    return f"{'; '.join(found)}. {RENUMBER_HELP}" if found else ""


RENUMBER_HELP = (
    "A new number would leave every file the old one owns on shared storage to whoever"
    " holds that number next. Make the roster say what the directory has (a person's uid"
    " and gid: scripts/deepops/people.py import drafts both from getent passwd and group),"
    " or move the files to the new numbers and change the entry by hand first"
    " (docs/deepops/accounts.md, A person's own group)."
)


def main():
    module = AnsibleModule(
        argument_spec={
            "uri": {"type": "str", "default": "ldapi:///"},
            "entries": {"type": "list", "elements": "dict", "default": []},
            "secrets": {"type": "dict", "default": {}, "no_log": True},
            "prune": {"type": "list", "elements": "str", "default": []},
            "report": {"type": "list", "elements": "str", "default": []},
            "remove": {"type": "list", "elements": "str", "default": []},
            "refuse_prune": {"type": "dict", "default": {}},
            "passwords": {"type": "dict", "default": {}, "no_log": True},
        },
        supports_check_mode=True,
    )
    if not HAS_LDAP:
        module.fail_json(msg=missing_required_lib("python3-ldap"))
    p, check = module.params, module.check_mode
    result = {
        "added": [],
        "modified": {},
        "deleted": [],
        "passwords_set": [],
        "undeclared": [],
        "no_password": [],
    }
    try:
        conn = ldap.initialize(p["uri"])
        conn.sasl_interactive_bind_s("", ldap.sasl.external())

        def read(dn, names):
            # Every user attribute, and the declared ones by name: an operational one
            # comes back only when asked for.
            try:
                [(_, attrs)] = conn.search_s(dn, ldap.SCOPE_BASE, EVERY, ["*", *names])
            except ldap.NO_SUCH_OBJECT:
                return None
            return {k.lower(): [v.decode() for v in vs] for k, vs in attrs.items()}

        declared = {norm(e["dn"]) for e in p["entries"]}
        removed = {norm(dn) for dn in p["remove"]} - declared

        def undeclared(base):
            try:
                children = conn.search_s(base, ldap.SCOPE_ONELEVEL, EVERY, ["1.1"])
            except ldap.NO_SUCH_OBJECT:
                return []
            return [dn for dn, _ in sorted(children, key=lambda c: -depth(c[0]))
                    if norm(dn) not in declared | removed]  # fmt: skip

        refused = [
            f"{base}: {reason}, so the prune would delete {', '.join(dns)}"
            for base, reason in sorted(p["refuse_prune"].items())
            if (dns := undeclared(base))
        ]
        # A renumbering is refused like a prune: before anything changes.
        refused += [why for why in [renumber_refusal(p["entries"], read)] if why]
        if refused:
            conn.unbind_s()
            module.fail_json(msg="The directory was not changed. " + " ".join(refused), **result)

        for entry in sorted(p["entries"], key=lambda e: depth(e["dn"])):
            dn = entry["dn"]
            attrs = {**(entry.get("attributes") or {}), **(p["secrets"].get(dn) or {})}
            current = read(dn, sorted(attrs))
            if entry.get("password_due") and not attrs.get(
                "userPassword", (current or {}).get("userpassword")
            ):
                result["no_password"].append(dn)
            if current is None:
                add = {
                    k: [v.encode() for v in vs]
                    for k, vs in new_entry(attrs, entry.get("initial"), dn in p["passwords"]).items()
                }
                result["added"].append(dn)
                if not check:
                    conn.add_s(dn, ldap.modlist.addModlist(add))
                continue
            todo = changes(current, attrs, entry.get("merge") or ())
            if todo:
                result["modified"][dn] = [name for _, name, _ in todo]
                mods = [
                    (ldap.MOD_ADD if op == "add" else ldap.MOD_REPLACE, name, [v.encode() for v in values])
                    if values
                    else (ldap.MOD_DELETE, name, None)
                    for op, name, values in todo
                ]
                if not check:
                    conn.modify_s(dn, mods)

        for dn, secret in sorted(p["passwords"].items()):
            if check and dn in result["added"]:
                result["passwords_set"].append(dn)
                continue
            probe = ldap.initialize(p["uri"])
            try:
                probe.simple_bind_s(dn, secret)
                continue
            except ldap.INVALID_CREDENTIALS:
                pass
            finally:
                probe.unbind_s()
            result["passwords_set"].append(dn)
            if not check:
                conn.passwd_s(dn, None, secret)

        for dn in sorted(p["remove"]):
            if norm(dn) in removed and read(dn, []) is not None:
                result["deleted"].append(dn)
                if not check:
                    conn.delete_s(dn)
        for base, remove in [(b, True) for b in p["prune"]] + [(b, False) for b in p["report"]]:
            for dn in undeclared(base):
                if not remove:
                    result["undeclared"].append(dn)
                    continue
                result["deleted"].append(dn)
                if not check:
                    conn.delete_s(dn)
        conn.unbind_s()
    except ldap.LDAPError as e:
        info = e.args[0] if e.args and isinstance(e.args[0], dict) else {"desc": str(e)}
        module.fail_json(msg=f"LDAP: {info.get('desc', '')} {info.get('info', '')}".strip(), **result)
    changed = bool(result["added"] or result["modified"] or result["deleted"] or result["passwords_set"])
    # Entry and attribute names only: values may be secrets.
    diff = deepops_diff.actions(
        [f"add {dn}" for dn in result["added"]]
        + [f"modify {dn}: {', '.join(names)}" for dn, names in result["modified"].items()]
        + [f"set the password of {dn}" for dn in result["passwords_set"]]
        + [f"delete {dn}" for dn in result["deleted"]]
    )
    module.exit_json(changed=changed, diff=diff if changed else {}, **result)


if __name__ == "__main__":
    main()
