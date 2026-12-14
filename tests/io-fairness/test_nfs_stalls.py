"""scripts/deepops/nfs_stalls.py: an NFS export's stalls counted under each condition and
the I/O rule replayed, from series as Prometheus gives them. 2026-12-06: the analysis
that found a login's write cap behind every stall of a home server was done by hand,
once; it is one command, so the next change can be judged the same way."""

import io
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import nfs_stalls  # noqa: E402

T0 = 1_800_000_000 // 600 * 600
NODES = ("n1", "n2", "n3", "n4")


def series(values, step, start=T0):
    return {start + i * step: v for i, v in enumerate(values)}


def data(write, writer=(), reader=(), busy=()):
    """Every node's WRITE as WRITE (seconds per sample), READ quick, and the server's."""
    step = nfs_stalls.STEP
    n = len(write)
    response = {(h, "WRITE"): series(write, step) for h in NODES}
    response.update({(h, "READ"): series([0.01] * n, step) for h in NODES})
    return {
        "response": response,
        "busy": series(busy or [0.4] * n, step),
        "written": series([1e6] * n, step),
        "dirty": series([2**20] * n, step),
        "writeback": series([0] * n, step),
        "login_writes": {("kim",): series(writer or [0] * n, step)},
        "login_reads": {("lee",): series(reader or [0] * n, step)},
    }


class Bases(unittest.TestCase):
    """--bases: who held the disk on the estimate, its proven part and the NFS server's
    measure, and where the estimate and the measure name different people."""

    def test_the_minutes_held_and_the_samples_that_differ(self):
        step = nfs_stalls.RULE_STEP
        data = {
            "estimate": {"kim": series([1, 1], step), "lee": series([1], step, T0 + 2 * step)},
            "proven": {"lee": series([1], step, T0 + 2 * step)},
            "measured": {"lee": series([1, 1, 1], step)},
            "fresh": series([1, 1, 1], step),
        }
        held, differ = nfs_stalls.compare_bases(data)
        self.assertEqual(held["kim"], {"estimate": 2 * step, "proven": 0, "measured": 0})
        self.assertEqual(held["lee"], {"estimate": step, "proven": step, "measured": 3 * step})
        self.assertEqual([t for t, _ in differ], [T0, T0 + step], "the third names lee on both")
        self.assertEqual(differ[0][1]["estimate"], ["kim"])
        out = io.StringIO()
        nfs_stalls.report_bases(data, out)
        self.assertIn("samples where the estimate and the measure name different people: 2", out.getvalue())

    def test_no_difference_is_counted_where_the_measure_was_not_there(self):
        step = nfs_stalls.RULE_STEP
        data = {"estimate": {"kim": series([1, 1], step)}, "proven": {}, "measured": {},
                "fresh": series([1], step, T0 + step)}  # fmt: skip
        self.assertEqual([t for t, _ in nfs_stalls.compare_bases(data)[1]], [T0 + step])


class Samples(unittest.TestCase):
    def test_a_stall_is_three_nodes_past_the_threshold(self):
        d = data([0.05, 5.0, 0.05])
        d["response"][("n4", "WRITE")] = series([0.05, 0.05, 30.0], nfs_stalls.STEP)  # one node alone
        rows = nfs_stalls.samples(d, 1.0)
        self.assertEqual([r["write_nodes"] for r in rows], [0, 3, 1])
        self.assertEqual([nfs_stalls.stalled(r) for r in rows], [False, True, False])
        self.assertEqual(rows[2]["write"], 30.0)
        self.assertEqual(rows[1]["read_nodes"], 0, "reads went on")

    def test_the_share_that_stalled_under_each_condition(self):
        # four samples with a login writing into its cap, three of them stalled; six
        # without, none stalled; the disk never busy
        write = [5.0, 5.0, 0.05, 5.0] + [0.05] * 6
        rows = nfs_stalls.samples(data(write, writer=[120, 150, 60, 90] + [3] * 6), 1.0)
        found = {title: (n, bad) for title, n, bad in nfs_stalls.shares(rows)}
        self.assertEqual(found["every sample"], (10, 3))
        self.assertEqual(found["a login writing 50/s or more on the server"], (4, 3))
        self.assertEqual(found["no login writing 50/s"], (6, 0))
        self.assertEqual(found["the disk 90% busy or more"], (0, 0))

    def test_a_reader_alone_is_its_own_condition(self):
        rows = nfs_stalls.samples(data([0.05] * 3, writer=[0, 80, 0], reader=[400, 400, 100]), 1.0)
        found = {title: n for title, n, _ in nfs_stalls.shares(rows)}
        self.assertEqual(found["a login reading 350/s or more, none writing 50/s"], 1)

    def test_the_period_is_cut_where_a_change_was_deployed(self):
        rows = nfs_stalls.samples(data([0.05] * 4 + [5.0] * 2), 1.0)
        before, after = nfs_stalls.periods(rows, [T0 + 4 * nfs_stalls.STEP])
        self.assertEqual((len(before[1]), len(after[1])), (4, 2))
        self.assertEqual(sum(map(nfs_stalls.stalled, before[1])), 0)
        self.assertEqual(sum(map(nfs_stalls.stalled, after[1])), 2)

    def test_stalls_close_together_are_one_episode(self):
        rows = nfs_stalls.samples(data([5, 5, 0.05, 5] + [0.05] * 5 + [5]), 1.0)
        self.assertEqual([len(e) for e in nfs_stalls.episodes(rows)], [3, 1])

    def test_the_report_is_text(self):
        rows = nfs_stalls.samples(data([5.0, 0.05], writer=[150, 0]), 1.0)
        out = io.StringIO()
        nfs_stalls.report(rows, [], out)
        text = out.getvalue()
        self.assertIn("== episodes (1)", text)
        self.assertRegex(text, r"a login writing 50/s or more on the server +1 samples +1 stalled 100\.00%")
        self.assertIn("login writes  150/s kim", text)


class Replay(unittest.TestCase):
    FIGURES = {"share": 0.25, "slow": 0.1, "stall": 1.0, "named": 1800, "after": 3600, "window": 10800}

    def rule(self, share, write, read=0.01, busy=0.5, n=20):
        step = nfs_stalls.RULE_STEP
        return {
            "job": {("kim", "n1"): series([share] * n, step)},
            "login": {("lee",): series([0.05] * n, step)},
            "total": series([1.0] * n, step),
            "busy": series([busy] * n, step),
            "response": {
                ("n2", "WRITE"): series([write] * n, step),
                ("n2", "READ"): series([read] * n, step),
            },
        }

    def test_named_at_io_minutes_ended_at_the_last_while_clients_are_slow(self):
        found = nfs_stalls.replay(self.rule(0.5, 0.4), "rule", **self.FIGURES)
        step = nfs_stalls.RULE_STEP
        # held from the first sample: 30 minutes are six samples, 60 are twelve
        self.assertEqual(
            [(k, u, (t - T0) // step) for k, u, t, _, _ in found], [("named", "kim", 5), ("ended", "kim", 11)]
        )
        self.assertEqual(found[0][3], 1800)
        late = nfs_stalls.replay(self.rule(0.5, 0.4), "rule", **dict(self.FIGURES, named=7200))
        self.assertEqual(
            [(k, (t - T0) // step) for k, _, t, _, _ in late], [("ended", 11)], "the cancel waits on nothing"
        )

    def test_nobody_is_named_while_no_client_is_slow_or_under_the_share(self):
        self.assertEqual(nfs_stalls.replay(self.rule(0.5, 0.05), "rule", **self.FIGURES), [])
        self.assertEqual(nfs_stalls.replay(self.rule(0.2, 0.4), "rule", **self.FIGURES), [])

    def test_the_signs_differ_where_only_writes_are_slow(self):
        rule = self.rule(0.5, 0.4)
        self.assertTrue(nfs_stalls.replay(rule, "rule", **self.FIGURES))
        self.assertEqual(nfs_stalls.replay(rule, "read", **self.FIGURES), [], "READ was quick")
        self.assertEqual(nfs_stalls.replay(rule, "three", **self.FIGURES), [], "one node only")
        self.assertEqual(nfs_stalls.replay(rule, "stall", **self.FIGURES), [], "0.4 s is slow, no stall")
        self.assertTrue(nfs_stalls.replay(rule, "others", **self.FIGURES), "n2 is not the person's node")
        self.assertEqual(nfs_stalls.replay(rule, "busy", **self.FIGURES), [])
        self.assertTrue(nfs_stalls.replay(self.rule(0.5, 0.05, busy=0.95), "busy", **self.FIGURES))

    def test_a_node_of_the_persons_own_is_not_the_others(self):
        rule = self.rule(0.5, 0.4)
        rule["response"] = {("n1", "WRITE"): rule["response"][("n2", "WRITE")]}
        self.assertEqual(nfs_stalls.replay(rule, "others", **self.FIGURES), [])
        self.assertTrue(nfs_stalls.replay(rule, "rule", **self.FIGURES))

    def test_every_sign_is_described(self):
        for sign in nfs_stalls.SIGNS:
            nfs_stalls.replay(self.rule(0.5, 0.4, n=3), sign, **self.FIGURES)
        with self.assertRaises(ValueError):
            nfs_stalls.replay(self.rule(0.5, 0.4, n=3), "nonesuch", **self.FIGURES)


class Fetch(unittest.TestCase):
    def test_the_series_are_asked_in_spans_and_joined(self):
        asked = []

        class Reply(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def opener(url, timeout):
            asked.append(url)
            return Reply(
                b'{"data": {"result": [{"metric": {"host": "n1"}, "values": [[%d, "1.5"], [%d, "NaN"]]}]}}'
                % (T0, T0 + 120)
            )

        prom = nfs_stalls.Prometheus("http://prometheus:9090/", opener)
        found = prom.series("up", T0, T0 + 120 * 25000, 120, ("host",))
        self.assertEqual(found, {("n1",): {T0: 1.5}}, "NaN is no value")
        self.assertEqual(len(asked), 3, "11,000 points a query at most")
        self.assertTrue(all(u.startswith("http://prometheus:9090/api/v1/query_range?") for u in asked))


if __name__ == "__main__":
    unittest.main()
