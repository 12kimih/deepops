"""The provisioning machine's side of account requests (scripts/deepops/account_requests.py):
what it refuses whatever the bot's host says, and the commands it runs for the rest."""

import json
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/deepops"))
import account_requests as ar  # noqa: E402
from cluster_bot import account_form, account_queue  # noqa: E402

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAABAgMEBQYHCAkKCwwNDg8QERITFBUWFxgZGhscHR4f ann@laptop"
ROSTER = """\
people:
  bob: {uid: 1002}
  boss: {uid: 1001, roles: [admin]}
  chief: {uid: 1003, roles: [admin]}
"""
JOIN = account_form.make("join", login="ann", name="Ann Lee", member="intern", key=KEY)
REMOVE = account_form.make("remove", login="bob")
A = "0000000a"


class Round(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        (self.dir / "people.yml").write_text(ROSTER)
        self.clock, self.ran, self.said, self.fails = 1_800_000_000, [], [], ""
        self.queue = account_queue.Queue(str(self.dir / "queue.json"), now=lambda: self.clock)
        self.applier = ar.Applier(
            {"ask": ["ask"], "config": str(self.dir), "state": str(self.dir / "own.json"), "hold_days": 7, "per_day": 2,
             "members": {"regular": {}, "intern": {"hosts": ["h1"]}}},
            run=self.run_, now=lambda: self.clock, say=self.said.append)  # fmt: skip

    def run_(self, argv, **_):
        """The bot's host, answered by its own queue; every other command is noted."""
        if argv[0] == "ask":
            try:
                return subprocess.CompletedProcess(argv, 0, account_queue.serve(self.queue, argv[1]), "")
            except account_queue.Refused as e:
                return subprocess.CompletedProcess(argv, 1, "", f"{e}\n")
        self.ran.append(shlex.join([Path(argv[1]).name, *argv[2:]]))
        failed = bool(self.fails) and self.fails in self.ran[-1]
        return subprocess.CompletedProcess(argv, int(failed), "new password: hunter2\n", "")

    def put(self, form, by="boss", key=A):
        self.queue.put(key, form, "someone", by)

    def state(self, key=A):
        record = self.queue.all()[key]
        return record["state"], record["detail"]

    def change(self, key=A, **fields):
        """What a taken bot could do: rewrite its own queue."""
        path = self.dir / "queue.json"
        doc = json.loads(path.read_text())
        doc["requests"][key].update(fields)
        path.write_text(json.dumps(doc))

    def test_a_join_is_the_command_an_administrator_would_type(self):
        self.put(JOIN)
        self.assertEqual(self.applier.round(), 0)
        self.assertEqual(self.ran, [f"people.py add ann '--name=Ann Lee' '--key={KEY}' --hosts=h1 --apply"])
        self.assertEqual(self.state(), ("done", ""))
        self.assertNotIn("hunter2", str(self.said) + (self.dir / "queue.json").read_text())

    def test_a_join_cut_short_is_finished(self):
        self.put(JOIN)
        self.queue.report(A, "applying")
        (self.dir / "people.yml").write_text(ROSTER + "  ann: {uid: 1004}\n")
        self.applier.round()
        self.assertEqual(self.ran, [f"people.py apply ann '--key={KEY}'"])
        self.assertEqual(self.state()[0], "done")

    def test_nothing_the_bots_host_says_is_taken_unread(self):
        for by, form, change, why in (
            ("bob", JOIN, {}, "holds no admin role"),
            ("ghost", JOIN, {}, "holds no admin role"),
            ("boss", JOIN, {"form": {**JOIN, "login": "eve"}}, "not the one that was approved"),
            ("boss", JOIN, {"form": {**JOIN, "login": "--file=x"}}, "not a request's form"),
            ("boss", {**JOIN, "member": "guest"}, {}, "no kind of member"),
            ("boss", {**JOIN, "login": "bob"}, {}, "in the roster already"),
            ("boss", account_form.make("leave", login="ghost", ends="2027-02-28"), {}, "not in the roster"),
            ("boss", account_form.make("remove", login="boss"), {}, "the person it is about"),
            ("boss", account_form.make("remove", login="chief"), {}, "holds the admin role"),
            ("boss", REMOVE, {"state": "held"}, "holds no such request"),
            ("boss", REMOVE, {"state": "removing"}, "holds no such request"),
        ):
            with self.subTest(why=why, change=change):
                (self.dir / "queue.json").unlink(missing_ok=True)
                self.put(form, by)
                if change:
                    self.change(**change)
                self.applier.round()
                self.assertEqual(self.ran, [])
                self.assertEqual(self.state()[0], "failed")
                self.assertIn(why, self.state()[1])

    def test_files_go_only_after_the_hold(self):
        self.put(REMOVE)
        self.applier.round()
        self.assertEqual(self.ran, ["people.py leave bob --apply"])
        self.assertEqual(self.state()[0], "held")
        self.clock += 7 * ar.DAY - 1
        self.applier.round()
        self.assertEqual(len(self.ran), 1)
        self.clock += 1
        self.applier.round()
        self.assertEqual(self.ran[1:], ["people.py purge bob --apply",
            "ansible-playbook playbooks/utilities/people-purge.yml -e people_purge_only=bob -e people_purge_confirm=bob"])  # fmt: skip
        self.assertEqual(self.state()[0], "done")

    def test_one_stopped_keeps_its_files(self):
        self.put(REMOVE)
        self.applier.round()
        self.queue.stop(A, "boss")
        self.clock += 30 * ar.DAY
        self.applier.round()
        self.assertEqual(self.ran, ["people.py leave bob --apply"])

    def test_one_stopped_while_the_round_runs_keeps_its_files_too(self):
        self.put(REMOVE)
        self.applier.round()
        self.clock += 7 * ar.DAY
        (record,) = self.queue.waiting()
        self.queue.stop(A, "boss")
        with self.assertRaises(ar.Unanswered):
            self.applier.one(record)
        self.assertEqual(self.ran, ["people.py leave bob --apply"])

    def test_a_step_that_fails_is_named_without_its_output(self):
        self.fails = "people.py add"
        self.put(JOIN)
        self.applier.round()
        self.assertEqual(self.state(), ("failed", "people.py add"))

    def test_more_than_a_days_number_wait(self):
        for n, login in enumerate(("ann", "cat", "dan")):
            self.put({**JOIN, "login": login}, key=f"0000000{n}")
            self.clock += 1
        self.applier.round()
        self.assertEqual([self.state(f"0000000{n}")[0] for n in range(3)], ["done", "done", "approved"])
        self.clock += ar.DAY
        self.applier.round()
        self.assertEqual(self.state("00000002")[0], "done")

    def test_a_host_that_does_not_answer_ends_the_round(self):
        self.applier.run = lambda argv, **_: subprocess.CompletedProcess(argv, 255, "", "no route\n")
        self.assertEqual(self.applier.round(), 1)
        self.assertIn("no route", self.said[0])


if __name__ == "__main__":
    unittest.main()
