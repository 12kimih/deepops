"""A stand-in for python-ldap, for running roles/ldap_server/library/ldap_tree.py in the
tests: the calls ldap_tree makes, over a tree kept in the JSON file FAKE_LDAP_STATE
({dn: {attribute: [values]}}), read at connect and written at each change."""

import json
import os
import sys
import types

SCOPE_BASE, SCOPE_ONELEVEL = 0, 1
MOD_ADD, MOD_DELETE, MOD_REPLACE = 0, 1, 2


class LDAPError(Exception):
    pass


class NO_SUCH_OBJECT(LDAPError):
    pass


class INVALID_CREDENTIALS(LDAPError):
    pass


def _str2dn(dn):
    return [[(part.split("=", 1)[0].strip(), part.split("=", 1)[1].strip(), 1)] for part in dn.split(",")]


def _key(dn):
    return ",".join(f"{a.lower()}={v.lower()}" for [(a, v, _)] in _str2dn(dn))


dn = types.SimpleNamespace(str2dn=_str2dn)
modlist = types.ModuleType("ldap.modlist")
modlist.addModlist = lambda entry: list(entry.items())
sasl = types.ModuleType("ldap.sasl")
sasl.external = lambda: None
sys.modules["ldap.modlist"], sys.modules["ldap.sasl"] = modlist, sasl


class _Connection:
    def __init__(self):
        self.path = os.environ["FAKE_LDAP_STATE"]
        with open(self.path) as f:
            self.tree = json.load(f)

    def _save(self):
        with open(self.path, "w") as f:
            json.dump(self.tree, f, indent=1, sort_keys=True)

    def _find(self, name):
        return next((d for d in self.tree if _key(d) == _key(name)), None)

    def sasl_interactive_bind_s(self, who, auth):
        pass

    def simple_bind_s(self, who, secret):
        found = self._find(who)
        if found is None or self.tree[found].get("userPassword") != [secret]:
            raise INVALID_CREDENTIALS({"desc": "Invalid credentials"})

    def unbind_s(self):
        pass

    def search_s(self, base, scope, filterstr, attrlist):
        found = self._find(base)
        if found is None:
            raise NO_SUCH_OBJECT({"desc": "No such object"})
        if scope == SCOPE_BASE:
            return [(found, {k: [v.encode() for v in vs] for k, vs in self.tree[found].items()})]
        return [
            (d, {}) for d in self.tree if _key(d).split(",", 1)[-1] == _key(found) and _key(d) != _key(found)
        ]

    def add_s(self, name, entry):
        self.tree[name] = {k: [v.decode() for v in vs] for k, vs in entry}
        self._save()

    def modify_s(self, name, mods):
        attrs = self.tree[self._find(name)]
        for op, attr, values in mods:
            if op == MOD_DELETE:
                attrs.pop(attr, None)
            elif op == MOD_ADD:
                attrs.setdefault(attr, []).extend(v.decode() for v in values)
            else:
                attrs[attr] = [v.decode() for v in values]
        self._save()

    def delete_s(self, name):
        del self.tree[self._find(name)]
        self._save()

    def passwd_s(self, name, old, new):
        self.tree[self._find(name)]["userPassword"] = [new]
        self._save()


def initialize(uri):
    return _Connection()
