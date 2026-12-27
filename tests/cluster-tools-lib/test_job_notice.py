"""cluster_tools.job_notice: Slurm's MailProg as Slack DMs. A notice reaches the job
user's Slack ID; notices close together become one message updated in place; a
muted person or a missing token gets nothing and the call still succeeds."""

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests/lib"))
from fake_slack import FakeDM  # noqa: E402
from slurm_reply import record, reply  # noqa: E402
from cluster_tools import job_notice as jn  # noqa: E402

ENV = {"SLURM_JOB_ID": "42", "SLURM_JOB_NAME": "train", "SLURM_JOB_STATE": "COMPLETED",
       "SLURM_JOB_RUN_TIME": "01:02:03", "SLURM_JOB_EXIT_CODE_MAX": "0"}  # fmt: skip


class FakeSlack(FakeDM):
    calls = []

    def __init__(self, token, dry_run=False, counts=None, tells=False):
        self.token, self.counts, self.tells = token, counts, tells

    def dm_channel(self, member):
        return "D" + member

    def post(self, channel, text, blocks=None, thread_ts=None, cls=None):
        ts = f"ts{len(FakeSlack.calls)}"
        FakeSlack.calls.append(("post", channel, text, thread_ts, ts))
        return ts

    def update(self, channel, ts, text, blocks=None):
        FakeSlack.calls.append(("update", channel, ts, text))


class JobNotice(unittest.TestCase):
    def setUp(self):
        FakeSlack.calls = []
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        (d / "token").write_text("xoxb-test\n")
        self.cfg = d / "cfg.json"
        self.cfg.write_text(json.dumps({"token_file": str(d / "token"), "members": {"alice": "UALICE"},
                                        "email_domain": "example.org", "state_file": str(d / "state" / "s.json"),
                                        "coalesce_seconds": 600, "prefs_file": str(d / "prefs.json"),
                                        "dm_metrics": "", "notify_medium": "slack"}))  # fmt: skip
        self.prefs = d / "prefs.json"

    def tearDown(self):
        self.tmp.cleanup()

    def run_notice(self, recipient, env=ENV, now=1000.0):
        with mock.patch.object(jn, "Slack", FakeSlack):
            return jn.main(
                ["job-notice", str(self.cfg), "-s", "Slurm Job_id=42", recipient], env=env, now=now
            )

    def scontrol(self, admin_comment=None, fails=False, others=()):
        """slurm.run as slurmctld answers `scontrol --json show job ID`: the job with
        ADMIN_COMMENT, or a failure. The calls it saw are in self.asked."""
        from cluster_tools import slurm

        self.asked = []

        def run(*cmd):
            self.asked.append(cmd)
            if fails:
                raise slurm.Failed("scontrol: no answer")
            return reply(
                [record(42, "CANCELLED", array=42, task=1, admin_comment=admin_comment or ""), *others]
            )

        return mock.patch.object(jn.slurm, "run", run)

    def test_a_job_the_cluster_cancelled_under_a_rule_gets_no_notice_here(self):
        """The own DM of the rule on jobs leaving their GPUs idle tells of its cancel; the end notice of
        the same job would tell it twice. The mark is the job's AdminComment, which only
        an administrator may set (vocab.RULE_CANCEL_MARK)."""
        from cluster_tools import vocab

        cancelled = {**ENV, "SLURM_JOB_STATE": "CANCELLED"}
        with self.scontrol(vocab.rule_cancel_comment("gpu-idle")):
            self.assertEqual(self.run_notice("alice", env=cancelled), 0)
        self.assertEqual(FakeSlack.calls, [])
        self.assertEqual(self.asked, [("scontrol", "--all", "--json", "show", "jobs", "42")])

    def test_any_other_job_is_told_and_slurmctld_is_asked_only_of_a_cancelled_one(self):
        cancelled = {**ENV, "SLURM_JOB_STATE": "CANCELLED"}
        with self.scontrol("a note of an admin"):
            self.run_notice("alice", env=cancelled)
        self.assertEqual(len(FakeSlack.calls), 1, "cancelled by a person: told")
        FakeSlack.calls = []
        with self.scontrol(fails=True):
            self.run_notice("alice", env=cancelled)
        self.assertEqual(len(FakeSlack.calls), 1, "the mark not read: told rather than lost")
        FakeSlack.calls = []
        with self.scontrol("cluster-rule-cancel gpu-idle"):
            self.run_notice("alice")
        self.assertEqual(self.asked, [], "a completed job: slurmctld not asked")
        self.assertEqual(len(FakeSlack.calls), 1)

    def test_the_mark_of_another_task_of_the_array_says_nothing_of_this_one(self):
        marked = record(43, "CANCELLED", array=42, task=2, admin_comment="cluster-rule-cancel gpu-idle")
        with self.scontrol(others=[marked]):
            self.run_notice("alice", env={**ENV, "SLURM_JOB_STATE": "CANCELLED"})
        self.assertEqual(len(FakeSlack.calls), 1, "cancelled by its owner: told")

    def test_a_skipped_job_leaves_the_open_message_and_the_others_alone(self):
        """A burst: two jobs told, then a rule-cancelled one in the same window: the open
        message keeps its two lines and gains none."""
        with self.scontrol("cluster-rule-cancel gpu-idle"):
            self.run_notice("alice", env={**ENV, "SLURM_JOB_ID": "40"})
            self.run_notice("alice", env={**ENV, "SLURM_JOB_ID": "41"}, now=1010.0)
            self.run_notice("alice", env={**ENV, "SLURM_JOB_STATE": "CANCELLED"}, now=1020.0)
        self.assertEqual([c[0] for c in FakeSlack.calls], ["post", "update"])
        self.assertNotIn("`42`", FakeSlack.calls[-1][-1])

    def test_a_notice_reaches_the_users_dm(self):
        self.assertEqual(self.run_notice("alice"), 0)
        self.assertEqual(FakeSlack.calls[0][:2], ("post", "DUALICE"))
        self.assertIn("- `42` train: 완료, 1시간 2분 실행", FakeSlack.calls[0][2])
        self.assertNotIn("exit", FakeSlack.calls[0][2], "a zero exit code is not shown")

    def test_only_the_jobs_own_user_is_told_never_whom_mail_user_names(self):
        # --mail-user may name anyone (a colleague, an outside address): the notice goes to
        # the job's user (SLURM_JOB_USER) or to no one.
        self.run_notice("bob@elsewhere.example", env={**ENV, "SLURM_JOB_USER": "alice"})
        self.assertEqual(FakeSlack.calls[0][1], "DUALICE")
        FakeSlack.calls = []
        self.run_notice("someone@elsewhere.example")
        self.assertEqual(FakeSlack.calls, [], "an outside address is never looked up")

    def test_the_job_name_is_shown_as_text(self):
        self.run_notice("alice", env={**ENV, "SLURM_JOB_NAME": "<!channel> & <@U1>"})
        self.assertIn("&lt;!channel&gt; &amp; &lt;@U1&gt;", FakeSlack.calls[0][2])
        self.assertNotIn("<!channel>", FakeSlack.calls[0][2])

    def test_the_member_cache_outlives_a_run(self):
        state_file = Path(json.loads(self.cfg.read_text())["state_file"])
        self.run_notice("alice@example.org", now=1000.0)
        first = json.loads(state_file.read_text())["_members"]["alice"]
        self.run_notice("alice@example.org", now=5000.0)  # past the message window
        self.assertEqual(json.loads(state_file.read_text())["_members"]["alice"], first,
                         "the cached answer is reused, not looked up again")  # fmt: skip

    def test_the_sites_email_domain_names_the_login(self):
        self.run_notice("alice@example.org")
        self.assertEqual(FakeSlack.calls[0][1], "DUALICE")

    def test_notices_close_together_become_one_message(self):
        self.run_notice("alice", now=1000)
        failed = dict(ENV, SLURM_JOB_ID="43", SLURM_JOB_STATE="FAILED", SLURM_JOB_EXIT_CODE_MAX="1")
        self.run_notice("alice", env=failed, now=1200)
        self.assertEqual([c[0] for c in FakeSlack.calls], ["post", "update"])
        self.assertEqual(FakeSlack.calls[1][3].count("\n- "), 2, "both jobs, the title without a count")
        self.assertIn("- `43` train: 실패, 1시간 2분 실행, 종료 코드 1", FakeSlack.calls[1][3])
        self.run_notice("alice", now=1700)  # past the window: a new message
        self.assertEqual(FakeSlack.calls[2][0], "post")

    def test_a_muted_person_or_no_token_gets_nothing(self):
        self.prefs.write_text(json.dumps({"muted": ["alice"]}))
        self.assertEqual(self.run_notice("alice"), 0)
        self.prefs.unlink()
        Path(json.loads(self.cfg.read_text())["token_file"]).write_text("")
        self.assertEqual(self.run_notice("alice"), 0)
        self.assertEqual(FakeSlack.calls, [])

    def test_only_a_list_mutes(self):
        """`muted` given as a text muted every login found inside it."""
        for prefs, told in (({"muted": ["alice"]}, 0), ({"muted": "malice"}, 1), ({"muted": {"alice": 1}}, 1),
                            ({"muted": None}, 1), (["alice"], 1), ("alice", 1)):  # fmt: skip
            with self.subTest(prefs=prefs):
                FakeSlack.calls = []
                self.prefs.write_text(json.dumps(prefs))
                self.assertEqual(self.run_notice("alice", now=1000.0 + 1000 * len(str(prefs))), 0)
                self.assertEqual(len(FakeSlack.calls), told)

    def test_a_token_file_that_cannot_be_read_is_one_line(self):
        token = Path(json.loads(self.cfg.read_text())["token_file"])
        for broken in (lambda: token.write_bytes(b"\xff\xfe"), token.unlink):
            broken()
            with mock.patch("sys.stderr", io.StringIO()) as err:
                self.assertEqual(self.run_notice("alice"), 3)
            self.assertEqual(err.getvalue().count("\n"), 1, err.getvalue())
            self.assertIn(str(token), err.getvalue())
        self.cfg.write_text(json.dumps({**json.loads(self.cfg.read_text()), "notify_medium": "none"}))
        self.assertEqual(self.run_notice("alice"), 0, "a cluster that tells nobody needs no token")
        self.assertEqual(FakeSlack.calls, [])

    def test_a_job_whose_reply_slack_refused_comes_with_the_next(self):
        for i in range(15):
            self.run_notice("alice", env=dict(ENV, SLURM_JOB_ID=str(i)), now=1000 + i)
        with mock.patch.object(
            FakeSlack, "post", side_effect=jn.SlackError("chat.postMessage", "ratelimited")
        ):
            self.run_notice("alice", env=dict(ENV, SLURM_JOB_ID="15"), now=1015)
        self.run_notice("alice", env=dict(ENV, SLURM_JOB_ID="16"), now=1016)
        reply = [c for c in FakeSlack.calls if c[0] == "post"][-1]
        for i in (15, 16):
            self.assertIn(f"`{i}` train", reply[2])

    def test_a_long_burst_keeps_every_job_the_rest_in_the_thread(self):
        """Past 15 jobs the oldest were cut ("앞의 N건 생략"): every job stays, the first 15
        in the DM, each next 15 a reply in its thread."""
        for i in range(32):
            self.run_notice("alice", env=dict(ENV, SLURM_JOB_ID=str(i)), now=1000 + i)
        posts = [c for c in FakeSlack.calls if c[0] == "post"]
        self.assertEqual(len(posts), 3, "the DM and two replies")
        self.assertEqual([p[3] for p in posts], [None, posts[0][4], posts[0][4]], "the replies in its thread")
        parent = [c for c in FakeSlack.calls if c[0] == "update" and c[2] == posts[0][4]][-1][3]
        self.assertTrue(parent.startswith("**잡 알림**\n"), "no count in the title")
        self.assertIn("나머지 17건: 스레드", parent)
        shown = parent + "".join(c[3] for c in FakeSlack.calls if c[0] == "update" and c[2] != posts[0][4])
        shown += "".join(p[2] for p in posts[1:])
        for i in range(32):
            self.assertIn(f"`{i}` train", shown)

    def test_a_notice_waits_only_so_long_for_the_one_before_it(self):
        """While Slack hangs, every job that ends would add a waiting process on the controller."""
        from cluster_tools import files

        state = json.loads(self.cfg.read_text())["state_file"]
        with files.held(state, "job-notice", 0), mock.patch.object(jn, "LOCK_WAIT", 0.3), \
                mock.patch("sys.stderr", io.StringIO()) as err:  # fmt: skip
            self.assertEqual(self.run_notice("alice"), 3)
        self.assertEqual(FakeSlack.calls, [])
        self.assertRegex(err.getvalue(), r"^job-notice: notice not sent: .* held after 0.3 s by `job-notice`")
        self.assertEqual(self.run_notice("alice"), 0)
        self.assertEqual(len(FakeSlack.calls), 1)

    def test_messages_that_cannot_be_read_are_left_and_the_notice_goes(self):
        state = Path(json.loads(self.cfg.read_text())["state_file"])
        state.parent.mkdir()
        state.mkdir()  # a file whose read fails
        with mock.patch("sys.stderr", io.StringIO()) as err, mock.patch.object(jn, "write_atomic") as write:
            self.assertEqual(self.run_notice("alice"), 0)
        self.assertEqual([c[0] for c in FakeSlack.calls], ["post"])
        write.assert_not_called()
        self.assertIn("left as it is and not written", err.getvalue())
        state.rmdir()
        state.write_text('{"UALICE": ')
        with mock.patch("sys.stderr", io.StringIO()):
            self.run_notice("alice")
        self.assertEqual([p.read_text() for p in state.parent.glob("s.json.bad.*")], ['{"UALICE": '])
        self.assertIn("UALICE", json.loads(state.read_text()))


if __name__ == "__main__":
    unittest.main()
