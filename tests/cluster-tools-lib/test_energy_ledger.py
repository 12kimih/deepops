"""cluster_tools.energy_ledger: each run's three figures from minute fixtures, the gap
rule, the runs Slurm's accounting gives, and the period's report with its common pool.
No live data: a "day" here is a few minutes, every input given."""

import contextlib
import datetime
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(ROOT / "tests/lib"))
from cluster_tools import accounting  # noqa: E402
from cluster_tools import energy_ledger as el  # noqa: E402
from cluster_tools.config import ConfigError  # noqa: E402
from slurm_reply import partition, partitions_reply, record, reply  # noqa: E402

T0 = 1_000_000_020 // 60 * 60  # a minute's edge
GPU_NODE = {"gpu_watts": 700.0, "cpu_watts": 3.0, "gpus": 2, "cpus": 100}
CPU_NODE = {"gpu_watts": 0.0, "cpu_watts": 4.0, "gpus": 0, "cpus": 100}


def config(**over):
    cfg = {"prometheus": "http://localhost:9090", "dir": "/nonexistent", "compute_nodes": ["g1", "g2", "c1"],
           "ratings": {"g1": GPU_NODE, "g2": GPU_NODE, "c1": CPU_NODE}, "members": {},
           "pool_split": "equal", "bill_figure": "", "max_gap_minutes": 2, "catch_up_days": 3,
           "maintenance": {"admin_groups": ["wheel"], "reservations": ["maintenance"]},
           "textfile_dir": "/nonexistent", "textfile": "energy-ledger.prom", "metrics_file": "/nonexistent/kept.prom"}  # fmt: skip
    cfg.update(over)
    return cfg


def run(job_id, start, end, nodes, cpus, gpus=0, user="u1", account="a1", partition="p", reservation=""):
    return {"job_id": str(job_id), "start": T0 + start * 60, "end": T0 + end * 60, "user": user,
            "account": account, "partition": partition, "reservation": reservation, "nodes": nodes,
            "cpus": cpus, "gpus": gpus, "job": {}}  # fmt: skip


def day(runs, wall, gpu=None, held=None, minutes=10, maint=lambda r: False, **cfg):
    return el.compute_day(T0, T0 + minutes * 60, runs, wall, gpu or {}, held or {}, config(**cfg), {}, maint)


def job(led, job_id, start=None):
    rows = [
        j
        for j in led["jobs"]
        if j["job_id"] == str(job_id) and (start is None or j["start"] == T0 + start * 60)
    ]
    assert len(rows) == 1, rows
    return rows[0]


def kwh(watts, minutes):
    return watts * minutes * 60 / el.J_PER_KWH


class Figures(unittest.TestCase):
    def test_a_gpu_job_gets_its_gpus_measured_energy_and_its_cpus_share_of_the_rest(self):
        # g1 draws 3000 W; its two GPUs 600 W and 100 W; job 1 holds GPU 0 and 50 CPUs.
        wall = {"g1": [3000.0] * 10}
        gpu = {"g1": {"0": [600.0 * 60] * 10, "1": [100.0 * 60] * 10}}
        held = {"g1": {"0": [{"1"}] * 10, "1": [set()] * 10}}
        led = day([run(1, 0, 10, ["g1"], 50, 1)], wall, gpu, held, compute_nodes=["g1"])
        j = job(led, 1)
        self.assertTrue(led["complete"])
        self.assertAlmostEqual(j["measured_gpu_kwh"], kwh(600, 10), places=5)
        # The rest, 3000 - 700 = 2300 W, half by CPUs.
        self.assertAlmostEqual(j["measured_kwh"], kwh(600 + 1150, 10), places=5)
        # Rated: one GPU at 700 W and 50 CPUs at 3 W.
        self.assertAlmostEqual(j["rated_kwh"], kwh(850, 10), places=5)
        # Allocated: 850 of the node's 2 * 700 + 100 * 3 = 1700 W rated, of 3000 W measured.
        self.assertAlmostEqual(j["allocated_kwh"], kwh(1500, 10), places=5)
        node = led["nodes"]["g1"]
        self.assertAlmostEqual(node["idle_allocated_kwh"] + j["allocated_kwh"], node["wall_kwh"], places=5)
        self.assertAlmostEqual(node["idle_measured_kwh"] + j["measured_kwh"], node["wall_kwh"], places=5)
        self.assertAlmostEqual(node["unheld_gpu_kwh"], kwh(100, 10), places=5)

    def test_a_cpu_job_on_a_gpu_node_shares_the_rest_by_cpus(self):
        wall = {"g1": [2000.0] * 10}
        gpu = {"g1": {"0": [100.0 * 60] * 10, "1": [100.0 * 60] * 10}}
        held = {"g1": {"0": [set()] * 10, "1": [set()] * 10}}
        led = day([run(2, 0, 10, ["g1"], 25)], wall, gpu, held, compute_nodes=["g1"])
        j = job(led, 2)
        self.assertEqual(j["measured_gpu_kwh"], 0)
        self.assertAlmostEqual(j["measured_kwh"], kwh(1800 / 4, 10), places=5)
        self.assertAlmostEqual(j["allocated_kwh"], kwh(2000 * 75 / 1700, 10), places=5)

    def test_a_job_on_several_nodes_holds_an_even_part_on_each(self):
        wall = {"c1": [400.0] * 10, "g2": [1700.0] * 10}
        led = day([run(3, 0, 10, ["c1", "g2"], 100)], wall, compute_nodes=["c1", "g2"],
                  ratings={"c1": CPU_NODE, "g2": GPU_NODE})  # fmt: skip
        j = job(led, 3)
        # 50 CPUs on each: half of c1 (400 W rated 400), 150 of g2's 1700 W rated.
        self.assertAlmostEqual(j["allocated_kwh"], kwh(200 + 150, 10), places=5)
        self.assertAlmostEqual(j["rated_kwh"], kwh(50 * 4 + 50 * 3, 10), places=5)
        self.assertEqual(j["seconds"], 2 * 600)

    def test_each_run_of_a_requeued_job_is_its_own_row(self):
        wall = {"c1": [400.0] * 10}
        led = day([run(4, 0, 3, ["c1"], 100), run(4, 5, 10, ["c1"], 100)], wall, compute_nodes=["c1"])
        self.assertAlmostEqual(job(led, 4, 0)["allocated_kwh"], kwh(400, 3), places=5)
        self.assertAlmostEqual(job(led, 4, 5)["allocated_kwh"], kwh(400, 5), places=5)
        self.assertAlmostEqual(led["nodes"]["c1"]["idle_allocated_kwh"], kwh(400, 2), places=5)

    def test_a_run_across_the_day_boundary_counts_its_part_within_the_day(self):
        wall = {"c1": [400.0] * 10}
        led = day([run(5, -30, 4, ["c1"], 100), run(6, 6, 50, ["c1"], 100)], wall, compute_nodes=["c1"])
        self.assertEqual(job(led, 5)["seconds"], 4 * 60)
        self.assertEqual(job(led, 6)["seconds"], 4 * 60)
        self.assertAlmostEqual(job(led, 6)["rated_kwh"], kwh(400, 4), places=5)

    def test_a_part_minute_counts_its_seconds(self):
        led = day([run(7, 0, 10, ["c1"], 100)], {"c1": [400.0] * 10}, compute_nodes=["c1"])
        led2 = el.compute_day(T0, T0 + 600, [{**run(7, 0, 10, ["c1"], 100), "end": T0 + 30}], {"c1": [400.0] * 10},
                              {}, {}, config(compute_nodes=["c1"]), {}, lambda r: False)  # fmt: skip
        self.assertAlmostEqual(job(led2, 7)["allocated_kwh"], kwh(400, 0.5), places=6)
        self.assertGreater(job(led, 7)["allocated_kwh"], job(led2, 7)["allocated_kwh"])

    def test_an_overbooked_node_is_shared_without_making_energy(self):
        led = day(
            [run(8, 0, 10, ["c1"], 100), run(9, 0, 10, ["c1"], 100)],
            {"c1": [400.0] * 10},
            compute_nodes=["c1"],
        )
        total = job(led, 8)["allocated_kwh"] + job(led, 9)["allocated_kwh"]
        self.assertAlmostEqual(total, led["nodes"]["c1"]["wall_kwh"], places=5)
        self.assertAlmostEqual(led["nodes"]["c1"]["idle_allocated_kwh"], 0, places=6)

    def test_gpus_without_metrics_leave_the_measured_figure_out_and_the_others_stand(self):
        led = day([run(10, 0, 10, ["g1"], 50, 1)], {"g1": [3000.0] * 10}, compute_nodes=["g1"])
        j = job(led, 10)
        self.assertFalse(j["measured_complete"])
        self.assertTrue(j["allocated_complete"])
        self.assertAlmostEqual(j["allocated_kwh"], kwh(1500, 10), places=5)
        self.assertEqual(led["measured_incomplete"], ["g1: gpus 10 min"])

    def test_a_gpu_run_no_gpu_is_mapped_to_is_short_and_says_so(self):
        gpu = {"g1": {"0": [600.0 * 60] * 10, "1": [100.0 * 60] * 10}}
        led = day([run(13, 0, 10, ["g1"], 50, 1)], {"g1": [3000.0] * 10}, gpu, {}, compute_nodes=["g1"])
        self.assertFalse(job(led, 13)["measured_complete"])
        self.assertEqual(led["measured_incomplete"], ["g1: gpu holders 10 min (2 at a run's start)"])
        self.assertEqual((led["complete"], led["incomplete"]), (True, []), "no bill uses the measured figure")
        self.assertAlmostEqual(led["nodes"]["g1"]["unheld_gpu_kwh"], kwh(700, 10), places=5)

    def test_a_shared_host_reports_its_wall_energy(self):
        led = day([], {"c1": [400.0] * 10, "login": [300.0] * 10}, compute_nodes=["c1"])
        self.assertAlmostEqual(led["shared"]["login"]["wall_kwh"], kwh(300, 10), places=5)

    def test_a_maintenance_run_is_marked(self):
        led = day([run(11, 0, 10, ["c1"], 100, reservation="maintenance")], {"c1": [400.0] * 10},
                  compute_nodes=["c1"], maint=lambda r: r["reservation"] == "maintenance")  # fmt: skip
        self.assertTrue(job(led, 11)["maintenance"])


class Gaps(unittest.TestCase):
    def test_a_short_gap_is_interpolated_a_long_one_is_not(self):
        row, missing = el.fill_gaps([1.0, None, None, 4.0, None, None, None, 8.0], 2)
        self.assertEqual(row[:4], [1.0, 2.0, 3.0, 4.0])
        self.assertEqual(row[4:7], [None] * 3)
        self.assertEqual(missing, 3)
        self.assertEqual(el.fill_gaps([None, 1.0, None], 2), ([None, 1.0, None], 2))

    def test_minutes_not_measured_go_to_no_one_and_mark_the_day(self):
        wall = {"c1": [400.0, None, 400.0, None, None, None, 400.0, 400.0, 400.0, 400.0]}
        led = day([run(12, 0, 10, ["c1"], 100)], wall, compute_nodes=["c1"])
        j = job(led, 12)
        self.assertAlmostEqual(j["allocated_kwh"], kwh(400, 7), places=5)  # 6 read, 1 interpolated
        self.assertFalse(j["allocated_complete"])
        self.assertEqual(led["incomplete"], ["c1: wall 3 min"])
        self.assertAlmostEqual(j["rated_kwh"], kwh(400, 10), places=5)  # nothing measured

    def test_a_gap_at_midnight_is_interpolated_like_any_other(self):
        """Its one neighbour within the day left it unmeasured, so a single minute missing
        at 00:00 or 23:59 had each run of the node charged its full rating for the day."""
        end = T0 + 600

        class Api:
            def __init__(self, missing):
                self.missing = missing

            def get(self, path, query, start, end, step):
                watts = {el.WALL: 400, el.GPU_POWER: 100}.get(query)
                values = [[t, str(watts)] for t in range(start, end + 1, step) if t not in self.missing]
                metric = {"host": "c1", "gpu": "0"}
                return {
                    "status": "success",
                    "data": {"result": [{"metric": metric, "values": values}] if watts else []},
                }

        whole = {"c1": [400.0] * 10}
        for missing in ({T0 + 60}, {end}, {T0, T0 + 60}, {end, end + 60}, {T0 + 60, T0 + 300, end}):
            wall, gpu, _ = el.read_power(Api(missing), T0, end, 2)
            self.assertEqual((wall, gpu), (whole, {"c1": {"0": [6000.0] * 10}}), missing)
        # longer than two minutes, though fewer of them are this day's
        wall, _, _ = el.read_power(Api({T0 - 60, T0, T0 + 60}), T0, end, 2)
        self.assertEqual(wall["c1"], [None] + [400.0] * 9)
        # a host that came up after the day is none of it
        self.assertEqual(el.read_power(Api(set(range(T0 + 60, end + 1, 60))), T0, end, 2)[:2], ({}, {}))

    def test_a_counter_gives_each_minutes_increase_and_none_where_it_went_back(self):
        result = [{"metric": {"host": "g1", "gpu": "0"},
                   "values": [[T0 + 60 * i, str(v)] for i, v in enumerate([100, 160, 230, 5, 65])]}]  # fmt: skip
        self.assertEqual(
            el.counter_minutes(result, T0, 4, ("host", "gpu")), {("g1", "0"): [60, 70, None, 60]}
        )

    def test_samples_stand_at_each_minutes_end(self):
        result = [{"metric": {"host": "c1"}, "values": [[T0 + 60, "5"], [T0 + 180, "7"], [T0 + 999, "1"]]}]
        self.assertEqual(el.minutes_of(result, T0, 3, ("host",)), {("c1",): [5.0, None, 7.0]})


class Accounting(unittest.TestCase):
    RECORD = {
        "job_id": 41, "user": "u1", "account": "a1", "partition": "gpu", "nodes": "g[1-2]",
        "reservation": {"name": "maintenance"},
        "time": {"start": T0, "end": 0, "elapsed": 60},
        "tres": {"allocated": [{"type": "cpu", "name": "", "count": 64}, {"type": "gres", "name": "gpu", "count": 4},
                               {"type": "gres", "name": "gpu:h100", "count": 4}]},
    }  # fmt: skip

    def test_a_run_as_the_ledger_reads_it(self):
        r = el.run_record(self.RECORD, T0 + 600)
        self.assertEqual((r["nodes"], r["cpus"], r["gpus"], r["end"]), (["g1", "g2"], 64, 4, T0 + 600))
        self.assertIsNone(el.run_record({**self.RECORD, "time": {"start": 0, "end": 0}}, T0))
        # An array task is named as the metrics name it (slurm_gpu_allocated's job_id).
        self.assertEqual(el.run_record({**self.RECORD, "array": {"job_id": 40, "task_id": {"set": True, "number": 1}}},
                                       T0)["job_id"], "40_1")  # fmt: skip

    def test_maintenance_is_the_shared_rule(self):
        found = accounting.Maintenance(
            reservations=frozenset({"maintenance"}), partitions=frozenset({"maint"})
        )
        self.assertTrue(accounting.is_maintenance(self.RECORD, found))
        self.assertTrue(accounting.is_maintenance({"partition": "maint"}, found))
        self.assertFalse(accounting.is_maintenance({"partition": "gpu"}, found))

    def test_partitions_name_a_node_without_the_administrators_own(self):
        parts = [
            {"name": "gpu", "nodes": {"configured": "g[1-2]"}},
            {"name": "maint", "nodes": {"configured": "g1,c1"}},
        ]
        self.assertEqual(el.partition_labels(parts, {"maint"}), {"g1": "gpu", "g2": "gpu"})
        self.assertEqual(el.partition_labels(parts)["g1"], "gpu+maint")


GROUPS = {"a1": "A", "a2": "A", "b1": "B"}


def ledger(nodes=None, shared=None, jobs=(), labs=("A", "B"), groups=GROUPS):
    return {"complete": True, "incomplete": [], "nodes": nodes or {}, "shared": shared or {}, "jobs": list(jobs),
            "labs_active": list(labs), "groups": groups}  # fmt: skip


def node(wall, idle_allocated, idle_measured=None, partition="p"):
    return {"partition": partition, "wall_kwh": wall, "idle_allocated_kwh": idle_allocated,
            "idle_measured_kwh": idle_allocated if idle_measured is None else idle_measured}  # fmt: skip


def row(user, allocated, measured=None, rated=None, maintenance=False, account="acct"):
    return {"user": user, "account": account, "maintenance": maintenance, "allocated_kwh": allocated,
            "measured_kwh": allocated if measured is None else measured,
            "rated_kwh": allocated if rated is None else rated}  # fmt: skip


class Report(unittest.TestCase):
    D1, D2 = datetime.date(2026, 12, 1), datetime.date(2026, 12, 2)

    def cfg(self, **over):
        return config(**over)

    def test_the_pool_is_split_equally_among_the_labs_active_and_totals_are_measured(self):
        days = {self.D1: ledger({"n": node(100, 40, partition="gpu")}, {"login": {"wall_kwh": 10}},
                                [row("a1", 50), row("b1", 5), row("root", 5, maintenance=True)])}  # fmt: skip
        model = el.report(days, self.cfg())
        labs = {r["lab"]: r for r in model["labs"]}
        pool = 40 + 10 + 5
        self.assertAlmostEqual(model["pool"]["total_kwh"], pool)
        self.assertEqual(model["pool"]["maintenance_kwh"], 5)
        self.assertEqual(model["pool"]["idle_by_partition_kwh"], {"gpu": 40})
        self.assertAlmostEqual(labs["A"]["common_kwh"], pool / 2)
        self.assertAlmostEqual(labs["B"]["common_kwh"], pool / 2)
        self.assertAlmostEqual(sum(r["total_kwh"] for r in model["labs"]), model["measured_total_kwh"])
        self.assertAlmostEqual(labs["A"]["direct_kwh"], 50)
        self.assertAlmostEqual(sum(r["percent"] for r in model["labs"]), 100)

    def test_a_run_on_a_node_not_measured_is_charged_its_rating(self):
        blind = {**row("a1", 0.0, rated=4.0), "allocated_complete": False}
        model = el.report({self.D1: ledger(jobs=[blind, row("b1", 6.0)])}, config())
        self.assertEqual({r["lab"]: r["direct_kwh"] for r in model["labs"]}, {"A": 4.0, "B": 6.0})
        self.assertEqual(model["charged_by_rating_kwh"], 4.0)

    def test_only_the_minutes_not_measured_are_charged_by_the_rating(self):
        """Six minutes without a sample had a lab pay the ratings of the whole day, three
        times what its idle nodes had drawn in the rest of it."""
        runs = [run(1, 0, 10, ["c1"], 100, user="a1"), run(2, 0, 4, ["c1"], 0, user="b1")]
        wall = {"c1": [100.0] * 4 + [None] * 3 + [100.0] * 3}
        led = day(runs, wall, compute_nodes=["c1"])
        led.update(groups={"a1": "A", "b1": "B"}, labs_active=["A", "B"])
        model = el.report({self.D1: led}, config())
        direct = {r["lab"]: r["direct_kwh"] for r in model["labs"]}
        self.assertAlmostEqual(direct["A"], kwh(100, 7) + kwh(400, 3), places=5)
        self.assertAlmostEqual(model["charged_by_rating_kwh"], kwh(400, 3), places=5)
        self.assertEqual(job(led, 2)["unmeasured_rated_kwh"], 0.0, "it had ended before the gap")
        self.assertEqual(model["charged_by_rating_days"], [self.D1.isoformat()])
        self.assertRegex(
            el.render_text(model), r"minutes nodes were not measured: \S+ kWh \(2026-\d\d-\d\d\)"
        )

    def test_a_node_that_draws_more_than_its_rating_is_charged_what_it_drew(self):
        """Its rating for the whole day was less than the measured minutes alone: with six minutes
        missing the lab paid too little."""
        led = day(
            [run(1, 0, 1440, ["c1"], 100, user="a1")],
            {"c1": [900.0] * 1000 + [None] * 6 + [900.0] * 434},
            compute_nodes=["c1"],
            minutes=1440,
        )
        led.update(groups={"a1": "A"}, labs_active=["A"])
        [lab] = el.report({self.D1: led}, config())["labs"]
        self.assertAlmostEqual(lab["direct_kwh"], kwh(900, 1434) + kwh(400, 6), places=4)
        self.assertGreater(lab["direct_kwh"], kwh(400, 1440), "the rating of the whole day")

    def test_a_day_not_measured_at_all_is_the_rating_alone(self):
        led = day(
            [run(1, 0, 1440, ["c1"], 100, user="a1")],
            {"c1": [None] * 1440},
            compute_nodes=["c1"],
            minutes=1440,
        )
        led.update(groups={"a1": "A"}, labs_active=["A"])
        new = el.report({self.D1: led}, config())
        self.assertAlmostEqual(new["labs"][0]["direct_kwh"], kwh(400, 1440), places=4)
        self.assertAlmostEqual(new["charged_by_rating_kwh"], kwh(400, 1440), places=4)
        for row_ in led["jobs"]:  # as the days from before the minutes were kept apart have it
            del row_["unmeasured_rated_kwh"]
        old = el.report({self.D1: led}, config())
        self.assertEqual(old, new, "the same bill of the day either way")

    def test_the_excluded_logins_runs_are_the_pools(self):
        model = el.report({self.D1: ledger(jobs=[row("a1", 4.0), row("b1", 6.0)])}, config(), {"b1"})
        self.assertEqual(model["pool"]["maintenance_kwh"], 6.0)
        self.assertEqual({r["lab"]: r["total_kwh"] for r in model["labs"]}, {"A": 7.0, "B": 3.0})

    def test_a_day_is_incomplete_only_where_wall_power_is_missing(self):
        """With a GPU job some minutes of each day name no holder: the month's incomplete
        days were all of them."""
        old = {**ledger(), "complete": False, "incomplete": ["g1: gpu holders 4 min", "g2: gpus 9 min"]}
        both = {**ledger(), "complete": False, "incomplete": ["g1: gpu holders 4 min", "g1: wall 7 min"]}
        new = {**ledger(), "measured_incomplete": ["g1: gpu holders 3 min (3 at a run's start)"]}
        model = el.report({self.D1: old, self.D2: both, self.D2 + datetime.timedelta(days=1): new}, config())
        self.assertEqual(list(model["incomplete_days"].values()), [["g1: wall 7 min"]])
        self.assertEqual([len(why) for why in model["measured_incomplete_days"].values()], [2, 1, 1])
        text = el.render_text(model)
        self.assertLess(text.index("g1: wall 7 min"), text.index("measured figure alone"))

    def test_a_lab_active_part_of_the_period_shares_by_its_days(self):
        days = {self.D1: ledger({"n": node(30, 30)}, labs=("A", "B", "C")),
                self.D2: ledger({"n": node(30, 30)}, labs=("A", "B"))}  # fmt: skip
        labs = {r["lab"]: r for r in el.report(days, self.cfg())["labs"]}
        self.assertAlmostEqual(labs["C"]["common_kwh"], 10)
        self.assertAlmostEqual(labs["A"]["common_kwh"], 10 + 15)
        self.assertEqual((labs["A"]["days_active"], labs["C"]["days_active"]), (2, 1))

    def test_the_pool_split_among_the_labs_that_ran_a_job(self):
        days = {self.D1: ledger({"n": node(30, 30)}, jobs=[row("a1", 45), row("x", 1)], labs=("A", "B", "C")),
                self.D2: ledger({"n": node(30, 30)}, jobs=[row("b1", 0.1), row("c1", 9, maintenance=True)],
                                labs=("A", "B", "C"))}  # fmt: skip
        model = el.report(days, self.cfg(pool_split="users"))
        common = {r["lab"]: r["common_kwh"] for r in model["labs"]}
        self.assertEqual(common, {"A": 34.5, "B": 34.5, "C": 0.0, el.UNASSIGNED: 0.0})
        self.assertIn("split users equally among the labs that ran a job", el.render_text(model))
        model = el.report({self.D1: ledger({"n": node(10, 10)})}, self.cfg(pool_split="users"))
        self.assertEqual(model["pool"]["unshared_kwh"], 10)

    def test_the_pool_split_by_direct_energy(self):
        days = {self.D1: ledger({"n": node(100, 40)}, jobs=[row("a1", 45), row("b1", 15)])}
        labs = {r["lab"]: r for r in el.report(days, self.cfg(pool_split="direct"))["labs"]}
        self.assertAlmostEqual(labs["A"]["common_kwh"], 30)
        self.assertAlmostEqual(labs["B"]["common_kwh"], 10)

    def test_without_groups_the_lab_is_the_slurm_account_and_unknown_people_are_unassigned(self):
        days = {self.D1: ledger({"n": node(10, 0)}, jobs=[row("x", 10, account="acct9")], labs=(), groups={})}
        self.assertEqual(el.report(days, config())["labs"][0]["lab"], "acct9")
        days = {self.D1: ledger({"n": node(10, 0)}, jobs=[row("x", 10, account="acct9")], labs=())}
        self.assertEqual(el.report(days, config())["labs"][0]["lab"], el.UNASSIGNED)

    def test_a_day_no_lab_is_active_keeps_its_pool_unshared(self):
        model = el.report({self.D1: ledger({"n": node(10, 10)}, labs=())}, self.cfg())
        self.assertEqual(model["pool"]["unshared_kwh"], 10)

    def test_the_other_figures_are_shown_with_their_own_shares(self):
        days = {
            self.D1: ledger(
                {"n": node(100, 0)}, jobs=[row("a1", 50, measured=80, rated=10), row("b1", 50, 20, 30)]
            )
        }
        labs = {r["lab"]: r for r in el.report(days, self.cfg())["labs"]}
        self.assertAlmostEqual(labs["A"]["measured_percent"], 80)
        self.assertAlmostEqual(labs["A"]["rated_percent"], 25)
        text = el.render_text(el.report(days, self.cfg(bill_figure="allocated")))
        self.assertIn("The bill would use the allocated figure.", text)


class Labs(unittest.TestCase):
    def test_a_lab_is_active_while_a_member_has_not_ended(self):
        members = {"a1": {"group": "A", "ends": "2026-12-10"}, "b1": {"group": "B", "ends": ""}}
        self.assertEqual(el.labs_active(members, datetime.date(2026, 12, 10)), ["A", "B"])
        self.assertEqual(el.labs_active(members, datetime.date(2026, 12, 11)), ["B"])


class Files(unittest.TestCase):
    def test_a_rerun_replaces_the_day_and_keeps_the_labs_it_first_saw(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = config(dir=d, members={"a1": {"group": "A", "ends": ""}}, compute_nodes=["c1"])
            when = datetime.date(2001, 9, 9)
            start, end = el.day_bounds(when)

            class Api:
                def get(self, path, **params):
                    values = [[t, "400"] for t in range(start + 60, end + 1, 60)]
                    is_wall = params["query"] == el.WALL
                    result = [{"metric": {"host": "c1"}, "values": values}] if is_wall else []
                    return {"status": "success", "data": {"result": result}}

            def slurm_run(*argv):
                if argv[0] == "sacct":
                    return json.dumps({"jobs": [{"cluster": "c", "job_id": 1, "user": "a1", "account": "x",
                                                 "partition": "p", "nodes": "c1", "reservation": {"name": ""}, "qos": "normal",
                                                 "time": {"start": start, "end": start + 3600},
                                                 "tres": {"allocated": [{"type": "cpu", "name": "", "count": 100}]}}]})  # fmt: skip
                return reply([]) if "jobs" in argv else partitions_reply(partition("p", "c1"))

            found = accounting.Maintenance()
            first = el.make_day(cfg, when, Api(), slurm_run, found, now=end + 10)
            self.assertEqual(first["labs_active"], ["A"])
            again = el.make_day({**cfg, "members": {}}, when, Api(), slurm_run, found, now=end + 20)
            self.assertEqual((again["labs_active"], again["groups"]), (["A"], {"a1": "A"}))
            self.assertEqual(again["jobs"], first["jobs"])
            self.assertAlmostEqual(again["jobs"][0]["allocated_kwh"], kwh(400, 60), places=5)
            self.assertEqual(el.period_days(cfg, when, when)[when]["computed"], end + 20)
            with tempfile.TemporaryDirectory() as prom:
                el.publish({**cfg, "textfile_dir": prom, "metrics_file": f"{prom}/kept.prom"}, when)
                text = Path(prom, "energy-ledger.prom").read_text()
            self.assertIn(f"energy_ledger_last_success_timestamp_seconds{{}} {end + 20}", text)
            with self.assertRaises(el.Incomplete):
                el.period_days(cfg, when, when + datetime.timedelta(days=1))
            with self.assertRaises(ValueError):
                el.make_day(cfg, when, Api(), slurm_run, found, now=end - 1)

    def test_a_day_that_fails_keeps_none_of_the_others_back(self):
        """The oldest missing day was tried first and ended the run: while it failed,
        yesterday was not computed either, and a missing day refuses the bill."""
        today, asked = datetime.date(2026, 12, 20), []

        class Today(datetime.date):
            @classmethod
            def today(cls):
                return cls(2026, 12, 20)

        def make(cfg, day):
            asked.append(day.day)
            if day.day == 17:
                raise RuntimeError("Prometheus range query failed")
            return {"jobs": [], "complete": True}

        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "c.json")
            path.write_text(json.dumps(config(dir=d, textfile_dir=d, metrics_file=f"{d}/kept.prom")))
            for args, days in (([], [16, 17, 18, 19]), (["--from", "2026-12-17", "--to", "2026-12-18"], [17, 18]),
                               (["--date", "2026-12-18"], [18])):  # fmt: skip
                asked.clear()
                said, out = io.StringIO(), io.StringIO()
                with (
                    mock.patch.object(el, "make_day", make), mock.patch.object(el.datetime, "date", Today),
                    contextlib.redirect_stderr(said), contextlib.redirect_stdout(out),
                ):  # fmt: skip
                    status = el.main(["day", str(path), *args])
                self.assertEqual((asked, status), (days, int(17 in days)))
                self.assertEqual("2026-12-17 is not computed: Prometheus" in said.getvalue(), 17 in days)
                self.assertTrue(Path(d, "energy-ledger.prom").exists(), today)

    def test_a_partition_gone_since_is_not_named(self):
        with mock.patch.object(el.order, "site_pools", return_value=("cpu", "gpu")):
            self.assertEqual([el.pools_now(x) for x in ("cpu+old", "gpu", "old")], ["cpu", "gpu", "earlier"])
        with mock.patch.object(el.order, "site_pools", return_value=()):
            self.assertEqual(el.pools_now("old"), "old", "site facts that name no partition")

    def test_a_month_without_its_report_fails_the_run(self):
        """The month's report is tried on the 1st alone: with a day missing it was not
        written, and the run ended well."""

        class First(datetime.date):
            @classmethod
            def today(cls):
                return cls(2027, 1, 1)

        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "c.json")
            path.write_text(json.dumps(config(dir=d, textfile_dir=d, metrics_file=f"{d}/kept.prom")))
            days = Path(d, "days")
            days.mkdir()
            empty = {"nodes": {}, "shared": {}, "jobs": [], "incomplete": [], "complete": True}
            for began, status in ((5, 0), (1, 1)):  # begun within the month there is none to have
                for n in range(began, 32):
                    if n != 10:
                        Path(days, f"2026-12-{n:02}.json").write_text(json.dumps(empty))
                said = io.StringIO()
                with (
                    mock.patch.object(el, "make_day", lambda cfg, day: empty), mock.patch.object(el.datetime, "date", First),
                    contextlib.redirect_stderr(said), contextlib.redirect_stdout(io.StringIO()),
                ):  # fmt: skip
                    self.assertEqual(el.main(["day", str(path)]), status, began)
                self.assertIn("no report of 2026-12: the ledger has no 2026-12-", said.getvalue())

    def test_a_mistake_of_the_roster_is_put_right_without_computing_again(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = config(dir=d, textfile_dir=d, metrics_file=f"{d}/kept.prom",
                         members={"a1": {"group": "B", "ends": ""}, "new": {"group": "C", "ends": "2026-12-01"}})  # fmt: skip
            path, days = Path(d, "c.json"), Path(d, "days")
            path.write_text(json.dumps(cfg))
            days.mkdir()
            led = {
                **ledger(jobs=[row("a1", 4.0), row("gone", 1.0)], groups={"a1": "A", "gone": "A"}),
                "end": 1,
                "computed": 5,
            }
            days.joinpath("2026-12-15.json").write_text(json.dumps(led))
            words = ["day", str(path), "--from", "2026-12-15", "--to", "2026-12-16", "--labs-of-now"]
            said, out = io.StringIO(), io.StringIO()
            with contextlib.redirect_stderr(said), contextlib.redirect_stdout(out):
                self.assertEqual(el.main(words), 1)
            self.assertEqual(out.getvalue(), "2026-12-15: 2 people under another lab than before\n")
            self.assertIn("2026-12-16 is not relabelled: the ledger does not have it", said.getvalue())
            now = el.read_day(cfg, datetime.date(2026, 12, 15))
            self.assertEqual(
                (now["groups"], now["labs_active"]), ({"a1": "B", "gone": "A", "new": "C"}, ["B"])
            )
            self.assertEqual((now["jobs"], now["computed"]), (led["jobs"], 5))
            with contextlib.redirect_stderr(said), self.assertRaises(SystemExit):
                el.main(["day", str(path), "--labs-of-now"])

    def test_a_run_the_controller_does_not_know_is_said_and_still_charged(self):
        """A run whose end never reached accounting was charged each day without a word."""
        when, a_day = datetime.date(2001, 9, 9), 86400
        start, end = el.day_bounds(when)

        def sacct(job_id, user, since, until, nodes="c1"):
            return {"cluster": "c", "job_id": job_id, "user": user, "account": "x", "partition": "p", "nodes": nodes,
                    "reservation": {"name": ""}, "qos": "normal", "time": {"start": since, "end": until},
                    "tres": {"allocated": [{"type": "cpu", "name": "", "count": 50}]}}  # fmt: skip

        class Api:
            def get(self, path, **params):
                values = (
                    [[t, "400"] for t in range(start + 60, end + 1, 60)] if params["query"] == el.WALL else []
                )
                result = [{"metric": {"host": "c1"}, "values": values}] if values else []
                return {"status": "success", "data": {"result": result}}

        def slurm_run(*argv):
            if argv[0] == "sacct":
                return json.dumps({"jobs": [sacct(1, "a1", start - a_day, 0), sacct(2, "b1", start + a_day // 2, 0),
                                            sacct(3, "b1", start, start + 60), sacct(4, "b1", start, 0, "elsewhere")]})  # fmt: skip
            return reply([record(2, "RUNNING")]) if "jobs" in argv else partitions_reply(partition("p", "c1"))

        with tempfile.TemporaryDirectory() as d:
            cfg = config(dir=d, compute_nodes=["c1"], members={"a1": {"group": "A"}, "b1": {"group": "B"}},
                         textfile_dir=d, metrics_file=f"{d}/kept.prom")  # fmt: skip
            led = el.make_day(cfg, when, Api(), slurm_run, accounting.Maintenance(), now=end + 10)
            self.assertEqual(led["unknown_runs"], [{"job_id": "1", "start": start - a_day, "seconds": a_day}])
            model = el.report({when: led}, cfg)
            self.assertEqual({k: model["unknown_runs"][k] for k in ("count", "hours", "job_ids")},
                             {"count": 1, "hours": 24.0, "job_ids": ["1"]})  # fmt: skip
            charged = {r["lab"]: r["direct_kwh"] for r in model["labs"]}["A"]
            self.assertEqual(model["unknown_runs"]["kwh"], charged)
            self.assertGreater(charged, 0)
            self.assertIn("does not know: 1, 24.0 h, ", el.render_text(model))
            el.publish(cfg, when + datetime.timedelta(days=1))
            text = Path(d, "energy-ledger.prom").read_text()
            self.assertIn("energy_ledger_unknown_runs{} 1\n", text)
            self.assertIn("energy_ledger_unknown_run_hours{} 48", text)

    def test_a_day_prometheus_no_longer_holds_is_not_written_over(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = config(dir=d, compute_nodes=["c1"])
            when = datetime.date(2001, 9, 9)
            start, end = el.day_bounds(when)
            kept = [t for t in range(start + 60, end + 1, 60)]

            class Api:
                def get(self, path, **params):
                    values = [[t, "400"] for t in kept] if params["query"] == el.WALL else []
                    result = [{"metric": {"host": "c1"}, "values": values}] if values else []
                    return {"status": "success", "data": {"result": result}}

            def slurm_run(*argv):
                if argv[0] == "sacct":
                    return json.dumps({"jobs": []})
                return reply([]) if "jobs" in argv else partitions_reply(partition("p", "c1"))

            def made():
                return el.make_day(cfg, when, Api(), slurm_run, accounting.Maintenance(), now=end + 10)

            first = made()
            self.assertEqual(made()["nodes"], first["nodes"])
            del kept[:]
            with self.assertRaisesRegex(RuntimeError, "holds 1440 minutes of wall power less"):
                made()
            self.assertEqual(el.read_day(cfg, when)["nodes"], first["nodes"])
            cfg["compute_nodes"] = ["c1", "c2"]  # a node the day did not know is no loss
            kept += range(start + 60, end + 1, 60)
            self.assertEqual(made()["nodes"]["c2"]["wall_missing_minutes"], 1440)

    def test_a_day_that_is_damaged_is_not_computed_over_and_keeps_no_other_back(self):
        """It counted as none: computed again, its labs and each person's were those of today."""
        with tempfile.TemporaryDirectory() as d:
            cfg = config(dir=d, compute_nodes=["c1"])
            when, other = datetime.date(2001, 9, 9), datetime.date(2001, 9, 10)
            path = Path(d, "days", f"{when}.json")
            path.parent.mkdir()
            path.write_text('{"labs_active": ["A"], "gro')
            said = io.StringIO()
            with contextlib.redirect_stderr(said), mock.patch.object(el, "Prometheus", side_effect=RuntimeError("asked")):  # fmt: skip
                self.assertEqual([el.lacks(cfg, when), el.lacks(cfg, other)], [True, True])
                self.assertEqual(el.make_days(cfg, [when, other]), [when, other])
            first, second = said.getvalue().splitlines()
            self.assertIn(f"{when} is not computed: ", first)
            self.assertIn(f"mv {path} {path}.bad", first)
            self.assertEqual(second, f"energy-ledger: {other} is not computed: asked")
            self.assertEqual([p.read_text() for p in path.parent.iterdir()], ['{"labs_active": ["A"], "gro'])
            with self.assertRaises(OSError):  # nor is a month reported, or billed, without it
                el.period_days(cfg, when, when)

    def test_what_was_asked_wrongly_is_said_in_a_line(self):
        """A config's mistake and a month that is none ended in a traceback, days the wrong
        way round in nothing at all."""
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "c.json")
            path.write_text(json.dumps(config(dir=d, pool_split="lottery")))
            good = Path(d, "good.json")
            good.write_text(json.dumps(config(dir=d)))
            for args, why in ((["publish", str(path)], "energy-ledger: .*pool_split"), (["publish", f"{d}/none"], "energy-ledger: .*none"),
                              (["report", str(good), "--month", "2026-13"], "argument --month: invalid"),
                              (["report", str(good), "--from", "2026-12-02", "--to", "2026-12-01"], "begin on 2026-12-02 and end on 2026-12-01"),
                              (["day", str(good), "--from", "2026-12-02", "--to", "2026-12-01"], "is after --to")):  # fmt: skip
                said = io.StringIO()
                with contextlib.redirect_stderr(said):
                    try:
                        status = el.main(args)
                    except SystemExit as e:
                        status = e.code
                self.assertEqual(status, 2, args)
                self.assertRegex(said.getvalue(), why)
                self.assertNotIn("Traceback", said.getvalue())

    def test_the_config_is_checked(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "c.json")
            path.write_text(json.dumps(config(pool_split="lottery")))
            with self.assertRaisesRegex(ConfigError, "pool_split"):
                el.load_config(path)
            path.write_text(json.dumps(config(ratings={"c1": {"gpu_watts": 1}})))
            with self.assertRaisesRegex(ConfigError, "ratings.c1"):
                el.load_config(path)
            path.write_text(json.dumps(config()))
            self.assertEqual(el.load_config(path)["pool_split"], "equal")


if __name__ == "__main__":
    unittest.main()
