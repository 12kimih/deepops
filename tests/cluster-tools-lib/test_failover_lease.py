"""Unit tests for cluster_tools.failover_lease, no database: the database's answers are given, and
the clock is the test's."""

import contextlib
import io
import os
import re
import signal
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from cluster_tools import failover_lease as lease, mariadb, prom  # noqa: E402
from repo_scan import tracked  # noqa: E402

CFG = {"host": "b", "place": 1, "ttl": 30, "interval": 5, "target": "deepops-primary.target"}


def held(holder, left_ms, running=None):
    """HELD's row; RUNNING, the host whose services may be running, is the holder's own."""
    running = holder if running is None else running
    return [[holder.encode().hex().upper(), str(left_ms), running.encode().hex().upper()]]


def told(applied):
    """The keywords of run() that keep what the target is told in APPLIED."""
    return {
        "start": lambda target, seconds: applied.append("start"),
        "stop": lambda target, own: applied.append("stop"),
    }


class Answers:
    """The database: each round's answer in turn, an exception raised as it is."""

    def __init__(self, *answers):
        self.answers, self.sent, self.seconds = list(answers), [], []

    def __call__(self, statement, seconds):
        self.sent.append(statement)
        self.seconds.append(seconds)
        answer = self.answers.pop(0) if self.answers else []
        if isinstance(answer, Exception):
            raise answer
        return answer


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class Holding(unittest.TestCase):
    def test_the_holder_runs_until_margin_intervals_before_its_lease_ends(self):
        clock = Clock()
        lease_ = lease.Lease(CFG, Answers(held("b", 30000)), clock=clock)
        self.assertTrue(lease_.step())
        clock.now += 30 - lease.MARGIN * CFG["interval"] - 0.1
        self.assertTrue(lease_.holding())
        clock.now += 0.2
        self.assertFalse(lease_.holding(), "stopped before the lease runs out in the database")

    def test_another_holder_or_none_is_not_this_host(self):
        for answer in (held("a", 30000), held("", 0)):
            with self.subTest(answer=answer):
                self.assertFalse(lease.Lease(CFG, Answers(answer), clock=Clock()).step())

    def test_a_lease_about_to_end_is_not_taken_up(self):
        self.assertFalse(lease.Lease(CFG, Answers(held("b", 9000)), clock=Clock()).step())

    def test_a_silent_database_keeps_what_was_held_until_then(self):
        clock = Clock()
        lease_ = lease.Lease(
            CFG, Answers(held("b", 30000), mariadb.Error("gone"), mariadb.Error("gone")), clock=clock
        )
        self.assertTrue(lease_.step())
        clock.now += 15
        self.assertTrue(lease_.step(), "renewal failed, the lease still runs")
        clock.now += 6
        self.assertFalse(lease_.step())

    def test_a_database_is_waited_for_no_longer_than_the_services_may_run(self):
        clock = Clock()
        sql = Answers(
            held("b", 30000), mariadb.Error("hangs"), mariadb.Error("hangs"), mariadb.Error("hangs")
        )
        lease_ = lease.Lease(CFG, sql, clock=clock)
        for later in (0, 5, 14.5, 10):
            clock.now += later
            lease_.step()
        self.assertEqual(sql.seconds, [mariadb.TIMEOUT, 15, 1, mariadb.TIMEOUT])

    def test_each_round_says_alive_gives_up_takes_and_reads(self):
        sent = lease.step_sql("b", 1, 30, 90)
        me = mariadb.hexed("b")
        self.assertIn(f"REPLACE INTO hosts VALUES ({me}, 1, NOW(3))", sent)
        self.assertIn("place < 1 AND seen > NOW(3) - INTERVAL 30 SECOND", sent)
        give_up, take = sent.index("SET holder = ''"), sent.index(f"SET holder = {me}")
        self.assertLess(give_up, take, "a host gives up before another takes in the same round")
        self.assertTrue(sent.endswith(lease.HELD))


class Daemon(unittest.TestCase):
    def test_the_target_follows_the_lease_and_stops_at_the_end(self):
        applied = []
        sql = Answers(held("", 0), [], held("b", 30000), held("b", 30000), held("a", 30000))
        lease.run(CFG, sql, 90, **told(applied), sleep=lambda s: None, rounds=4)
        self.assertEqual(applied, ["stop", "start", "stop"])

    def test_a_host_says_when_it_last_saw_the_lease_held(self):
        """On every standby host, and on all of them once nobody holds it, the primary's
        gauge is 0 and what reads it is quiet: the time alone tells the two apart."""
        clock = Clock()

        def later(seconds):
            clock.now += 60

        with tempfile.TemporaryDirectory() as tmp:
            cfg = {**CFG, "textfile": str(Path(tmp) / "failover_lease.prom")}
            for answers, last in (
                ([held("a", 30000), [], *[held("a", 30000)] * 2], 220),  # another host holds it all along
                ([held("a", 30000), [], held("", 0), held("", 0)], 100),  # then nobody
                ([held("a", 30000), [], mariadb.Error("no quorum"), mariadb.Error("no quorum")], 100),
            ):
                clock.now = 100.0
                with self.subTest(answers=answers):
                    lease.run(cfg, Answers(*answers), 90, **told([]), sleep=later, rounds=3, now=clock)
                    values = prom.parse(Path(cfg["textfile"]).read_text())
                    self.assertEqual(values[prom.key("deepops_failover_primary")], "0")
                    self.assertEqual(
                        values[prom.key("deepops_failover_lease_last_success_timestamp_seconds")], str(last)
                    )

    def test_metrics_that_cannot_be_written_stop_nothing(self):
        applied = []
        cfg = {**CFG, "textfile": f"{__file__}/failover_lease.prom"}  # its directory is a file
        with contextlib.redirect_stderr(io.StringIO()) as said:
            lease.run(cfg, Answers(held("b", 30000)), 90, **told(applied), sleep=lambda s: None, rounds=1)
        self.assertEqual(applied, ["start", "stop"], "the stop is the end's own")
        self.assertIn(cfg["textfile"], said.getvalue())

    def test_stopping_while_holding_gives_the_lease_up(self):
        applied = []
        sql = Answers(held("b", 30000))
        lease.run(CFG, sql, 90, **told(applied), sleep=lambda s: None, rounds=1)
        self.assertEqual(applied[-1], "stop")
        self.assertIn("SET holder = '', until = NOW(3) WHERE id = 1 AND holder =", sql.sent[-1])

    def test_a_start_that_fails_is_stopped_and_the_lease_given_up(self):
        applied, sql = [], Answers(held("b", 30000))

        def start(target, seconds):
            applied.append("start")
            raise OSError("no")

        with self.assertRaises(OSError):
            lease.run(CFG, sql, 90, **{**told(applied), "start": start}, sleep=lambda s: None, rounds=1)
        self.assertEqual(applied, ["start", "stop"])
        self.assertIn("SET holder = '', until = NOW(3) WHERE id = 1 AND holder =", sql.sent[-1])

    def test_what_a_killed_daemon_left_running_is_stopped_first(self):
        said = []
        with (
            mock.patch.object(lease, "load", return_value={**CFG, "database": "d", "socket": "s"}),
            mock.patch.object(lease, "own_seconds", lambda target: 7),
            mock.patch.object(lease, "end", lambda *a: said.append(a)),
            mock.patch.object(lease.mariadb, "run", side_effect=mariadb.Error("gone")),
            self.assertRaises(mariadb.Error),
        ):
            lease.main(["run", "c"])
        self.assertEqual(said, [(CFG["target"], 7)])

    def test_a_start_is_not_waited_for_and_has_what_is_left_of_the_lease(self):
        """It was given ten minutes: one that systemd took up after the lease ran out started the
        services beside those of the host that held it by then."""
        clock, given = Clock(), []
        sql = Answers(held("b", 30000))
        with mock.patch.object(lease.Lease.__init__, "__defaults__", (0, clock)):
            lease.run(CFG, sql, 90, start=lambda t, seconds: given.append(seconds), stop=lambda t, own: None,
                      sleep=lambda s: None, rounds=1)  # fmt: skip
        self.assertEqual(given, [20.0])
        with mock.patch.object(lease.proc, "run") as run:
            lease.begin("t", 20.0)
        self.assertEqual(run.call_args.args[0], ["systemctl", "--no-block", "start", "t"])
        self.assertEqual(run.call_args.kwargs["timeout"], 20.0)

    def stopped(self, hangs, own=90):
        """What systemctl is told by end(), where the first stop HANGS or not."""
        said, stops = [], iter((hangs, False))

        def run(argv, *, timeout, **kwargs):
            said.append((" ".join(argv[1:]), timeout))
            if argv[1] == "stop" and next(stops):
                raise lease.proc.TimeoutExpired(argv, timeout)
            return mock.Mock(stdout="a.timer b.service\n" if argv[1] == "show" else "")

        with mock.patch.object(lease.proc, "run", run), contextlib.redirect_stderr(io.StringIO()):
            lease.end("t", own)
        return said

    def test_a_stop_waits_for_each_of_the_services(self):
        """`systemctl stop` of the target alone returned with its services still stopping, and
        the lease was given up to a host that started its own beside them."""
        self.assertEqual([words for words, _ in self.stopped(False)],
                         ["show --property=ConsistsOf --value t", "stop t a.timer b.service"])  # fmt: skip

    def test_services_that_do_not_end_are_killed_within_the_time_the_others_wait(self):
        said = self.stopped(True)
        self.assertEqual([words for words, _ in said][2:],
                         ["kill --signal=SIGKILL a.timer b.service", "stop t a.timer b.service"])  # fmt: skip
        for interval in (1, 5, 30):
            late = 1 + interval  # a statement gets a second at least, and the round sleeps after it
            with self.subTest(interval=interval):
                told = re.search(
                    r"INTERVAL (\d+) SECOND WHERE id = 1 AND \(host IN", lease.step_sql("b", 1, 0, 90)
                )
                self.assertLessEqual(
                    late + sum(timeout for _, timeout in said), lease.MARGIN * interval + int(told[1])
                )

    def test_a_service_gets_the_time_its_own_unit_gives_it(self):
        """All of them were killed after 30 s: slurmdbd ends "waiting for in-progress rollups to
        finish", for which its unit has systemd's 90 s."""

        def ask(shown):
            def run(argv, *, timeout, **kwargs):
                if "ConsistsOf" in argv[2]:
                    return mock.Mock(stdout="a.timer b.service c.service\n" if shown is not None else "\n")
                self.assertEqual(argv[3:], ["--value", "a.timer", "b.service", "c.service"])
                return mock.Mock(stdout=shown)

            with mock.patch.object(lease.proc, "run", run):
                return lease.own_seconds("t")

        for shown, own in (
            ("\n\n1min 30s\n\n5s\n", 90), ("\n\n5s\n\n1h 2min 3.500s\n", 3723.5), ("\n\n500ms\n", 0.5),
            ("\n\n1min 30s\n\ninfinity\n", lease.ENDLESS_SECONDS), ("\n\n\n", 0), (None, 0),
        ):  # fmt: skip
            with self.subTest(shown=shown):
                self.assertAlmostEqual(ask(shown), own)
        self.assertEqual(
            self.stopped(False, 90)[-1][1], 90 + lease.STEP_SECONDS, "systemd's own kill is first"
        )

    def test_what_a_timer_of_the_target_starts_ends_with_it(self):
        """The timer alone was part of the target: a run under way when the lease moved went on
        beside the one the next host's timer began, and one that is stopped is no failure."""
        units = {p.name.removesuffix(".j2"): p.read_text() for p in tracked("roles/*/templates/*.j2")
                 if p.name.endswith((".timer.j2", ".service.j2")) and "{{ failover_target" in p.read_text()}  # fmt: skip
        timers = [name for name in units if name.endswith(".timer")]
        self.assertGreaterEqual(len(timers), 4)
        for timer in timers:
            service = timer.replace(".timer", ".service")
            with self.subTest(service=service):
                self.assertIn("\nPartOf={{ failover_target }}\n", units.get(service, ""))
                self.assertIn("\nSuccessExitStatus=SIGTERM\n", units[service])
                self.assertEqual(
                    "_hosts | length > 1 %}" in units[service], "_hosts | length > 1 %}" in units[timer]
                )

    def test_the_services_start_once_those_of_the_host_before_have_ended(self):
        applied, sql = [], Answers(held("b", 30000, "a"), [], held("b", 30000, "a"), held("b", 30000, "b"))
        with contextlib.redirect_stderr(io.StringIO()) as said:
            lease.run(CFG, sql, 90, **told(applied), sleep=lambda s: applied.append("round"), rounds=3)
        self.assertEqual(applied, ["stop", "round", "round", "start", "round", "stop"])
        self.assertEqual(said.getvalue().count("waits until the services of a have ended"), 1)

    def test_the_signal_ends_the_wait_between_two_rounds_at_once(self):
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        applied, sql = [], Answers(held("b", 300000), held("b", 300000))
        done = threading.Event()

        def ask():
            """Again until it ended: a signal in the moment before the wait begins cuts none short."""
            while not done.wait(0.3):
                os.kill(os.getpid(), signal.SIGTERM)

        asking = threading.Thread(target=ask)
        asking.start()
        begun = time.monotonic()
        try:
            lease.run({**CFG, "ttl": 300, "interval": 40}, sql, 90, **told(applied))
        finally:
            done.set()
            asking.join()
        self.assertLess(time.monotonic() - begun, 10)
        self.assertEqual(applied, ["start", "stop"])

    def test_the_other_hosts_are_told_once_the_services_have_ended(self):
        order = []

        def sql(statement, seconds):
            order.append("told" if statement == lease.ended_sql("b") else "asked")
            return answers.pop(0) if statement.endswith(lease.HELD) else []

        answers = [held("b", 30000), held("a", 30000)]
        keep = {**told(order), "sleep": lambda s: None}
        lease.run(CFG, sql, 90, **keep, rounds=2)
        self.assertEqual(order, ["asked", "start", "asked", "stop", "told"])
        order.clear()
        answers = [held("b", 30000)]
        lease.run(CFG, sql, 90, **keep, rounds=1)
        self.assertEqual(order, ["asked", "start", "stop", "told", "asked"], "then the lease is given up")

    def test_the_end_after_a_killed_daemon_is_told_too(self):
        said, sql = [], []
        with (
            mock.patch.object(lease, "load", return_value={**CFG, "database": "d", "socket": "s"}),
            mock.patch.object(lease, "own_seconds", lambda target: 7),
            mock.patch.object(lease, "end", lambda *a: said.append(a)),
            mock.patch.object(lease.mariadb, "run", lambda d, s, statement, seconds: sql.append(statement)),
        ):
            self.assertEqual(lease.main(["end", "c"]), 0)
        self.assertEqual((said, sql), ([(CFG["target"], 7)], [lease.ended_sql("b")]))
        unit = (
            Path(__file__).resolve().parents[2] / "roles/failover_lease/templates/failover-lease.service.j2"
        )
        self.assertIn(
            "ExecStopPost={{ _failover_lease_command }} end {{ _failover_lease_config }}\n", unit.read_text()
        )

    def test_a_silent_database_is_said_once(self):
        """The services stopped with the lease, and the journal did not say why."""
        sql = Answers(held("b", 30000), mariadb.Error("gone 1"), mariadb.Error("gone 2"), held("b", 30000))
        with contextlib.redirect_stderr(io.StringIO()) as said:
            lease.run(CFG, sql, 90, **told([]), sleep=lambda s: None, rounds=4)
        self.assertEqual(said.getvalue().splitlines(),
                         ["failover-lease: the database gives no answer: gone 1",
                          "failover-lease: the database answers again"])  # fmt: skip

    def test_a_lease_shorter_than_its_margin_is_refused(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "lease.json"
        path.write_text(
            '{"host": "b", "place": 1, "ttl": 10, "interval": 5, "target": "t", "database": "d", "socket": "s"}'
        )
        with self.assertRaises(SystemExit):
            lease.load(str(path))

    def test_an_interval_below_zero_is_refused(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "lease.json"
        path.write_text(
            '{"host": "b", "place": 1, "ttl": 30, "interval": -5, "target": "t", "database": "d", "socket": "s"}'
        )
        with self.assertRaisesRegex(SystemExit, "interval"):
            lease.load(str(path))


if __name__ == "__main__":
    unittest.main()
