"""cluster_tools.maintenance_window on a stand-in host and real directories: a maintenance window
carried out at its start with nobody there (the window of that day
passed unmet, every step a hand step at 02:00). The works are real (a directory moved
into its owners' homes, each login's own /tmp turned on); Slurm, logind and Slack are
stand-ins that keep what was asked of them, in order. What must hold: the window stops
only what its works need stopped, the way in (sshd, the PAM stack) is never touched, a
work is never carried twice, and a window that cannot end well stays closed and says so."""

import ast
import contextlib
import errno
import io
import itertools
import json
import os
import pwd
import re
import signal
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "tests/lib"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from cluster_tools import maintenance_window as mw  # noqa: E402
from cluster_tools import enforcement, files, i18n, move_to_owners, notices, private_dirs, rich, slack  # noqa: E402
from fake_slack import FakeDM, refuse_foreign_words  # noqa: E402
from slurm_reply import value  # noqa: E402
import ansible_yaml  # noqa: E402
import site_facts  # noqa: E402

START, END = "2026-12-09T02:00", "2026-12-09T10:00"
ME = pwd.getpwuid(os.getuid()).pw_name
UID = os.getuid()
# The commands with which a window takes something: a job, a session, the cluster for longer.
TAKING = ("scancel", "loginctl terminate-user", "scontrol update")
CANCEL = f"scancel --admin-comment={mw.rule_cancel_comment(mw.CANCEL_RULE)} "  # and the jobs


def setUpModule():
    site_facts.given(service_uids=[])


class FakeSlack(FakeDM):
    def __init__(self):
        self.posts = []

    def post(self, channel, text, blocks=None, thread_ts=None, metadata=None, *, cls=None, key=None):
        if channel == "#status":
            refuse_foreign_words(channel, text)
        self.posts.append((channel, cls, text))
        return "1.0"

    def call(self, method, **params):
        return {"ok": True}


def job(job_id, user, end, cwd="/home/x/work", state="RUNNING", **more):
    return {
        "job_id": job_id, "user_name": user, "job_state": [state], "current_working_directory": cwd,
        "command": f"{cwd}/run.sh", "standard_output": f"{cwd}/out", "standard_error": "",
        "end_time": {"set": True, "infinite": False, "number": mw.when(end)},
        "array_job_id": value(0), "array_task_id": value(None), "het_job_id": value(0), "het_job_offset": value(0),
        **more,
    }  # fmt: skip


class World(mw.Host):
    """A host whose Slurm and logind answer as the real ones do and keep what was asked."""

    def __init__(self, test):
        tmp = tempfile.TemporaryDirectory()
        test.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.t = mw.when(START)
        self.calls, self.logged = [], []
        self.reserved = True
        self.queue = []
        self.lingering = False  # scancel answers 0 and the jobs run on
        self.sessions = [(999, "svc"), (2001, "alice"), (2002, "bob"), (2003, "admin1")]
        self.mine = None
        self.banners, self.unreadable = True, set()
        self.fail = {}
        self.namespace_works, self.proved, self.at_end = True, [], []
        self.stray = {}
        self.dying = {}  # uid: seconds its processes outlive loginctl terminate-user
        self.told, self.stuck = [], set()  # uids told to end; those even a kill leaves
        self.managers_failed = set()  # uids whose manager terminate-user leaves failed
        self.silent, self.after = None, None  # {two words: what they answer}; called after each

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds
        self.dying = {uid: left - seconds for uid, left in self.dying.items()}

    def session_groups(self, uid):
        return {f"user-{uid}.slice/session-1.scope": uid}

    def manager_failed(self, uid):
        return uid in self.managers_failed

    def populated(self, group, inode):
        return self.dying.get(inode, 0) > 0

    def end_group(self, group, inode, force=False):
        self.told.append((inode, force))
        if force and inode not in self.stuck:
            self.dying[inode] = 0

    def log(self, text):
        self.logged.append(text)

    def jobs(self):
        if self.queue is None:
            raise mw.slurm.Failed("scontrol: no answer")
        return list(self.queue)

    def own_user(self):
        return self.mine

    def logged_in(self):
        return None if self.sessions is None else list(self.sessions)

    def first_uid(self):
        return 1000

    def service_uids(self):
        return getattr(self, "services", frozenset())

    def outside_sessions(self, keep):
        return {k: v for k, v in self.stray.items() if k not in keep}

    def sshd_addresses(self, port):
        return ["192.0.2.7"]

    def banner(self, address, port):
        return self.banners

    def home(self, login):
        return str(self.dir / "home" / login)

    def readable_as(self, login, path):
        return login not in self.unreadable

    def inode_as(self, login, path):
        """As pam_namespace does for a new session: with the settings written, the
        person's instance (made when it is not there) over the directory."""
        self.proved.append((login, path))
        self.calls.append(["prove", login])
        conf = self.dir / "namespace.conf"
        if self.namespace_works and conf.exists():
            theirs = Path(private_dirs.instance(path, login))
            theirs.mkdir(exist_ok=True)
            return theirs.stat().st_ino
        return Path(path).stat().st_ino

    def slurm(self, *cmd, timeout=120):
        return self.outcome(cmd, timeout)

    def outcome(self, argv, timeout=120):
        argv = list(argv)
        self.calls.append(argv)
        if self.after:
            self.after(argv)
        if " ".join(argv[:2]) in (self.silent or {}):
            return self.silent[" ".join(argv[:2])]
        if argv[0] in self.fail:
            return self.fail[argv[0]], "", "refused"
        if argv[0] == "scancel" and not self.lingering:
            self.queue = [j for j in self.queue if mw.slurm.address(j) not in argv[1:]]
        elif argv[:2] == ["loginctl", "terminate-user"]:
            self.sessions = [s for s in self.sessions if str(s[0]) != argv[2]]
            # what stood when a session was ended: the settings, and whether anything had moved
            self.at_end.append(
                ((self.dir / "namespace.conf").exists(), (self.dir / "tmp" / "mine.txt").exists())
            )
        elif argv[:2] == ["scontrol", "show"]:
            if not self.reserved:
                return 1, "Reservation maintenance not found", ""
            return 0, f"ReservationName=maintenance StartTime={START}:00 EndTime={END}:00 Users=root", ""
        elif argv[:2] == ["scontrol", "delete"]:
            self.reserved = False
        return 0, "", ""


class Stop:
    """A work that needs every job stopped, as one that takes a filesystem away does."""

    kind = "stop"
    label = "stop"
    fate = None  # an exception carry raises
    is_done = False
    carried = 0

    @staticmethod
    def check(work):
        pass

    def __init__(self, work):
        pass

    def needs(self):
        return {"jobs": mw.ALL, "sessions": None}

    def tells(self, run, jobs):
        return []

    def done(self, run):
        return Stop.is_done

    def refusals(self, run):
        return []

    def carry(self, run):
        Stop.carried += 1
        if Stop.fate:
            raise Stop.fate
        Stop.is_done = True

    def finish(self, run):
        if run.interrupted("stop"):
            raise mw.Hold("stop began and was not seen to end")

    def after(self, run):
        run.step("after stop")


class Base(unittest.TestCase):
    def setUp(self):
        self.w = World(self)
        d = self.w.dir
        for path in ("home/alice", "home/bob", "data/alice", "data/bob", "data/stranger", "tmp", "tmp-inst"):
            (d / path).mkdir(parents=True)
        (d / "home" / ME / ".ssh").mkdir(parents=True)
        (d / "home" / ME / ".ssh" / "authorized_keys").write_text("ssh-ed25519 AAAA\n")
        (d / "data" / "alice" / "set.tar").write_text("x")
        (d / "tmp" / "mine.txt").write_text("x")
        (d / "stack").write_text("session optional pam_namespace.so\n")
        (d / "tmp-inst").chmod(0o755)
        (d / "tmp").chmod(0o1777)
        mw.WORKS["stop"] = Stop
        self.addCleanup(mw.WORKS.pop, "stop")
        self.live = d / "live.json"  # never the host's own
        patch = mock.patch.object(mw, "LIVE", str(self.live))
        patch.start()
        self.addCleanup(patch.stop)
        Stop.fate, Stop.is_done, Stop.carried = None, False, 0

    def move(self, **more):
        return {
            "kind": "move_to_owners", "source": str(self.w.dir / "data"), "home_root": str(self.w.dir / "home"),
            "subdir": "from-data", "logins": {str(UID): "alice"}, "home_mode": "0750", "remove_source": True, **more,
        }  # fmt: skip

    def private(self, **more):
        return {
            "kind": "private_dirs", "conf_file": str(self.w.dir / "namespace.conf"),
            "conf_text": f"{self.w.dir}/tmp {self.w.dir}/tmp-inst/ user root\n", "paths": [str(self.w.dir / "tmp")],
            "excluded": ["root", "admin1"], "session_stack": str(self.w.dir / "stack"), **more,
        }  # fmt: skip

    def config(self, works, **more):
        cfg = {
            "name": "maintenance", "start": START, "end": END, "armed": True, "works": works,
            "state_file": str(self.w.dir / "state" / "state.json"), "textfile": str(self.w.dir / "mw.prom"),
            "title": "`/home` maintenance", "channel": "#status", "admin_channel": "#admin", "admin_group_id": "S1",
            "command": ["/usr/local/sbin/maintenance-window", "/etc/cluster-tools/maintenance-window.json"],
            "sshd_ports": [22], "login_users": [ME], "members": {"user1": "U1", "user2": "U2"}, **more,
        }  # fmt: skip
        path = self.w.dir / "config.json"
        path.write_text(json.dumps(cfg))
        return mw.load_config(str(path))

    def started(self, works, confirmed=True, **more):
        """A run of the window; CONFIRMED, an administrator said go before it (every test
        but those of the go-ahead itself)."""
        chat = FakeSlack()
        run = mw.Run(self.config(works, **more), self.w, chat)
        if confirmed and run.start and run.state["phase"] == "idle" and not run.confirmed():
            run.confirm("admin1")
        for work in run.works:
            if isinstance(work, mw.PrivateDirs):
                work.parent = (UID, 0o755)  # a test's instance parent is its own
        return run, chat

    def rehearsal(self):
        """The settings of a rehearsal: its state file in the directory that holds the rest."""
        return {"rehearsal": True, "name": "rehearsal", "state_file": str(self.w.dir / "state.json")}

    def words(self):
        return [" ".join(c) for c in self.w.calls]


class Texts(unittest.TestCase):
    def test_the_lines_people_read(self):
        a, b = mw.when(START), mw.when(END)
        self.assertEqual(
            mw.line_start("`/home` maintenance", a, b),
            "`/home` maintenance started: 2026-12-09(Wed) 02:00, expected to end 10:00",
        )
        self.assertEqual(
            mw.line_ahead("`/home` maintenance", a, b),
            "`/home` maintenance upcoming: 2026-12-09(Wed) 02:00, expected to end 10:00",
        )
        self.assertEqual(mw.line_end("`/home` maintenance", mw.when("2026-12-09T07:42")),
                         "`/home` maintenance ended: 2026-12-09(Wed) 07:42, the cluster is open")  # fmt: skip
        self.assertEqual(mw.line_extended("`/home` maintenance", mw.when("2026-12-09T11:00")),
                         "`/home` maintenance extended: expected to end 2026-12-09(Wed) 11:00")  # fmt: skip
        self.assertEqual(
            mw.line_called_off("`/home` maintenance"),
            "`/home` maintenance cancelled: nothing was done, the cluster is open",
        )
        self.assertEqual(
            mw.notice_text(a, b, ["96398", "96423"]),
            "점검: 2026-12-09(수) 02:00부터 10:00까지\n취소 시각: 2026-12-09(수) 02:00\n잡: `96398`, `96423`",
        )
        self.assertEqual(
            mw.span(a, mw.when("2026-12-10T01:00")), "2026-12-09(수) 02:00부터 2026-12-10(목) 01:00까지"
        )

    def test_every_line_shows_in_slack_as_written_and_mentions_no_one(self):
        a, b = mw.when(START), mw.when(END)
        for text in (
            mw.line_start("`/home` maintenance", a, b),
            mw.line_held("`/home` maintenance"),
            mw.line_called_off("`/home` maintenance"),
            mw.notice_text(a, b, ["1"]),
        ):
            with self.subTest(text=text):
                self.assertEqual(rich.problems(rich.message(text)), [])
                self.assertEqual(slack.mentions(rich.message(text)), (False, False))

    def test_the_notice_is_told_once_and_the_lines_are_events(self):
        self.assertEqual(notices.KINDS[mw.NOTICE_KIND], notices.EVENT)
        self.assertEqual(notices.KINDS[mw.MOVE_KIND], notices.EVENT)
        self.assertIn(mw.EVENT, slack.CLASSES)

    def test_the_jobs_a_need_covers(self):
        jobs = [
            job(1, "a", "2026-12-12T00:00"),
            job(2, "a", "2026-12-09T01:00"),  # over before the start
            job(3, "b", "2026-12-12T00:00", cwd="/home/data/b/exp"),
            job(4, "b", "2026-12-12T00:00", cwd="/home/database"),  # another directory, not below
            job(5, "c", "2026-12-12T00:00", cwd="/home/data/c", state="PENDING"),
        ]
        start = mw.when(START)
        self.assertEqual(mw.affected(jobs, mw.ALL, start), {"a": ["1"], "b": ["3", "4"]})
        self.assertEqual(mw.affected(jobs, ["/home/data"], start), {"b": ["3"]})
        self.assertEqual(mw.affected(jobs, [], start), {})


class Needs(Base):
    def test_the_window_stops_the_union_of_what_its_works_need(self):
        run, _ = self.started([self.move(), self.private()])
        self.assertEqual(run.needs(), {"jobs": [str(self.w.dir / "data")], "sessions": ["admin1", "root"]})
        run, _ = self.started([self.move()])
        self.assertEqual(run.needs(), {"jobs": [str(self.w.dir / "data")], "sessions": None})
        run, _ = self.started([self.move(), {"kind": "stop"}])
        self.assertEqual(run.needs()["jobs"], mw.ALL)


class TheRun(Base):
    def test_a_cancelled_task_leaves_the_rest_of_its_array(self):
        """The last started task has the array's own id, and `scancel <array id>` is every task."""
        data = str(self.w.dir / "data")
        self.w.queue = [
            job(9, "a", "2026-12-12T00:00", cwd=f"{data}/a", array_job_id=value(9), array_task_id=value(3)),
            job(10, "a", "2026-12-12T00:00", array_job_id=value(9), array_task_id=value(0), state="PENDING"),
        ]
        run, _ = self.started([self.move()])
        run.cancel_jobs([data])
        self.assertEqual([c for c in self.words() if c.startswith("scancel")], [CANCEL + "9_3"])
        self.assertEqual([j["job_id"] for j in self.w.queue], [10])

    def test_a_window_that_moves_a_directory_ends_only_what_works_there(self):
        data = str(self.w.dir / "data")
        self.w.queue = [
            job(1, "x", "2026-12-12T00:00"),
            job(2, "user2", "2026-12-12T00:00", cwd=f"{data}/alice/exp"),
        ]
        self.w.reserved = False
        run, chat = self.started([self.move(), self.private()])
        self.assertEqual(run.tick_now(), 0)
        self.assertEqual([c for c in self.words() if c.startswith("scancel")], [CANCEL + "2"])
        self.assertEqual([j["job_id"] for j in self.w.queue], [1], "a job working elsewhere runs on")
        self.assertEqual(
            [c for c in self.words() if c.startswith("loginctl")],
            ["loginctl terminate-user 2001", "loginctl terminate-user 2002"],
            "the system's accounts and the excluded logins keep their sessions",
        )
        moved = self.w.dir / "home" / "alice" / "from-data" / "alice" / "set.tar"
        self.assertEqual(moved.read_text(), "x")
        self.assertFalse(
            (self.w.dir / "data").exists(), "emptied, the directory goes: no path is left behind"
        )
        self.assertEqual((self.w.dir / "namespace.conf").read_text(), run.cfg["works"][1]["conf_text"])
        self.assertEqual((self.w.dir / "tmp-inst" / ME / "mine.txt").read_text(), "x")
        self.assertFalse((self.w.dir / "tmp" / "mine.txt").exists())
        self.assertFalse(
            [c for c in self.words() if c.startswith("scontrol delete")],
            "no reservation was made, none removed",
        )
        self.assertEqual([t for c, _, t in chat.posts if c == "#status"],
                         [mw.line_start("`/home` maintenance", mw.when(START), mw.when(END)),
                          mw.line_end("`/home` maintenance", self.w.t)])  # fmt: skip
        self.assertEqual({cls for c, cls, _ in chat.posts if c == "#status"}, {mw.EVENT})
        self.assertEqual(run.state["phase"], "done")
        self.assertFalse([t for c, _, t in chat.posts if c == "#admin"])

    def test_an_entry_that_stays_keeps_the_directory_and_is_said(self):
        run, chat = self.started([self.move(logins={"1": "alice"})])
        run.tick_now()
        self.assertTrue((self.w.dir / "data" / "stranger").is_dir(), "an entry of no active person stays")
        self.assertEqual(run.state["phase"], "skipped")
        self.assertTrue([t for c, _, t in chat.posts if c == "#admin" and "stranger" in t])

    def test_the_way_in_is_never_touched(self):
        run, _ = self.started([self.move(), self.private(), {"kind": "stop"}])
        run.tick_now()
        for call in self.words():
            self.assertNotRegex(
                call, r"\bsshd?\b|pam|nologin|usermod|passwd|systemctl (?!reset-failed user@)", call
            )

    def test_the_run_never_ends_the_session_that_carries_it(self):
        self.w.mine = 2002
        run, _ = self.started([self.private()])
        run.tick_now()
        self.assertEqual(
            [c for c in self.words() if c.startswith("loginctl")], ["loginctl terminate-user 2001"]
        )

    def test_a_service_account_in_a_person_s_range_keeps_its_sessions(self):
        """2026-12-15: deepops' service accounts may hold numbers from UID_MIN on (slurm's
        22078); a session of one is a service's (cluster_tools.accounts)."""
        self.w.mine, self.w.services = 2002, frozenset({2001})
        run, _ = self.started([self.private()])
        run.tick_now()
        self.assertEqual([c for c in self.words() if c.startswith("loginctl")], [])

    def test_a_work_that_needs_all_jobs_stopped_closes_and_opens_the_cluster(self):
        self.w.queue = [job(1, "x", "2026-12-12T00:00"), job(2, "y", "2026-12-12T00:00", state="PENDING")]
        run, _ = self.started([{"kind": "stop"}])
        run.tick_now()
        self.assertEqual(
            [c for c in self.words() if c.startswith("scancel")], [CANCEL + "1"], "a pending job waits"
        )
        self.assertIn("scontrol delete ReservationName=maintenance", self.words())
        self.assertEqual(run.state["phase"], "done")
        self.assertIn("after stop", [s for _, s in run.state["steps"]])

    def test_a_window_that_ended_asks_for_no_reservation(self):
        # The role reserves every node when the command says all jobs must stop: a deploy
        # after the cluster opened, the window's end still ahead, would have closed it.
        for fate, phase in ((None, "done"), (mw.Skip("an error"), "skipped")):
            with self.subTest(phase=phase):
                Stop.fate = fate
                run, _ = self.started([{"kind": "stop"}])
                if phase == "done":
                    self.assertEqual(run.outstanding()["jobs"], mw.ALL)
                run.state["phase"] = "waiting"
                self.assertEqual(run.outstanding()["jobs"], mw.ALL)
                run.phase(phase)
                again, _ = self.started([{"kind": "stop"}])
                self.assertEqual(again.outstanding(), {"jobs": [], "sessions": None})
                moved = mw.Run({**again.cfg, "start": "2027-01-31T09:00"}, again.host)
                self.assertEqual(
                    moved.outstanding()["jobs"], mw.ALL, "another window is not the one that ended"
                )

    def test_a_skipped_work_stops_the_ones_after_it_and_the_cluster_opens(self):
        Stop.fate = mw.Skip("the filesystem recorded an error")
        run, chat = self.started([{"kind": "stop"}, self.move()])
        run.tick_now()
        self.assertEqual(run.state["phase"], "skipped")
        self.assertTrue((self.w.dir / "data" / "alice").is_dir(), "the work after it was not carried")
        self.assertIn("scontrol delete ReservationName=maintenance", self.words())
        admin = [t for c, _, t in chat.posts if c == "#admin"]
        self.assertTrue(admin and "Not done: stop" in admin[-1] and "recorded an error" in admin[-1], admin)
        self.assertEqual(rich.problems(rich.message(admin[-1])), [])

    def test_a_state_nobody_vouches_for_holds_the_cluster_closed(self):
        Stop.fate = mw.Hold("tune2fs ended with 1")
        run, chat = self.started([{"kind": "stop"}])
        self.assertEqual(run.tick_now(), 2)
        self.assertEqual(run.state["phase"], "held")
        self.assertFalse([c for c in self.words() if c.startswith("scontrol delete")])
        self.assertIn("scontrol update ReservationName=maintenance EndTime=2026-12-10T02:00", self.words())
        self.assertIn(mw.line_held("`/home` maintenance"), [t for _, _, t in chat.posts])
        self.assertTrue(
            [t for c, cls, t in chat.posts if c == "#admin" and cls == "action" and "<!subteam^S1>" in t]
        )
        # a held window is left alone by the ticks; an administrator's `works` only finishes
        Stop.fate = None
        calls = len(self.w.calls)
        again, _ = self.started([{"kind": "stop"}])
        again.tick_now()
        self.assertEqual([c for c in self.w.calls[calls:] if c[:2] != ["scontrol", "show"]], [])
        self.assertEqual(again.works_now(), 0)
        self.assertEqual(Stop.carried, 1, "a work is never carried twice")
        self.assertEqual(again.state["phase"], "skipped")

    def test_a_held_window_stays_closed_for_as_long_as_it_is_held(self):
        """Its end moved once, a day out, and at that end the reservation let jobs in with
        the administrators' work half done. Where nothing looked until that end was past
        (the host down), Slurm has let the jobs in: it finishes and says how it stands."""
        Stop.fate = mw.Hold("tune2fs ended with 1")
        self.started([{"kind": "stop"}])[0].tick_now()
        self.w.t = mw.when("2026-12-09T13:00")
        self.started([{"kind": "stop"}])[0].tick_now()
        self.assertNotIn("EndTime=2026-12-10T13:00", " ".join(self.words()), "half a day is left")
        for now, end in (("2026-12-09T14:00", "2026-12-10T14:00"), ("2026-12-10T09:00", "2026-12-11T09:00")):
            self.w.t = mw.when(now)
            again, chat = self.started([{"kind": "stop"}])
            again.tick_now()
            self.assertEqual(again.state["phase"], "held")
            self.assertIn(f"scontrol update ReservationName=maintenance EndTime={end}", self.words())
            self.assertEqual(chat.posts, [], "said once, when it was held")
        self.w.t = mw.when("2026-12-12T09:00")
        calls = len(self.w.calls)
        late, chat = self.started([{"kind": "stop"}])
        late.tick_now()
        self.assertEqual((late.state["phase"], Stop.carried), ("skipped", 1))
        self.assertFalse([c for c in self.words()[calls:] if "EndTime" in c], "never closed again")
        [admin] = [t for c, _, t in chat.posts if c == "#admin"]
        self.assertIn("Not done: stop", admin)

    def test_a_run_a_reboot_interrupted_only_finishes(self):
        run, _ = self.started([{"kind": "stop"}])
        run.state.update(phase="running", prepared=True, carried=True)
        run.mark("stop", "begin")
        again, _ = self.started([{"kind": "stop"}])
        self.assertEqual(again.tick_now(), 2)
        self.assertEqual((Stop.carried, again.state["phase"]), (0, "held"))
        self.assertIn("not seen to end", again.state["why"])

    def test_a_fault_of_the_tool_holds_too(self):
        Stop.fate = RuntimeError("a bug")
        run, _ = self.started([{"kind": "stop"}])
        with self.assertRaises(RuntimeError):
            run.tick_now()
        self.assertEqual(run.state["phase"], "held")
        self.assertFalse([c for c in self.words() if c.startswith("scontrol delete")])

    def test_a_long_work_extends_the_window(self):
        self.w.t = mw.when("2026-12-09T09:55")
        run, chat = self.started([{"kind": "stop"}])
        run.tick()
        self.assertIn("scontrol update ReservationName=maintenance EndTime=2026-12-09T11:00", self.words())
        self.assertIn(
            mw.line_extended("`/home` maintenance", mw.when("2026-12-09T11:00")),
            [t for _, _, t in chat.posts],
        )
        self.assertEqual(run.state["end"], "2026-12-09T11:00")

    def test_no_work_begins_past_the_end(self):
        """The reservation ended with the window: a work that began then closed a cluster
        whose people were told it is open."""

        def too_long(work, run):
            Stop.is_done = True
            self.w.t = mw.when(END) + 60

        with mock.patch.object(Stop, "carry", too_long):
            run, chat = self.started([{"kind": "stop"}, self.move()])
            run.tick_now()
        self.assertFalse([c for c in self.words() if "EndTime" in c])
        self.assertTrue((self.w.dir / "data" / "alice" / "set.tar").exists(), "nothing moved")
        self.assertEqual(run.state["phase"], "skipped")
        self.assertIn("it ended at 2026-12-09T10:00", run.state["why"])

    def test_a_work_begun_near_the_end_extends_the_window_first(self):
        """tick() was never called outside the tests: a window whose first work ran up
        to its end began the next one with the end people read already gone."""

        def long_work(work, run):
            Stop.carried += 1
            Stop.is_done = True
            self.w.t = mw.when("2026-12-09T09:55")

        with mock.patch.object(Stop, "carry", long_work):
            run, chat = self.started([{"kind": "stop"}, self.move()])
            run.tick_now()
        self.assertIn("scontrol update ReservationName=maintenance EndTime=2026-12-09T11:00", self.words())
        status = [t for c, _, t in chat.posts if c == "#status"]
        self.assertEqual(status[1], mw.line_extended("`/home` maintenance", mw.when("2026-12-09T11:00")))
        self.assertEqual((run.state["end"], run.state["phase"]), ("2026-12-09T11:00", "done"))

    def test_unarmed_works_wait_for_an_administrator_and_lapse_at_the_end(self):
        self.w.queue = [job(1, "x", "2026-12-12T00:00")]
        run, chat = self.started([{"kind": "stop"}], armed=False)
        run.tick_now()
        self.assertEqual((run.state["phase"], Stop.carried), ("waiting", 0))
        self.assertIn(CANCEL + "1", self.words())
        self.assertTrue([t for c, _, t in chat.posts if c == "#admin" and "works" in t])
        self.w.t = mw.when(END) + 60
        late, _ = self.started([{"kind": "stop"}], armed=False)
        late.tick_now()
        self.assertEqual((late.state["phase"], Stop.carried), ("skipped", 0))
        self.assertIn("scontrol delete ReservationName=maintenance", self.words())

    def test_the_administrators_own_work_waits_for_them_and_their_works_opens(self):
        hand = {"kind": "by_hand", "what": "NVIDIA driver 620, reboot"}
        self.assertEqual(self.started([hand])[0].needs(), {"jobs": mw.ALL, "sessions": None})
        self.w.queue = [job(1, "x", "2026-12-12T00:00")]
        run, chat = self.started([hand])  # armed, but the run never carries it
        run.tick_now()
        self.assertEqual(run.state["phase"], "waiting")
        self.assertIn(CANCEL + "1", self.words())
        self.assertTrue([t for c, _, t in chat.posts if c == "#admin" and "NVIDIA driver 620, reboot" in t])
        # the administrators' `works`: done, the cluster opens
        done, _ = self.started([hand])
        self.assertEqual(done.works_now(), 0)
        self.assertEqual(done.state["phase"], "done")
        self.assertIn("scontrol delete ReservationName=maintenance", self.words())

    def test_the_end_of_a_window_nobody_works_in_opens_the_cluster(self):
        """2026-12-21: a by_hand window nobody started held the cluster closed past its
        end, a day at a time. Its end opens it, the work said not done."""
        hand = {"kind": "by_hand", "what": "NVIDIA driver 620, reboot"}
        run, _ = self.started([hand])
        run.tick_now()
        self.w.t = mw.when(END) + 60
        late, chat = self.started([hand])
        late.tick_now()
        self.assertEqual(late.state["phase"], "skipped")
        self.assertIn("scontrol delete ReservationName=maintenance", self.words())
        self.assertIn(mw.line_end("`/home` maintenance", self.w.t), [t for _, _, t in chat.posts])
        admin = [t for c, _, t in chat.posts if c == "#admin"]
        self.assertTrue(admin and "Not done: by_hand NVIDIA driver 620, reboot" in admin[-1], admin)
        self.assertIn("extend MINUTES", admin[-1])

    def test_those_doing_the_work_extend_the_window(self):
        hand = {"kind": "by_hand", "what": "NVIDIA driver 620, reboot"}
        run, chat = self.started([hand])
        with self.assertRaises(mw.Error):
            run.extend_by(60)  # nothing is under way before the start
        run.tick_now()
        self.w.t = mw.when(END) - 300
        run.extend_by(90)
        self.assertEqual(run.state["end"], "2026-12-09T11:30")
        self.assertIn("scontrol update ReservationName=maintenance EndTime=2026-12-09T11:30", self.words())
        self.assertIn(
            mw.line_extended("`/home` maintenance", mw.when("2026-12-09T11:30")),
            [t for _, _, t in chat.posts],
        )
        self.w.t = mw.when(END) + 60
        again, _ = self.started([hand])
        again.tick_now()
        self.assertEqual(again.state["phase"], "waiting", "the extended end has not come")

    def test_a_confirmed_window_is_said_a_day_and_an_hour_before(self):
        said = lambda chat: [t for c, _, t in chat.posts if c == "#status"]  # noqa: E731
        run, chat = self.started([{"kind": "stop"}])
        line = mw.line_ahead("`/home` maintenance", mw.when(START), mw.when(END))
        for hours, lines in ((30, 0), (24, 1), (23, 1), (2, 1), (1, 2), (0.5, 2)):
            with self.subTest(hours=hours):
                self.w.t = mw.when(START) - hours * 3600
                run.tick_now()
                self.assertEqual(said(chat), [line] * lines)

    def test_a_window_confirmed_late_gets_one_line_and_an_unconfirmed_one_none(self):
        run, chat = self.started([{"kind": "stop"}], confirmed=False)
        self.w.t = mw.when(START) - 1200
        run.tick_now()
        self.assertEqual(chat.posts, [])
        run.confirm("admin1")
        run.tick_now()
        run.tick_now()
        self.assertEqual(len([t for c, _, t in chat.posts if c == "#status"]), 1)

    def test_a_window_nobody_confirmed_is_called_off_at_its_start(self):
        """2026-12-21: a window stated a week before ran at its hour while the person
        responsible had forgotten it. Without a go-ahead its start takes nothing."""
        self.w.queue = [job(1, "x", "2026-12-12T00:00")]
        run, chat = self.started([{"kind": "stop"}], confirmed=False)
        self.assertFalse(run.confirmed())
        self.refused(run, "not confirmed as it is set now")
        self.assertEqual(run.tick_now(), 0)
        self.assertEqual(run.state["phase"], "unconfirmed")
        self.assertEqual(Stop.carried, 0)
        self.assertFalse([c for c in self.words() if c.startswith("scancel")])
        self.assertIn("scontrol delete ReservationName=maintenance", self.words())
        self.assertIn(
            mw.line_called_off("`/home` maintenance"), [t for c, _, t in chat.posts if c == "#status"]
        )
        admin = [t for c, _, t in chat.posts if c == "#admin"]
        self.assertTrue(
            admin and "nobody confirmed it" in admin[-1] and admin[-1].endswith(" confirm."), admin
        )
        self.assertEqual(run.outstanding(), {"jobs": [], "sessions": None}, "no deploy reserves it again")
        self.assertIn(
            'maintenance_window_confirmed{window="maintenance"} 0', Path(run.cfg["textfile"]).read_text()
        )
        with self.assertRaises(mw.Error):
            run.confirm("admin1")  # its start has run
        self.refused(run, "it is over (unconfirmed)")

    def refused(self, run, why):
        """An administrator's `works` refused for WHY, with nothing taken."""
        before = len([c for c in self.words() if c.startswith(TAKING)]), Stop.carried
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(mw.Refused, re.escape(why)):
            mw.works(run)
        self.assertEqual((len([c for c in self.words() if c.startswith(TAKING)]), Stop.carried), before)

    def test_works_is_refused_outside_the_window_and_once_it_is_over(self):
        """`works` asked for no go-ahead and looked at no clock: days before the start, or a
        week after the end, it cancelled every job of the cluster."""
        self.w.queue = [job(1, "x", "2027-01-12T00:00")]
        run, _ = self.started([{"kind": "stop"}])
        self.w.t = mw.when("2026-12-04T12:00")
        self.refused(run, f"it starts at {START}")
        self.w.t = mw.when(END) + 60
        self.refused(run, f"it ended at {END}")
        self.w.t = mw.when(START) + 60
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(mw.works(run), 0)
        self.assertEqual(
            out.getvalue(),
            "cancels: 1 jobs still run (1)\ncarries stop: 1 jobs still run (1)\n",
            "said first",
        )
        self.assertEqual((run.state["phase"], Stop.carried, self.w.queue), ("done", 1, []))
        self.w.queue = [job(2, "x", "2027-01-12T00:00")]
        self.refused(run, "it is over (done)")

    def test_a_start_cut_short_is_not_begun_again_past_the_end(self):
        """A host that stopped in the start and was back days later cancelled every job then."""
        self.w.queue = [job(1, "x", "2027-01-12T00:00")]
        run, _ = self.started([{"kind": "stop"}])
        run.phase("running")
        self.w.t = mw.when("2026-12-14T10:00")
        late, chat = self.started([{"kind": "stop"}])
        late.tick_now()
        self.assertEqual((late.state["phase"], Stop.carried, len(self.w.queue)), ("skipped", 0, 1))
        self.assertFalse([c for c in self.words() if c.startswith(TAKING)])
        [admin] = [t for c, _, t in chat.posts if c == "#admin"]
        self.assertIn("Its start was cut short", admin)

    def test_a_window_changed_under_way_takes_nothing_more_until_it_is_confirmed(self):
        """The go-ahead was looked at before the start alone: a work or an end written into the
        config after it was carried with nobody's word for it."""
        hand = {"kind": "by_hand", "what": "firmware"}
        self.started([hand])[0].tick_now()
        calls = len(self.w.calls)
        for change in ({"works": [hand, self.move()]}, {"works": [self.private()]}, {"works": [hand], "end": "2026-12-09T12:00"}):  # fmt: skip
            with self.subTest(change=change):
                works = change["works"]
                more = {k: v for k, v in change.items() if k != "works"}
                changed, chat = self.started(works, confirmed=False, **more)
                self.assertEqual((changed.tick_now(), changed.state["phase"]), (0, "waiting"))
                changed.tick_now()
                self.assertEqual(changed.state["end"], END, "the end that was confirmed")
                self.refused(changed, "not confirmed as it is set now")
                with self.assertRaises(mw.Refused):
                    changed.extend_by(60)
                told = [t for c, _, t in chat.posts if c == "#admin"]
                self.assertEqual(len(told), 1, "once")
                for part in (
                    "nobody can run jobs until 2026-12-09 10:00, when the cluster opens",
                    "Its start ran",
                    "Not done: ",
                    "call-off opens the cluster",
                ):
                    self.assertIn(part, told[0])
        self.assertFalse([c for c in self.words()[calls:] if c.startswith((*TAKING, "scontrol delete"))])
        self.assertTrue(self.w.reserved)
        self.w.t = mw.when(END) + 60
        with self.assertRaisesRegex(mw.Error, f"the window ended at {END}"):
            changed.confirm("admin1")  # its reservation has gone
        self.w.t = mw.when(START) + 60
        # confirmed as it is now, it goes on, with its new end
        changed.confirm("admin1")
        self.assertIn("scontrol update ReservationName=maintenance EndTime=2026-12-09T12:00", self.words())
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(mw.works(changed), 0)
        self.assertEqual(changed.state["phase"], "done")

    def test_a_window_changed_under_way_opens_at_the_end_that_was_confirmed(self):
        for phase in ("waiting", "running", "held"):
            with self.subTest(phase=phase):
                self.w.t, self.w.reserved = mw.when(START), True
                Path(self.w.dir / "state" / "state.json").unlink(missing_ok=True)
                run, _ = self.started([{"kind": "stop"}])
                run.state["prepared"] = True
                run.phase(phase)
                more = {"end": "2026-12-09T23:00"}
                self.started([{"kind": "stop"}], confirmed=False, **more)[0].tick_now()
                self.assertTrue(self.w.reserved)
                self.w.t = mw.when(END)
                late, chat = self.started([{"kind": "stop"}], confirmed=False, **more)
                late.tick_now()
                self.assertEqual((late.state["phase"], Stop.carried, self.w.reserved), ("skipped", 0, False))
                [admin] = [t for c, _, t in chat.posts if c == "#admin"]
                self.assertIn(
                    "not confirmed as it is set now, so nothing more was taken. Its start ran", admin
                )
                self.assertIn("Not done: stop", admin)

    def test_an_administrator_calls_a_window_off(self):
        for begun in (False, True):
            with self.subTest(begun=begun):
                self.w.reserved = True
                Path(self.w.dir / "state" / "state.json").unlink(missing_ok=True)
                run, chat = self.started([{"kind": "by_hand", "what": "firmware"}])
                if begun:
                    run.tick_now()
                run.called_off("admin1")
                self.assertEqual(run.state["phase"], "skipped" if begun else "unconfirmed")
                self.assertFalse(self.w.reserved)
                self.assertEqual(run.outstanding(), {"jobs": [], "sessions": None})
                self.assertIn("called off by admin1", [t for c, _, t in chat.posts if c == "#admin"][-1])
                self.refused(run, "it is over")
                with self.assertRaises(mw.Error):
                    run.called_off("admin1")

    def test_a_go_ahead_is_for_the_window_it_was_given_for(self):
        run, _ = self.started([{"kind": "stop"}], confirmed=False)
        run.confirm("admin1")
        self.assertTrue(run.confirmed())
        self.assertEqual(run.state["confirmed"]["by"], "admin1")
        self.assertIn("confirmed by admin1", [s for _, s in run.state["steps"]])
        for change in ({"end": "2026-12-09T11:00"}, {"works": [{"kind": "stop"}, self.move()]}):
            with self.subTest(change=change):
                moved = mw.Run({**run.cfg, **change}, self.w)
                self.assertFalse(moved.confirmed(), "a changed window is asked again")
        moved = mw.Run({**run.cfg, "start": "2027-01-31T09:00", "end": "2027-01-31T10:00"}, self.w)
        self.assertFalse(moved.confirmed())
        self.assertEqual(run.state["end"], END)
        longer, _ = self.started([{"kind": "stop"}], confirmed=False, end="2026-12-09T12:00")
        self.assertEqual(longer.state["end"], "2026-12-09T12:00", "an end changed before the start")

    def test_on_report_no_go_ahead_is_asked(self):
        run, _ = self.started([{"kind": "stop"}], confirmed=False, mode="report")
        run.tick_now()
        self.assertNotEqual(run.state["phase"], "unconfirmed")
        self.assertNotIn("maintenance_window_confirmed", Path(run.cfg["textfile"]).read_text())

    def test_the_administrators_work_says_what_it_is(self):
        for work in (
            {"kind": "by_hand"},
            {"kind": "by_hand", "what": " "},
            {"kind": "by_hand", "what": "x", "y": 1},
        ):
            with self.subTest(work=work), self.assertRaises(mw.config.ConfigError):
                self.config([work])

    def test_logins_are_proven_before_the_end_is_said(self):
        self.w.unreadable = {ME}
        run, chat = self.started([{"kind": "stop"}])
        run.tick_now()
        self.assertEqual(run.state["phase"], "held")
        self.assertIn(f"{ME} cannot read", run.state["why"])
        self.assertFalse([c for c in self.words() if c.startswith("scontrol delete")])
        self.assertFalse([t for _, _, t in chat.posts if "종료:" in t])
        self.w.unreadable, self.w.banners = set(), False
        silent = ["no SSH server answers on port 22 of 192.0.2.7"]
        self.assertEqual(self.started([{"kind": "stop"}])[0].logins_work(), silent)

    def test_the_check_says_what_would_hold_the_end(self):
        """2026-12-16: the check said ready, and the window it was asked about was held by the
        login check, which it had left out."""
        cfg = self.config([{"kind": "by_hand", "what": "x"}])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(mw.check(cfg, self.w), 0)
        self.assertIn("logins: ready", out.getvalue())
        self.w.banners = False
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(mw.check(cfg, self.w), 1)
        self.assertIn("logins: no SSH server answers on port 22", out.getvalue())

    def test_a_port_is_asked_where_the_ssh_server_takes_it(self):
        """2026-12-16: a port taken at the public address alone was asked at the loopback."""
        said = (
            "port 22\nport 7777\nlistenaddress 192.0.2.7:7777\nlistenaddress 127.0.0.1:22\n"
            "listenaddress [::]:22\nlistenaddress 0.0.0.0:2222\n"
        )
        host = mw.Host()
        with mock.patch.object(host, "outcome", return_value=(0, said, "")):
            self.assertEqual(host.sshd_addresses(7777), ["192.0.2.7"])
            self.assertEqual(host.sshd_addresses(22), ["127.0.0.1", "::1"])
            self.assertEqual(host.sshd_addresses(2222), ["127.0.0.1"])
            self.assertEqual(host.sshd_addresses(80), [])

    def test_a_rehearsal_never_reaches_slurm_logind_or_slack(self):
        run, _ = self.started([self.move(), self.private()], token_file="/nonexistent", **self.rehearsal())
        run._slack = None
        for by in ("scancel", "scontrol", "loginctl"):  # each of its own calls is left out, too
            with self.assertRaisesRegex(mw.Refused, f"{by} is the live cluster's"):
                run.take("take something", by=by)
        with self.assertRaises(mw.Refused):
            run.extend(mw.when(END) + 3600)
        self.assertEqual(run.works_now(), 0)
        self.assertEqual([c for c in self.w.calls if c[0] != "prove"], [], "no job, session or reservation")
        self.assertTrue((self.w.dir / "home" / "alice" / "from-data" / "alice").is_dir())
        self.assertTrue(
            (self.w.dir / "tmp-inst" / ME / "mine.txt").exists(), "the private directories are rehearsed"
        )
        for forbidden in (run.tick_now, run.prepare):
            with self.assertRaises(mw.Error):
                forbidden()

    def test_the_role_reads_the_second_look_as_the_tool_says_it(self):
        """The rehearsal took the line on logins, "ready" as ever, for a work left to do: from
        2026-12-16 none passed, and no window's works could be armed."""
        run, _ = self.started([self.move(), self.private()], token_file="/nonexistent", **self.rehearsal())
        looks = []
        for _ in range(2):  # before the works, and after
            with contextlib.redirect_stdout(io.StringIO()) as out:
                mw.check(run.cfg, self.w)
            looks.append(out.getvalue().splitlines())
            run.works_now()
        play = ansible_yaml.load(ROOT / "roles/maintenance_window/tasks/rehearse.yml")
        steps = [t for task in play for t in task.get("block", [task])]
        (task,) = [t for t in steps if t["name"] == "Check the rehearsal"]
        asked = [a for a in task["assert"]["that"] if "_again" in str(a)]
        self.assertEqual(len(asked), 2)
        for lines, passes in zip(looks, (False, True)):
            said = {"maintenance_window_rehearsal_again": {"stdout_lines": lines}}
            again = ansible_yaml.render(task["vars"]["_again"], said)
            self.assertEqual(ansible_yaml.condition(asked, {"_again": again}), passes, lines)

    def test_people_whose_jobs_will_be_cancelled_are_told_once_per_point(self):
        self.w.t = mw.when("2026-12-06T12:00")
        self.w.queue = [job(96423, "user1", "2026-12-12T09:00"), job(96398, "user1", "2026-12-12T09:00"),
                        job(7, "user1", "2026-12-08T09:00"), job(8, "nobody", "2026-12-12T09:00")]  # fmt: skip
        run, chat = self.started([{"kind": "stop"}])
        run.tick_now()
        run.tick_now()
        self.assertEqual(chat.dms, [(mw.NOTICE_KIND, "user1", True)])
        self.assertEqual(chat.posts[0][2], mw.notice_text(mw.when(START), mw.when(END), ["96398", "96423"]))
        self.w.t = mw.when("2026-12-08T03:00")
        day, chat2 = self.started([{"kind": "stop"}])
        day.tick_now()
        day.tick_now()
        self.assertEqual(len(chat2.dms), 1, "and once more a day before")
        self.assertEqual(
            self.w.calls,
            [c for c in self.w.calls if c[0] == "scontrol"],
            "nothing is stopped before the start",
        )

    def test_where_nobody_is_told_no_dm_goes_and_slurm_is_not_asked(self):
        """notify_medium none (cluster_person_notices false): the window's notices are a
        person's, so none goes; the start's cancels are the same either way."""
        self.w.t = mw.when("2026-12-06T12:00")
        self.w.queue = [job(96423, "user1", "2026-12-12T09:00")]
        run, chat = self.started([{"kind": "stop"}], notify_medium="none")
        run.tick_now()
        self.assertEqual(getattr(chat, "dms", []), [])
        self.assertNotIn("looked", run.state, "no job asked for")
        kept, chat = self.started([{"kind": "stop"}], notify_medium="none", dm_log_channel="#admins")
        kept.tick_now()
        self.assertEqual(len(chat.dms), 1, "with the administrators' record, the same notice is made for it")
        with self.assertRaisesRegex(mw.config.ConfigError, "notify_medium is one of slack, none"):
            self.config([{"kind": "stop"}], notify_medium="email")

    def test_people_whose_jobs_work_under_a_moved_directory_are_told_the_new_path(self):
        data = str(self.w.dir / "data")
        home = str(self.w.dir / "home")
        self.w.t = mw.when("2026-12-06T12:00")
        self.w.queue = [
            job(11, "user2", "2026-12-12T09:00", cwd=f"{data}/alice/exp"),
            job(
                12,
                "user2",
                "2026-12-12T09:00",
                cwd="/elsewhere",
                state="PENDING",
                standard_output=f"{data}/bob/out",
            ),
            job(13, "user2", "2026-12-07T09:00", cwd="/elsewhere"),
            job(14, "user1", "2026-12-12T09:00", cwd="/elsewhere"),
        ]
        run, chat = self.started([self.move()])
        run.tick_now()
        run.tick_now()
        # 2026-12-06: one DM for the jobs a move touches, saying each one's fate by how
        # it stands; the cancel's own notice no longer repeats the same job, and nobody
        # reads a cancel into a job that is still to start.
        self.assertEqual(sorted(chat.dms), [(mw.MOVE_KIND, "user2", True)])
        texts = [t for _, _, t in chat.posts]
        self.assertIn(
            f"점검: 2026-12-09(수) 02:00부터 10:00까지\n"
            f"기존 경로: `{data}/alice`\n새 경로: `{home}/alice/from-data/alice`\n"
            f"기존 경로: `{data}/bob`\n새 경로: `{home}/alice/from-data/bob`\n"
            "점검 시작 시 실행 중인 잡: 2026-12-09(수) 02:00 취소\n- `11`\n"
            "대기 중인 잡: 점검 시작 시 실행 중인 경우 취소, 점검 후 기존 경로 사용 불가\n- `12`",
            texts,
        )
        self.assertEqual(
            mw.move_text(mw.when(START), mw.when(END), [("/a", "/b")], {"before": ["7"]}).splitlines()[1:],
            ["기존 경로: `/a`", "새 경로: `/b`"],
        )
        self.assertEqual(rich.problems(rich.message(texts[-1])), [])

    def test_the_metrics_say_what_an_alert_needs(self):
        self.w.t = mw.when("2026-12-06T12:00")
        self.w.reserved = False
        run, _ = self.started([{"kind": "stop"}])
        run.tick_now()
        text = Path(run.cfg["textfile"]).read_text()
        for line in (
            'maintenance_window_reservation_needed{window="maintenance"} 1',
            'maintenance_window_reserved{window="maintenance"} 0',
            'maintenance_window_phase{phase="idle",window="maintenance"} 1',
            'maintenance_window_work_done{window="maintenance",work="stop"} 0',
            'maintenance_window_armed{window="maintenance"} 1',
            "maintenance_window_start_timestamp_seconds",
            "maintenance_window_last_success_timestamp_seconds",
        ):
            self.assertIn(line, text)
        run, _ = self.started([self.move()])
        run.metrics()
        self.assertIn(
            'maintenance_window_reservation_needed{window="maintenance"} 0',
            Path(run.cfg["textfile"]).read_text(),
        )

    def test_no_window_is_no_run(self):
        run, _ = self.started([self.move()], start="", end="")
        self.assertEqual(run.tick_now(), 0)
        self.assertEqual(self.w.calls, [])
        self.assertTrue((self.w.dir / "data" / "alice").is_dir())
        self.assertIn(
            "maintenance_window_last_success_timestamp_seconds", Path(run.cfg["textfile"]).read_text()
        )

    def test_the_starts_cancel_is_marked_and_told_after_once(self):
        """Each job the start cancels is marked as the cluster's cancel
        (its AdminComment, as cluster_tools.ladder marks one), so the MailProg sends no end
        notice of its own, and its person gets one DM of them after the cancel, once."""
        self.w.queue = [job(2, "user2", "2026-12-12T00:00"), job(3, "user2", "2026-12-12T00:00")]
        self.w.reserved = False
        run, chat = self.started([{"kind": "stop"}])
        run.tick_now()
        # One request marks and cancels them all: one for each mark took minutes for thousands.
        self.assertEqual([c for c in self.words() if not c.startswith("scontrol show")], [CANCEL + "2 3"])
        told = [d for d in chat.dms if d[0] == mw.CANCELLED_KIND]
        self.assertEqual([d[1] for d in told], ["user2"])
        self.assertTrue([t for _, _, t in chat.posts if t == mw.cancelled_text(mw.when(START), ["2", "3"])])
        run.tick_now()
        self.assertEqual(len([d for d in chat.dms if d[0] == mw.CANCELLED_KIND]), 1, "once")

    def test_a_silent_slurm_at_the_end_is_not_an_open_cluster(self):
        """No answer was read as no reservation: the status channel said the cluster open, the
        window was over, and the reservation kept everybody out until its end."""
        gone = (124, "", "timeout after 60s")
        for how in ("the end", "the delete", "called off"):
            with self.subTest(how=how):
                self.w.reserved, self.w.silent = True, None
                Path(self.w.dir / "state" / "state.json").unlink(missing_ok=True)
                Stop.is_done, Stop.fate = False, mw.Skip("a fault")
                run, chat = self.started([{"kind": "stop"}], confirmed=how != "called off")
                self.w.silent = {"scontrol show": gone} if how != "the delete" else {"scontrol delete": gone}
                if how == "the delete":  # and nothing more after it
                    self.w.after = lambda argv: (
                        argv[1] == "delete" and self.w.silent.update({"scontrol show": gone})
                    )
                self.assertEqual(run.tick_now(), 2)
                self.assertNotIn(
                    "the cluster is open", " ".join(t for c, _, t in chat.posts if c == "#status")
                )
                self.assertTrue([t for c, _, t in chat.posts if c == "#admin" and "Slurm does not say" in t])
                self.assertEqual(run.state["end"], END, "nor closed for longer")
                again, chat = self.started([{"kind": "stop"}], confirmed=False)
                self.assertEqual(again.tick_now(), 2)
                self.w.silent = self.w.after = None
                last, chat = self.started([{"kind": "stop"}], confirmed=False)
                self.assertEqual(last.tick_now(), 0)
                self.assertFalse(self.w.reserved)
                self.assertIn("the cluster is open", " ".join(t for c, _, t in chat.posts if c == "#status"))
                if how != "called off":
                    self.assertIn("stop: a fault", " ".join(t for c, _, t in chat.posts if c == "#admin"))

    def test_an_extension_slurm_did_not_take_is_none(self):
        hand = {"kind": "by_hand", "what": "firmware"}
        run, chat = self.started([hand])
        run.tick_now()
        self.w.silent, posts = {"scontrol update": (1, "", "Invalid EndTime")}, len(chat.posts)
        with self.assertRaisesRegex(mw.Error, f"still ends {END}.*Invalid EndTime"):
            run.extend_by(60)
        self.assertEqual((run.state["end"], len(chat.posts)), (END, posts))

    def test_a_scancel_that_fails_is_said(self):
        self.w.queue = [job(2, "user2", "2026-12-12T00:00", cwd=f"{self.w.dir}/data/alice/exp")]
        self.w.reserved = False
        self.w.fail["scancel"] = 1
        run, chat = self.started([self.move()])
        run.tick_now()
        self.assertTrue([t for c, _, t in chat.posts if c == "#admin" and "scancel failed (refused)" in t])

    def test_a_session_list_or_an_end_that_fails_is_said_never_read_as_nobody_or_done(self):
        """loginctl failing read as nobody logged in, and terminate-user's exit status
        was not read: the window went on as if every session had ended."""
        self.w.sessions = None
        run, chat = self.started([self.private()])
        run.tick_now()
        self.assertFalse([c for c in self.words() if c.startswith("loginctl terminate-user")])
        self.assertTrue([t for c, _, t in chat.posts if c == "#admin" and "no login session was ended" in t])

    def test_an_end_of_sessions_that_fails_is_said(self):
        self.w.fail["loginctl"] = 1
        run, chat = self.started([self.private()])
        run.tick_now()
        self.assertTrue([t for c, _, t in chat.posts
                         if c == "#admin" and "terminate-user failed for alice, bob" in t])  # fmt: skip

    def test_on_report_everything_is_worked_out_and_said_and_nothing_taken(self):
        """2026-12-10: dry_run silenced Slack and nothing else: the jobs were cancelled,
        the sessions ended and the directories moved, unseen. The window's mode is every
        enforcer's (cluster_tools.enforcement): on report it is worked out, listed and
        posted as it would run, in words that say nothing is taken yet, and takes nothing;
        nobody is sent a DM (a DM only of what is done)."""
        data = str(self.w.dir / "data")
        self.w.t = mw.when("2026-12-06T12:00")
        self.w.queue = [job(2, "user2", "2026-12-12T00:00", cwd=f"{data}/alice/exp")]
        self.w.reserved = False
        run, chat = self.started([self.move(), self.private()], mode="report")
        run.tick_now()
        self.assertFalse(getattr(chat, "dms", []), "no DM on report")
        self.w.t += mw.NOTIFY_EVERY
        enforced, told_again = self.started([self.move(), self.private()])
        enforced.tick_now()
        self.assertTrue(told_again.dms, "told once it will be taken")
        self.assertFalse([t for _, _, t in told_again.posts if enforcement.REPORT_ONLY in t])
        self.w.t, chat.posts = mw.when(START), []
        run, chat = self.started([self.move(), self.private()], mode="report")
        self.assertEqual(run.tick_now(), 0)
        self.assertEqual([c for c in self.words() if c.startswith(("scancel", "loginctl", "prove"))], [])
        self.assertEqual(self.w.queue[0]["job_id"], 2, "the job runs on")
        self.assertTrue((self.w.dir / "data" / "alice" / "set.tar").exists(), "nothing moved")
        self.assertFalse((self.w.dir / "namespace.conf").exists(), "nothing switched")
        self.assertTrue((self.w.dir / "tmp" / "mine.txt").exists())
        status = [t for c, _, t in chat.posts if c == "#status"]
        self.assertEqual(
            status[0],
            f"{mw.line_start('`/home` maintenance', mw.when(START), mw.when(END))}\n{i18n.EN[enforcement.REPORT_ONLY]}",
        )
        [said] = [t for c, _, t in chat.posts if c == "#admin"]
        self.assertIn("1 jobs working under", said)
        self.assertIn("would be cancelled (2); none was", said)
        self.assertIn("on report, not carried (the login sessions of alice, bob would end)", said)
        self.assertEqual(run.state["phase"], "skipped", "the works were not done")
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(mw.Refused, "it is over"):
            mw.works(run)
        # the functions that take refuse on report, whoever calls them
        for work in run.works:
            with self.assertRaises(enforcement.NotEnforced):
                work.carry(run)
        with self.assertRaises(enforcement.NotEnforced):
            run.end_sessions([])
        # nothing is closed on report: no reservation is needed
        all_jobs, _ = self.started([{"kind": "stop"}], mode="report")
        all_jobs.metrics()
        self.assertIn(
            'maintenance_window_reservation_needed{window="maintenance"} 0',
            Path(run.cfg["textfile"]).read_text(),
        )
        with self.assertRaises(mw.config.ConfigError):  # off is no window, not a mode of one
            self.config([self.move()], mode="off")
        # retired, as a key leaves a tool: accepted from a config written before, never read
        self.assertEqual(self.config([self.move()], dry_run=True)["mode"], enforcement.ENFORCE)

    def test_slurm_silent_cancels_nothing_and_says_so(self):
        self.w.queue = None
        run, chat = self.started([self.move()])
        run.tick_now()
        self.assertFalse([c for c in self.words() if c.startswith("scancel")])
        self.assertTrue([t for c, _, t in chat.posts if c == "#admin" and "Slurm did not answer" in t])

    def test_a_work_is_never_carried_while_its_jobs_may_still_run(self):
        """2026-12-10: a stop that failed was only noted, and the work went on: a
        directory renamed away under a running job, and the window recorded done. Before
        each work Slurm is read again; a work whose jobs it does not list as gone is
        skipped, and the skip is what the alert reads, not only a line in Slack."""
        data = str(self.w.dir / "data")
        for how in ("slurm silent", "scancel refused", "jobs outlive the wait"):
            with self.subTest(how=how):
                Path(self.w.dir / "state" / "state.json").unlink(missing_ok=True)
                self.w.t, self.w.calls, self.w.reserved = mw.when(START), [], False
                self.w.queue = [job(2, "user2", "2026-12-12T00:00", cwd=f"{data}/alice/exp")]
                self.w.fail = {"scancel": 1} if how == "scancel refused" else {}
                self.w.lingering = how == "jobs outlive the wait"
                if how == "slurm silent":
                    self.w.queue = None
                run, chat = self.started([self.move()])
                run.tick_now()
                self.assertTrue((self.w.dir / "data" / "alice" / "set.tar").exists(), "nothing moved")
                self.assertEqual(run.state["phase"], "skipped")
                self.assertIn("not carried", run.state["why"])
                self.assertTrue(
                    [t for c, _, t in chat.posts if c == "#admin" and "Not done: move_to_owners" in t]
                )
                prom = Path(run.cfg["textfile"]).read_text()
                for line in (
                    'maintenance_window_phase{phase="skipped",window="maintenance"} 1',
                    f'maintenance_window_work_done{{window="maintenance",work="move_to_owners {data}"}} 0',
                ):
                    self.assertIn(line, prom, "what MaintenanceWindowWorkNotDone reads")

    def test_an_administrators_works_after_a_start_that_never_ran_cancels_first(self):
        """MaintenanceWindowNotRun tells the administrators to run `works`; it went
        straight to the works, with no job cancelled, and moved a directory under one."""
        data = str(self.w.dir / "data")
        self.w.queue = [job(2, "user2", "2026-12-12T00:00", cwd=f"{data}/alice/exp")]
        self.w.reserved = False
        run, _ = self.started([self.move()])
        self.w.t = mw.when(START) + 3600  # the timer was off at the start
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(mw.works(run), 0)
        again = run
        self.assertEqual([c for c in self.words() if c.startswith("scancel")], [CANCEL + "2"])
        self.assertEqual((again.state["phase"], self.w.queue), ("done", []))
        self.assertTrue((self.w.dir / "home" / "alice" / "from-data" / "alice" / "set.tar").exists())
        # a rehearsal never cancels, whatever its state says
        calls = len(self.w.calls)
        rehearsal, _ = self.started(
            [self.move()], start="2026-12-16T02:00", end="2026-12-16T10:00", **self.rehearsal()
        )
        rehearsal.works_now()
        self.assertEqual([c for c in self.w.calls[calls:] if c[0] != "prove"], [])


class Works(Base):
    def test_move_to_owners_is_the_one_module_the_playbook_runs_too(self):
        cfg = {k: v for k, v in self.move().items() if k != "kind"}
        plan = move_to_owners.plan(cfg)
        self.assertEqual([m["to"] for m in plan["move"]],
                         [str(self.w.dir / "home/alice/from-data" / n) for n in ("alice", "bob", "stranger")])  # fmt: skip
        self.assertEqual({m["uid"] for m in plan["move"]}, {UID})
        (self.w.dir / "home/alice/from-data").mkdir()
        (self.w.dir / "home/alice/from-data/bob").mkdir()
        done = move_to_owners.apply({**cfg, "logins": {str(UID): "alice"}})
        self.assertEqual(
            done["blocked"], [str(self.w.dir / "data/bob")], "a destination that exists is never written over"
        )
        self.assertEqual(done["removed"], "", "the directory stays while an entry does")
        (self.w.dir / "data/bob").rmdir()
        self.assertEqual(move_to_owners.apply(cfg)["removed"], str(self.w.dir / "data"))
        self.assertEqual(
            move_to_owners.plan(cfg), {"move": [], "kept": [], "blocked": []}, "gone: nothing to move"
        )
        self.assertEqual(oct((self.w.dir / "home/alice/from-data").stat().st_mode & 0o777), "0o755")

    def test_a_move_never_follows_what_a_person_put_in_its_way(self):
        """2026-12-06: the move runs as root inside each owner's home, which the owner
        writes in. A link named as the subdirectory took the rename (and the new
        directory's chown) wherever its owner pointed it: another person's home, a file
        of the system's. A subdirectory, or a home, that is not the owner's own directory
        blocks the entry instead, and nothing is created, owned or moved through it."""
        cfg = {k: v for k, v in self.move().items() if k != "kind"}
        victim = self.w.dir / "home" / "victim"
        victim.mkdir()
        (self.w.dir / "home/alice/from-data").symlink_to(victim)
        self.assertEqual(move_to_owners.plan(cfg)["move"], [], "a link is no destination")
        done = move_to_owners.apply(cfg)
        self.assertEqual((done["moved"], sorted(os.listdir(victim))), ([], []))
        self.assertEqual(len(done["blocked"]), 3)
        self.assertTrue((self.w.dir / "data/alice/set.tar").exists(), "the entries stay")
        # the link put there after the plan was read: the move's own look refuses it
        (self.w.dir / "home/alice/from-data").unlink()
        planned = move_to_owners.plan(cfg)
        self.assertEqual(len(planned["move"]), 3)
        (self.w.dir / "home/alice/from-data").symlink_to(victim)
        with mock.patch.object(move_to_owners, "plan", lambda _: planned):
            done = move_to_owners.apply(cfg)
        self.assertEqual((done["moved"], sorted(os.listdir(victim))), ([], []))
        # a home that is a link is no home
        (self.w.dir / "home/alice/from-data").unlink()
        (self.w.dir / "home/alice").rename(self.w.dir / "home/real")
        (self.w.dir / "home/alice").symlink_to(self.w.dir / "home/real")
        self.assertEqual(move_to_owners.apply(cfg)["moved"], [])
        self.assertFalse((self.w.dir / "home/real/from-data").exists(), "nothing made through the link")

    def test_a_move_across_filesystems_or_with_a_bad_name_is_refused(self):
        cfg = {k: v for k, v in self.move().items() if k != "kind"}
        for bad in (
            {"subdir": "../x"},
            {"source": "data"},
            {"home_mode": "750"},
            {"logins": {"alice": "alice"}},
            {"logins": {str(UID): "1234"}},
            {"logins": {str(UID): ".alice"}},
        ):
            with self.subTest(bad=bad), self.assertRaises(move_to_owners.Error):
                move_to_owners.check({**cfg, **bad})
        for login in ("_svc", "a.b", "Ab"):  # the roster's rule, plugins/filter/logins.py
            self.assertEqual(
                move_to_owners.check({**cfg, "logins": {str(UID): login}})["logins"], {str(UID): login}
            )
        with self.assertRaises(move_to_owners.Error):
            move_to_owners.plan({**cfg, "source": "/proc/self", "home_root": str(self.w.dir / "home")})

    def test_private_dirs_keep_every_path_a_person_uses(self):
        tmp, inst = self.w.dir / "tmp", self.w.dir / "tmp-inst"
        (tmp / "work").mkdir()
        (tmp / "work" / "a").write_text("a")
        # a workspace: a tree with a link that stores its own absolute path
        (tmp / "work" / "venv").mkdir()
        (tmp / "work" / "venv" / "python").symlink_to(tmp / "work" / "a")
        tree = (tmp / "work").stat().st_ino
        moved = private_dirs.migrate([str(tmp)], ["root"], first_uid=0, owned=(UID, 0o755))
        self.assertEqual(sorted(Path(a).name for a, _ in moved["moved"]), ["mine.txt", "work"])
        self.assertEqual((inst / ME / "work" / "a").read_text(), "a")
        self.assertEqual(
            (inst / ME / "work").stat().st_ino, tree, "one rename of the top-level entry, whatever it holds"
        )
        self.assertEqual(
            os.readlink(inst / ME / "work" / "venv" / "python"),
            str(tmp / "work" / "a"),
            "a stored absolute path is as it was: right again where the instance is the directory (the next login)",
        )
        self.assertEqual(
            inst.joinpath(ME).stat().st_mode & 0o7777,
            tmp.stat().st_mode & 0o7777,
            "as pam_namespace makes it",
        )
        (tmp / "work").mkdir()
        again = private_dirs.migrate([str(tmp)], ["root"], first_uid=0, owned=(UID, 0o755))
        self.assertEqual(
            again,
            {"moved": [], "blocked": [str(tmp / "work")], "failed": []},
            "a name the instance holds is not written over",
        )
        self.assertEqual(private_dirs.migrate([str(tmp)], [ME], first_uid=0, owned=(UID, 0o755))["moved"], [])
        self.assertEqual(
            private_dirs.migrate([str(tmp)], [], first_uid=UID + 1, owned=(UID, 0o755))["moved"], []
        )

    def test_private_dirs_move_each_persons_entries_of_a_nested_directory(self):
        """A directory made by the system to hold one entry per person (enroot's
        /tmp/enroot-data/user-<uid>, root's) stayed behind with every person's containers
        in it: its owner logs in as nobody. It is never moved whole; each entry moves into
        the same name in its owner's instance, the directory there made as the shared one."""
        tmp, inst = self.w.dir / "tmp", self.w.dir / "tmp-inst"
        holder = tmp / "enroot-data"
        holder.mkdir(mode=0o755)
        holder.chmod(0o751)
        (holder / f"user-{UID}").mkdir()
        (holder / f"user-{UID}" / "rootfs").write_text("c")
        nested = [str(holder)]
        moved = private_dirs.migrate([str(tmp)], ["root"], first_uid=0, owned=(UID, 0o755), nested=nested)
        self.assertIn(
            [str(holder / f"user-{UID}"), str(inst / ME / "enroot-data" / f"user-{UID}")], moved["moved"]
        )
        self.assertEqual((inst / ME / "enroot-data" / f"user-{UID}" / "rootfs").read_text(), "c")
        self.assertTrue(holder.is_dir(), "the shared one stays, for what runs outside a login")
        self.assertEqual(list(holder.iterdir()), [])
        self.assertEqual((inst / ME / "enroot-data").stat().st_mode & 0o7777, 0o751, "made as the shared one")

        # a name the instance holds is not written over; one of an excluded login stays
        (holder / f"user-{UID}").mkdir()
        again = private_dirs.migrate([str(tmp)], ["root"], first_uid=0, owned=(UID, 0o755), nested=nested)
        self.assertEqual(again, {"moved": [], "blocked": [str(holder / f"user-{UID}")], "failed": []})
        self.assertEqual(
            private_dirs.migrate([str(tmp)], [ME], first_uid=0, owned=(UID, 0o755), nested=nested)["moved"],
            [],
        )

    def test_private_dirs_never_follow_a_link_where_a_nested_entry_goes(self):
        """The directory in the instance must be a directory of the shared one's owner,
        reached without following a link: a person's session opened in the seconds
        before the move could have made it a link elsewhere."""
        tmp, inst = self.w.dir / "tmp", self.w.dir / "tmp-inst"
        holder = tmp / "enroot-data"
        holder.mkdir()
        (holder / f"user-{UID}").mkdir()
        elsewhere = self.w.dir / "elsewhere"
        elsewhere.mkdir()
        (inst / ME).mkdir()
        (inst / ME / "enroot-data").symlink_to(elsewhere)
        out = private_dirs.migrate(
            [str(tmp)], ["root"], first_uid=0, owned=(UID, 0o755), nested=[str(holder)]
        )
        self.assertIn(str(holder / f"user-{UID}"), out["blocked"])
        self.assertEqual(list(elsewhere.iterdir()), [])
        self.assertTrue((holder / f"user-{UID}").is_dir())

    def test_private_dirs_give_back_what_an_administrator_had(self):
        """Who keeps the shared directories from now on finds every path as it was, in the
        logins still open too: the instance is taken off, and what they wrote until then
        follows."""
        tmp, inst = self.w.dir / "tmp", self.w.dir / "tmp-inst"
        holder = tmp / "enroot-data"
        holder.mkdir()
        (holder / f"user-{UID}").mkdir()
        nested, seen = [str(holder)], []
        private_dirs.migrate([str(tmp)], ["root"], first_uid=0, owned=(UID, 0o755), nested=nested)

        def take_off(pid, path):
            seen.append((pid, path))
            (inst / ME / "late").write_text("l")
            return ""

        def back():
            return private_dirs.give_back(
                [str(tmp)], [ME, "nobody-here"], (UID, 0o755), lambda theirs, path: ["7"], take_off
            )

        having = {"paths": [str(tmp)], "logins": [ME, "nobody-here"]}
        self.assertEqual(private_dirs.plan(having), {"logins": [ME]})
        # what both have by now: a directory of theirs (an agent's) and a file
        for base, text in ((tmp, "shared"), (inst / ME, "own")):
            (base / "agent").mkdir()
            (base / "agent" / text).write_text(text)
            (base / "agent" / "both").write_text(text)
        out = back()
        self.assertEqual((out["failed"], out["uncovered"], seen), ([], 1, [("7", str(tmp))]))
        self.assertEqual(sorted(os.listdir(tmp)), ["agent", "enroot-data", "late", "mine.txt"])
        self.assertEqual(sorted(os.listdir(tmp / "agent")), ["both", "both.private", "own", "shared"])
        self.assertEqual((tmp / "agent" / "both").read_text(), "shared", "nothing is written over")
        self.assertTrue((holder / f"user-{UID}").is_dir())
        self.assertFalse((inst / ME).exists(), "the emptied instance goes")
        self.assertEqual((back()["moved"], private_dirs.plan(having)), ([], {"logins": []}))

    def test_private_dirs_the_command_gives_back_from_its_config(self):
        """As the role calls it; the first run on a host failed reading its config."""
        tmp, inst = self.w.dir / "tmp", self.w.dir / "tmp-inst"
        private_dirs.migrate([str(tmp)], ["root"], first_uid=0, owned=(UID, 0o755))
        cfg = self.w.dir / "give-back.json"
        cfg.write_text(json.dumps({"paths": [str(tmp)], "logins": [ME]}))
        said = []
        with mock.patch.object(private_dirs, "check_parents"):  # root's, mode 0000
            for command in ("plan", "apply", "plan"):
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(private_dirs.main([command, str(cfg)]), 0)
                said.append(json.loads(out.getvalue()))
        moved = [[str(inst / ME / "mine.txt"), str(tmp / "mine.txt")]]
        self.assertEqual(
            said, [{"logins": [ME]}, {"moved": moved, "failed": [], "uncovered": 0}, {"logins": []}]
        )

    def test_private_dirs_refuse_a_nested_directory_outside_the_shared_ones(self):
        tmp = self.w.dir / "tmp"
        for bad in (str(self.w.dir / "elsewhere"), str(tmp / "a" / "b"), "enroot-data"):
            with self.subTest(bad=bad), self.assertRaises(private_dirs.Error):
                private_dirs.migrate([str(tmp)], ["root"], first_uid=0, owned=(UID, 0o755), nested=[bad])
        with self.assertRaises(ValueError):
            mw.PrivateDirs.check(self.private(nested=[str(self.w.dir / "elsewhere")]))
        mw.PrivateDirs.check(self.private(nested=[str(tmp / "enroot-data")]))

    def test_private_dirs_carry_the_nested_directories_in_a_window(self):
        holder = self.w.dir / "tmp" / "enroot-data"
        holder.mkdir()
        (holder / f"user-{UID}").mkdir()
        run, _ = self.started([self.private(nested=[str(holder)])])
        run.tick_now()
        self.assertEqual(run.state["phase"], "done")
        self.assertTrue((self.w.dir / "tmp-inst" / ME / "enroot-data" / f"user-{UID}").is_dir())

    def entries(self):
        return sorted(p.name for p in (self.w.dir / "tmp").iterdir())

    def test_private_dirs_one_entry_that_goes_or_cannot_move_leaves_the_rest_moving(self):
        """2026-12-07: a socket its dying owner removed between the look at it and its
        rename ended the move. The rest stayed behind and the window said done."""
        for name in ("a.sock", "dead", "held", "z.txt"):
            (self.w.dir / "tmp" / name).write_text("x")
        rename, look = files.rename_new, private_dirs.held_open

        def renames(src, dst, *fds):
            if str(src).endswith("a.sock"):
                os.unlink(src, dir_fd=fds[0])
            if str(src).endswith("held"):
                raise OSError(errno.EBUSY, "Device or resource busy")
            return rename(src, dst, *fds)

        def looks(path, **kw):
            if str(path).endswith("tmp/dead"):
                raise OSError(errno.ENOTCONN, "Transport endpoint is not connected")
            return look(path, **kw)

        run, chat = self.started([self.private()])
        with (
            mock.patch.object(files, "rename_new", renames),
            mock.patch.object(private_dirs, "held_open", looks),
        ):
            run.tick_now()
        self.assertEqual(self.entries(), ["dead", "held"], "mine.txt and z.txt moved")
        self.assertEqual(run.state["phase"], "done", "every entry was gone through")
        [said] = [t for c, _, t in chat.posts if c == "#admin"]
        self.assertIn("tmp/dead stays in the shared directory (Transport endpoint is not connected)", said)
        self.assertIn("tmp/held stays in the shared directory (Device or resource busy)", said)
        self.assertNotIn("a.sock", said)

    def test_private_dirs_cut_short_are_not_done_and_the_administrators_hear(self):
        run, chat = self.started([self.private()])
        with mock.patch.object(private_dirs, "migrate", side_effect=OSError(5, "Input/output error")):
            run.tick_now()
        # 2026-12-10: the settings stayed on, and every login opened on an instance its
        # entries had not reached. Cut short, the work takes them back.
        self.assertFalse((self.w.dir / "namespace.conf").exists(), "the settings are taken back")
        self.assertTrue((self.w.dir / "tmp" / "mine.txt").exists(), "the shared view is whole again")
        self.assertEqual(run.state["phase"], "skipped")
        self.assertTrue([t for c, _, t in chat.posts if c == "#admin" and "Not done: private_dirs" in t])
        self.assertIn('maintenance_window_work_done{window="maintenance",work="private_dirs"} 0',
                      (self.w.dir / "mw.prom").read_text())  # fmt: skip
        later, _ = self.started([self.private()], start="2026-12-16T02:00", end="2026-12-16T10:00")
        self.assertFalse(later.works[0].done(later), "the next window still has it to do")
        again, _ = self.started([self.private()])
        self.assertEqual(again.works_now(), 0)
        self.assertEqual((again.state["phase"], self.entries()), ("done", []))

    def test_a_stop_in_the_middle_of_the_private_dirs_takes_the_settings_back(self):
        """SIGTERM (a stop, the end of the unit's time) ended the run where it stood: the
        settings stayed on, and every login opened on an instance its entries had not reached."""
        run, _ = self.started([self.private()])
        conf = self.w.dir / "namespace.conf"

        def stopped(*_, **__):
            self.assertTrue(conf.exists())
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(10)

        with mock.patch.object(private_dirs, "migrate", stopped):
            pid = os.fork()
            if not pid:  # the signal ends the process that gets it
                try:
                    with mw.proc.unwound():
                        run.tick_now()
                finally:
                    os._exit(1)
            _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), -signal.SIGTERM)
        self.assertFalse(conf.exists())
        self.assertTrue((self.w.dir / "tmp" / "mine.txt").exists())

    def cut_off(self):
        """The state a run killed in the middle of the private directories leaves: its mark,
        and the settings on."""
        run, _ = self.started([self.private()])
        run.phase("running")
        run.state.update(prepared=True, carried=True)
        run.began("private_dirs")
        private_dirs.activate(self.private()["conf_file"], self.private()["conf_text"])

    def test_what_a_killed_run_left_on_is_taken_back_by_the_next_look(self):
        for how in ("the next look", "call-off", "the window's end"):
            with self.subTest(how=how):
                (self.w.dir / "state" / "state.json").unlink(missing_ok=True)
                self.w.t, self.w.reserved = mw.when(START), True
                self.cut_off()
                self.w.t = mw.when(END) if how == "the window's end" else mw.when(START) + 60
                run, chat = self.started([self.private()])
                self.assertTrue((self.w.dir / "namespace.conf").exists())
                run.called_off("admin1") if how == "call-off" else run.tick_now()
                self.assertFalse((self.w.dir / "namespace.conf").exists())
                self.assertEqual(run.state["phase"], "skipped")
                self.assertTrue(
                    [t for c, _, t in chat.posts if c == "#admin" and "the settings taken back" in t]
                )

    def test_settings_that_cannot_be_taken_back_do_not_hide_what_failed_first(self):
        run, chat = self.started([self.private()])
        with (
            mock.patch.object(private_dirs, "migrate", side_effect=OSError(5, "Input/output error")),
            mock.patch.object(private_dirs, "deactivate", side_effect=OSError(30, "Read-only file system")),
        ):
            run.tick_now()
        said = " ".join(t for c, _, t in chat.posts if c == "#admin")
        self.assertIn("Input/output error", said)
        self.assertIn("could not be removed (Read-only file system)", said)

    def test_a_skipped_work_is_told_whatever_the_system_shows(self):
        run, chat = self.started([{"kind": "stop"}])
        Stop.is_done = True
        run.finish([("stop", "half of it")])
        self.assertEqual(run.state["phase"], "skipped")
        self.assertTrue(
            [t for c, _, t in chat.posts if c == "#admin" and "Not done: stop (stop: half of it)" in t]
        )

    def test_private_dirs_move_once_the_ended_sessions_processes_are_gone(self):
        """2026-12-09: 20 people's detached tmux outlived the window: logind ends no
        session it already counts as closing."""
        wait = mw.SESSION_WAIT
        for seconds, stuck, took, said in (
            (3, False, 3, False),
            (500, False, wait, False),
            (500, True, wait + mw.KILL_WAIT, True),
        ):
            with self.subTest(seconds=seconds, stuck=stuck):
                self.w.told, self.w.stuck = [], {2001} if stuck else set()
                self.w.sessions, self.w.dying = (
                    # 2004: no name, as the directory does not answer: it may be admin1's own
                    [(2001, "alice"), (2003, "admin1"), (2004, "2004")],
                    {2001: seconds, 2003: 999, 2004: 999},
                )
                run, _ = self.started([self.private()])
                began = self.w.t
                run.end_sessions(["admin1"])
                self.assertEqual(self.w.t - began, took)
                self.assertEqual(self.w.told, [(2001, False)] + [(2001, True)] * (seconds > wait))
                self.assertEqual(
                    run.state["notes"],
                    ["processes of ended login sessions were still running: alice"] if said else [],
                )

    def test_private_dirs_move_nothing_unless_every_session_ended(self):
        """2026-12-10: loginctl silent or refused, or processes that outlived the kill,
        were only noted: the entries moved out from under the sessions still open, and
        the work was recorded done. Each takes the settings back and moves nothing."""
        for how in ("loginctl silent", "terminate refused", "processes outlive the kill", "no site facts"):
            with self.subTest(how=how):
                Path(self.w.dir / "state" / "state.json").unlink(missing_ok=True)
                self.w.sessions = None if how == "loginctl silent" else [(2001, "alice"), (2003, "admin1")]
                self.w.fail = {"loginctl": 1} if how == "terminate refused" else {}
                self.w.dying, self.w.stuck = (
                    ({2001: 999}, {2001}) if how == "processes outlive the kill" else ({}, set())
                )
                run, chat = self.started([self.private()])
                ended = sum("terminate-user" in c for c in self.words())
                refusing = mock.patch.object(
                    self.w, "service_uids", side_effect=mw.config.ConfigError("cluster.json: not JSON")
                )
                with refusing if how == "no site facts" else contextlib.nullcontext():
                    run.tick_now()
                if how == "no site facts":
                    self.assertIn("cluster.json: not JSON: no login session was ended", run.state["notes"])
                    self.assertEqual(sum("terminate-user" in c for c in self.words()), ended)
                self.assertTrue((self.w.dir / "tmp" / "mine.txt").exists(), "nothing moved")
                self.assertFalse((self.w.dir / "namespace.conf").exists(), "the settings taken back")
                self.assertEqual(run.state["phase"], "skipped")
                self.assertIn("not every login session ended", run.state["why"])
                self.assertIn(
                    'maintenance_window_work_done{window="maintenance",work="private_dirs"} 0',
                    Path(run.cfg["textfile"]).read_text(),
                )

    def test_a_manager_left_failed_by_the_ending_is_cleared_once_its_processes_are_gone(self):
        """2026-12-09: Ubuntu gives a user manager 5 s to stop; two people's took longer,
        failed, and HostUserManagersFailed rang for 4 h over what the window itself did."""
        self.w.sessions = [(2001, "alice"), (2002, "bob"), (2003, "admin1")]
        self.w.dying, self.w.stuck, self.w.managers_failed = {2001: 999, 2002: 3}, {2001}, {2001, 2002, 2003}
        run, _ = self.started([self.private()])
        run.end_sessions(["admin1"])
        self.assertEqual(
            [c for c in self.words() if c.startswith("systemctl")], ["systemctl reset-failed user@2002.service"],
            "a manager whose processes still run, or one this run did not stop, stays as it is",
        )  # fmt: skip
        self.assertEqual(
            run.state["notes"],
            ["processes of ended login sessions were still running: alice",
             "the systemd managers of bob failed to stop in time; cleared"],
        )  # fmt: skip

    def test_private_dirs_are_seen_to_work_before_anything_of_anyones_moves(self):
        run, _ = self.started([self.private()])
        run.tick_now()
        self.assertEqual(self.w.proved, [(ME, str(self.w.dir / "tmp"))])
        self.assertEqual(
            (run.state["phase"], (self.w.dir / "tmp-inst" / ME / "mine.txt").exists()), ("done", True)
        )

    def test_private_dirs_switch_first_then_end_the_sessions_then_move(self):
        """2026-12-05: with the sessions ended first, a login in the seconds before the
        switch kept the shared view while its entries moved out of it. The switch comes
        first and is seen to work, then every session still open ends, then entries move."""
        run, _ = self.started([self.private()])
        run.tick_now()
        words = self.words()
        proved, ended = words.index(f"prove {ME}"), words.index("loginctl terminate-user 2001")
        self.assertLess(proved, ended, "a session ends only once the switch is seen to work")
        self.assertEqual(set(self.w.at_end), {(True, True)}, "the settings written, nothing moved yet")
        self.assertFalse((self.w.dir / "tmp" / "mine.txt").exists(), "moved after the sessions ended")
        self.assertEqual(
            run.needs()["sessions"], ["admin1", "root"], "what the role and the docs say it ends"
        )

    def test_private_dirs_move_only_what_an_account_that_logs_in_owns(self):
        """2026-12-06: every UID from the first person's up moved, so nobody's entries
        (65534) and a service account's with a person's UID would have left the shared
        directory their processes keep using."""
        account = types.SimpleNamespace(pw_name="svc", pw_shell="/usr/sbin/nologin")
        with mock.patch.object(private_dirs.pwd, "getpwuid", lambda uid: account):
            self.assertIsNone(private_dirs._login(2000, 1000, [], 60000), "no login shell")
            account.pw_shell = "/bin/bash"
            self.assertEqual(private_dirs._login(2000, 1000, [], 60000), "svc")
            self.assertIsNone(private_dirs._login(65534, 1000, [], 60000), "past the last person's UID")
            self.assertIsNone(private_dirs._login(2000, 1000, ["svc"], 60000))

    def test_private_dirs_say_whose_processes_outside_a_session_keep_the_shared_view(self):
        """What no session holds is not ended (a cron job, a web service's per-user servers)
        and no stack gives it a directory of its own: its owner's entries move away from
        under it, and the administrators hear whose."""
        self.w.stray = {"alice": 3, "admin1": 1}
        run, chat = self.started([self.private()])
        run.tick_now()
        said = [t for c, _, t in chat.posts if c == "#admin" and "outside a login session" in t]
        self.assertEqual(len(said), 1)
        self.assertIn("alice 3", said[0])
        self.assertNotIn("admin1", said[0], "an excluded account keeps the shared directories anyway")

    def test_private_dirs_a_login_does_not_follow_are_taken_back(self):
        self.w.namespace_works = False
        run, chat = self.started([self.private()])
        run.tick_now()
        self.assertEqual(self.w.at_end, [], "no session is ended for a switch that does not work")
        self.assertEqual(run.state["phase"], "skipped")
        self.assertFalse((self.w.dir / "namespace.conf").exists(), "taken back")
        self.assertTrue((self.w.dir / "tmp" / "mine.txt").exists(), "nothing moved")
        self.assertTrue([t for c, _, t in chat.posts if c == "#admin" and "does not get its own" in t])

    def test_private_dirs_with_no_one_to_prove_them_with_are_skipped(self):
        """2026-12-06: carried without a proof, a switch that did not take would end
        everyone's session and move their entries out of their sight. No login to prove
        it with (none set, or every one excluded): nothing written, ended or moved."""
        run, chat = self.started([self.private()], login_users=[])
        run.tick_now()
        self.assertTrue([t for c, _, t in chat.posts if c == "#admin" and "no login to prove it with" in t])
        self.assertFalse((self.w.dir / "namespace.conf").exists(), "never written")
        self.assertTrue((self.w.dir / "tmp" / "mine.txt").exists(), "nothing moved")
        with self.assertRaises(mw.Skip):  # the one login named keeps the shared directories
            mw.PrivateDirs(self.private()).carry(
                types.SimpleNamespace(
                    cfg={"login_users": ["admin1"]}, mode=enforcement.ENFORCE, take=lambda what: None
                )
            )
        self.assertFalse((self.w.dir / "namespace.conf").exists())

    def test_private_dirs_refuse_what_pam_namespace_would(self):
        with self.assertRaises(private_dirs.Error):  # the parent is not root's with mode 0000
            private_dirs.migrate([str(self.w.dir / "tmp")], [])
        self.assertTrue((self.w.dir / "tmp" / "mine.txt").exists(), "nothing moved")
        run, _ = self.started([self.private(session_stack=str(self.w.dir / "nostack"))])
        self.assertIn("pam_namespace is not in", run.works[0].refusals(run)[0])
        self.assertTrue(private_dirs.activate(str(self.w.dir / "c"), "x\n"))
        self.assertFalse(private_dirs.activate(str(self.w.dir / "c"), "x\n"))


class Taking(Base):
    """Nothing is taken without a person's go-ahead for the window as it stands, begun and
    not past its end, in whatever state the file says it is. The reservation, jobs and
    sessions of a whole cluster hang on it (2026-12-21)."""

    # What of the modules the works rest on only reads (or gives back); the rest takes.
    READS = {
        "slurm": {"num"},
        "move_to_owners": {"check", "plan"},
        "private_dirs": {"active", "instance", "instance_parent", "check_nested", "check_parents",
                         "in_login_stack", "deactivate"},
        "self.host": {"now", "sleep", "log", "read", "write", "exists", "jobs", "logged_in", "own_user", "first_uid",
                      "service_uids", "session_groups", "manager_failed", "populated", "sshd_addresses", "banner",
                      "readable_as", "home"},
        "run.host": {"now", "log", "inode_as", "outside_sessions"},
    }  # fmt: skip
    # The commands that read, open the cluster or clean up after what was taken.
    COMMANDS = {("scontrol", "show"), ("scontrol", "delete"), ("systemctl", "reset-failed")}

    def takes(self, call):
        """What the CALL (an ast.Call of Run or a work) takes, "" for nothing."""
        name = ast.unparse(call.func)
        module, _, attr = name.rpartition(".")
        if name == "work.carry" or (name == "run.mark" and call.args[1].value == "begin"):
            return name
        if name.endswith((".host.slurm", ".host.outcome", ".host.run")):
            argv = call.args[0].elts if isinstance(call.args[0], ast.List) else call.args
            words = tuple(a.value if isinstance(a, ast.Constant) else "?" for a in argv)[:2]
            return "" if words in self.COMMANDS else " ".join(words)
        return name if module in self.READS and attr not in self.READS[module] else ""

    def test_every_step_that_takes_asks_first(self):
        tree = ast.parse(Path(mw.__file__).read_text())
        classes = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name in ("Run", *(w.__name__ for w in mw.WORKS.values()))]  # fmt: skip
        self.assertEqual(len(classes), 4)
        seen = set()
        for owner in classes:
            for function in [n for n in owner.body if isinstance(n, ast.FunctionDef)]:
                calls = [n for n in ast.walk(function) if isinstance(n, ast.Call)]
                asked = False  # since the last step that took
                for call in sorted(calls, key=lambda c: (c.lineno, c.col_offset)):
                    what = self.takes(call)
                    if ast.unparse(call.func) in ("self.take", "run.take"):
                        by = next((k.value.value for k in call.keywords if k.arg == "by"), "")
                    if what:
                        seen.add(what)
                        programs = {"slurm.cancel": "scancel",
                                    "self.host.end_group": "loginctl"}  # fmt: skip
                        program = programs.get(what, what.split()[0] if " " in what else "")
                        where = f"{owner.name}.{function.name}, line {call.lineno}"
                        self.assertTrue(asked, f"{where}: {what} without take() right before it")
                        self.assertEqual(by, program, f"{where}: {what} is taken by {program}")
                    asked = not what and (asked or ast.unparse(call.func) in ("self.take", "run.take"))
        self.assertLessEqual({"slurm.cancel", "loginctl terminate-user", "scontrol update", "work.carry", "self.host.end_group",
                              "move_to_owners.apply", "private_dirs.activate", "private_dirs.migrate", "run.mark"}, seen)  # fmt: skip
        rest = [n for n in tree.body if isinstance(n, ast.FunctionDef)]
        self.assertFalse(
            [w for f in rest for c in ast.walk(f) if isinstance(c, ast.Call) and (w := self.takes(c))]
        )

    def test_a_state_that_cannot_be_read_is_told_and_the_cluster_stays_as_it_is(self):
        """Nobody was told: the window stood still, and only its metrics grew old."""
        path = self.w.dir / "state" / "state.json"
        config = self.config([{"kind": "stop"}])
        path.parent.mkdir()
        for how in ("{", "[]", "directory"):
            with self.subTest(how=how):
                if how == "directory":  # read as an I/O error is: it is there and gives nothing
                    path.unlink()
                    path.mkdir()
                else:
                    path.write_text(how)
                chat, self.w.calls = FakeSlack(), []
                with self.assertRaises(mw.Unreadable):
                    mw.Run(config, self.w, chat)
                ((channel, _, text),) = chat.posts
                self.assertEqual(channel, "#admin")
                self.assertIn(str(path), text)
                self.assertIn("Nothing is stopped, done or opened until it can", text)
                self.assertEqual((self.w.calls, self.w.reserved), ([], True))

    def test_a_rehearsal_that_is_held_says_so(self):
        """It asked for an extension of a reservation it does not have: it ended on its own
        refusal, neither held nor said why."""
        self.w.banners = False
        run, _ = self.started([self.move()], **self.rehearsal())
        self.assertEqual(run.works_now(), 2)
        self.assertEqual(run.state["phase"], "held")
        self.assertIn("no SSH server answers", run.state["why"])
        self.assertFalse([c for c in self.words() if c.startswith(("scontrol", "scancel"))])

    def test_a_token_that_cannot_be_read_is_said(self):
        run = mw.Run(self.config([], token_file=str(self.w.dir / "none")), self.w)
        run.say("x")
        self.assertTrue([t for t in self.w.logged if "none: No such file or directory: nobody is told" in t])

    def test_no_state_file_stands_for_the_go_ahead(self):
        other = ["2026-12-09T02:00", "2026-12-09T09:00", ["stop"]]
        records = (None, "yes", True, [], {}, {"window": None}, {"window": "x"}, {"window": []}, {"window": other},
                   {"window": [START, END, []]}, {"by": "admin1", "at": START})  # fmt: skip
        works = [{"kind": "stop"}, self.move(), self.private()]
        path = self.w.dir / "state" / "state.json"
        path.parent.mkdir()
        tried = 0
        for phase, prepared, carried in itertools.product((*mw.PHASES, "?"), (False, True), (False, True)):
            for record, now in itertools.product(records, (START, "2026-12-09T09:55", END, "2026-12-20T02:00", "2026-12-04T00:00")):  # fmt: skip
                state = {"window": START, "phase": phase, "prepared": prepared, "carried": carried,
                         "confirmed": record}  # fmt: skip
                for step in ("tick", "works", "extend"):
                    path.write_text(json.dumps(state))
                    self.w.t, self.w.calls = mw.when(now), []
                    self.w.queue = [job(1, "x", "2027-01-12T00:00")]
                    run, chat = self.started(works, confirmed=False)
                    with contextlib.redirect_stdout(io.StringIO()), contextlib.suppress(mw.Error):
                        {"tick": run.tick_now, "works": lambda: mw.works(run), "extend": lambda: run.extend_by(5)}[step]()  # noqa: B023  # fmt: skip
                    if step == "works":
                        with self.assertRaises(mw.Refused):
                            run.prepare()  # nor is its start said
                        self.assertFalse([t for _, _, t in chat.posts if " started: " in t])
                    taken = [c for c in self.words() if c.startswith(TAKING)]
                    self.assertEqual((taken, Stop.carried), ([], 0), f"{step} at {now}: {state}")
                    tried += 1
        self.assertTrue((self.w.dir / "data" / "alice" / "set.tar").exists())
        self.assertFalse((self.w.dir / "namespace.conf").exists())
        self.assertEqual(tried, 8 * 4 * len(records) * 5 * 3)


class OneRunAtATime(Base):
    """2026-12-07: the timer's look took the phase "running" of a window an administrator was
    carrying for a run that had been interrupted, and opened the cluster in the middle."""

    def setUp(self):
        super().setUp()
        self.config([{"kind": "stop"}])
        self.path = str(self.w.dir / "config.json")
        self.ran = []
        test = self

        class Run:
            start = 1

            def __init__(self, cfg):
                pass

            def tick_now(self):
                test.ran.append("tick")
                return 0

            def works_now(self):
                test.ran.append("works")
                return 0

            def metrics(self):
                pass

        for target, name, value_ in ((mw, "Run", Run), (mw, "works", Run.works_now), (mw, "LOCK_WAIT", 0.3)):
            patch = mock.patch.object(target, name, value_)
            patch.start()
            self.addCleanup(patch.stop)

    def test_a_look_of_the_timer_leaves_a_run_under_way_alone_and_works_refuses(self):
        cfg = mw.load_config(self.path)
        with mw.only_run(cfg, "works") as holder:
            self.assertEqual(holder, "")
            self.assertEqual(mw.main([self.path, "tick"]), 0)
            with mock.patch("sys.stderr") as err:
                self.assertEqual(mw.main([self.path, "works"]), 2)
            said = "".join(c.args[0] for c in err.write.call_args_list)
            self.assertIn(f"`works`, PID {os.getpid()}", said)
            self.assertEqual(self.ran, [])
        self.assertEqual((mw.main([self.path, "tick"]), mw.main([self.path, "works"])), (0, 0))
        self.assertEqual(self.ran, ["tick", "works"])

    def test_the_lock_goes_with_a_killed_run(self):
        code = (f"import sys, time; sys.path.insert(0, {str(ROOT / 'roles/cluster_tools_lib/files')!r})\n"
                f"from cluster_tools import maintenance_window as mw\n"
                f"with mw.only_run(mw.config.require({self.path!r}, mw.CONFIG_KEYS, mw.CONFIG_OPTIONAL), 'works') as h:\n"
                f"    print('held', flush=True); time.sleep(60)\n")  # fmt: skip
        with subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True) as child:
            self.assertEqual(child.stdout.readline(), "held\n")
            self.assertEqual((mw.main([self.path, "tick"]), self.ran), (0, []))
            child.kill()
        self.assertEqual((mw.main([self.path, "tick"]), self.ran), (0, ["tick"]))


class Config(Base):
    def test_a_setting_of_another_kind_or_a_day_nobody_has_is_refused_in_words(self):
        """Each ended in a traceback, on every look of the timer."""
        for why, change in (
            ("not '2026-02-30T09:00'", {"start": "2026-02-30T09:00"}),
            ("logins is missing or not a dict", {"works": [self.move(logins=["alice"])]}),
            ("source is missing or not a str", {"works": [{"kind": "move_to_owners"}]}),
            ("conf_text is missing or not a str", {"works": [self.private(conf_text=["x"])]}),
            ("nested is missing or not a list", {"works": [self.private(nested="/tmp/x")]}),
            ("what is missing or not a str", {"works": [{"kind": "by_hand", "what": 5}]}),
        ):
            with self.subTest(change=change), self.assertRaisesRegex(mw.config.ConfigError, why):
                self.config(change.pop("works", [self.move()]), **change)

    def test_a_rehearsal_shares_nothing_with_the_live_window(self):
        """It asks for no go-ahead: `"rehearsal": true` over the live window's own paths would
        have moved people's directories with nobody's word for it."""
        works, own = [self.move(), self.private()], self.rehearsal()
        self.config(works, **own)
        d = str(self.w.dir)
        elsewhere = tempfile.TemporaryDirectory()
        self.addCleanup(elsewhere.cleanup)
        out = elsewhere.name
        (self.w.dir / "link").symlink_to(out)
        for why, change in (
            ("is not in", {"state_file": f"{out}/state.json"}),
            ("is not in", {"textfile": f"{out}/mw.prom"}),
            ("is not in", {"works": [self.move(source=out)]}),
            ("is not in", {"works": [self.move(source=f"{d}/link")]}),
            ("is not in", {"works": [self.move(home_root=out)]}),
            ("is not in", {"works": [self.private(paths=[out])]}),
            ("would name", {"works": [self.private(conf_text=f"{out} {out}-inst/ user root\n")]}),
            ("a directory made for it", {"state_file": "/state.json"}),
        ):
            with self.subTest(change=change), self.assertRaisesRegex(mw.config.ConfigError, why):
                self.config(change.pop("works", works), **{**own, **change})
        (self.w.dir / "namespace.conf").write_text("/tmp /tmp-inst/ user root\n")
        with self.assertRaisesRegex(mw.config.ConfigError, "holds other settings"):
            self.config(works, **own)
        (self.w.dir / "namespace.conf").unlink()
        live = {
            "name": "maintenance",
            "state_file": f"{out}/state.json",
            "textfile": f"{out}/mw.prom",
            "works": [],
        }
        for why, change in (
            ("", {}),
            ("the name rehearsal is the live window's", {"name": "rehearsal"}),
            ("the live window's", {"state_file": f"{d}/other.json"}),
            ("the live window's", {"textfile": f"{d}/other.prom"}),
            ("the live window's", {"works": [self.move(home_root=out)]}),
            ("the live window's", {"works": [self.move(source=str(self.w.dir.parent), home_root=out)]}),
            ("the live window's", {"works": [{"kind": "private_dirs", "conf_file": f"{d}/namespace.conf"}]}),
        ):
            self.live.write_text(json.dumps({**live, **change}))
            with self.subTest(live=change):
                if not why:
                    self.config(works, **own)
                    continue
                with self.assertRaisesRegex(mw.config.ConfigError, why):
                    self.config(works, **own)
        for text in ("{", "[]", "3", '{"works": 3}', '{"works": ["x"]}'):
            self.live.write_text(text)
            with self.subTest(live=text), self.assertRaisesRegex(mw.config.ConfigError, "cannot be read"):
                self.config(works, **own)

    def test_a_window_is_whole_and_its_works_known(self):
        for bad in (
            {"start": START, "end": ""},
            {"end": "2026-12-09T01:00"},
            {"start": "2026-12-09 02:00"},
            {"works": [{"kind": "reboot"}]},
            {"works": [self.move(subdir="a/b")]},
            {"works": [self.move(extra=1)]},
            {"works": [self.private(paths=[])]},
            {"works": [self.private(paths=["tmp"])]},
        ):
            with self.subTest(bad=bad), self.assertRaises(mw.config.ConfigError):
                self.config(bad.pop("works", [self.move()]), **bad)


class EndGroup(unittest.TestCase):
    def test_only_a_process_still_of_the_group_is_ended(self):
        """Its number may be another's by the time of the signal: a child of the test's stands in."""
        for stays in (True, False):
            with self.subTest(stays=stays), tempfile.TemporaryDirectory() as group:
                child = subprocess.Popen(["sleep", "60"])
                self.addCleanup(child.wait)
                self.addCleanup(child.kill)
                host, reads = mw.Host(), []

                def read(path, child=child, stays=stays, reads=reads):
                    reads.append(path)
                    return f"{child.pid}\n" if stays or len(reads) == 1 else ""

                with mock.patch.object(host, "read", read):
                    host.end_group(group, os.stat(group).st_ino)
                try:
                    self.assertEqual(
                        (stays, child.wait(timeout=5 if stays else 0.3)), (True, -signal.SIGTERM)
                    )
                except subprocess.TimeoutExpired:
                    self.assertFalse(stays)


class Outside(unittest.TestCase):
    def test_a_process_of_one_without_a_name_is_told_by_its_number(self):
        """Who has no name (the directory does not answer) was left out: nobody heard that their
        processes still saw the directories the window had moved from under them."""
        host = mw.Host()
        uids = {"11": 2001, "12": 2002, "13": 2002, "14": 0}

        def read(path):
            pid, what = path.split("/")[2:]
            return f"Uid:\t{uids[pid]}\t0\n" if what == "status" else "0::/system.slice/cron.service\n"

        with (
            mock.patch.object(host, "read", read),
            mock.patch.object(mw.os, "listdir", lambda path: [*uids, "self"]),
            mock.patch.object(mw, "service_uids", lambda: ()),
            mock.patch.object(mw, "is_person", lambda uid, services: uid > 0),
            mock.patch("pwd.getpwuid", side_effect=lambda uid: {2001: mock.Mock(pw_name="alice")}[uid]),
        ):
            self.assertEqual(host.outside_sessions([]), {"alice": 1, "2002": 2})
            self.assertEqual(host.outside_sessions(["alice"]), {"2002": 2})


if __name__ == "__main__":
    unittest.main()
