"""Unit tests for cluster_tools.failover_lease, no database: the database's answers are given, and
the clock is the test's."""

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import failover_lease as lease, mariadb, prom  # noqa: E402

CFG = {"host": "b", "place": 1, "ttl": 30, "interval": 5, "target": "deepops-primary.target"}


def held(holder, left_ms):
    return [[holder.encode().hex().upper(), str(left_ms)]]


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
        lease_ = lease.Lease(CFG, Answers(held("b", 30000)), clock)
        self.assertTrue(lease_.step())
        clock.now += 30 - lease.MARGIN * CFG["interval"] - 0.1
        self.assertTrue(lease_.holding())
        clock.now += 0.2
        self.assertFalse(lease_.holding(), "stopped before the lease runs out in the database")

    def test_another_holder_or_none_is_not_this_host(self):
        for answer in (held("a", 30000), held("", 0)):
            with self.subTest(answer=answer):
                self.assertFalse(lease.Lease(CFG, Answers(answer), Clock()).step())

    def test_a_lease_about_to_end_is_not_taken_up(self):
        self.assertFalse(lease.Lease(CFG, Answers(held("b", 9000)), Clock()).step())

    def test_a_silent_database_keeps_what_was_held_until_then(self):
        clock = Clock()
        lease_ = lease.Lease(
            CFG, Answers(held("b", 30000), mariadb.Error("gone"), mariadb.Error("gone")), clock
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
        lease_ = lease.Lease(CFG, sql, clock)
        for later in (0, 5, 14.5, 10):
            clock.now += later
            lease_.step()
        self.assertEqual(sql.seconds, [mariadb.TIMEOUT, 15, 1, mariadb.TIMEOUT])

    def test_each_round_says_alive_gives_up_takes_and_reads(self):
        sent = lease.step_sql("b", 1, 30)
        me = mariadb.hexed("b")
        self.assertIn(f"REPLACE INTO hosts VALUES ({me}, 1, NOW(3))", sent)
        self.assertIn("place < 1 AND seen > NOW(3) - INTERVAL 30 SECOND", sent)
        give_up, take = sent.index("SET holder = ''"), sent.index(f"SET holder = {me}")
        self.assertLess(give_up, take, "a host gives up before another takes in the same round")
        self.assertTrue(sent.endswith(lease.HELD))


class Daemon(unittest.TestCase):
    def test_the_target_follows_the_lease_and_stops_at_the_end(self):
        applied = []
        sql = Answers(held("", 0), held("b", 30000), held("b", 30000), held("a", 30000))
        lease.run(CFG, sql, apply=lambda *a: applied.append(a), sleep=lambda s: None, rounds=4)
        self.assertEqual(
            applied, [("stop", CFG["target"]), ("start", CFG["target"]), ("stop", CFG["target"])]
        )

    def test_a_host_says_when_it_last_saw_the_lease_held(self):
        """On every standby host, and on all of them once nobody holds it, the primary's
        gauge is 0 and what reads it is quiet: the time alone tells the two apart."""
        clock = Clock()

        def later(seconds):
            clock.now += 60

        with tempfile.TemporaryDirectory() as tmp:
            cfg = {**CFG, "textfile": str(Path(tmp) / "failover_lease.prom")}
            for answers, last in (
                ([held("a", 30000)] * 3, 220),  # another host holds it all along
                ([held("a", 30000), held("", 0), held("", 0)], 100),  # then nobody
                ([held("a", 30000), mariadb.Error("no quorum"), mariadb.Error("no quorum")], 100),
            ):
                clock.now = 100.0
                with self.subTest(answers=answers):
                    lease.run(cfg, Answers(*answers), lambda *a: None, later, rounds=3, now=clock)
                    values = prom.parse(Path(cfg["textfile"]).read_text())
                    self.assertEqual(values[prom.key("deepops_failover_primary")], "0")
                    self.assertEqual(
                        values[prom.key("deepops_failover_lease_last_success_timestamp_seconds")], str(last)
                    )

    def test_metrics_that_cannot_be_written_stop_nothing(self):
        applied = []
        cfg = {**CFG, "textfile": f"{__file__}/failover_lease.prom"}  # its directory is a file
        with contextlib.redirect_stderr(io.StringIO()) as said:
            lease.run(
                cfg, Answers(held("b", 30000)), lambda *a: applied.append(a[0]), lambda s: None, rounds=1
            )
        self.assertEqual(applied, ["start", "stop"], "the stop is the end's own")
        self.assertIn(cfg["textfile"], said.getvalue())

    def test_stopping_while_holding_gives_the_lease_up(self):
        applied = []
        sql = Answers(held("b", 30000))
        lease.run(CFG, sql, apply=lambda *a: applied.append(a), sleep=lambda s: None, rounds=1)
        self.assertEqual(applied[-1], ("stop", CFG["target"]))
        self.assertIn("SET holder = '', until = NOW(3) WHERE id = 1 AND holder =", sql.sent[-1])

    def test_a_start_that_fails_is_stopped_and_the_lease_given_up(self):
        applied, sql = [], Answers(held("b", 30000))

        def apply(verb, target):
            applied.append(verb)
            if verb == "start":
                raise OSError("no")

        with self.assertRaises(OSError):
            lease.run(CFG, sql, apply=apply, sleep=lambda s: None, rounds=1)
        self.assertEqual(applied, ["start", "stop"])
        self.assertIn("SET holder = '', until = NOW(3) WHERE id = 1 AND holder =", sql.sent[-1])

    def test_what_a_killed_daemon_left_running_is_stopped_first(self):
        said = []
        with (
            mock.patch.object(lease, "load", return_value={**CFG, "database": "d", "socket": "s"}),
            mock.patch.object(lease, "systemctl", lambda *a: said.append(a)),
            mock.patch.object(lease.mariadb, "run", side_effect=mariadb.Error("gone")),
            self.assertRaises(mariadb.Error),
        ):
            lease.main(["run", "c"])
        self.assertEqual(said, [("stop", CFG["target"])])

    def test_only_the_stop_is_waited_for(self):
        with mock.patch.object(lease.proc, "run") as run:
            lease.systemctl("start", "t")
            lease.systemctl("stop", "t")
        self.assertEqual([c.args[0] for c in run.call_args_list],
                         [["systemctl", "--no-block", "start", "t"], ["systemctl", "stop", "t"]])  # fmt: skip

    def test_a_lease_shorter_than_its_margin_is_refused(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "lease.json"
        path.write_text(
            '{"host": "b", "place": 1, "ttl": 10, "interval": 5, "target": "t", "database": "d", "socket": "s"}'
        )
        with self.assertRaises(SystemExit):
            lease.load(str(path))


if __name__ == "__main__":
    unittest.main()
