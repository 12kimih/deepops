"""An empty declaration never empties the LDAP tree: the roster, the cluster groups, the
netgroups and the readers each declare what their branch holds, and ldap_tree prunes
whatever else is there. Left empty, a list deleted every entry of its kind (the sudo
netgroup, every project group). plugins/filter/directory.py names each such branch and
ldap_tree refuses, before any change, a prune that would delete anything there, unless
the site says the emptiness is meant. The module runs as Ansible runs it
(tests/lib/in_tree.py), over a stand-in python-ldap (tests/lib/fake_ldap)."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402

spec = importlib.util.spec_from_file_location("directory", ROOT / "plugins/filter/directory.py")
directory = importlib.util.module_from_spec(spec)
spec.loader.exec_module(directory)

SUFFIX = "dc=example,dc=internal"
PEOPLE = {"alice": {"uid": 1001}, "bob": {"uid": 1002}}
GROUPS = [{"name": "dockerusers", "gid": 4000, "members": ["alice"]}]
NETGROUPS = [{"name": "admins", "users": ["alice"]}]
READERS = {"sssd": "secret"}


def build(people=PEOPLE, groups=GROUPS, netgroups=NETGROUPS, readers=READERS, allow=()):
    return directory.directory_entries(people, SUFFIX, groups=groups, netgroups=netgroups, readers=readers,
                                       allow_empty=allow)  # fmt: skip


class Declaration(unittest.TestCase):
    def test_a_full_declaration_refuses_nothing(self):
        self.assertEqual(build()["refuse_prune"], {})

    def test_each_empty_list_names_its_branch(self):
        got = build(people={}, groups=[], netgroups=[], readers={})["refuse_prune"]
        self.assertEqual(
            sorted(got), sorted(f"ou={ou},{SUFFIX}" for ou in ("groups", "netgroups", "services"))
        )
        self.assertIn("roster (people) is empty", got[f"ou=groups,{SUFFIX}"])
        self.assertIn("directory_groups_allow_empty", got[f"ou=groups,{SUFFIX}"])
        self.assertIn("directory_netgroups_allow_empty", got[f"ou=netgroups,{SUFFIX}"])

    def test_an_empty_list_the_site_means_is_not_refused(self):
        self.assertEqual(build(groups=[], netgroups=[], allow=("groups", "netgroups"))["refuse_prune"], {})

    def test_an_empty_roster_or_reader_list_is_never_meant(self):
        got = build(people={}, groups=[], netgroups=[], readers={}, allow=("groups", "netgroups"))[
            "refuse_prune"
        ]
        self.assertEqual(sorted(got), [f"ou=groups,{SUFFIX}", f"ou=services,{SUFFIX}"])

    def test_an_unknown_name_stops_the_build(self):
        with self.assertRaisesRegex(Exception, "allow_empty"):
            build(allow=("people",))


class Module(unittest.TestCase):
    """ldap_tree itself, over a tree in a file."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.state = self.dir / "tree.json"
        self.state.write_text("{}")
        # A converged directory: what the full declaration makes.
        self.assertFalse(self.run_tree(build())["failed"])
        self.assertFalse(self.run_tree(build())["changed"], "converged")
        self.before = json.loads(self.state.read_text())

    def run_tree(self, tree, check=False):
        args = {
            k: tree[k]
            for k in ("entries", "secrets", "passwords", "prune", "report", "refuse_prune", "remove")
        }
        args["_ansible_check_mode"] = check
        path = self.dir / "args.json"
        path.write_text(json.dumps({"ANSIBLE_MODULE_ARGS": args}))
        env = {
            **os.environ,
            "FAKE_LDAP_STATE": str(self.state),
            "PYTHONPATH": str(ROOT / "tests/lib/fake_ldap"),
        }
        done = subprocess.run([sys.executable, str(ROOT / "tests/lib/in_tree.py"),
                               str(ROOT / "roles/ldap_server/library/ldap_tree.py"), str(path)],
                              capture_output=True, text=True, env=env, timeout=bounds.CHILD)  # fmt: skip
        self.assertTrue(done.stdout.strip(), done.stderr[-3000:])
        out = json.loads(done.stdout)
        out.setdefault("failed", False)
        return out

    def tree(self):
        return json.loads(self.state.read_text())

    def test_an_empty_list_with_entries_to_delete_is_refused_and_nothing_changes(self):
        for kind in ("groups", "netgroups"):
            with self.subTest(kind=kind):
                got = self.run_tree(build(**{kind: []}))
                self.assertTrue(got["failed"])
                self.assertIn("The directory was not changed", got["msg"])
                self.assertIn(f"directory_{kind}_allow_empty", got["msg"])
                self.assertEqual(self.tree(), self.before)
        no_members = ([{**GROUPS[0], "members": []}], [{**NETGROUPS[0], "users": []}])
        got = self.run_tree(build(people={}, groups=no_members[0], netgroups=no_members[1]))
        self.assertTrue(got["failed"])
        self.assertIn(
            f"cn=alice,ou=groups,{SUFFIX}", got["msg"], "the per-user groups it would delete are named"
        )
        self.assertEqual(self.tree(), self.before)

    def test_a_meant_empty_list_deletes_its_kind_and_then_changes_nothing(self):
        tree = build(groups=[], netgroups=[], allow=("groups", "netgroups"))
        got = self.run_tree(tree)
        self.assertFalse(got["failed"], got)
        self.assertEqual(
            sorted(got["deleted"]), [f"cn=admins,ou=netgroups,{SUFFIX}", f"cn=dockerusers,ou=groups,{SUFFIX}"]
        )
        self.assertIn(f"cn=alice,ou=groups,{SUFFIX}", self.tree(), "per-user groups stay")
        self.assertFalse(self.run_tree(tree)["changed"], "converged")

    def test_an_empty_list_with_nothing_to_delete_passes(self):
        self.run_tree(build(groups=[], netgroups=[], allow=("groups", "netgroups")))
        got = self.run_tree(build(groups=[], netgroups=[]))
        self.assertEqual((got["failed"], got["changed"]), (False, False), got)

    def test_a_shrunk_list_still_prunes_without_a_switch(self):
        got = self.run_tree(build(groups=[{"name": "other", "gid": 4001, "members": []}]))
        self.assertFalse(got["failed"], got)
        self.assertEqual(got["deleted"], [f"cn=dockerusers,ou=groups,{SUFFIX}"])

    # A purged person (status: purged) leaves no entry: theirs and their own group go,
    # and the check that the directory holds no one the roster does not know passes.
    def test_a_purged_persons_entry_and_own_group_go_and_nothing_is_undeclared(self):
        tree = build(people={**PEOPLE, "bob": {"uid": 1002, "status": "purged", "ends": "2026-11-01"}})
        gone = [f"cn=bob,ou=groups,{SUFFIX}", f"uid=bob,ou=people,{SUFFIX}"]
        self.assertEqual(sorted(tree["remove"]), gone)
        preview = self.run_tree(tree, check=True)
        self.assertEqual((sorted(preview["deleted"]), preview["undeclared"]), (gone, []), preview)
        self.assertEqual(self.tree(), self.before, "a preview changes nothing")
        got = self.run_tree(tree)
        self.assertEqual((sorted(got["deleted"]), got["undeclared"]), (gone, []), got)
        self.assertFalse(set(gone) & set(self.tree()))
        self.assertFalse(self.run_tree(tree)["changed"], "converged")

    # With no cluster groups declared the groups' prune is refused, which must not hold
    # back a purge: the person's own group goes by name, and nothing else is touched.
    def test_a_purge_goes_through_where_no_cluster_group_is_declared(self):
        self.assertFalse(self.run_tree(build(groups=[], allow=("groups",)))["failed"])  # a site without any
        tree = build(people={**PEOPLE, "bob": {"uid": 1002, "status": "purged", "ends": "2026-11-01"}},
                     groups=[])  # fmt: skip
        self.assertIn(f"ou=groups,{SUFFIX}", tree["refuse_prune"])
        got = self.run_tree(tree)
        self.assertFalse(got["failed"], got)
        self.assertEqual(
            sorted(got["deleted"]), [f"cn=bob,ou=groups,{SUFFIX}", f"uid=bob,ou=people,{SUFFIX}"]
        )

    def test_a_purged_persons_gid_stays_no_one_elses(self):
        with self.assertRaisesRegex(Exception, "gid 1002 is bob's own group's"):
            build(people={**PEOPLE, "bob": {"uid": 1002, "status": "purged", "ends": "2026-11-01"}},
                  groups=[*GROUPS, {"name": "lab", "gid": 1002, "members": []}])  # fmt: skip


if __name__ == "__main__":
    unittest.main()
