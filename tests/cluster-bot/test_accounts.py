"""cluster_bot.accounts: what is refused before an administrator sees it, what an approval
puts in the queue, and what is said of it afterwards."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_bot/files"))
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))  # cluster_tools, which the bot imports
sys.path.insert(0, str(ROOT / "tests/lib"))
import in_tree  # noqa: E402
from cluster_bot import account_form, account_queue, accounts, accounts_blocks, blocks, requests  # noqa: E402

people = in_tree.load("plugins/filter/people.py")
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAABAgMEBQYHCAkKCwwNDg8QERITFBUWFxgZGhscHR4f carl@laptop"
SETTINGS = {
    "members": {},
    "teams": ["team-a", "team-b"],
    "logins": ["alice", "boss", "chief"],
    "admins": ["boss", "chief"],
    "linked": {"UALICE": "alice"},
    "hold_days": 7,
    "command": "people.py requests --apply",
}


class Harness(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.queue = account_queue.Queue(os.path.join(tmp.name, "queue.json"))
        self.pending = os.path.join(tmp.name, "pending.json")
        self.serve()

    def serve(self, **settings):
        made = accounts.features({**SETTINGS, **settings}, self.queue, people.logins)
        self.engine = requests.Engine(made, self.pending)

    def join(self, **kw):
        return self.engine.submit(
            {"kind": "join", "user": "carl", "name": "Carl", "member": "", "account": "team-a", "key": KEY,
             "slack": "U0CARL001", "asked_by": "U0CARL001", **kw})  # fmt: skip

    def remove(self, user="alice"):
        return self.engine.submit({"kind": "remove", "user": user, "slack": "UALICE", "asked_by": "boss"})


class Accounts(Harness):
    def test_an_approved_join_waits_in_the_queue(self):
        held = self.join()
        self.assertEqual((held.status, self.queue.all()), ("held", {}))
        done = self.engine.approve(held.key, "boss")
        self.assertEqual(done.status, "done", done.text)
        (record,) = self.queue.waiting()
        self.assertEqual(
            (record["key"], record["approved_by"], record["about"]), (held.key, "boss", "U0CARL001")
        )
        self.assertEqual(record["form"], account_form.make(
            "join", login="carl", name="Carl", account="team-a", key=KEY, slack="U0CARL001"))  # fmt: skip
        self.assertIn("people.py requests --apply", blocks.decided_admin(done, True, "boss"))

    def test_join_refuses_before_an_admin_sees_it(self):
        for kw in ({"user": "Bad Name"}, {"user": "alice"}, {"user": "Alice"}, {"account": "nosuch"}, {"key": "ssh-rsa AAAA"},
                   {"user": "1234"}, {"user": ".carl"}, {"name": ""}, {"slack": "UALICE"}):  # fmt: skip
            self.assertEqual(self.join(**kw).status, "refused", kw)

    def test_join_takes_the_logins_the_roster_takes(self):
        for login in ("c.arl", "Carl", "1carl"):
            self.assertEqual(self.join(user=login).status, "held", login)

    def test_a_site_with_kinds_of_members_takes_one_of_them(self):
        self.serve(members={"regular": {}, "intern": {"account": "x"}}, teams=[])
        self.assertEqual(self.join(account="").status, "refused", "none given")
        self.assertEqual(self.join(account="", member="guest").status, "refused")
        self.assertEqual(self.join(account="", member="intern").status, "held")

    def test_only_another_administrator_of_the_roster_approves(self):
        """One who may not leaves the request held for one who may."""
        held = self.remove()
        for admin, why in (("alice", "no admin role"), ("U0BOSS", "no admin role")):
            said = self.engine.approve(held.key, admin)
            self.assertEqual((said.status, said.request), ("refused", {}))
            self.assertIn(why, blocks.decided_admin(said, True, admin))
        own = self.engine.submit({"kind": "leave", "user": "boss", "ends": "2027-02-28", "asked_by": "boss"})
        self.assertIn("your own account", self.engine.approve(own.key, "boss").text)
        self.assertEqual(self.engine.approve(own.key, "chief").status, "done")
        self.assertEqual(self.engine.approve(held.key, "boss").status, "done")
        self.assertEqual(
            {r["form"]["kind"]: r["approved_by"] for r in self.queue.waiting()},
            {"leave": "chief", "remove": "boss"},
        )

    def test_leave_and_remove_are_of_someone_in_the_roster(self):
        self.assertEqual(self.remove("nobody").status, "refused")
        self.assertEqual(self.remove("chief").status, "refused", "an administrator")
        leave = {"kind": "leave", "user": "alice", "asked_by": "alice"}
        self.assertEqual(self.engine.submit({**leave, "ends": "soon"}).status, "refused")
        self.assertEqual(self.engine.submit({**leave, "ends": "2027-02-28"}).status, "held")


class Told(Harness):
    """The states of an approved request, said by the bot's round."""

    def setUp(self):
        super().setUp()
        self.dms = mock.Mock()
        self.key = self.remove().key
        self.engine.approve(self.key, "boss")

    def round(self):
        self.dms.reset_mock()
        return accounts.tell(self.queue, self.dms, "#admin")

    def test_each_state_is_said_once_in_the_thread_of_the_request(self):
        self.queue.place(self.key, "CADMIN", "5.0")
        self.assertEqual(self.round(), [])
        self.dms.post.assert_not_called()  # the approval's own message says it
        self.queue.report(self.key, "applying")
        self.queue.report(self.key, "held", "2027-01-05")
        self.round()
        (channel, text, shown), kw = self.dms.post.call_args
        self.assertEqual((channel, kw["thread_ts"], kw["cls"]), ("CADMIN", "5.0", None))
        self.assertIn("2027-01-05", text)
        self.assertEqual(shown[-1]["elements"][0]["action_id"], accounts_blocks.STOP)
        self.assertEqual(self.dms.dm.call_args.args[0], "UALICE")
        self.assertIn("2027-01-05", self.dms.dm.call_args.args[1])
        self.round()
        self.dms.post.assert_not_called()

    def test_what_slack_did_not_take_is_said_by_the_next_round(self):
        self.queue.report(self.key, "failed", "people.py leave")
        self.dms.post.side_effect = OSError("away")
        self.assertIn("away", self.round()[0])
        self.dms.post.side_effect = None
        self.assertEqual(self.round(), [])
        self.assertIn("people.py leave", self.dms.post.call_args.args[1])
        self.dms.dm.assert_not_called()

    def test_every_state_has_its_words(self):
        record = self.queue.all()[self.key]
        for kind in ("join", "leave", "remove"):
            for state in account_queue.STEPS:
                if state != "approved":  # told by the approval itself
                    form = {**record["form"], "kind": kind}
                    text, shown = accounts_blocks.state_line(
                        {**record, "form": form, "state": state, "detail": "x"}
                    )
                    self.assertTrue(text and shown, (kind, state))


class Forms(unittest.TestCase):
    @staticmethod
    def fields(form):
        return [b["block_id"] for b in form["blocks"] if "block_id" in b]

    def test_a_form_asks_only_what_the_site_has(self):
        for args, want in (
            (({}, []), ["login", "name", "key"]),
            (({}, ["team-a"]), ["login", "name", "team", "key"]),
            (({"regular": {}}, [], True), ["login", "name", "member", "key", "slack"]),
        ):
            with self.subTest(args=args):
                self.assertEqual(self.fields(accounts_blocks.join_form(*args)), want)
        self.assertEqual(
            self.fields(accounts_blocks.leave_form("alice", False, "2026-11-22")), ["how", "ends"]
        )
        self.assertEqual(
            self.fields(accounts_blocks.leave_form(None, True, "2026-11-22")), ["how", "ends", "login"]
        )


if __name__ == "__main__":
    unittest.main()
