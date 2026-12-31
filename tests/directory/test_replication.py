"""roles/ldap_server/tasks/replication.yml on two throwaway servers: a server that joins
copies the tree, a change made on either is on both, one made while the other is away
follows when it is back, and a second run changes nothing. And one server of more people
than slapd returns to a search by default (500: the admin guide, Limits)."""

import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import throwaway_slapd  # noqa: E402

SUFFIX = "dc=example,dc=internal"
ALICE = f"uid=alice,ou=people,{SUFFIX}"
READERS = {"sssd": "reader-Pass-1", "replicator": "replicator-Pass-2"}
TASKS = f"""
    - name: Configure the server
      ldap_tree:
        entries: "{{{{ ldap_server_config }}}}"
    - name: Fill the directory, the same on every server
      ansible.builtin.import_tasks: {ROOT}/roles/ldap_server/tasks/replication.yml
  handlers:
    - name: Restart the directory server
      ansible.builtin.debug:
"""
WHY = throwaway_slapd.missing()


@unittest.skipIf(WHY, WHY)
class TwoServers(unittest.TestCase):
    def setUp(self):
        self.a, self.b = (self.enterContext(throwaway_slapd.Slapd(SUFFIX)) for _ in range(2))
        # Each trusts both test CAs, as the cluster's servers trust its one.
        both = self.a.dir / "both.crt"
        both.write_text(self.a.ca.read_text() + self.b.ca.read_text())
        for me, peer, number in ((self.a, self.b, 1), (self.b, self.a, 2)):
            me.vars = {
                "ldap_ca_file": str(both), "ldap_server_id": number, "ldap_reader_passwords": READERS,
                "people": {"alice": {"uid": 1001}, "bob": {"uid": 1002}}, "directory_groups_all": [],
                "directory_netgroups": [], "people_home_root": "/home", "people_default_shell": "/bin/bash",
                "directory_groups_exclusive": True, "directory_allow_empty": [], "people_login_ends": {},
                "break_glass_password": "",
            }  # fmt: skip
            me.peered = {**me.vars, "ldap_server_hosts": ["localhost", f"127.0.0.1:{peer.port}"]}

    def changed(self, done):
        return (
            next(line for line in done.stdout.splitlines() if "ok=" in line).split("changed=")[1].split()[0]
        )

    def set_password(self, server, password):
        server.run("ldappasswd", "-Q", "-Y", "EXTERNAL", "-H", server.ldapi, "-s", password, ALICE)

    def binds(self, server, password):
        """Whether alice binds with PASSWORD on SERVER, waiting for a change to arrive."""
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            done = server.run(
                "ldapwhoami", "-x", "-H", server.ldapi, "-D", ALICE, "-w", password, check=False
            )
            if done.returncode == 0:
                return True
            time.sleep(0.5)
        return False

    def marked(self, server, want):
        """Does SERVER ask alice for a new password, WANT or not, within a while?"""
        for _ in range(40):
            out = server.run("ldapsearch", "-Q", "-LLL", "-Y", "EXTERNAL", "-H", server.ldapi, "-s", "base",
                             "-b", ALICE, "pwdReset").stdout  # fmt: skip
            if ("pwdReset: TRUE" in out) == want:
                return True
            time.sleep(0.5)
        return False

    def test_a_joining_server_copies_the_tree_and_each_follows_the_other(self):
        self.a.play(TASKS, self.a.vars)
        self.set_password(self.a, "first-Pass-1")
        self.a.play(TASKS, self.a.peered)
        # The run is of the joining server alone here: another one writes the tree.
        joining = {**self.b.peered, "ldap_server_writer": "the-other"}
        self.b.play(TASKS, joining)
        self.assertTrue(self.binds(self.b, "first-Pass-1"), "the tree came with its passwords")
        self.set_password(self.b, "second-Pass-2")
        self.assertTrue(
            self.binds(self.a, "second-Pass-2"), "a change on the joined server counts on the first"
        )
        self.set_password(self.a, "third-Pass-3")
        self.assertTrue(self.binds(self.b, "third-Pass-3"))
        self.assertTrue(
            self.marked(self.b, True), "a password an administrator gave is to be changed anywhere"
        )
        self.b.run("ldappasswd", "-x", "-H", self.b.ldapi, "-D", ALICE, "-w", "third-Pass-3", "-a", "third-Pass-3",
                   "-s", "her-own-Pass-4")  # fmt: skip
        self.assertTrue(self.marked(self.a, False), "changed on one server, nobody asks again on another")
        self.assertTrue(self.binds(self.a, "her-own-Pass-4"))
        self.assertEqual(self.changed(self.a.play(TASKS, self.a.peered)), "0")
        self.assertEqual(self.changed(self.b.play(TASKS, joining)), "0")

    def test_a_server_that_holds_no_tree_makes_none_of_its_own(self):
        done = self.b.play(TASKS, self.b.peered, check=False)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("a tree made here would be a second one", " ".join(done.stdout.split()))


@unittest.skipIf(WHY, WHY)
class MorePeopleThanADefaultSearchReturns(unittest.TestCase):
    """Root over the local socket is not the database's rootdn, the one identity slapd's
    limits do not bind: the role lifts them for it, or the run that lists everyone fails."""

    def test_a_second_run_lists_them_all_and_changes_nothing(self):
        people = {f"user{n}": {"uid": 2000 + n} for n in range(520)}
        with throwaway_slapd.Slapd(SUFFIX) as server:
            settings = {
                "ldap_ca_file": str(server.ca), "ldap_reader_passwords": {"sssd": "reader-Pass-1"},
                "people": people, "directory_groups_all": [], "directory_netgroups": [],
                "people_home_root": "/home", "people_default_shell": "/bin/bash",
                "directory_groups_exclusive": True, "directory_allow_empty": [], "people_login_ends": {},
                "break_glass_password": "",
            }  # fmt: skip
            server.play(TASKS, settings)
            self.assertIn("changed=0", server.play(TASKS, settings).stdout)
            found = server.run("ldapsearch", "-Q", "-LLL", "-Y", "EXTERNAL", "-H", server.ldapi, "-s", "one",
                               "-b", f"ou=people,{SUFFIX}", "(uid=*)", "1.1").stdout  # fmt: skip
        self.assertEqual(found.count("dn: uid="), len(people))


if __name__ == "__main__":
    unittest.main()
