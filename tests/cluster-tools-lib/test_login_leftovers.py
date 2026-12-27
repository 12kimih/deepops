"""cluster_tools.login_leftovers on a stand-in /proc: what people leave behind on a login
node, told apart from what they keep on purpose (a multiplexer in use, an srun waiting
for its job, an editor's server while its owner is logged in), each kind on its mode."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import login_leftovers as ll  # noqa: E402
from cluster_tools import prom  # noqa: E402
from cluster_tools.config import ConfigError  # noqa: E402

UID = 1500
OTHER = 1600
NOW = 2_000_000_000.0
HOUR = 3600
HZ = os.sysconf("SC_CLK_TCK")


def scope(uid=UID, session="3"):
    return f"0::/user.slice/user-{uid}.slice/session-{session}.scope"


class Host:
    """A temporary /proc and a home; each process its stat, status, cgroup, exe, cmdline."""

    def __init__(self, test):
        tmp = tempfile.TemporaryDirectory()
        test.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        (self.d / "proc").mkdir()
        self.home = self.d / "home"
        self.home.mkdir()

    @property
    def proc(self):
        return str(self.d / "proc")

    def process(self, pid, ppid, comm, state="S", uid=UID, cgroup=None, tty=0, cpu=0, exe=None, argv=None):
        d = self.d / "proc" / str(pid)
        d.mkdir()
        ticks = int(cpu * HZ)
        rest = [state, ppid, pid, pid, tty, -1, 0, 0, 0, 0, 0, ticks, 0, 0, 0, 20, 0, 1, 0, 1000 + pid]
        (d / "stat").write_text(f"{pid} ({comm}) " + " ".join(map(str, rest)) + "\n")
        (d / "status").write_text(f"Name:\t{comm}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
        (d / "cgroup").write_text((cgroup or scope(uid)) + "\n")
        (d / "cmdline").write_bytes("\0".join(argv or [comm]).encode() + b"\0")
        if exe:
            os.symlink(exe, d / "exe")
        return f"{pid}:{1000 + pid}"


def cfg(state, **over):
    return ll.config({"modes": {k: "report" for k in ll.KINDS}, "state": state, "people_uids": [1000, 60000],
                      **over}, "test")  # fmt: skip


def state_of(seen_ago=None, busy_ago=None, keys=(), since_ago=None, st="S", clients=None):
    """A state as a run before NOW would have left: the owner last seen SEEN_AGO, each of
    KEYS busy last BUSY_AGO and in state ST since SINCE_AGO."""
    s = {"seen": {}, "clients": clients or {}, "procs": {}, "told": {}}
    if seen_ago is not None:
        s["seen"][str(UID)] = NOW - seen_ago
    for k in keys:
        s["procs"][k] = {"cpu": 0.0, "at": NOW - 60, "busy": NOW - (busy_ago or 0),
                         "since": NOW - (since_ago or 0), "st": st}  # fmt: skip
    return s


class Judge(unittest.TestCase):
    def setUp(self):
        self.h = Host(self)
        self.c = cfg(str(self.h.d / "state.json"))

    def judge(self, state, present=None, **kw):
        procs = ll.read(self.h.proc)
        homes = {UID: str(self.h.home), OTHER: str(self.h.home)}
        return ll.judge(self.c, procs, {} if present is None else present, state, NOW, homes=homes.get, **kw)

    def kinds(self, found):
        return sorted((f.kind, f.top.comm, f.count) for f in found)

    def test_idle_tree_of_someone_long_gone(self):
        keys = [self.h.process(10, 1, "bash"), self.h.process(11, 10, "sleep")]
        found = self.judge(state_of(25 * HOUR, 25 * HOUR, keys))
        self.assertEqual(self.kinds(found), [("idle", "bash", 2)])
        self.assertIn("no login of its owner for 1d 1h", found[0].reason)

    def test_time_nobody_watched_counts_for_no_span(self):
        # The rule did not run for 25 h: its owner was logged in until a minute ago, for
        # all it knows, and their waiting program was ended as one left a day ago.
        keys = [self.h.process(10, 1, "bash")]
        state = state_of(26 * HOUR, 26 * HOUR, keys, since_ago=26 * HOUR)
        state["procs"][keys[0]]["at"] = NOW - 25 * HOUR
        self.assertEqual(self.judge(state), [])
        self.assertEqual(state["seen"][str(UID)], NOW - HOUR, "what was seen before the gap counts")
        # The span goes on from there: 23 h later it is a day.
        state["procs"][keys[0]]["at"] = NOW - 60
        state["seen"][str(UID)] = state["procs"][keys[0]]["busy"] = NOW - 24 * HOUR
        self.assertEqual(self.kinds(self.judge(state)), [("idle", "bash", 1)])

    def test_idle_waits_for_its_span(self):
        keys = [self.h.process(10, 1, "bash")]
        self.assertEqual(self.judge(state_of(23 * HOUR, 25 * HOUR, keys)), [])  # back 23h ago
        self.assertEqual(self.judge(state_of(25 * HOUR, 2 * HOUR, keys)), [])  # used CPU 2h ago

    def test_cpu_since_the_last_run_is_use(self):
        keys = [self.h.process(10, 1, "python", cpu=30)]  # 30 s over the last minute
        state = state_of(25 * HOUR, 25 * HOUR, keys)
        self.assertEqual(self.judge(state), [])
        self.assertEqual(state["procs"][keys[0]]["busy"], NOW)

    def test_a_login_now_keeps_everything(self):
        keys = [self.h.process(10, 1, "bash")]
        state = state_of(25 * HOUR, 25 * HOUR, keys)
        self.assertEqual(self.judge(state, present={UID: ["3"]}), [])
        self.assertEqual(state["seen"][str(UID)], NOW)

    def test_logind_silent_counts_everyone_present(self):
        keys = [self.h.process(10, 1, "bash")]
        self.assertEqual(
            ll.judge(self.c, ll.read(self.h.proc), None, state_of(25 * HOUR, 25 * HOUR, keys), NOW), []
        )

    def test_first_run_starts_every_span(self):
        self.h.process(10, 1, "bash")
        state = state_of()
        self.assertEqual(self.judge(state), [])
        self.assertEqual(state["seen"][str(UID)], NOW)

    def test_srun_keeps_its_tree(self):
        keys = [self.h.process(10, 1, "bash"), self.h.process(11, 10, "srun", exe="/usr/bin/srun")]
        self.assertEqual(self.judge(state_of(30 * HOUR, 30 * HOUR, keys)), [])

    def test_multiplexer_kept_while_attached(self):
        keys = [self.h.process(20, 1, "tmux: server", exe="/usr/bin/tmux"), self.h.process(21, 20, "bash")]
        clients = {f"{UID} tmux": NOW - 31 * 86400}
        state = state_of(40 * 86400, 40 * 86400, keys, clients=clients)
        self.assertEqual(self.kinds(self.judge(state)), [("multiplexer", "tmux: server", 2)])
        self.h.process(22, 30, "tmux: client", tty=34816, exe="/usr/bin/tmux")  # attached now
        state = state_of(40 * 86400, 40 * 86400, keys, clients=clients)
        self.assertEqual(self.judge(state), [])

    def test_multiplexer_panes_are_not_idle(self):
        keys = [self.h.process(20, 1, "tmux: server", exe="/usr/bin/tmux"), self.h.process(21, 20, "bash")]
        state = state_of(30 * 86400, 30 * 86400, keys, clients={f"{UID} tmux": NOW - 86400})
        self.assertEqual(self.judge(state), [])

    def test_editor_server_and_its_launcher(self):
        server = str(self.h.home / ".vscode-server/cli/servers/Stable-x/server/node")
        keys = [self.h.process(30, 1, "sh"), self.h.process(31, 30, "node", exe=server),
                self.h.process(32, 31, "rg")]  # fmt: skip
        found = self.judge(state_of(13 * HOUR, 13 * HOUR, keys))
        self.assertEqual(self.kinds(found), [("ide", "node", 2)])  # the shell that started it is kept
        self.assertEqual(self.judge(state_of(11 * HOUR, 13 * HOUR, keys)), [])

    def test_jupyter_by_its_command(self):
        keys = [self.h.process(40, 1, "python3", argv=["/usr/bin/python3", "/opt/venv/bin/jupyter-lab"])]
        self.assertEqual(
            self.kinds(self.judge(state_of(13 * HOUR, 13 * HOUR, keys))), [("ide", "python3", 1)]
        )

    def test_stopped(self):
        keys = [self.h.process(50, 1, "vim", state="T")]
        found = self.judge(state_of(0, 0, keys, since_ago=73 * HOUR, st="T"), present={UID: ["3"]})
        self.assertEqual(self.kinds(found), [("stopped", "vim", 1)])
        self.assertEqual(
            self.judge(state_of(0, 0, keys, since_ago=73 * HOUR, st="S"), present={UID: ["3"]}), []
        )

    def test_stopped_in_a_multiplexer_is_its_sessions(self):
        keys = [
            self.h.process(20, 1, "tmux: server", exe="/usr/bin/tmux"),
            self.h.process(21, 20, "vim", state="T"),
        ]
        state = state_of(0, 0, keys, since_ago=73 * HOUR, st="T", clients={f"{UID} tmux": NOW})
        self.assertEqual(self.judge(state, present={UID: ["3"]}), [])

    def test_zombie_names_its_parent(self):
        keys = [self.h.process(60, 1, "python"), self.h.process(61, 60, "python", state="Z")]
        state = state_of(0, 0, keys, since_ago=2 * HOUR, st="Z")
        found = self.judge(state, present={UID: ["3"]})
        self.assertEqual(self.kinds(found), [("zombie", "python", 1)])
        self.assertEqual(found[0].top.pid, 60)

    def test_stuck_is_reported(self):
        keys = [self.h.process(70, 1, "cp", state="D")]
        found = self.judge(state_of(0, 0, keys, since_ago=HOUR, st="D"), present={UID: ["3"]})
        self.assertEqual(self.kinds(found), [("stuck", "cp", 1)])

    def test_former_member(self):
        self.h.process(80, 1, "tmux: server", uid=OTHER, cgroup=scope(OTHER), exe="/usr/bin/tmux")
        self.h.process(81, 80, "bash", uid=OTHER, cgroup=scope(OTHER))
        found = self.judge(state_of(), present={OTHER: ["4"]}, ended_logins={str(OTHER): "2000-01-01"})
        self.assertEqual(self.kinds(found), [("former", "tmux: server", 2)])
        self.assertIn("login ended 2000-01-01", found[0].reason)
        self.assertEqual(
            self.judge(state_of(), present={OTHER: ["4"]}, ended_logins={str(OTHER): "2999-01-01"}), []
        )

    def test_not_people_jobs_or_managers(self):
        self.h.process(90, 1, "sleep", uid=0, cgroup="0::/system.slice/cron.service")
        self.h.process(91, 1, "sleep", cgroup="0::/system.slice/slurmstepd.scope/job_7/step_0/user/task_0")
        self.h.process(
            92,
            1,
            "dbus-daemon",
            cgroup=f"0::/user.slice/user-{UID}.slice/user@{UID}.service/app.slice/dbus.service",
        )
        keys = [f"{p}:{1000 + p}" for p in (90, 91, 92)]
        self.assertEqual(self.judge(state_of(30 * HOUR, 30 * HOUR, keys)), [])


class Config(unittest.TestCase):
    def test_every_kind_and_a_mode(self):
        with self.assertRaisesRegex(ConfigError, "modes of former"):
            ll.config({"modes": {"idle": "report"}, "state": "/x", "people_uids": [1, 2]}, "f")
        with self.assertRaisesRegex(ConfigError, "one of enforce, report, off"):
            ll.config({"modes": {k: "yes" for k in ll.KINDS}, "state": "/x", "people_uids": [1, 2]}, "f")
        with self.assertRaisesRegex(ConfigError, "idle_hours is a positive number"):
            ll.config(
                {
                    "modes": {k: "off" for k in ll.KINDS},
                    "state": "/x",
                    "people_uids": [1, 2],
                    "idle_hours": 0,
                },
                "f",
            )

    def test_defaults_filled(self):
        c = ll.config({"modes": {k: "enforce" for k in ll.KINDS}, "state": "/x", "people_uids": [1, 2]}, "f")
        self.assertEqual(c["modes"]["idle"], "enforce")
        self.assertEqual(c["multiplexer_days"], 30)

    def test_each_threshold_is_a_key_the_config_takes(self):
        self.assertLessEqual(set(ll.THRESHOLDS), set(ll.CONFIG_OPTIONAL))


class Run(unittest.TestCase):
    def setUp(self):
        self.h = Host(self)
        self.path = self.h.d / "state.json"
        self.keys = [self.h.process(10, 1, "bash"), self.h.process(11, 10, "sleep")]
        self.lines = []

    def seed(self):
        self.path.write_text(json.dumps(state_of(25 * HOUR, 25 * HOUR, self.keys)))

    def run_once(self, mode, present=lambda _: {}, **kw):
        c = cfg(str(self.path))
        c["modes"]["idle"] = mode
        return ll.run(c, {}, NOW, log=self.lines.append, proc_root=self.h.proc, present_now=present,
                      names=lambda uid: f"u{uid}", **kw)  # fmt: skip

    def test_report_records_once_and_publishes(self):
        self.seed()
        values = self.run_once("report")
        key = prom.key(ll.SERIES, user=f"u{UID}", kind="idle", process="bash", mode="report")
        self.assertEqual(values, {key: 2})
        self.assertEqual(len(self.lines), 1)
        self.assertRegex(
            self.lines[0], r"^login-leftovers: idle: would end bash \(pid 10\) of u1500 \(report\): "
        )
        state = json.loads(self.path.read_text())
        self.assertIn(f"idle {self.keys[0]}", state["told"])
        self.run_once("report")
        self.assertEqual(len(self.lines), 1)  # said once

    def test_enforce_ends_the_tree(self):
        self.seed()
        with mock.patch.object(ll.forbidden, "end", return_value=True) as end:
            values = self.run_once("enforce")
        self.assertEqual(sorted(c.args[0] for c in end.call_args_list), [10, 11])
        ended = prom.key(ll.forbidden.SERIES, rule=ll.RULE, user=f"u{UID}", kind="idle", process="bash")
        self.assertEqual(values, {ended: int(NOW)})
        self.assertTrue(any("ended" in line for line in self.lines))

    def test_nothing_is_ended_of_one_the_directory_does_not_name(self):
        """Whose editor's server a process is goes by the home of its account: with no answer
        a server was an idle program. One whose login has ended is on the site's own list."""
        self.seed()
        unnamed = prom.key("rule_unnamed_accounts", rule=ll.RULE)
        with mock.patch.object(ll.forbidden, "end", return_value=True) as end:
            c = cfg(str(self.path))
            c["modes"].update(idle="enforce", former="enforce")
            values = ll.run(c, {}, NOW, log=self.lines.append, proc_root=self.h.proc, present_now=lambda _: {}, names=str)  # fmt: skip
            end.assert_not_called()
            self.assertEqual(values.pop(unnamed), 1)
            self.assertEqual(list(values.values()), [2])
            c["ended_logins"] = {str(UID): "2000-01-01"}
            values = ll.run(c, {}, NOW, log=self.lines.append, proc_root=self.h.proc, present_now=lambda _: {}, names=str)  # fmt: skip
        self.assertEqual(sorted(call.args[0] for call in end.call_args_list), [10, 11])
        self.assertNotIn(unnamed, values)

    def test_enforce_waits_for_one_who_logged_in_meanwhile(self):
        self.seed()
        answers = iter([{}, {UID: ["9"]}])
        with mock.patch.object(ll.forbidden, "end", return_value=True) as end:
            values = self.run_once("enforce", present=lambda _: next(answers))
        end.assert_not_called()
        self.assertEqual(list(values.values()), [2])

    def test_enforce_never_acts_when_logind_is_silent_the_second_time(self):
        self.seed()
        answers = iter([{}, None])
        with mock.patch.object(ll.forbidden, "end", return_value=True) as end:
            self.run_once("enforce", present=lambda _: next(answers))
        end.assert_not_called()

    def test_off_looks_at_nothing(self):
        self.seed()
        self.assertEqual(self.run_once("off"), {})


class Sessions(unittest.TestCase):
    def test_remote_or_terminal_sessions_count(self):
        shown = ("Id=3\nUser=1500\nState=active\nRemote=yes\nTTY=pts/1\nType=tty\n\n"
                 "Id=4\nUser=1600\nState=active\nRemote=no\nTTY=\nType=unspecified\n\n"
                 "Id=5\nUser=1700\nState=closing\nRemote=yes\nTTY=\nType=tty\n")  # fmt: skip
        answers = iter(["3 1500 a  pts/1\n4 1600 b\n5 1700 c\n", shown])

        def run(argv, **_):
            return mock.Mock(stdout=next(answers))

        with mock.patch.object(ll.proc, "run", side_effect=run):
            self.assertEqual(ll.sessions(), {1500: ["3"]})


if __name__ == "__main__":
    unittest.main()
