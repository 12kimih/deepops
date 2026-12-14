"""The directory as 389 Directory Server takes it (plugins/filter/directory.py with
server "389ds", roles/ldap_server on the RHEL family): the same tree, its password policy
as 389's passwordPolicy attributes, nsAccountLock where slapd has pwdEndTime, the access
rules and indexes as 389 entries, and ldap_tree's handling of what only 389 needs."""

import importlib.util
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402
from ansible_yaml import load as load_yaml  # noqa: E402


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


directory = load("directory", "plugins/filter/directory.py")
sys.modules.setdefault("ldap", types.ModuleType("ldap"))
tree = in_tree.load("roles/ldap_server/library/ldap_tree.py")
VARS = load_yaml("roles/ldap_server/vars/main.yml")

SUFFIX = "dc=example,dc=internal"
PEOPLE = {
    "alice": {"uid": 1001, "name": "Alice Example"},
    "bob": {"uid": 1002},
    "carol": {"uid": 1003, "status": "left"},
}
TODAY = 20800
BACKEND = "cn=userroot,cn=ldbm database,cn=plugins,cn=config"


def build(**kw):
    kw.setdefault("today", TODAY)
    kw.setdefault("server", "389ds")
    return directory.directory_entries(PEOPLE, SUFFIX, readers={"sssd": "x"}, **kw)


def entry(result, dn):
    return next(e for e in result["entries"] if e["dn"] == dn)


def policy(result, name="people"):
    return entry(result, f"cn={name},ou=policies,{SUFFIX}")["attributes"]


def refused(**kw):
    from ansible.errors import AnsibleFilterError

    with unittest.TestCase().assertRaises(AnsibleFilterError) as caught:
        build(**kw)
    return str(caught.exception)


class Tree(unittest.TestCase):
    def test_people_point_at_the_people_policy_and_have_no_end_time(self):
        alice = entry(build(), f"uid=alice,ou=people,{SUFFIX}")["attributes"]
        self.assertEqual(alice["pwdPolicySubentry"], [f"cn=people,ou=policies,{SUFFIX}"])
        self.assertNotIn("pwdEndTime", alice, "389's schema has no pwdEndTime")
        self.assertEqual(alice["nsAccountLock"], [])

    def test_someone_who_left_is_locked(self):
        carol = entry(build(), f"uid=carol,ou=people,{SUFFIX}")["attributes"]
        self.assertEqual(
            (carol["nsAccountLock"], carol["shadowExpire"], carol["userPassword"]), (["true"], ["1"], [])
        )
        self.assertNotIn("pwdEndTime", carol)

    def test_an_end_day_locks_from_that_day_on(self):
        for day, lock in ((TODAY + 1, []), (TODAY, ["true"]), (TODAY - 5, ["true"])):
            alice = entry(build(ends={"alice": day}), f"uid=alice,ou=people,{SUFFIX}")["attributes"]
            self.assertEqual((alice["shadowExpire"], alice["nsAccountLock"]), ([str(day)], lock), day)

    def test_groups_take_a_structural_class(self):
        got = build(groups=[{"name": "dockerusers", "gid": 4000, "members": ["alice"]}])
        for dn in (f"cn=alice,ou=groups,{SUFFIX}", f"cn=dockerusers,ou=groups,{SUFFIX}"):
            self.assertEqual(entry(got, dn)["attributes"]["objectClass"], ["groupOfNames", "posixGroup"])

    def test_readers_keep_their_policy(self):
        sssd = entry(build(), f"cn=sssd,ou=services,{SUFFIX}")["attributes"]
        self.assertEqual(sssd["pwdPolicySubentry"], [f"cn=services,ou=policies,{SUFFIX}"])

    def test_openldap_is_unchanged(self):
        got = directory.directory_entries(PEOPLE, SUFFIX, readers={"sssd": "x"})
        alice = entry(got, f"uid=alice,ou=people,{SUFFIX}")["attributes"]
        self.assertNotIn("pwdPolicySubentry", alice)
        self.assertNotIn("nsAccountLock", alice)
        self.assertEqual(
            entry(got, f"cn=alice,ou=groups,{SUFFIX}")["attributes"]["objectClass"], ["posixGroup"]
        )
        self.assertIn("pwdPolicy", policy(got)["objectClass"])

    def test_an_unknown_server_is_refused(self):
        self.assertIn("server is one of", refused(server="ad"))


class Policy(unittest.TestCase):
    def test_policy_entries_are_389_password_policies(self):
        got = build()
        for name in ("people", "services"):
            attrs = policy(got, name)
            self.assertEqual(attrs["objectClass"], ["top", "ldapSubEntry", "passwordPolicy"])
            self.assertEqual(attrs["cn"], [name])
            self.assertFalse(
                any(k.startswith("pwd") for k in attrs), "no pwdPolicy attribute in 389's schema"
            )
            self.assertEqual({k: v for k, v in attrs.items() if v and k not in ("objectClass", "cn")}, {})

    def test_the_policy_maps_onto_389s_attributes(self):
        got = build(policy={"pwdLockout": True, "pwdMaxFailure": 10, "pwdFailureCountInterval": 900,
                            "pwdLockoutDuration": 900, "pwdCheckQuality": 2, "pwdMinLength": 12,
                            "pwdInHistory": 5, "pwdMaxAge": 0, "pwdMustChange": False})  # fmt: skip
        attrs = {k: v for k, v in policy(got).items() if v and k not in ("objectClass", "cn")}
        self.assertEqual(attrs, {
            "passwordLockout": ["on"], "passwordMaxFailure": ["10"], "passwordResetFailureCount": ["900"],
            "passwordUnlock": ["on"], "passwordLockoutDuration": ["900"], "passwordCheckSyntax": ["on"],
            "passwordMinCategories": ["0"], "passwordMinLength": ["12"], "passwordHistory": ["on"],
            "passwordInHistory": ["5"], "passwordExp": ["off"], "passwordMustChange": ["off"],
        })  # fmt: skip
        self.assertEqual(policy(got, "services")["passwordLockout"], [], "the readers' policy has no checks")

    def test_a_lockout_of_no_duration_waits_for_an_operator(self):
        attrs = policy(build(policy={"pwdLockout": True, "pwdLockoutDuration": 0}))
        self.assertEqual((attrs["passwordUnlock"], attrs["passwordLockoutDuration"]), (["off"], []))

    def test_what_ppolicy_leaves_out_keeps_ppolicys_meaning(self):
        attrs = policy(build(policy={"pwdLockout": True, "pwdMaxFailure": 5, "pwdCheckQuality": 1}))
        self.assertEqual(
            (
                attrs["passwordLockout"],
                attrs["passwordResetFailureCount"],
                attrs["passwordUnlock"],
                attrs["passwordMinLength"],
            ),
            (["on"], ["2147483647"], ["off"], ["2"]),
            "failures never forgotten, locked until an operator, no minimum length",
        )
        for policy_ in (
            {"pwdLockout": True},
            {"pwdLockout": True, "pwdMaxFailure": 0},
            {"pwdLockout": "FALSE", "pwdMaxFailure": 3},
        ):
            self.assertEqual(policy(build(policy=policy_))["passwordLockout"], ["off"], policy_)
        interval = policy(
            build(policy={"pwdLockout": True, "pwdMaxFailure": 5, "pwdFailureCountInterval": 0})
        )
        self.assertEqual(interval["passwordResetFailureCount"], ["2147483647"])

    def test_every_settable_attribute_is_declared_so_one_dropped_is_removed(self):
        attrs = policy(build())
        for name in directory.DIRSRV_POLICY_ATTRIBUTES:
            self.assertEqual(attrs[name], [], name)

    def test_what_389_has_no_equivalent_for_is_refused(self):
        for name in ("pwdMaxLength", "pwdSafeModify", "pwdMaxIdle", "pwdGraceExpiry"):
            self.assertIn(f"{name} has no equivalent", refused(policy={name: 1}))
        self.assertIn(
            "pwdFailureCountInterval is 0 to 2147483647", refused(policy={"pwdFailureCountInterval": -1})
        )
        self.assertIn("pwdInHistory is 0 to 24", refused(policy={"pwdInHistory": 30}))
        self.assertIn("takes a number", refused(policy={"pwdMinLength": "twelve"}))

    def test_refused_passwords_are_389s_dictionary_check(self):
        attrs = policy(build(policy={"pwdCheckQuality": 2}, checker="/etc/dirsrv/refused-passwords"))
        self.assertEqual((attrs["passwordDictCheck"], attrs["passwordDictPath"]),
                         (["on"], ["/etc/dirsrv/refused-passwords"]))  # fmt: skip
        self.assertIn("pwdCheckQuality 1 or 2", refused(checker="/etc/dirsrv/refused-passwords"))


class Access(unittest.TestCase):
    ACIS = directory.ldap_dirsrv_acis(SUFFIX, VARS["ldap_server_dirsrv_read_attributes"])

    def test_no_negation_and_no_wildcard(self):
        for aci in self.ACIS:
            self.assertNotIn("!=", aci)
            self.assertNotIn('targetattr = "*"', aci)
            self.assertNotIn("ldap:///anyone", aci, "nothing to anonymous")

    def test_passwords_are_written_by_their_owner_only_and_read_by_no_one(self):
        self.assertNotIn("userPassword", VARS["ldap_server_dirsrv_read_attributes"])
        writes = [a for a in self.ACIS if "allow (write)" in a]
        self.assertEqual(
            writes, [a for a in writes if 'targetattr = "userPassword"' in a and "ldap:///self" in a]
        )
        self.assertEqual(len(writes), 1)

    def test_readers_entries_are_their_own(self):
        services = [a for a in self.ACIS if f"ou=services,{SUFFIX}" in a]
        self.assertEqual(len(services), 1)
        self.assertIn("ldap:///self", services[0])
        for ou in ("people", "groups", "netgroups", "policies"):
            self.assertEqual(len([a for a in self.ACIS if f'"ldap:///ou={ou},{SUFFIX}"' in a]), 1, ou)

    def test_every_attribute_of_the_tree_is_readable(self):
        got = build(policy={"pwdMaxFailure": 3, "pwdMinLength": 12}, ends={"alice": TODAY + 1},
                    groups=[{"name": "g", "gid": 4000, "members": ["alice"]}], netgroups=[{"name": "n", "users": ["alice"]}])  # fmt: skip
        declared = {a for e in got["entries"] for a in e["attributes"]} - {"userPassword"}
        readable = {a.lower() for a in VARS["ldap_server_dirsrv_read_attributes"]}
        self.assertEqual(sorted(a for a in declared if a.lower() not in readable), [])


class Indexes(unittest.TestCase):
    def test_slapd_lines_become_389_index_entries(self):
        got = directory.ldap_dirsrv_indexes(
            ["objectClass eq", "cn,uid eq", "uidNumber eq,pres", "uid sub"], BACKEND
        )
        by_dn = {e["dn"]: e for e in got}
        self.assertEqual(by_dn[f"cn=uid,cn=index,{BACKEND}"]["attributes"], {"nsIndexType": ["eq", "sub"]})
        self.assertEqual(
            by_dn[f"cn=uidNumber,cn=index,{BACKEND}"]["attributes"], {"nsIndexType": ["eq", "pres"]}
        )
        for e in got:
            self.assertEqual(e["merge"], ["nsIndexType"], "the default indexes keep their types")
            self.assertEqual(e["initial"]["objectClass"], ["top", "nsIndex"])
            self.assertEqual(e["initial"]["nsSystemIndex"], ["false"])

    def test_the_roles_indexes_are_understood(self):
        got = directory.ldap_dirsrv_indexes(
            load_yaml("roles/ldap_server/defaults/main.yml")["ldap_server_indexes"], BACKEND
        )
        self.assertEqual(
            sorted(e["dn"].split(",")[0] for e in got),
            sorted(
                f"cn={a}"
                for a in ("objectClass", "cn", "uid", "uidNumber", "gidNumber", "member", "memberUid")
            ),
        )

    def test_an_unknown_type_is_refused(self):
        from ansible.errors import AnsibleFilterError

        with self.assertRaises(AnsibleFilterError):
            directory.ldap_dirsrv_indexes(["uid fuzzy"], BACKEND)


class LdapTree(unittest.TestCase):
    def test_initial_attributes_only_when_added(self):
        add = tree.new_entry(
            {"nsIndexType": ["eq"]}, {"objectClass": ["top", "nsIndex"], "cn": ["uidNumber"]}
        )
        self.assertEqual(add, {"objectClass": ["top", "nsIndex"], "cn": ["uidNumber"], "nsIndexType": ["eq"]})
        self.assertEqual(tree.changes({"nsindextype": ["eq", "pres"]}, {"nsIndexType": ["eq"]}, ["nsIndexType"]), [],
                         "a merged attribute keeps the server's other values")  # fmt: skip

    def test_a_new_entry_with_a_password_gets_an_unusable_one(self):
        self.assertEqual(tree.new_entry({"cn": ["sssd"], "sn": []}, password=True),
                         {"cn": ["sssd"], "userPassword": [tree.UNUSABLE]})  # fmt: skip

    def test_every_search_asks_for_subentries(self):
        self.assertEqual(tree.EVERY, "(|(objectClass=*)(objectClass=ldapSubEntry))")


if __name__ == "__main__":
    unittest.main()
