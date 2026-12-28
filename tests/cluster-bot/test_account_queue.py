"""Approved account requests between the bot and the provisioning machine
(cluster_bot.account_queue): each step once and in order, a stop and a removal never both."""

import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGES = [str(ROOT / p) for p in ("roles/cluster_bot/files", "roles/cluster_tools_lib/files")]
for path in PACKAGES:
    sys.path.insert(0, path)
from cluster_bot import account_form, account_queue as aq  # noqa: E402
from cluster_tools import bot_serve  # noqa: E402

REMOVE = account_form.make("remove", login="ann")
A, B = "0000000a", "0000000b"


class Requests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.clock = 1_800_000_000
        self.queue = aq.Queue(f"{folder.name}/account-queue.json", now=lambda: self.clock)

    def put(self, key=A, form=REMOVE):
        return self.queue.put(key, form, "ann", "boss")

    def steps(self, *states, key=A):
        for to in states:
            self.queue.report(key, to)

    def test_an_approval_is_kept_with_the_digest_of_its_form(self):
        self.assertIsNone(self.queue.heard())
        self.put()
        (record,) = json.loads(aq.serve(self.queue, "waiting"))["requests"]
        self.assertEqual((record["form"], record["approved_by"]), (REMOVE, "boss"))
        self.assertEqual(record["digest"], account_form.digest(REMOVE))
        self.assertEqual(self.queue.heard(), self.clock)
        with self.assertRaisesRegex(aq.Refused, "kept already"):
            self.put()
        with self.assertRaises(account_form.Invalid):
            self.put(B, {**REMOVE, "command": "id"})

    def test_what_is_finished_no_longer_waits_and_goes_in_time(self):
        self.put()
        self.clock += 1
        self.put(B)
        self.assertEqual([r["key"] for r in self.queue.waiting()], [A, B])
        self.steps("applying", "failed")
        self.assertEqual([r["key"] for r in self.queue.waiting()], [B])
        self.clock += (aq.KEEP_DAYS + 1) * 86400
        self.put("0000000c")
        self.assertEqual(sorted(self.queue.all()), [B, "0000000c"], "one still open never goes")

    def test_a_step_twice_is_one_and_one_out_of_order_is_refused(self):
        self.put()
        with self.assertRaisesRegex(aq.Refused, "is approved: it cannot become done"):
            self.queue.report(A, "done")
        self.steps("applying")
        at = self.queue.all()[A]["at"]
        self.clock += 60
        self.steps("applying")
        self.assertEqual(self.queue.all()[A]["at"], at)
        with self.assertRaisesRegex(aq.Refused, "no request"):
            self.queue.report(B, "applying")

    def test_a_stop_and_a_removal_never_both(self):
        self.put()
        self.steps("applying", "held")
        self.queue.stop(A, "boss")
        with self.assertRaisesRegex(aq.Refused, "is stopped"):
            self.queue.report(A, "removing")
        self.put(B)
        self.steps("applying", "held", "removing", key=B)
        with self.assertRaisesRegex(aq.Refused, "is removing"):
            self.queue.stop(B, "boss")

    def test_the_provisioning_machine_may_neither_approve_nor_stop(self):
        self.put()
        for request in (f"report {A} stopped", f"report {A} approved"):
            with self.subTest(request=request), self.assertRaisesRegex(aq.Refused, "not a step to report"):
                aq.serve(self.queue, request)
        for request in ("", "put a b", "waiting now", f"report {A}", f"stop {A}"):
            with self.subTest(request=request), self.assertRaises(bot_serve.Error):
                aq.serve(self.queue, request)

    def test_a_detail_is_one_word_of_the_request_and_bounded(self):
        self.put()
        self.steps("applying")
        said = json.loads(aq.serve(self.queue, shlex.join(["report", A, "failed", "it's $(id); no"])))
        self.assertEqual(said["detail"], "it's $(id); no")
        self.put(B)
        self.assertEqual(len(self.queue.report(B, "applying", "x" * 5000)["detail"]), aq.DETAIL_LONGEST)

    def test_the_service_answers_one_request_or_says_why_not(self):
        self.put()
        cfg = Path(self.queue.path).with_name("config.json")
        cfg.write_text(json.dumps({"accounts": {"queue": self.queue.path}}))

        def ask(request, path=cfg):
            env = {**os.environ, "SSH_ORIGINAL_COMMAND": request, "PYTHONPATH": os.pathsep.join(PACKAGES)}
            return subprocess.run([sys.executable, "-m", "cluster_bot.account_queue", str(path)],
                                  capture_output=True, text=True, env=env)  # fmt: skip

        self.assertEqual([r["key"] for r in json.loads(ask("waiting").stdout)["requests"]], [A])
        refused = ask(f"report {A} done")
        self.assertEqual((refused.returncode, refused.stdout), (1, ""))
        self.assertEqual(refused.stderr, f"account-requests: {A} is approved: it cannot become done\n")
        cfg.write_text("{}")
        self.assertIn("no account requests here", ask("waiting").stderr)

    def test_the_channel_is_told_each_state_once(self):
        self.put()
        self.assertEqual(self.queue.untold(), [])
        self.steps("applying")
        (record,) = self.queue.untold()
        self.steps("held")  # moved on while it was being said
        self.queue.told(A, record["state"])
        self.assertEqual([r["state"] for r in self.queue.untold()], ["held"])
        self.queue.told(A, "held")
        self.assertEqual(self.queue.untold(), [])


if __name__ == "__main__":
    unittest.main()
