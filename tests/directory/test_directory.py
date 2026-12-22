"""plugins/filter/directory.py (the tree a roster declares) and ldap_tree's comparison."""

import importlib.util
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


directory = load("directory", "plugins/filter/directory.py")
# ldap_tree imports python-ldap only to talk to a server; changes() needs none of it.
sys.modules.setdefault("ldap", types.ModuleType("ldap"))
tree = in_tree.load("roles/ldap_server/library/ldap_tree.py")

SUFFIX = "dc=example,dc=internal"
PEOPLE = {
    "alice": {"uid": 1001, "name": "Alice Example", "roles": ["admin"]},
    "bob": {"uid": 1002, "shell": "/bin/zsh", "name": "Bob Kim"},
    "carol": {"uid": 1003, "status": "left"},
}
SHADOW = {"alice": ["$y$j9T$salt$hash", "19000"], "bob": ["!$6$locked", "19000"]}


def build(**kw):
    return directory.directory_entries(PEOPLE, SUFFIX, **kw)


def entry(result, dn):
    return next(e for e in result["entries"] if e["dn"] == dn)


class Tree(unittest.TestCase):
    def test_people_and_their_groups(self):
        got = build()
        alice = entry(got, f"uid=alice,ou=people,{SUFFIX}")["attributes"]
        self.assertEqual(alice["uidNumber"], ["1001"])
        self.assertEqual(alice["gidNumber"], ["1001"])
        self.assertEqual(alice["loginShell"], ["/bin/bash"])
        self.assertNotIn("userPassword", alice, "without a shadow source the directory keeps passwords")
        self.assertEqual(entry(got, f"cn=bob,ou=groups,{SUFFIX}")["attributes"]["gidNumber"], ["1002"])

    def test_someone_who_left_is_expired_not_removed(self):
        carol = entry(build(), f"uid=carol,ou=people,{SUFFIX}")["attributes"]
        self.assertEqual((carol["shadowExpire"], carol["userPassword"]), (["1"], []))
        self.assertEqual(carol["loginShell"], ["/usr/sbin/nologin"])
        self.assertIn(f"ou=people,{SUFFIX}", build()["report"])
        self.assertNotIn(f"ou=people,{SUFFIX}", build()["prune"], "people are never pruned")

    def test_someone_leaving_expires_on_their_day(self):
        got = build(ends={"alice": 20849, "bob": "", "carol": 1})
        alice = entry(got, f"uid=alice,ou=people,{SUFFIX}")["attributes"]
        bob = entry(got, f"uid=bob,ou=people,{SUFFIX}")["attributes"]
        self.assertEqual((alice["shadowExpire"], alice["loginShell"]), (["20849"], ["/bin/bash"]))
        self.assertEqual(bob["shadowExpire"], [], "no end clears an earlier expiry")

    def test_shadow_hashes_are_secrets_and_locked_ones_none(self):
        got = build(shadow=SHADOW)
        self.assertEqual(
            got["secrets"], {f"uid=alice,ou=people,{SUFFIX}": {"userPassword": ["{CRYPT}$y$j9T$salt$hash"]}}
        )
        self.assertEqual(entry(got, f"uid=bob,ou=people,{SUFFIX}")["attributes"]["userPassword"], [])
        self.assertNotIn("$y$", str(got["entries"]), "no hash among the logged entries")

    def test_an_account_whose_password_is_the_hosts_has_none_here(self):
        for shadow in (None, SHADOW):
            got = build(shadow=shadow, host_password=["alice"])
            self.assertEqual(entry(got, f"uid=alice,ou=people,{SUFFIX}")["attributes"]["userPassword"], [])
            self.assertNotIn(f"uid=alice,ou=people,{SUFFIX}", got["secrets"])

    def test_the_mirror_follows_the_people_whose_hash_a_run_copies(self):
        """directory_mirrored and directory_entries agree on whose password is the source's."""
        everyone = {login: ["$y$j9T$salt$hash"] for login in PEOPLE}
        for kept in ((), ("alice",)):
            copied = build(shadow=everyone, host_password=kept)["secrets"]
            want = {f"uid={n},ou=people,{SUFFIX}" for n in directory.directory_mirrored(PEOPLE, kept)}
            self.assertEqual(set(copied), want, kept)

    def test_someone_the_source_no_longer_holds_keeps_their_password(self):
        got = build(shadow={"alice": SHADOW["alice"]})
        self.assertNotIn("userPassword", entry(got, f"uid=bob,ou=people,{SUFFIX}")["attributes"])

    def test_gecos_only_when_ascii(self):
        # A name in Hangul: IA5 cannot hold it.
        got = directory.directory_entries({"dan": {"uid": 1004, "name": "\uae40\ub2e8"}}, SUFFIX)
        self.assertEqual(entry(got, f"uid=dan,ou=people,{SUFFIX}")["attributes"]["gecos"], [])

    def test_groups_netgroups_and_readers(self):
        got = build(
            groups=[{"name": "dockerusers", "gid": 4000, "members": ["alice"]}],
            netgroups=[{"name": "admins", "users": ["alice"]}],
            readers={"sssd": "secret"},
            exclusive=False,
        )
        group = entry(got, f"cn=dockerusers,ou=groups,{SUFFIX}")
        self.assertEqual((group["attributes"]["memberUid"], group["merge"]), (["alice"], ["memberUid"]))
        net = entry(got, f"cn=admins,ou=netgroups,{SUFFIX}")["attributes"]
        self.assertEqual(net["nisNetgroupTriple"], ["(,alice,)"])
        self.assertEqual(got["passwords"], {f"cn=sssd,ou=services,{SUFFIX}": "secret"})

    def test_an_empty_reader_password_stops_the_build(self):
        # Left out, cn=sssd was pruned and every node's SSSD bind failed.
        for empty in ("", "  \n", None):
            with (
                self.subTest(empty=empty),
                self.assertRaisesRegex(Exception, "reader sssd: an empty password"),
            ):
                build(readers={"sssd": empty, "grafana": "secret"})

    def test_conflicts_stop_the_build(self):
        bad = [
            {"name": "alice", "gid": 4000, "members": []},
            {"name": "x", "gid": 1002, "members": []},
            {"name": "y", "gid": 27, "members": []},
            {"name": "z", "gid": 4001, "members": ["carol"]},
        ]
        with self.assertRaises(Exception) as caught:
            build(groups=bad, netgroups=[{"name": "n", "users": ["nobody"]}])
        text = str(caught.exception)
        for part in ("a person's login", "bob's own group's", "below 1000", "carol", "nobody"):
            self.assertIn(part, text)

    def test_names_a_directory_takes_for_one_stop_the_build(self):
        # /etc/group held a lab's group and a person's own, alike but for their case: the
        # directory kept one entry, and the person's own GID had no name (2026-12-16).
        with self.assertRaisesRegex(Exception, "cn=ALICE,.* and cn=alice,.*upper from lower case"):
            build(groups=[{"name": "ALICE", "gid": 4000, "members": []}])

    def test_the_server_refuses_binds_past_the_end_day(self):
        got = build(ends={"alice": 20849, "bob": "", "carol": 1})
        attrs = {
            n: entry(got, f"uid={n},ou=people,{SUFFIX}")["attributes"] for n in ("alice", "bob", "carol")
        }
        self.assertEqual(attrs["alice"]["pwdEndTime"], ["20270131000000Z"], "00:00 UTC of shadow day 20849")
        self.assertEqual(attrs["bob"]["pwdEndTime"], [], "no end clears an earlier one")
        self.assertEqual(attrs["carol"]["pwdEndTime"], ["19700102000000Z"], "left: shadow day 1")

    def test_policies_people_from_the_setting_readers_never_locked(self):
        got = build(readers={"sssd": "secret"}, policy={"pwdLockout": True, "pwdMaxFailure": 10})
        people = entry(got, f"cn=people,ou=policies,{SUFFIX}")["attributes"]
        services = entry(got, f"cn=services,ou=policies,{SUFFIX}")["attributes"]
        self.assertEqual(
            (people["pwdLockout"], people["pwdMaxFailure"], people["pwdMinLength"]), (["TRUE"], ["10"], [])
        )
        self.assertEqual((services["pwdLockout"], services["pwdAttribute"]), ([], ["userPassword"]))
        reader = entry(got, f"cn=sssd,ou=services,{SUFFIX}")["attributes"]
        self.assertEqual(reader["pwdPolicySubentry"], [f"cn=services,ou=policies,{SUFFIX}"])
        self.assertIn(f"ou=policies,{SUFFIX}", got["prune"])
        empty = entry(build(), f"cn=people,ou=policies,{SUFFIX}")["attributes"]
        self.assertEqual(sorted(k for k, v in empty.items() if v and k.startswith("pwd")), ["pwdAttribute"])

    def test_a_check_module_on_people_only_and_only_where_it_runs(self):
        quality = {"pwdCheckQuality": 2}
        people = entry(build(policy=quality, checker="minQuality 0\n"), f"cn=people,ou=policies,{SUFFIX}")
        attrs = people["attributes"]
        self.assertIn("pwdPolicyChecker", attrs["objectClass"])
        self.assertEqual(
            (attrs["pwdUseCheckModule"], attrs["pwdCheckModuleArg"]), (["TRUE"], ["minQuality 0\n"])
        )
        services = entry(build(policy=quality, checker="minQuality 0\n"), f"cn=services,ou=policies,{SUFFIX}")
        self.assertNotIn("pwdPolicyChecker", services["attributes"]["objectClass"])
        off = entry(build(policy=quality), f"cn=people,ou=policies,{SUFFIX}")["attributes"]
        self.assertEqual((off["pwdUseCheckModule"], off["pwdCheckModuleArg"]), ([], []), "off removes them")
        self.assertNotIn("pwdPolicyChecker", off["objectClass"])
        with self.assertRaisesRegex(Exception, "pwdCheckQuality 1 or 2"):
            build(policy={}, checker="minQuality 0\n")

    def test_an_unknown_policy_attribute_stops_the_build(self):
        with self.assertRaises(Exception) as caught:
            build(policy={"pwdLockot": True})
        self.assertIn("pwdLockot", str(caught.exception))

    def test_reader_dn(self):
        self.assertEqual(directory.ldap_reader_dn("sssd", SUFFIX), f"cn=sssd,ou=services,{SUFFIX}")


class Changes(unittest.TestCase):
    def test_exact_values_and_removal(self):
        current = {"loginshell": ["/bin/bash"], "shadowexpire": ["1"], "cn": ["a"]}
        got = tree.changes(
            current, {"loginShell": ["/bin/zsh"], "shadowExpire": [], "cn": ["a"], "gecos": []}
        )
        self.assertEqual(got, [("replace", "loginShell", ["/bin/zsh"]), ("replace", "shadowExpire", [])])

    def test_classes_a_server_adds_are_no_change(self):
        # 389 DS writes the superior classes into each entry: every deploy rewrote all 708
        # of them and emptied every host's cache of accounts (2026-12-16).
        person = {"objectClass": ["inetOrgPerson", "posixAccount", "shadowAccount"]}
        have = ["inetOrgPerson", "posixAccount", "shadowAccount", "organizationalPerson", "top", "person"]
        self.assertEqual(tree.changes({"objectclass": have}, person), [])
        self.assertEqual(tree.changes({"objectclass": have[1:]}, person)[0][0], "replace", "one is missing")
        self.assertEqual(
            tree.changes({"objectclass": [*have, "posixGroup"]}, person)[0][0], "replace", "one is extra"
        )
        self.assertEqual(tree.changes({"objectclass": ["top", "a"]}, {"objectClass": ["a"]}), [])

    def test_merge_only_adds_and_objectclass_folds_case(self):
        current = {"memberuid": ["bob"], "objectclass": ["posixgroup"]}
        got = tree.changes(
            current, {"memberUid": ["alice"], "objectClass": ["posixGroup"]}, merge=["memberUid"]
        )
        self.assertEqual(
            got, [("add", "memberUid", ["alice"])], "an add of the missing value, never a replace"
        )
        self.assertEqual(
            tree.changes({"memberuid": ["bob", "alice"]}, {"memberUid": ["alice"]}, ["memberUid"]), []
        )

    def test_a_merged_value_matches_the_one_slapd_numbered(self):
        # cn=config numbers ordered values ({1}ppolicy) and refuses to delete olcModuleLoad.
        current = {"olcmoduleload": ["{0}back_mdb", "{1}ppolicy"]}
        self.assertEqual(tree.changes(current, {"olcModuleLoad": ["ppolicy"]}, ["olcModuleLoad"]), [])
        self.assertEqual(
            tree.changes(
                {"olcmoduleload": ["{0}back_mdb"]}, {"olcModuleLoad": ["ppolicy"]}, ["olcModuleLoad"]
            ),
            [("add", "olcModuleLoad", ["ppolicy"])],
        )


# A migrated site: each person's own group one above their UID, so alice's group is
# bob's UID. gidNumber = uidNumber would put alice in bob's group's files.
MIGRATED = {"alice": {"uid": 2001, "gid": 2002}, "bob": {"uid": 2002, "gid": 2003}, "dave": {"uid": 2010}}


class OwnGroup(unittest.TestCase):
    def test_a_persons_entry_and_group_carry_their_own_gid(self):
        got = directory.directory_entries(MIGRATED, SUFFIX)
        for login, uid, gid in (("alice", "2001", "2002"), ("bob", "2002", "2003"), ("dave", "2010", "2010")):
            with self.subTest(login=login):
                person = entry(got, f"uid={login},ou=people,{SUFFIX}")
                group = entry(got, f"cn={login},ou=groups,{SUFFIX}")
                self.assertEqual((person["attributes"]["uidNumber"], person["attributes"]["gidNumber"]),
                                 ([uid], [gid]))  # fmt: skip
                self.assertEqual(group["attributes"]["gidNumber"], [gid])
                self.assertEqual(
                    (person["fixed"], group["fixed"]), (["uidNumber", "gidNumber"], ["gidNumber"])
                )

    def test_a_cluster_group_on_a_persons_own_group_stops_the_build(self):
        with self.assertRaisesRegex(Exception, "gid 2003 is bob's own group's"):
            directory.directory_entries(MIGRATED, SUFFIX, groups=[{"name": "x", "gid": 2003, "members": []}])
        # 2001 is alice's UID, but no one's group.
        directory.directory_entries(MIGRATED, SUFFIX, groups=[{"name": "x", "gid": 2001, "members": []}])

    def test_two_people_on_one_group_stop_the_build(self):
        with self.assertRaisesRegex(Exception, "bob: own group GID 2002 is also alice's"):
            directory.directory_entries({"alice": {"uid": 2001, "gid": 2002}, "bob": {"uid": 2002}}, SUFFIX)


class Renumber(unittest.TestCase):
    """ldap_tree refuses, before any change, a declaration that would change a person's
    uidNumber or gidNumber, or their own group's gidNumber, on an entry the directory
    has: the files on shared storage keep the old number. local_accounts refuses the
    same in the local files."""

    def declared(self):
        return directory.directory_entries(MIGRATED, SUFFIX)["entries"]

    def test_a_changed_number_is_refused_with_the_way_out(self):
        held = {
            # The directory as an older deploy wrote it: gidNumber = uidNumber.
            f"uid=alice,ou=people,{SUFFIX}": {"uidnumber": ["2001"], "gidnumber": ["2001"]},
            f"cn=alice,ou=groups,{SUFFIX}": {"gidnumber": ["2001"]},
            f"uid=bob,ou=people,{SUFFIX}": {"uidnumber": ["2002"], "gidnumber": ["2003"]},
            f"cn=bob,ou=groups,{SUFFIX}": {"gidnumber": ["2003"]},
        }
        message = tree.renumber_refusal(self.declared(), lambda dn, names: held.get(dn))
        self.assertIn(
            f"uid=alice,ou=people,{SUFFIX}: gidNumber is 2001 here and 2002 in the declaration", message
        )
        self.assertIn(
            f"cn=alice,ou=groups,{SUFFIX}: gidNumber is 2001 here and 2002 in the declaration", message
        )
        self.assertNotIn("uid=bob", message, "bob's numbers are the directory's")
        self.assertIn("people.py import", message)

    def test_what_the_directory_lacks_or_holds_alike_is_no_renumbering(self):
        held = {f"uid=alice,ou=people,{SUFFIX}": {"uidnumber": ["2001"]}}
        self.assertEqual(tree.renumber_refusal(self.declared(), lambda dn, names: held.get(dn)), "")
        self.assertEqual(
            tree.renumbered({"uidnumber": ["2001"], "gidnumber": ["2002"]},
                            {"uidNumber": ["2001"], "gidNumber": ["2002"]}, ["uidNumber", "gidNumber"]),
            [],
        )  # fmt: skip
        self.assertEqual(
            tree.renumbered({"uidnumber": ["2001"]}, {"uidNumber": ["2005"]}, ["uidNumber"]),
            [("uidNumber", "2001", "2005")],
        )


if __name__ == "__main__":
    unittest.main()
