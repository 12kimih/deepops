"""cluster_bot.accounts: join and leave requests go through the engine to a pull request made
with the roster's own editors (plugins/filter/people.py); bad logins, keys, teams and
duplicates are refused before an administrator sees them."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_bot/files"))
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))  # cluster_tools, which the bot imports
sys.path.insert(0, str(ROOT / "tests/lib"))
import bounds  # noqa: E402
import in_tree  # noqa: E402
from cluster_bot import accounts, accounts_blocks, requests  # noqa: E402

people = in_tree.load("plugins/filter/people.py")

FILES = {"people.yml": (ROOT / "config.example/people.yml").read_text(),
         "files/slurm/accounting.yml": (ROOT / "config.example/files/slurm/accounting.yml").read_text()}  # fmt: skip
SETTINGS = {
    "base": "main",
    "roster": "people.yml",
    "accounting": "files/slurm/accounting.yml",
    "exclude": ["root", "admin"],
    "reserved": [22078],
}


class FakeRepo:
    def __init__(self):
        self.proposed = []

    def read(self, path, ref):
        return FILES[path], "sha-" + path

    def propose(self, base, branch, files, title, body):
        self.proposed.append((base, branch, files, title, body))
        return f"https://github.example/pr/{len(self.proposed)}"


class Accounts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        key = os.path.join(tmp.name, "k")
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True, timeout=bounds.CHILD
        )
        self.key = Path(key + ".pub").read_text()
        self.repo = FakeRepo()
        self.engine = requests.Engine({"join": accounts.JoinFeature(self.repo, people, SETTINGS),
                                       "leave": accounts.LeaveFeature(self.repo, people, SETTINGS)},
                                      os.path.join(tmp.name, "pending.json"))  # fmt: skip

    def join(self, **kw):
        req = {
            "kind": "join",
            "user": "carl",
            "name": "Carl",
            "account": "team-a",
            "key": self.key,
            "slack": "U0CARL001",
        }
        return self.engine.submit({**req, **kw})

    def test_join_waits_for_an_admin_then_opens_a_pull_request(self):
        held = self.join()
        self.assertEqual((held.status, self.repo.proposed), ("held", []))
        done = self.engine.approve(held.key, "<@UADMIN>")
        self.assertEqual(done.status, "done", done.text)
        base, branch, files, title, body = self.repo.proposed[0]
        self.assertEqual((base, title), ("main", "people: add carl"))
        self.assertRegex(branch, r"^join/carl-[0-9a-f]{6}$")
        text, sha = files["people.yml"]
        self.assertEqual(sha, "sha-people.yml")
        self.assertEqual(people.check(accounts.load(text)), [])
        self.assertIn("carl", accounts.load(text)["people"])
        self.assertIn("SHA256:", body)

    def test_a_new_uid_is_no_ones_group_on_a_migrated_roster(self):
        """The roster's last person, dave (1004), has his own group at 1005, as a migrated
        site numbers groups: the next UID, also the new group's GID, skips it."""
        migrated = FILES["people.yml"].replace("    uid: 1004\n", "    uid: 1004\n    gid: 1005\n", 1)
        self.assertIn("gid: 1005", migrated)
        with mock.patch.dict(FILES, {"people.yml": migrated}):
            held = self.join()
            done = self.engine.approve(held.key, "<@UADMIN>")
        self.assertEqual(done.status, "done", done.text)
        text = self.repo.proposed[0][2]["people.yml"][0]
        self.assertEqual(accounts.load(text)["people"]["carl"]["uid"], 1006)
        self.assertEqual(people.check(accounts.load(text)), [])

    def test_join_refuses_before_an_admin_sees_it(self):
        for kw in ({"user": "Bad Name"}, {"user": "alice"}, {"account": "nosuch"}, {"key": "ssh-rsa AAAA"},
                   {"user": "Alice"}, {"user": "1234"}, {"user": ".carl"}):  # fmt: skip
            self.assertEqual(self.join(**kw).status, "refused", kw)

    def test_join_takes_the_logins_the_roster_takes(self):
        """The roster's one rule (plugins/filter/logins.py): a dot, a capital, a leading
        digit. The branch holds no dot: a Git ref may not end in '.' or hold '..'."""
        for login in ("c.arl", "Carl", "1carl"):
            held = self.join(user=login)
            self.assertEqual(held.status, "held", (login, held.text))
            self.assertEqual(self.engine.approve(held.key, "<@UADMIN>").status, "done", login)
        branches = [p[1] for p in self.repo.proposed]
        self.assertRegex(branches[0], r"^join/c-arl-[0-9a-f]{6}$")
        self.assertRegex(branches[1], r"^join/Carl-[0-9a-f]{6}$")
        self.assertRegex(branches[2], r"^join/1carl-[0-9a-f]{6}$")
        self.assertIn("Carl", accounts.load(self.repo.proposed[1][2]["people.yml"][0])["people"])

    def test_each_proposal_has_a_branch_of_its_own(self):
        """A fixed join/LOGIN branch, left by a failed proposal, refused every later
        approval for that login (422): each proposal's branch is its own now."""
        self.assertNotEqual(accounts.branch("join", "carl"), accounts.branch("join", "carl"))
        self.assertNotEqual(accounts.branch("leave", "a.b"), accounts.branch("leave", "a-b"))

    def test_leave_sets_the_last_day_and_keeps_the_account(self):
        held = self.engine.submit(
            {"kind": "leave", "user": "alice", "ends": "2027-02-28", "asked_by": "alice"}
        )
        self.assertEqual(self.engine.approve(held.key, "<@UADMIN>").status, "done")
        text = self.repo.proposed[0][2]["people.yml"][0]
        alice = accounts.load(text)["people"]["alice"]
        self.assertEqual(
            (alice.get("status", "active"), str(alice["ends"]), alice["uid"]), ("active", "2027-02-28", 1001)
        )
        self.assertIn("2027-02-28", self.repo.proposed[0][4])
        self.assertEqual(
            self.engine.submit({"kind": "leave", "user": "nobody", "ends": "2027-01-01"}).status, "refused"
        )

    def test_the_form_opens_on_the_teams_last_read_without_asking_github(self):
        """Slack gives a command's trigger_id 3 seconds; the form opened only after a
        GitHub read (a token, then the file) and could miss it. The round reads ahead
        (cluster_bot.app TEAMS_EVERY); a command reads only when no round has yet."""
        join = accounts.JoinFeature(self.repo, people, SETTINGS)
        self.assertEqual(join.read_teams(), ["team-a", "team-b"])
        with mock.patch.object(self.repo, "read", side_effect=AssertionError("read at the command")):
            self.assertEqual(join.teams(), ["team-a", "team-b"])

    def test_the_form_offers_the_leaf_teams_and_names_what_the_handler_reads(self):
        teams = accounts.JoinFeature(self.repo, people, SETTINGS).teams()
        self.assertEqual(teams, ["team-a", "team-b"])
        form = accounts_blocks.join_form(teams)
        self.assertEqual([b.get("block_id") for b in form["blocks"][1:]], ["login", "name", "team", "key"])
        leave = accounts_blocks.leave_form("alice", False, "2026-11-22")
        self.assertEqual([b.get("block_id") for b in leave["blocks"]], [None, "ends"])
        self.assertEqual(
            accounts_blocks.leave_form("alice", True, "2026-11-22")["blocks"][-1]["block_id"], "login"
        )


if __name__ == "__main__":
    unittest.main()
