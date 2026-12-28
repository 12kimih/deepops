"""The provisioning machine's side of account requests (scripts/deepops/account_requests.py):
what it refuses whatever the bot's host says, and the commands it runs for the rest."""

import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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
        env = {f"GIT_{who}_{what}": value for who in ("AUTHOR", "COMMITTER")
               for what, value in (("NAME", "Op"), ("EMAIL", "op@example.invalid"))}  # fmt: skip
        patch = mock.patch.dict(
            "os.environ", env | {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
        )
        patch.start()
        self.addCleanup(patch.stop)
        self.clock, self.ran, self.said, self.fails, self.no = 1_800_000_000, [], [], "", set()
        origin, self.config = self.dir / "origin.git", self.dir / "config"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        subprocess.run(["git", "clone", "-q", str(origin), str(self.config)], check=True, capture_output=True)
        self.commit("start", ROSTER)
        self.queue = account_queue.Queue(str(self.dir / "queue.json"), now=lambda: self.clock)
        self.applier = ar.Applier(
            {"host": "h1", "hold_days": 7, "per_day": 2, "members": {"regular": {}, "intern": {"hosts": ["h1"]}}},
            self.config, self.ask, run=self.run_, now=lambda: self.clock, say=self.said.append,
            may=lambda form, step: step not in self.no)  # fmt: skip

    def commit(self, message, roster=None):
        """A commit of the site's config on its origin, made at the test's clock."""
        if roster is not None:
            (self.config / "people.yml").write_text(roster)
        for args in (
            ("add", "-A"),
            ("commit", "-q", "--allow-empty", "-m", message),
            ("push", "-q", "origin", "HEAD:main"),
        ):
            subprocess.run(["git", "-C", str(self.config), *args], check=True,
                           env={**os.environ, "GIT_COMMITTER_DATE": f"@{self.clock} +0000"})  # fmt: skip

    def ask(self, words):
        """The bot's host, answered by its own queue."""
        try:
            return account_queue.serve(self.queue, shlex.join(words))
        except account_queue.Refused as e:
            raise ar.Unanswered(str(e)) from None

    def run_(self, argv, **_):
        """Every command is noted; a roster edit leaves its commit."""
        words = [a for a in argv[2:] if not a.startswith("--request=")]
        self.ran.append(shlex.join([Path(argv[1]).name, *words]))
        for name in [a.partition("=")[2] for a in argv if a.startswith("--request=")]:
            self.commit(f"feat(people): x\n\n{ar.TRAILER}: {name}")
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
        name = ar.named(A, account_form.digest(JOIN))
        self.commit(f"feat(people): add ann\n\n{ar.TRAILER}: {name}", ROSTER + "  ann: {uid: 1004}\n")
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
            ("boss", REMOVE, {"state": "held", "approved": 1}, "holds no such request"),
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
            """ansible-playbook playbooks/utilities/people-purge.yml -e '{"people_purge_only": "bob", "people_purge_confirm": "bob"}'"""])  # fmt: skip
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
        (line,) = [x for x in self.said if " failed: " in x]
        log = Path(line.partition(" failed: ")[2])
        self.addCleanup(log.unlink)
        self.assertEqual((log.stat().st_mode & 0o777, log.read_text()), (0o600, "new password: hunter2\n"))

    def test_one_the_operator_leaves_waits_on(self):
        self.no = {"applying"}
        self.put(REMOVE)
        self.applier.round()
        self.assertEqual((self.ran, self.state()[0]), ([], "approved"))
        self.no = {"removing"}
        self.applier.round()
        self.clock += 7 * ar.DAY
        self.applier.round()
        self.assertEqual((self.ran, self.state()[0]), (["people.py leave bob --apply"], "held"))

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
        def nobody(words):
            raise ar.Unanswered("no route")

        self.applier._ask = nobody
        self.assertEqual(self.applier.round(), 1)
        self.assertIn("no route", self.said[0])


class TheWayIn(unittest.TestCase):
    """The bot's host by the operator's own Ansible."""

    def answer(self, result, words=("waiting",), password=""):
        self.argv = None

        def call(argv, input, **_):
            self.argv, self.input = argv, input
            return subprocess.CompletedProcess(
                argv, 0, json.dumps({"plays": [{"tasks": [{"hosts": result}]}]}), ""
            )

        return ar.through_ansible("/config", "h1", password, call)(list(words))

    def test_words_reach_the_command_as_they_are(self):
        words = ("report", A, "failed", 'it\'s "over"')
        self.assertEqual(self.answer({"h1": {"rc": 0, "stdout": "{}"}}, words), "{}")
        given = json.loads(self.argv[self.argv.index("-a") + 1])
        self.assertEqual(given, {"argv": ["/usr/local/sbin/cluster-bot", "accounts", *words]})

    def test_the_password_goes_by_standard_input_alone(self):
        self.answer({"h1": {"rc": 0, "stdout": "{}"}}, password="hunter2")
        self.assertNotIn("hunter2", " ".join(self.argv))
        self.assertEqual(self.input, "hunter2\n")

    def test_no_answer_says_why(self):
        for result, why in (({"h1": {"rc": 1, "stderr": "a\nno such key"}}, "no such key"),
                            ({"h1": {"unreachable": True, "msg": "timed out"}}, "timed out"), ({}, "exit 0")):  # fmt: skip
            with self.subTest(why=why), self.assertRaisesRegex(ar.Unanswered, why):
                self.answer(result)

    def test_a_template_is_never_sent(self):
        with self.assertRaises(ar.Unanswered):
            self.answer({}, ("report", A, "failed", "{{ lookup('env', 'X') }}"))
        self.assertIsNone(self.argv)


class Operator(unittest.TestCase):
    def test_a_site_that_takes_none_or_half_a_rule(self):
        said = []
        self.assertEqual(ar.operator({}, "/config", say=said.append), 1)
        self.assertIn("takes no account requests", said[0])
        with self.assertRaisesRegex(SystemExit, "hold_days, per_day"):
            ar.operator({"host": "h1", "members": {}}, "/config")
        with self.assertRaisesRegex(SystemExit, "no template"):
            ar.operator({"host": "{{ groups.x[0] }}", "members": {}, "hold_days": 7, "per_day": 1}, "/config")

    def test_a_request_in_one_line_without_the_key_itself(self):
        line = ar.described(JOIN)
        self.assertIn("join ann, name Ann Lee, member intern", line)
        self.assertIn("SHA256:", line)
        self.assertNotIn("AAAA", line)


if __name__ == "__main__":
    unittest.main()
