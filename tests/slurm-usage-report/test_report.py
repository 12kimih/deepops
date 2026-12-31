"""Unit tests for the Slurm usage report, cluster_tools.usage_report (no cluster needed)."""

import inspect
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROLES = Path(__file__).resolve().parents[2] / "roles"
sys.path.insert(0, str(ROLES / "cluster_tools_lib/files"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests/lib"))
from cluster_tools import cards, rich, slack, slurm  # noqa: E402
from cluster_tools import usage_report as report  # noqa: E402
from fake_slack import FakeDM, stopped_at  # noqa: E402
from slurm_reply import Controller, holding, job_reply, record  # noqa: E402
from tool_config import REPORT  # noqa: E402

NOW = 1_800_000_000


def unset():
    return {"set": False, "infinite": False, "number": 0}


def value(n):
    return {"set": True, "infinite": False, "number": n}


def job(jid, user, state="RUNNING", nodes="", gres=(), name="train", **extra):
    """One entry of `scontrol -d --json show job`, as Slurm 25.11 prints it."""
    return {
        "job_id": jid,
        "name": name,
        "user_name": user,
        "partition": "a10",
        "qos": "normal",
        "job_state": [state],
        "nodes": nodes,
        "gres_detail": list(gres),
        "start_time": value(NOW - 3 * 3600),
        "submit_time": value(NOW - 7200),
        "array_job_id": value(0),
        "array_task_id": unset(),
        "state_reason": "None",
        "tres_req_str": "cpu=4,mem=16G,node=1",
        **extra,
    }


def node(name, gres, state=("IDLE",), reason="", user="", changed=0):
    return {
        "name": name,
        "gres": gres,
        "state": list(state),
        "reason": reason,
        "reason_set_by_user": user,
        "reason_changed_at": value(changed) if changed else unset(),
    }


def setUpModule():
    """No order read from the host's rules file: each QoS by the word its name starts with."""
    patch = mock.patch.object(report.order, "_rules", lambda path: {})
    patch.start()
    unittest.addModuleCleanup(patch.stop)


class ParseTests(unittest.TestCase):
    def test_typed_typeless_array_and_multinode_jobs(self):
        data = {
            "jobs": [
                job(1, "alice", nodes="gpu1", gres=["gpu:a10:2(IDX:0-1)"]),
                job(
                    2,
                    "bob",
                    nodes="gpu3",
                    gres=["gpu:3(IDX:0,2-3)"],
                    array_job_id=value(10),
                    array_task_id=value(7),
                ),
                job(3, "carol", nodes="gpu[1-2]", gres=["gpu:a10:1(IDX:5)", "gpu:a10:1(IDX:6)"]),
                job(
                    5,
                    "erin",
                    nodes="gpu4",
                    gres=["gpu:a10:1(IDX:0)"],
                    array_job_id=value(20),
                    array_task_id=value(0),
                ),
                job(4, "dave", state="PENDING"),
            ]
        }
        running, _ = report.parse_jobs(data, NOW)
        jobs = {j["id"]: j for j in running}
        self.assertEqual(sorted(jobs), ["1", "2", "3", "5"])
        self.assertEqual(jobs["1"]["gpus"], [("gpu1", 0), ("gpu1", 1)])
        self.assertEqual(jobs["1"]["gpu_type"], "a10")
        self.assertEqual(jobs["2"]["gpus"], [("gpu3", 0), ("gpu3", 2), ("gpu3", 3)])
        self.assertEqual(jobs["2"]["gpu_type"], "")  # untyped: its count is not a type
        self.assertEqual(jobs["2"]["label"], "10_7")
        self.assertEqual(jobs["5"]["label"], "20_0")
        self.assertEqual(jobs["1"]["label"], "1")
        self.assertEqual(jobs["3"]["gpus"], [("gpu1", 5), ("gpu2", 6)])
        self.assertEqual(jobs["1"]["runtime"], 3 * 3600)

    def test_job_name_cannot_pose_as_other_fields(self):
        hostile = "x UserId=alice(1) QOS=high Nodes=gpu9 CPU_IDs=0 Mem=1 GRES=gpu:a10:8(IDX:0-7)"
        running, _ = report.parse_jobs(
            {"jobs": [job(7, "mallory", nodes="gpu1", gres=["gpu:a10:1(IDX:3)"], name=hostile)]}, NOW
        )
        self.assertEqual(running[0]["user"], "mallory")
        self.assertEqual(running[0]["qos"], "normal")
        self.assertEqual(running[0]["gpus"], [("gpu1", 3)])

    def test_mismatched_gres_detail_attributes_nothing(self):
        running, _ = report.parse_jobs(
            {"jobs": [job(8, "u", nodes="gpu[1-2]", gres=["gpu:a10:1(IDX:0)"])]}, NOW
        )
        self.assertEqual(running[0]["gpus"], [])

    def test_pending_counts_total_requested_gpus(self):
        data = {
            "jobs": [
                job(
                    11,
                    "alice",
                    state="PENDING",
                    state_reason="Priority",
                    tres_req_str="cpu=8,node=2,billing=8,gres/gpu=8,gres/gpu:a10=8",
                ),
                job(12, "alice", state="PENDING", state_reason="Resources", submit_time=value(NOW - 600)),
            ]
        }
        _, pending = report.parse_jobs(data, NOW)
        self.assertEqual((pending["alice"]["jobs"], pending["alice"]["gpus"]), (2, 8))
        self.assertEqual(pending["alice"]["wait"], 7200)
        self.assertEqual(pending["alice"]["reasons"], report.Counter({"Priority": 1, "Resources": 1}))

    def test_a_pending_array_record_counts_every_task(self):
        record = job(13, "bob", state="PENDING", state_reason="Priority", tres_req_str="cpu=1,node=1,gres/gpu=2",
                     array_job_id=value(13), array_task_string="0-9:2%1")  # fmt: skip
        _, pending = report.parse_jobs({"jobs": [record]}, NOW)
        self.assertEqual((pending["bob"]["jobs"], pending["bob"]["gpus"]), (5, 10))
        self.assertEqual(pending["bob"]["reasons"], report.Counter({"Priority": 5}))

    def test_nodes_and_unavailable_states(self):
        data = {
            "nodes": [
                node("gpu1", "gpu:a10:8(S:0-1)"),
                node("gpu2", "gpu:a30:7(S:0-1)", ("IDLE", "DRAIN"), "maint", "root", NOW),
                node("gpu3", "gpu:a30:8(S:0-1)", ("MIXED", "DRAIN"), "fan", "root", NOW),
                node("gpu4", "gpu:a10:4(S:0-1)", ("DOWN", "NOT_RESPONDING"), "Not responding", "slurm", NOW),
                node("cpu1", ""),
            ]
        }
        gpus, unavailable = report.parse_nodes(data)
        self.assertEqual(gpus, {"gpu1": 8, "gpu2": 7, "gpu3": 8, "gpu4": 4, "cpu1": 0})
        self.assertEqual(
            [(n, s, u, r) for n, s, _, u, r in unavailable],
            [
                ("gpu2", "drained", "root", "maint"),
                ("gpu3", "draining", "root", "fan"),
                ("gpu4", "down", "slurm", "Not responding"),
            ],
        )
        self.assertEqual(unavailable[0][2], report.datetime.fromtimestamp(NOW).isoformat(timespec="seconds"))

    def test_span(self):
        # one Korean form for every message, never squeue's clock-like one
        from cluster_tools.render import span

        self.assertEqual(span(93784), "1일 2시간")
        self.assertEqual(span(306.9), "5분")
        self.assertEqual(span(5 * 3600 + 12 * 60), "5시간 12분")
        self.assertEqual(span(5 * 3600), "5시간")
        self.assertEqual(span(30), "0분")


class IdleTests(unittest.TestCase):
    def job(self, jid, runtime, gpus):
        return {
            "id": jid,
            "label": jid,
            "user": "u",
            "running": True,
            "runtime": runtime,
            "gpus": gpus,
            "gpu_type": "a10",
            "qos": "normal",
            "partition": "p",
        }

    def test_one_idle_gpu_for_the_full_window_makes_the_job_idle(self):
        """Any GPU of the job, whatever its others do; one without data (or faulty,
        collect_gpus) is judged neither way."""
        gpu = {
            "util_max": {("n", 0): 0, ("n", 1): 0, ("n", 2): 50},
            "util": {("n", 0): 0, ("n", 1): 0, ("n", 2): 40},
            "mem_gib": {},
        }
        jobs = [
            self.job("all-idle", 7200, [("n", 0), ("n", 1)]),
            self.job("too-young", 60, [("n", 0)]),
            self.job("no-data", 7200, [("n", 0), ("n", 9)]),
            self.job("partly", 7200, [("n", 0), ("n", 2)]),
            dict(self.job("suspended", 7200, [("n", 0)]), running=False),
        ]
        idle = report.analyze(jobs, gpu, window=7200, threshold=0)
        self.assertEqual([j["id"] for j in idle], ["all-idle", "no-data", "partly"])
        self.assertEqual(jobs[2]["idle_on"], [("n", 0)], "the GPU nobody measured is not idle")
        self.assertEqual(jobs[3]["idle_on"], [("n", 0)])
        self.assertEqual(jobs[3]["util_peak"], 0, "the idle GPU's, not the busy one's")
        busy = [self.job("busy", 7200, [("n", 2)]), self.job("unknown", 7200, [("n", 9)])]
        self.assertEqual(report.analyze(busy, gpu, window=7200, threshold=0), [])

    def test_a_job_that_was_suspended_is_judged_from_when_it_went_on(self):
        """Its GPUs sat at 0% for the hours it was suspended: by its runtime it was due its
        cancel in the first run after it was resumed."""
        window = 7200
        gpu = {"util_max": {("n", 0): 0}, "util": {}, "mem_gib": {}}
        for resumed, idle, held in ((NOW - 60, [], {}), (NOW - 7199, [], {}), (NOW - 8000, ["9"], {"9": 8000}),
                                    (0, ["9"], {"9": 10800}), (None, ["9"], {"9": 10800})):  # fmt: skip
            with self.subTest(resumed=resumed):
                record = job(9, "u", nodes="n", gres=["gpu:a10:1(IDX:0)"])
                if resumed is not None:
                    record["suspend_time"] = value(resumed)
                jobs, _ = report.parse_jobs({"jobs": [record]}, NOW)
                self.assertEqual(jobs[0]["runtime"], 3 * 3600, "what a message shows stays")
                found = report.analyze(jobs, gpu, window, 0)
                self.assertEqual([j["id"] for j in found], idle)
                minutes = [{"metric": {"host": "n", "device": "nvidia0"}, "value": [0, "180"]}]
                prom = mock.Mock(query=lambda expr: minutes if "count_over_time(" in expr else [])
                self.assertEqual(report.idle_for(found, prom, window, 0, 10800), held)

    def test_idle_since_is_kept_and_forgotten_when_no_longer_idle(self):
        state, j = {}, self.job("1", 7200, [("n", 0)])
        report.track_idle([j], state, now=10000, window=7200)
        self.assertEqual(state["1"], {"since": 2800, "seen": 10000})
        self.assertIs(j["state"], state["1"])
        report.track_idle([j], state, now=16000, window=7200)
        self.assertEqual(state["1"]["since"], 2800, "the first time it turned idle stays")
        report.track_idle([], state, now=19600, window=7200)
        self.assertEqual(state["1"]["since"], 2800, "one run that missed it (a scrape gap) resets nothing")
        report.track_idle([], state, now=30000, window=7200)
        self.assertEqual(state, {}, "a window after it was last seen idle")

    def test_the_clock_starts_at_the_last_busy_minute(self):
        """2026-12-13: it started a window before the first hourly run that saw the job
        idle, so "6 hours" was 6 to 7. At most the reach back, never before the job's
        start, and no further than the window where a GPU's earlier data is missing."""
        window, reach = 7200, 10800
        minutes = {0: 180, 1: 180, 2: 100, 3: 180}
        busy = {0: 9000, 1: 7900, 2: 9000}  # GPU 3: no busy minute in the reach

        def query(expr):
            values = minutes if "count_over_time(" in expr else busy
            return [{"metric": {"host": "n", "gpu": str(i), "device": f"nvidia{i}"}, "value": [0, str(v)]}
                    for i, v in values.items()]  # fmt: skip

        jobs = [self.job("one", 90000, [("n", 0)]), self.job("two", 90000, [("n", 0), ("n", 1)]),
                self.job("gap", 90000, [("n", 0), ("n", 2)]), self.job("never", 90000, [("n", 3)]),
                self.job("young", 8000, [("n", 3)])]  # fmt: skip
        for j in jobs:
            j["idle_on"] = j["gpus"]
        jobs.append(dict(self.job("part", 90000, [("n", 0), ("n", 1)]), idle_on=[("n", 1)]))
        held = report.idle_for(jobs, mock.Mock(query=query), window, 0, reach)
        self.assertEqual(
            held,
            {"one": 9000, "two": 9000, "gap": 9000, "never": 10800, "young": 8000, "part": 7900},
            "the longest idle GPU's own clock; a busy GPU of the job has none",
        )
        state = {}
        report.track_idle(jobs, state, now=100000, window=window, held=held)
        self.assertEqual(state["one"]["since"], 91000)
        report.track_idle(jobs, state, now=103600, window=window, held=dict.fromkeys(held, window))
        self.assertEqual(state["one"]["since"], 91000, "a clock once started stays")

    def test_the_clock_looks_back_the_hour_between_two_runs_past_the_window(self):
        for mode in ("enforce", "report"):
            self.assertEqual(
                report.idle_reach({"idle_hours": 2, "idle_cancel": mode}), 3 * 3600, "whatever the cancel"
            )

    def test_a_record_no_run_saw_for_a_window_starts_afresh(self):
        # Runs failed for longer than the window: whether the job was busy meanwhile is
        # unknown, so its old since must not cancel it at once.
        state, j = {}, self.job("1", 7200, [("n", 0)])
        state["1"] = {"since": 0, "seen": 1000}
        report.track_idle([j], state, now=1000 + 7201, window=7200)
        self.assertEqual(state["1"], {"since": 1001, "seen": 8201})
        old = {"1": {"since": 0, "notified": 100}}  # a record from before "seen" existed
        report.track_idle([j], old, now=5000, window=7200)
        self.assertEqual(old["1"], {"since": -2200, "seen": 5000})

    def test_a_persons_jobs_are_one_group_in_the_order_every_list_has(self):
        a, b = self.job("a", 7200, [("n", 0)]), self.job("b", 7200, [("n", 1), ("n", 2)])
        c = dict(self.job("c", 7200, [("n", 3)]), user="v")
        a["order"], b["order"], c["order"] = (2,), (1,), (0,)
        self.assertEqual({u: [j["id"] for j in js] for u, js in report.by_owner([a, b, c]).items()},
                         {"u": ["b", "a"], "v": ["c"]})  # fmt: skip
        self.assertEqual(report.job_lines([a]), "- `a`: GPU 1장, 2시간째 실행 중")


class RenderTests(unittest.TestCase):
    def test_large_cluster_stays_within_slack_limits(self):
        jobs = []
        for u in range(40):
            for k in range(25):
                jobs.append(
                    {
                        "id": f"{u}{k}",
                        "label": f"{u}{k}",
                        "user": f"user{u}",
                        "runtime": 3600 * k,
                        "gpus": [(f"gpu{k}", 0)],
                        "gpu_type": "a10",
                        "qos": "normal",
                        "partition": "p",
                        "util": 50.0,
                        "mem_gib": 10.0,
                        "mem_known": 1,
                        "order": (),
                        "idle": False,
                        "idle_on": [],
                    }
                )
        data = {
            "jobs": jobs,
            "idle": [],
            "total_gpus": 1000,
            "reasons": [],
            "now": 0,
            # Every section over Slack's limit: pending users, drained nodes, jobs leaving their GPUs idle.
            "pending": {
                f"user{u}": {"jobs": 1, "gpus": 1, "reasons": report.Counter({"Priority": 1}), "wait": 60}
                for u in range(200)
            },
        }
        data["reasons"] = [
            (f"gpu{k}", "drain", "2026-01-01T00:00:00", "root", "maintenance window") for k in range(100)
        ]
        data["idle"] = jobs[:200]
        cfg = {"idle_util_threshold": 0, "idle_hours": 2, "dashboard_url": ""}
        text, summary = report.status_card(data, cfg)
        thread = report.hour_record(data, cfg)
        self.assertTrue(text)
        for blocks in [summary] + [b for _, b in thread]:
            self.assertLessEqual(len(blocks), 50)
            for b in blocks:
                self.assertLessEqual(len(rich.read([b])), 3000)
        self.assertLessEqual(
            len(rich.read(summary)), slack.MAX_PAGE, "the card is one message, whatever the size"
        )
        self.assertLessEqual(len(summary[0]["text"]["text"]), 150)
        # One noun for these jobs in the notification, the card and the thread.
        for shown in (text, rich.read(summary), rich.read(thread[0][1])):
            self.assertIn(report.IDLE_TITLE.lower(), shown.lower())
        self.assertIn(f"*{report.DOWN_TITLE}*", rich.read(summary))
        self.assertNotIn("<@", str(summary) + str(thread), "a record names, never mentions")
        # The time the card stands for, in its header (small print went unseen).
        when = report.datetime.fromtimestamp(data["now"])
        self.assertTrue(summary[0]["text"]["text"].endswith(f"{when:%Y-%m-%d %H:%M}"), summary[0])

    def test_every_status_message_shows_gpu_hours_alike(self):
        """The day message, the day's summary and the week each show the
        GPU-hours their window held by person (collect_hours: today so far, the day, the
        week), the same part, the same table, the first cards.TOP;
        never GPUs held now, nor a list of idle hours alone."""
        from cluster_tools import cards

        rows = [
            {"user": f"u{i}", "gpu_type": "t1", "qos": "low", "held": float(h), "idle": h / 4}
            for i, h in enumerate((300, 9.5, 120, 0.02, 40, 70, 12, 11, 10.5, 10.2, 10.1, 9, 8))
        ]
        part = rich.read(report.hours_part(rows))
        lines = part.strip("`\n").splitlines()
        self.assertEqual(lines[0], cards.TOP_TITLE)
        said = [line.split() for line in lines[2:]]
        self.assertEqual(said[0], ["User", "Total", "GPU", "low", "Idle"])
        self.assertEqual([r[:2] for r in said[1:]], [["u0", "300h"], ["u2", "120h"], ["u5", "70h"], ["u4", "40h"],
                                                    ["u6", "12h"], ["u7", "11h"], ["u8", "10h"], ["u9", "10h"],
                                                    ["u10", "10h"], ["u1", "9.5h"]], "u11 and u12 are past it")  # fmt: skip
        self.assertEqual({r[-1] for r in said[1:]}, {"25%"})
        self.assertEqual(len(said) - 1, cards.TOP)
        self.assertIn("No GPU jobs", rich.read(report.hours_part([rows[3]])), "0.0 hours is no row")

        def job(jid, user, gpus):
            return {"id": jid, "label": jid, "user": user, "runtime": 60, "gpus": [("g", i) for i in range(gpus)],
                    "gpu_type": "a10", "qos": "normal", "partition": "p", "util": 50.0, "mem_gib": 1.0,
                    "mem_known": 1, "idle": False, "idle_on": [], "order": ()}  # fmt: skip

        data = {"jobs": [job("1", "u0", 8)], "idle": [], "total_gpus": 64, "reasons": [], "now": 0, "pending": {},
                "hours": rows}  # fmt: skip
        cfg = {"idle_util_threshold": 0, "idle_hours": 2, "dashboard_url": ""}
        live = rich.read(report.status_card(data, cfg)[1])
        summary = rich.read(report.day_summary("2026-12-02", [report.day_sample(data)], hours=rows)[1])
        week = rich.read(report.render_week(rows, 5)[1])
        for shown in (live, summary, week):
            self.assertIn(part, shown)
            self.assertNotIn("GPU시간", shown)
            self.assertNotIn("GPU 할당 상위", shown)
            self.assertNotIn("사용자별)", shown, "no idle-hours list")
        self.assertNotIn(cards.TOP_TITLE, rich.read(report.day_summary("2026-12-02", [report.day_sample(data)])[1]),
                         "Prometheus silent: left out")  # fmt: skip

    def test_what_a_rule_ended_is_listed_under_a_title_true_of_jobs_and_processes(self):
        """2026-12-05: a login node's process the I/O rule ended stood in the hour's and
        the day's record under a title of jobs alone. The list holds both, so its one title
        (cards.TITLES) names both."""
        data = {"jobs": [], "idle": [], "total_gpus": 64, "reasons": [], "now": 0, "pending": {}}
        ended = [
            {"user": "alice", "label": "9001", "gpus": []},
            {"user": "bob", "label": "process rsync", "gpus": []},
        ]
        self.assertEqual(cards.TITLES["cancelled"], "Auto-cancelled jobs and processes")
        self.assertIn("2 auto-cancelled (alice, bob)", report.hour_line(data, ended))
        summary = rich.read(report.day_summary("2026-12-02", [report.day_sample(data, ended)])[1])
        self.assertIn("Auto-cancelled jobs and processes\n- alice: `9001`\n- bob: `process rsync`", summary)

    def test_a_days_window_is_its_midnights_or_now(self):
        start, end = report.day_window("2026-12-02")
        self.assertEqual(end - start, 86400)
        self.assertEqual(report.day_window("2026-12-02", start + 3600), (start, start + 3600))

    def test_hours_are_counted_over_the_window_at_its_end(self):
        asked = []

        class Prom:
            def query(self, expr, at=None):
                asked.append((expr, at))
                return [
                    {
                        "metric": {"user": "a", "gpu_type": "t", "qos": q},
                        "value": [0, v if "<=" not in expr else "15"],
                    }
                    for q, v in (("high", "60"), ("low", "30"))
                ]

        rows = report.collect_hours(Prom(), 5, 1000, 1000 + 90 * 60)
        asked = [(e, at) for e, at in asked if e != report.RENAMED]
        # count_over_time answers in minutes: the rows are hours.
        self.assertEqual(rows, [{"user": "a", "gpu_type": "t", "qos": "high", "held": 1.0, "idle": 0.25},
                                {"user": "a", "gpu_type": "t", "qos": "low", "held": 0.5, "idle": 0.25}])  # fmt: skip
        self.assertTrue(all("[90m:1m]" in e and at == 1000 + 90 * 60 for e, at in asked), asked)
        self.assertIn("<= 0.05", asked[1][0])
        # Each held GPU carries its job's QoS from Slurm's own series, earlier windows too.
        self.assertTrue(
            all(
                "group_left (qos)" in e and "by (user, gpu_type, qos, job_id, account, host, device)" in e
                for e, _ in asked
            ),
            asked,
        )
        self.assertEqual(report.per_person(rows), [{"user": "a", "held": 1.5, "idle": 0.5}])
        self.assertEqual(report.kinds(rows), [{"gpu_type": "t", "qos": "low", "held": 0.5, "idle": 0.25},
                                              {"gpu_type": "t", "qos": "high", "held": 1.0, "idle": 0.25}])  # fmt: skip

    def test_a_long_period_is_asked_for_day_by_day(self):
        """2026-12-31: a month in one query ran into Prometheus' bound on a query (503), a
        day before the first of a month: no monthly message would have been posted."""
        asked = []

        class Prom:
            def query(self, expr, at=None):
                if expr not in (report.RENAMED, report.CARD_TYPES) and "<=" not in expr:
                    asked.append((int(re.search(r"\[(\d+)m:1m\]", expr)[1]), at))
                    return [{"metric": {"user": "a", "gpu_type": "t", "qos": "high"}, "value": [0, "60"]}]
                return []

        start = 1000 * 86400
        rows = report.collect_hours(Prom(), 5, start, start + 31 * 86400 - 5400)
        self.assertEqual(asked, [(1440, start + n * 86400) for n in range(1, 31)]
                         + [(1350, start + 31 * 86400 - 5400)])  # fmt: skip
        self.assertEqual([r["held"] for r in rows], [31.0])
        self.assertEqual(list(report.day_windows(start, start + 86400)), [(start, start + 86400)])

    def test_the_hours_are_the_same_whatever_order_prometheus_answers_in(self):
        """Whole minutes summed, hours once: a sum of hours (minutes / 60) differs in its
        last bit by order, and a figure on a half (211.5) showed 211 or 212 by the run, so
        restyle drew an earlier message again at every run."""
        minutes = [37, 2, 4021, 4, 113, 1, 5, 7499, 11, 3]

        def prom(order):
            class Prom:
                def query(self, expr, at=None):
                    if expr in (report.RENAMED, report.CARD_TYPES):
                        return []
                    return [{"metric": {"user": "a", "gpu_type": "t", "qos": "low", "job_id": str(i), "account": "x"},
                             "value": [0, str(minutes[i])]} for i in order]  # fmt: skip

            return Prom()

        order = list(range(len(minutes)))
        held = {
            report.collect_hours(prom(o), 5, 0, 86400, qos_of=None)[0]["held"] for o in (order, order[::-1])
        }
        self.assertEqual(held, {sum(minutes) / 60})

    def test_a_name_since_retired_is_read_as_todays(self):
        """A GPU type the cluster renamed (its Prometheus publishes them) and the QoS the
        rules gave a GPU outside Slurm until 2026-12-21 count under today's names, one row."""

        class Prom:
            def query(self, expr, at=None):
                if expr == report.RENAMED:
                    return [{"metric": {"gpu_type": "old_t", "to": "t"}, "value": [0, "1"]}]
                return [
                    {"metric": {"user": "a", "gpu_type": t, "qos": q}, "value": [0, "60" if "<=" not in expr else "0"]}
                    for t, q in (("old_t", "high"), ("t", "high"), ("old_t", "(no job)"), ("t", report.OUTSIDE_SLURM))
                ]  # fmt: skip

        rows = report.collect_hours(Prom(), 5, 0, 3600, qos_of=None)
        self.assertEqual([(r["gpu_type"], r["qos"], r["held"]) for r in rows],
                         [("t", "high", 2.0), ("t", report.OUTSIDE_SLURM, 2.0)])  # fmt: skip

    def test_the_hours_of_a_renamed_qos_are_the_new_ones(self):
        """2026-12-31: with one `high` for every team, the messages of the day, the week and the
        month kept a column for the old name and one more for those the site had dropped. The
        runs the accounting knows by the old name count under the new one too."""

        class Prom:
            def query(self, expr, at=None):
                if expr == report.RENAMED:
                    return [{"metric": {"qos": "high_a", "to": "high"}, "value": [0, "1"]}]
                if expr == report.CARD_TYPES:
                    return []
                return [
                    {"metric": {"user": "a", "gpu_type": "t", "qos": q, "job_id": j, "account": "x"},
                     "value": [0, "60"]} for q, j in (("high_a", "1"), ("high", "2"), ("", "3"))
                ]  # fmt: skip

        runs = {("3", "a", "x"): [(0, 1800, "high_a"), (1800, 3600, "high")]}
        rows = report.collect_hours(Prom(), 5, 0, 3600, qos_of=lambda *_: runs)
        self.assertEqual([(r["gpu_type"], r["qos"], r["held"]) for r in rows], [("t", "high", 3.0)])

    def test_a_card_recorded_without_its_type_has_the_one_it_has_now(self):
        """2026-12-20: hosts whose gres.conf AutoDetect gave host_evidence no type recorded
        the GPUs used outside Slurm with gpu_type="": each has its card's type now, renamed
        as any; a card the evidence does not know keeps none."""

        class Prom:
            def query(self, expr, at=None):
                if expr == report.RENAMED:
                    return [{"metric": {"gpu_type": "old_t", "to": "t"}, "value": [0, "1"]}]
                if expr == report.CARD_TYPES:
                    return [
                        {"metric": {"host": "h", "device": "nvidia0", "gpu_type": "old_t"}, "value": [0, "1"]}
                    ]
                return [
                    {"metric": {"user": "a", "gpu_type": "", "qos": report.OUTSIDE_SLURM, "host": "h", "device": d},
                     "value": [0, "60" if "<=" not in expr else "0"]}
                    for d in ("nvidia0", "nvidia1")
                ]  # fmt: skip

        rows = report.collect_hours(Prom(), 5, 0, 3600, qos_of=None)
        self.assertEqual([(r["gpu_type"], r["held"]) for r in rows], [("", 1.0), ("t", 1.0)])

    def test_a_job_recorded_without_its_qos_takes_it_from_the_accounting(self):
        whole = (0, 3600)
        asked_windows = []

        class Prom:
            def query(self, expr, at=None):
                held = "<=" not in expr
                if 'job_id="6"' in expr:  # job 6 alone, over one of its runs
                    asked_windows.append(at)
                    minutes = 20 if at == 1200 else 30
                    return [{"metric": {"user": "a", "gpu_type": "t", "qos": "", "job_id": "6", "account": "x"},
                             "value": [0, str(minutes) if held else "0"]},
                            {"metric": {"user": "a", "gpu_type": "t", "qos": "high", "job_id": "6", "account": "x"},
                             "value": [0, "5" if held else "0"]}]  # fmt: skip
                return [
                    {"metric": {"user": "a", "gpu_type": "t", "qos": "", "job_id": "7", "account": "x"},
                     "value": [0, "60" if held else "0"]},
                    {"metric": {"user": "a", "gpu_type": "t", "qos": "", "job_id": "8", "account": "x"},
                     "value": [0, "30" if held else "0"]},
                    {"metric": {"user": "a", "gpu_type": "t", "qos": "high", "job_id": "9", "account": "x"},
                     "value": [0, "10" if held else "0"]},
                    {"metric": {"user": "a", "gpu_type": "t", "qos": "", "job_id": "6", "account": "x"},
                     "value": [0, "50" if held else "0"]},
                    {"metric": {"user": "a", "gpu_type": "t", "qos": "high", "job_id": "6", "account": "x"},
                     "value": [0, "5" if held else "0"]},
                ]  # fmt: skip

        asked = []

        def qos_of(jobs, start, end):
            asked.append((jobs, start, end))
            # Job 6 ran under low until 1200, then, requeued, under high.
            return {
                ("7", "a", "x"): ((0, 0, "high"),),
                ("6", "a", "x"): ((0, 1200, "low"), (1500, 0, "high")),
            }

        rows = report.collect_hours(Prom(), 5, *whole, qos_of=qos_of)
        self.assertEqual(asked, [({("7", "a", "x"), ("8", "a", "x"), ("6", "a", "x")}, *whole)])
        # Each run's minutes recorded without a QoS under that run's; those recorded with
        # one stand under their own, counted once.
        self.assertEqual(asked_windows, [1200, 1200, 3600, 3600])
        self.assertEqual(
            [(r["qos"], r["held"] * 60) for r in rows], [("high", 105.0), ("", 30.0), ("low", 20.0)]
        )
        # None (another cluster's share) asks nothing; the default asks this cluster's
        # accounting, so no caller (restyle drawing an earlier message) leaves it out.
        self.assertEqual(
            [r["qos"] for r in report.collect_hours(Prom(), 5, *whole, qos_of=None)], ["", "high"]
        )
        default = inspect.signature(report.collect_hours).parameters["qos_of"].default
        self.assertIs(default, report.accounting_runs)

    def test_every_gpu_message_shows_hours_by_type_and_qos(self):
        """Every GPU status message shows the hours by GPU type and QoS, after its top
        people; none where nobody held a GPU."""
        rows = [{"user": "a", "gpu_type": "t1", "qos": "low", "held": 30.0, "idle": 3.0},
                {"user": "b", "gpu_type": "t1", "qos": "high", "held": 60.0, "idle": 0.0},
                {"user": "b", "gpu_type": "t2", "qos": "high", "held": 9.5, "idle": 9.5}]  # fmt: skip
        text = rich.read(report.usage_parts(rows))
        self.assertLess(text.index(report.cards.TOP_TITLE), text.index(report.KINDS_TITLE))
        table = text[text.index(report.KINDS_TITLE) :].splitlines()
        self.assertEqual([line.split() for line in table[3:6]],
                         [["t1", "low", "30h", "10%", "a", "30h"], ["high", "60h", "0%", "b", "60h"],
                          ["t2", "high", "9.5h", "100%", "b", "9.5h"]])  # fmt: skip
        self.assertEqual(report.kinds_part([]), [])
        week = rich.read(report.render_week(rows, 5)[1])
        self.assertIn(report.KINDS_TITLE, week)
        self.assertIn("*GPU job users*\n2\n", week, "the people are counted once whatever their GPUs' kinds")

    def test_the_month_is_the_last_calendar_month(self):
        now = report.datetime(2026, 3, 1, 9, 0).timestamp()
        start, end = report.last_month(now)
        self.assertEqual((report.datetime.fromtimestamp(start), report.datetime.fromtimestamp(end)),
                         (report.datetime(2026, 2, 1), report.datetime(2026, 3, 1)))  # fmt: skip
        text, blocks = report.render_month([], 5, start)
        self.assertTrue(text.startswith("Monthly GPU usage 2026-02:"), text)
        self.assertIn("No GPU jobs", rich.read(blocks))

    def test_every_pending_reason_is_shown(self):
        """The waiting jobs' reasons were cut to the two most common."""
        reasons = report.Counter({"Priority": 3, "Resources": 2, "QOSMaxGRESPerUser": 1})
        rows = rich.read(
            report.pending_section({"alice": {"jobs": 6, "gpus": 6, "reasons": reasons, "wait": 60}})
        )
        for reason in ("Priority (3)", "Resources (2)", "QOSMaxGRESPerUser (1)"):
            self.assertIn(reason, rows, "each reason, as Slurm says it")

    def test_an_idle_job_leaves_everyone_in_the_per_person_table(self):
        """The per-person table lists every running GPU job, not the idle section's last
        owner's jobs (with one job leaving its GPUs idle, the thread showed only it)."""

        def gpu_job(jid, user, idle):
            return {"id": jid, "label": jid, "user": user, "runtime": 7200, "gpus": [("gpu1", int(jid))],
                    "gpu_type": "a10", "qos": "normal", "partition": "p", "util": 0.0 if idle else 80.0,
                    "mem_gib": 1.0, "mem_known": 1, "idle": idle, "idle_on": [("gpu1", int(jid))] if idle else [],
                    "order": (int(jid),)}  # fmt: skip

        jobs = [gpu_job("1", "alice", False), gpu_job("2", "bob", True), gpu_job("3", "carol", False)]
        data = {"jobs": jobs, "idle": [jobs[1]], "total_gpus": 8, "reasons": [], "now": 0, "pending": {}}
        cfg = {"idle_util_threshold": 0, "idle_hours": 2, "dashboard_url": ""}
        body = "\n".join(rich.read(blocks) for _, blocks in report.hour_record(data, cfg))
        people = body[body.index(report.PEOPLE_TITLE) :]
        rows = [
            line.split()[0]
            for line in people.splitlines()
            if line.split() and line.split()[0] in ("alice", "bob", "carol")
        ]
        self.assertEqual(rows, ["alice", "bob", "carol"], "one row per person, each with their own job")


CONFIG = {**REPORT, "channel": "#gpu", "idle_hours": 2, "idle_util_threshold": 1,
          "prometheus_url": "",
          "slack_token": "t", "user_map": {"alice": "UALICE", "bob": "UBOB"}, "email_domain": "",
          "admin_channel": "#admin", "admin_mention": "",
          "repeat_idle_gpu_hours": 50, "repeat_idle_share": 0.5, "repeat_weeks": 2,
          "people": [], "holds_on": False, "stale_days": 60,
          "io_mounts": ["/home"]}  # fmt: skip


def idle_job(jid, user):
    return {"id": jid, "label": jid, "user": user, "gpus": [("gpu1", 0)], "gpu_type": "a10", "runtime": 9000,
            "qos": "normal", "partition": "p", "util": 0.0, "mem_gib": 1.0, "mem_known": 1, "idle": True,
            "idle_on": [("gpu1", 0)], "run": [0, 0], "order": ()}  # fmt: skip


class RunTests(unittest.TestCase):
    """report_once: the day's one message in the status channel, the owners told by DM,
    and a failure part-way still records what this run did."""

    def run_hours(self, d, hours, idle=(), fail=()):
        """Run report_once at each of HOURS (Unix times); (DMs [(member, text)], the day
        messages kept {key: [(card text, thread, record)]} with their records appended
        {key: [(record key, [replies as shown])]} under "appended", exit codes)."""
        dms, kept = [], {"appended": {}, "pinned": []}

        class Slack(FakeDM):
            token = "t"
            counts = None

            def __init__(self, *_, **__):
                pass

            def post(self, channel, text, blocks=None, thread_ts=None, cls=None):
                if channel in fail:
                    raise RuntimeError("Slack chat.postMessage failed: channel_not_found")
                dms.append((channel, text))
                return "ts"

        def keep(slack_, channel, key, card, thread=(), record=None, **_):
            self.assertEqual(slack.mentions(rich.message(*card)), (False, False), "the card mentions no one")
            kept.setdefault(key, []).append((card[0], thread, record))
            return {"channel": "C", "ts": key}

        def append(slack_, channel, ts, entry, key):
            for t, b in entry:
                self.assertEqual(slack.mentions(rich.message(t, b)), (False, False), "nor its records")
            kept["appended"].setdefault(ts, []).append((key, [rich.read(b) for _, b in entry]))

        Path(f"{d}/config.json").write_text(json.dumps(dict(CONFIG, state_file=f"{d}/state.json")))
        slurm = {"jobs": list(idle), "nodes": {"gpu1": 8}, "reasons": [], "pending": {}}
        codes = []
        for now in hours:
            with mock.patch.object(sys, "argv", ["r", "--config", f"{d}/config.json"]), \
                    mock.patch.object(report, "collect_slurm", lambda now: dict(slurm, jobs=[dict(j) for j in idle])), \
                    mock.patch.object(report, "collect_gpus", lambda *_: {}), \
                    mock.patch.object(report, "idle_for", lambda jobs, prom, window, *_: {j["id"]: window for j in jobs}), \
                    mock.patch.object(report, "analyze", lambda jobs, *_: jobs), \
                    mock.patch.object(report, "site_info", lambda: {}), \
                    mock.patch.object(report, "keep", keep), \
                    mock.patch.object(report, "pin_newest", lambda *a: kept["pinned"].append(a[1:])), \
                    mock.patch.object(report, "append", append), \
                    mock.patch.object(report.time, "time", lambda: now), \
                    mock.patch.object(report, "Slack", Slack):  # fmt: skip
                codes.append(report.main())
        return dms, kept, codes

    def test_the_clock_is_saved_and_nobody_told_before_a_cancel(self):
        """No DM comes before the cancel (here on report: none at all)."""
        idle = [idle_job("1", "alice"), idle_job("2", "bob")]
        with tempfile.TemporaryDirectory() as d:
            dms, _, codes = self.run_hours(d, [NOW, NOW + 3600], idle)
            self.assertEqual(codes, [0, 0])
            state = json.loads(Path(f"{d}/state.json").read_text())
            self.assertEqual(state["idle"]["1"]["since"], NOW - 7200, "the clock runs from the first run")
            self.assertNotIn("told", state)
            self.assertFalse([m for m, _ in dms if m.startswith("U")])
            self.assertEqual(Path(f"{d}/state.json").stat().st_mode & 0o777, 0o600)

    def test_one_message_a_day_a_record_an_hour_and_the_days_summary_after_midnight(self):
        """Decision 12 (2026-11-28): 24 posts a day became one message, edited hourly; each
        hour's full record is appended under it once and never touched again, the summary
        included (an edit never takes a record away)."""
        midnight = report.datetime.fromtimestamp(NOW).replace(hour=0, minute=0, second=0).timestamp()
        hours = [midnight + 3600 * h for h in (2, 3, 4)]
        with tempfile.TemporaryDirectory() as d:
            dms, kept, codes = self.run_hours(d, hours, [idle_job("1", "alice")])
            self.assertEqual(codes, [0, 0, 0])
            appended, pinned = kept.pop("appended"), kept.pop("pinned")
            self.assertEqual([(p[0], next(iter(p[1]))) for p in pinned], [("C", report.DAY_KEY)] * 3,
                             "every run sets the pins right, the day's on top")  # fmt: skip
            [key] = kept
            self.assertEqual(len(kept[key]), 3, "the same message, kept three times")
            card, thread, record = kept[key][-1]
            self.assertEqual(record, {"channel": "C", "ts": key}, "edited by its record")
            self.assertIsNone(thread, "its replies are records, not pages to keep")
            self.assertTrue(card.startswith(report.DAY_TITLE))
            records = appended[key]
            self.assertEqual([k for k, _ in records], [f"{key} 02:00", f"{key} 03:00", f"{key} 04:00"])
            for _, replies in records:
                shown = "\n".join(replies)
                self.assertIn("(alice)", shown, "the owner named as text")
                self.assertIn("`1`", shown, "the hour's jobs leaving their GPUs idle, in full")
            self.assertEqual(dms, [], "no DM before a cancel")
            dms, kept2, _ = self.run_hours(d, [midnight + 86400 + 600], [idle_job("1", "alice")])
            summary = kept2[key][0]
            self.assertTrue(summary[0].startswith(f"{report.DAY_TITLE} "), summary[0])
            self.assertIn(
                "Peak GPUs allocated", summary[0], "the day's summary, under the day message's own title"
            )
            self.assertIsNone(summary[1], "the summary leaves the hours' records as they are")
            self.assertNotIn(key, kept2["appended"], "nothing added to the last day")
            self.assertEqual(
                len([k for k in kept2 if k not in (key, "appended", "pinned")]), 1, "the new day's message"
            )

    def test_a_day_recorded_before_keeps_its_date_and_samples(self):
        """A state written when the thread's lines were kept in it (before 2026-11-29) is
        read as the day it was; its lines are in Slack already, left as posted."""
        with tempfile.TemporaryDirectory() as d:
            Path(f"{d}/s.json").write_text(json.dumps({"day": {
                "date": "2026-11-29", "lines": ["**01:00** GPU 1/8장 할당"], "samples": [], "kept": None}}))  # fmt: skip
            self.assertEqual(
                report.load_state(f"{d}/s.json")["day"], {"date": "2026-11-29", "samples": [], "kept": None}
            )


class GpuIndexTests(unittest.TestCase):
    def test_keyed_on_the_device_slurm_counts_not_the_nvml_index(self):
        # NVML index 0 is /dev/nvidia1 here: Slurm's IDX 1 must read its figure. The
        # query goes through the minor-number mapping; its device label is Slurm's.
        prom = report.Prometheus("http://x")
        asked = []
        rows = [{"metric": {"host": "n", "gpu": "0", "device": "nvidia1"}, "value": [0, "70"]},
                {"metric": {"host": "n", "gpu": "1", "device": "nvidia0"}, "value": [0, "0"]},
                {"metric": {"host": "n", "gpu": "2"}, "value": [0, "5"]}]  # fmt: skip
        with mock.patch.object(prom, "query", lambda expr: asked.append(expr) or rows):
            self.assertEqual(report.per_gpu(prom, "q"), {("n", 1): 70.0, ("n", 0): 0.0})
        self.assertIn("group_left (device) host_gpu:dcgm_slurm_device:info", asked[0])

    def test_a_gpu_measured_in_part_of_the_window_has_no_peak(self):
        """2026-12-07: after an exporter's outage the window's last minutes stood for all of
        it, and a job loading data counted as idle for two hours."""

        judged = self.judged(seen=(120, 108, 107, 5), healthy=(120,) * 4, fault=(0,) * 4)
        self.assertEqual(judged, {("n", 0): 0, ("n", 1): 0})

    def test_a_faulty_gpu_is_not_judged_until_it_was_healthy_for_the_window(self):
        """host_gpu:fault:bool (rules/gpu.yml): a fault at any minute of the window, a health
        known for too little of it, and one not known at all each leave the GPU out."""
        judged = self.judged(seen=(120,) * 4, healthy=(120, 119, 60, 0), fault=(0, 1, 0, None))
        self.assertEqual(judged, {("n", 0): 0})

    def test_a_window_under_a_minute_still_needs_a_measured_and_healthy_gpu(self):
        judged = self.judged(seen=(1, 0, 1), healthy=(1, 1, None), fault=(0, 0, None), window=36)
        self.assertEqual(judged, {("n", 0): 0})

    def test_a_gpu_with_no_figure_now_is_not_judged(self):
        """An exporter silent for the window's last minutes hides the job that has begun
        to use its GPU: nine tenths of the window seen say nothing of now."""
        judged = self.judged(seen=(120, 110), healthy=(120,) * 2, fault=(0,) * 2, recent=(0, None))
        self.assertEqual(judged, {("n", 0): 0})

    def test_a_gpu_whose_worst_fault_is_not_answered_is_not_judged(self):
        judged = self.judged(seen=(120,) * 2, healthy=(120,) * 2, fault=(0, None))
        self.assertEqual(judged, {("n", 0): 0})

    @staticmethod
    def judged(seen, healthy, fault, window=7200, recent=None):
        """collect_gpus' util_max of GPUs at 0%, by the minutes each was SEEN and known
        HEALTHY, its worst FAULT in the window and its RECENT mean (0 when not given)."""

        def query(expr):
            if "[10m]" in expr:
                values = recent or (0,) * len(seen)
            elif "host_gpu:fault:bool" in expr:
                values = healthy if "count_over_time(" in expr else fault
            else:
                values = seen if "count_over_time(" in expr else (0,) * len(seen)
            return [{"metric": {"host": "n", "gpu": str(i), "device": f"nvidia{i}"}, "value": [0, str(v)]}
                    for i, v in enumerate(values) if v is not None]  # fmt: skip

        return report.collect_gpus(mock.Mock(query=query), window)["util_max"]


class ConfigTests(unittest.TestCase):
    BASE = {**REPORT, "slack_token": "t", "channel": "#c", "prometheus_url": "", "idle_hours": 2,
            "idle_util_threshold": 0, "user_map": {},
            "email_domain": "", "state_file": "/nonexistent", "admin_channel": "#admin", "admin_mention": "",
            "repeat_idle_gpu_hours": 50, "repeat_idle_share": 0.5, "repeat_weeks": 2,
            "people": ["alice"], "holds_on": False, "stale_days": 60,
            "io_mounts": ["/home"]}  # fmt: skip

    def load(self, **change):
        with tempfile.TemporaryDirectory() as d:
            Path(f"{d}/c.json").write_text(json.dumps(dict(self.BASE, **change)))
            return report.load_config(f"{d}/c.json")

    def test_every_key_is_needed_and_a_retired_one_is_read_by_nothing(self):
        for key in self.BASE:
            with self.subTest(key=key), self.assertRaisesRegex(report.ConfigError, f"{key} is missing"):
                self.load(**{key: None})
        for key in report.CONFIG_RETIRED:
            self.assertEqual(self.load(**{key: 3}), self.load(), key)

    def test_a_good_config_loads(self):
        self.assertEqual(self.load()["channel"], "#c")
        self.assertEqual(self.load()["idle_cancel"], "report", "no switch: nothing cancelled")
        self.assertEqual(self.load(idle_cancel="off")["idle_cancel"], "off")

    def test_each_mistake_is_named_before_anything_runs(self):
        for change, word in (({"idle_hours": "2"}, "idle_hours"),
                             ({"idle_cancel": "on"}, "idle_cancel"),
                             ({"channel": None}, "channel"),
                             ({"people": "alice"}, "people"),
                             ({"io_minutes": 2}, "io_minutes"),
                             ({"io_busy": 0}, "io_busy"), ({"io_mounts": ["home"]}, "io_mounts"),
                             ({"io_mounts": {"/home": {}}}, "io_mounts")):  # fmt: skip
            with self.subTest(change=change), self.assertRaisesRegex(report.ConfigError, word):
                self.load(**change)

    def test_a_day_without_its_message_is_read(self):
        """It ended the hourly run, the cancels of idle GPUs with it, every hour."""
        with tempfile.TemporaryDirectory() as d:
            Path(f"{d}/s").write_text(
                json.dumps({"day": {"date": "x", "samples": []}, "site_day": {"date": "x"}})
            )
            state = report.load_state(f"{d}/s")
        self.assertEqual((state["day"]["kept"], state["site_day"]["kept"]), (None, None))

    def test_a_sites_day_is_read_in_the_order_it_is_written(self):
        """Read back otherwise, the state of an unchanged day was another file."""
        day = {"date": "2026-12-26", "samples": [1], "kept": None}
        with tempfile.TemporaryDirectory() as d:
            Path(f"{d}/s").write_text(json.dumps({"site_day": day}))
            self.assertEqual(json.dumps(report.load_state(f"{d}/s")["site_day"]), json.dumps(day))

    def test_a_damaged_entry_of_the_state_is_a_fresh_start_for_it(self):
        with tempfile.TemporaryDirectory() as d:
            for text in ("{}", '{"idle": [], "users": 3}',
                         '{"idle": {"1": {"since": "x"}, "2": {"since": 5, "notified": null},'
                         ' "3": {"since": 5}, "4": {"since": true, "notified": null}}}'):  # fmt: skip
                Path(f"{d}/s").write_text(text)
                state = report.load_state(f"{d}/s")
                self.assertEqual(
                    set(state),
                    {"idle", "users", "day", "site_day", "site_past", "io_recorded", "idle_cancels"},
                )
                self.assertEqual(state["day"], {})
                self.assertEqual(set(state["idle"]) - {"2", "3"}, set())


def rich_text(call):
    """What a DM call (slack.dm(member, text, blocks, ...)) shows: its text and blocks."""
    return " ".join([str(a) for a in call.args[1:]])


HELD = holding({"n": [0]})


class CancelTests(unittest.TestCase):
    """Cancelling: any job, batch or interactive, in the run that finds
    it idle idle_hours, with no notice before; one DM per person after, for all their
    jobs that went."""

    CFG = {**REPORT, "idle_cancel": "enforce", "channel": "#c", "idle_hours": 24, "idle_util_threshold": 0}

    def job(self, jid, user="u", since=NOW - 30 * 3600):
        return {
            "id": jid,
            "label": jid,
            "user": user,
            "gpus": [("n", 0)],
            "idle_on": [("n", 0)],
            "runtime": 9,
            "order": (),
            "run": [0, 0],
            "state": {"since": since},
        }

    def run_act(self, jobs, member="UU", after=("CANCELLED", "COMPLETING"), **cfg):
        """AFTER: the state Slurm's record of a job shows once it was scancelled."""
        self.slack = mock.Mock()
        self.slack.post.return_value = "ts"
        report_data = {"idle": jobs}
        self.failures = []
        owners = {j["id"]: j["user"] for j in jobs}

        gone = set()

        def slurm_answer(*cmd):
            if cmd[0] == "scancel":
                gone.add(cmd[-1])
            if cmd[-3:-1] != ("show", "jobs"):
                return ""
            state = after if cmd[-1] in gone else ("RUNNING",)
            return job_reply(cmd[-1], *state, user=owners.get(cmd[-1]), **HELD)

        with mock.patch.object(report, "slack_id", lambda *a: member), \
                mock.patch.object(report, "run", side_effect=slurm_answer) as run, mock.patch("sys.stderr"):  # fmt: skip
            self.cancelled = report.act(
                report_data, dict(self.CFG, **cfg), self.slack, {}, NOW, self.failures
            )
        self.slurm_calls = [c.args for c in run.call_args_list]
        return [c.args[-1] for c in run.call_args_list if c.args[0] == "scancel"]

    def test_cancelled_in_the_run_that_finds_it_and_nobody_told_before(self):
        """No notice comes before a cancel."""
        self.assertEqual(self.run_act([self.job("7")]), ["7"])
        self.assertEqual([c.kwargs["kind"] for c in self.slack.dm.call_args_list], ["idle-cancelled"])
        self.assertEqual(self.run_act([self.job("7", since=NOW - 23 * 3600)]), [], "not before its time")
        self.slack.dm.assert_not_called()

    def test_on_report_nothing_is_cancelled_or_sent_and_the_journal_says_it_once(self):
        job = self.job("7")
        with mock.patch.object(report, "journal") as said:
            self.assertEqual(self.run_act([job], idle_cancel="report"), [])
            self.run_act([job], idle_cancel="report")
        self.slack.dm.assert_not_called()
        self.assertEqual(len(said.call_args_list), 1, "once per job")
        self.assertIn("would have cancelled 7 of u (gpu-idle, report)", said.call_args.args[0])
        self.assertEqual(self.run_act([self.job("8")], idle_cancel="off"), [])
        self.slack.dm.assert_not_called()

    def test_one_dm_per_person_after_the_cancel_for_all_their_jobs(self):
        jobs = [self.job("7"), self.job("8"), self.job("9", user="v")]
        self.assertEqual(self.run_act(jobs), ["7", "8", "9"])
        texts = [c.args[1] for c in self.slack.dm.call_args_list]
        self.assertEqual(len(texts), 2, "one DM to u, one to v")
        self.assertTrue(texts[0].startswith("자동 취소된 잡: 2개\n- `7`"), texts[0])

    def test_marked_where_only_an_administrator_writes_by_the_scancel(self):
        """The job's AdminComment carries the rule's mark once it ends: the MailProg
        (job_notice) then sends no end notice of its own."""
        from cluster_tools import vocab

        self.assertEqual(self.run_act([self.job("7")]), ["7"])
        look = ("scontrol", "--all", "-d", "--json", "show", "jobs", "7")
        mark = f"--admin-comment={vocab.rule_cancel_comment('gpu-idle')}"
        self.assertEqual(self.slurm_calls, [look, ("scancel", mark, "7"),
                                            ("scontrol", "--all", "--json", "show", "jobs", "7")],
                         "nothing between the look and the scancel")  # fmt: skip
        self.assertTrue(vocab.rule_cancelled(vocab.rule_cancel_comment("gpu-idle")))
        self.assertFalse(vocab.rule_cancelled("a note of an admin"))

    def test_a_cancel_counts_only_once_slurms_record_says_cancelled(self):
        """scancel exits 0 for a job that had ended by itself or that Slurm does not
        know (Slurm 26.05.6 src/scancel/scancel.c, _cancel_job_id): the rule then says
        nothing was cancelled, and a job still running after it is a failure."""
        j = self.job("7")
        self.assertEqual(self.run_act([j], after=("COMPLETED",)), ["7"])
        self.assertEqual((self.cancelled, self.failures), ([], []), "ended by itself: no cancel, no DM")
        self.slack.dm.assert_not_called()
        self.run_act([dict(j)], after=())
        self.assertEqual(self.cancelled, [])
        self.assertEqual(self.failures, ["reading 7 after its scancel, so it is not counted as cancelled: "
                                         "Slurm has no record of it"])  # fmt: skip
        self.run_act([dict(j)], after=("RUNNING",))
        self.assertEqual(self.cancelled, [])
        self.assertEqual(self.failures, ["scancel 7 exited 0 and the job is RUNNING"])

    def test_a_cancel_whose_job_cannot_be_read_back_is_not_counted_and_is_said(self):
        def run(*cmd):
            asked.append(cmd[0])
            if cmd[-3:-1] == ("show", "jobs"):
                if "scancel" in asked:
                    raise slurm.Failed("scontrol: slurmctld does not answer")
                return job_reply(cmd[-1], "RUNNING", user="u", **HELD)
            return ""

        asked = []
        with mock.patch.object(report, "slack_id", lambda *a: "UU"), mock.patch.object(report, "run", run):
            failures = []
            done = report.act({"idle": [self.job("7")]},
                              dict(self.CFG), mock.Mock(), {}, NOW, failures)  # fmt: skip
        self.assertEqual(done, [])
        self.assertTrue(failures and failures[0].startswith("reading 7 after its scancel"), failures)

    def test_only_the_run_that_was_judged_is_cancelled(self):
        """A job requeued keeps its id, name and person, and one suspended, resumed or
        resized its id: what it is now nobody measured."""
        now = {
            "requeued": (("RUNNING",), holding({"n": [0]}, start=NOW - 5)),
            "waiting again": (("PENDING",), holding({})),
            "suspended": (("SUSPENDED",), holding({"n": [0]}, resumed=NOW - 5)),
            "resumed": (("RUNNING",), holding({"n": [0]}, resumed=NOW - 5)),
            "without the GPU": (("RUNNING",), holding({"n": [1]})),
            "ended": (("COMPLETED",), HELD),
        }
        for what, (state, fields) in now.items():
            with self.subTest(what=what), mock.patch("sys.stderr"):
                ctld = Controller(record(7, *state, user_name="u", **fields))
                failures, slack = [], mock.Mock(token="t")
                with mock.patch.object(report, "run", ctld):
                    done = report.act({"idle": [self.job("7")]}, dict(self.CFG), slack, {}, NOW, failures)
                self.assertEqual((done, failures, len(ctld.calls), ctld.marked()), ([], [], 1, []))
                slack.dm.assert_not_called()

    def killed(self, at, ctld):
        """What a run killed AT ("before the scancel", "after it") on CTLD leaves in its
        state file, by its last save."""
        saved = []

        def run(*cmd):
            if cmd[0] == "scancel" and at == "before the scancel":
                raise KeyboardInterrupt
            out = ctld(*cmd)
            if cmd[0] == "scancel":
                raise KeyboardInterrupt
            return out

        cancels, slack = {}, mock.Mock(token="t")
        with mock.patch.object(report, "run", run), self.assertRaises(KeyboardInterrupt):
            report.act({"idle": [self.job("7")]}, dict(self.CFG), slack, {}, NOW, [], cancels,
                       lambda: saved.append(json.dumps(cancels)))  # fmt: skip
        slack.dm.assert_not_called()
        return json.loads(saved[-1])

    def after(self, cancels, run, now=NOW + 3600, idle=(), **cfg):
        """(jobs cancelled, DMs, failures) of the next run, with CANCELS as it read them."""
        slack, failures = mock.Mock(token="t"), []
        with mock.patch.object(report, "run", run), mock.patch.object(report, "slack_id", lambda *_: "UU"), \
                mock.patch("sys.stderr"):  # fmt: skip
            done = report.act({"idle": list(idle)}, dict(self.CFG, **cfg), slack, {}, now, failures, cancels)
        return [j["id"] for j in done], [c.args[1] for c in slack.dm.call_args_list], failures

    def test_a_cancel_whose_run_was_killed_is_told_by_the_next_and_once(self):
        """The mark holds the job's own end notice back: without this nobody ever said it."""
        ctld = Controller(record(7, "RUNNING", user_name="u", **HELD))
        cancels = self.killed("after it", ctld)
        for mode in ("enforce", "report"):
            left = json.loads(json.dumps(cancels))
            done, dms, failures = self.after(left, ctld, idle_cancel=mode)
            self.assertEqual((done, len(dms), failures, left), (["7"], 1, [], {}))
            self.assertIn("1장 중 1장, 1일 6시간", dms[0], "idle as long as it was at the cancel")
        self.assertEqual(self.after(left, ctld), ([], [], []), "told once")

    def test_a_cancel_never_asked_is_not_told(self):
        ctld = Controller(record(7, "RUNNING", user_name="u", **HELD))
        cancels = self.killed("before the scancel", ctld)
        self.assertEqual((self.after(cancels, ctld), cancels), (([], [], []), {}))
        self.assertEqual(ctld.marked(), [], "its owner's own cancel is told by its notice")

    def test_one_slurm_forgot_is_looked_up_in_its_accounting(self):
        ctld = Controller(record(7, "RUNNING", user_name="u", **HELD))
        cancels = self.killed("after it", ctld)
        ctld.jobs.clear()
        mark = "cluster-rule-cancel gpu-idle"
        for state, start, note, told in (("CANCELLED", 0, mark, 1), ("COMPLETED", 0, mark, 0),
                                         ("CANCELLED", 5, mark, 0), ("CANCELLED", 0, "", 0)):  # fmt: skip
            fields = dict.fromkeys(slurm.FIELDS["accounting"])
            job = dict(fields, job_id=7, state={"current": [state]}, time={"start": start},
                       comment={"administrator": note})  # fmt: skip

            def run(*cmd, job=job):
                return json.dumps({"jobs": [job]}) if cmd[0] == "sacct" else ctld(*cmd)

            with self.subTest(state=state, start=start, note=note):
                left = json.loads(json.dumps(cancels))
                done, dms, failures = self.after(left, run)
                self.assertEqual((len(done), len(dms), failures, left), (told, told, [], {}))

    def test_a_run_that_is_stopped_tells_nobody_again_and_the_rest_next(self):
        """Everybody left the record before the first DM: a run stopped after it told no other."""
        jobs = [dict(self.job(str(n)), user=user) for n, user in ((7, "kim"), (8, "lee"), (9, "park"))]
        ctld = Controller(*(record(int(j["id"]), "RUNNING", user_name=j["user"], **HELD) for j in jobs))
        cancels, told, failures = {}, [], []
        cfg = dict(self.CFG, user_map={"kim": "UKIM", "lee": "ULEE", "park": "UPARK"}, email_domain="")
        slack = mock.Mock(token="t")
        slack.dm.side_effect = lambda *_, login, **__: told.append(login)
        with mock.patch.object(report, "run", ctld), mock.patch("sys.stderr"):
            with stopped_at("lee"):
                report.act({"idle": jobs}, cfg, slack, {}, NOW, failures, cancels)
            self.assertEqual((failures, told, sorted(cancels)), ([], ["kim"], ["8", "9"]))
            report.act({"idle": []}, cfg, slack, {}, NOW + 3600, failures, cancels)
        self.assertEqual((told, cancels), (["kim", "lee", "park"], {}))

    def test_one_slurm_does_not_answer_for_is_asked_again_for_two_days(self):
        def silent(*_):
            raise slurm.Failed("no answer")

        cancels = self.killed("after it", Controller(record(7, "RUNNING", user_name="u", **HELD)))
        self.assertEqual(self.after(cancels, silent)[2], ["asking whether 7 was cancelled: no answer"])
        self.assertEqual(list(cancels), ["7"])
        self.after(cancels, silent, now=NOW + 2 * 86400)
        self.assertEqual(cancels, {})

    def test_a_dm_that_failed_is_not_tried_again(self):
        """Out of the record before the DM is tried: a run killed in it tells nobody twice."""
        cancels, saved = {}, []
        slack = mock.Mock(token="t")
        slack.dm.side_effect = lambda *_, **__: saved.append("dm")
        ctld = Controller(record(7, "RUNNING", user_name="u", **HELD))
        with mock.patch.object(report, "run", ctld), mock.patch.object(report, "slack_id", lambda *_: "UU"), \
                mock.patch("sys.stderr"):  # fmt: skip
            report.act({"idle": [self.job("7")]}, dict(self.CFG), slack, {}, NOW, [], cancels,
                       lambda: saved.append(sorted(cancels)))  # fmt: skip
        self.assertEqual(saved, [["7"], [], "dm"])

    def test_batch_and_interactive_alike(self):
        batch = dict(self.job("7"), interactive=False)
        self.assertEqual(self.run_act([batch]), ["7"])

    def test_a_cancel_is_told_to_its_owner_by_dm_and_named_in_no_channel(self):
        self.run_act([self.job("7"), self.job("8")])
        self.assertEqual([j["id"] for j in self.cancelled], ["7", "8"])
        [dm] = self.slack.dm.call_args_list
        self.assertEqual(dm.kwargs["kind"], "idle-cancelled")
        self.assertIn("`7`", dm.args[1])
        self.slack.post.assert_not_called()

    def test_the_dm_states_the_criterion_and_the_measure(self):
        """A DM that judges a job says by which figures: how many jobs,
        each with how long its GPUs were idle by the rule's clock and the highest any
        reached in the window, then the criteria the rule's settings give."""
        cfg = dict(self.CFG, idle_hours=2, idle_util_threshold=5)
        job = dict(self.job("7", since=NOW - 3 * 3600 - 600), runtime=5 * 3600, util_peak=3.0,
                   gpus=[("n1", 0), ("n1", 1), ("n2", 3)], idle_on=[("n1", 1), ("n2", 3)])  # fmt: skip
        self.assertEqual(
            report.idle_text([job], cfg, NOW),
            "자동 취소된 잡: 1개\n- `7`: GPU 3장, 5시간 실행 후 취소\n"
            "  - GPU 유휴: 3장 중 2장, 3시간 10분\n  - 대상: n1 GPU 1; n2 GPU 3\n"
            "  - 최근 2시간 최대 사용률: 3%\n\n"
            "**기준**\n- GPU 유휴: 할당된 GPU 중 하나라도 사용률이 2시간 넘게 5% 이하 (이상 감지 GPU 제외)\n- 자동 취소: GPU 유휴 2시간",
        )
        self.assertEqual(rich.problems(rich.blocks(report.idle_text([job], cfg, NOW))), [])

    def test_slack_away_or_no_token_holds_no_cancel_back(self):
        for token, error in (("t", RuntimeError("Slack is away")), ("t", report.NotDelivered("x", code="unlinked")),
                             ("", None)):  # fmt: skip
            with self.subTest(token=token, error=error):
                slack = mock.Mock(token=token)
                slack.dm.side_effect = error

                def slurm_answer(*cmd):
                    return job_reply(cmd[-1], "CANCELLED" if any(c[0] == "scancel" for c in calls) else "RUNNING",
                                     user="u", **HELD) if "--json" in cmd else ""  # fmt: skip

                calls = []
                with mock.patch.object(report, "slack_id", lambda *a: "UU"), \
                        mock.patch.object(report, "run", side_effect=lambda *c: calls.append(c) or slurm_answer(*c)), \
                        mock.patch("sys.stderr"):  # fmt: skip
                    done = report.act({"idle": [self.job("7")]}, dict(self.CFG), slack, {}, NOW, [])
                self.assertEqual([j["id"] for j in done], ["7"])

    def test_the_cancels_come_before_any_notice(self):
        """A Slack that hangs past the unit's time cannot hold a cancel back: every cancel
        of the run is made before its first DM is tried."""
        order = []
        slack = mock.Mock(token="t")
        slack.dm.side_effect = lambda *a, **k: order.append("dm")

        def slurm_answer(*cmd):
            if cmd[0] == "scancel":
                order.append("scancel")
            return (
                job_reply(cmd[-1], "CANCELLED" if "scancel" in order else "RUNNING", user="u", **HELD)
                if "--json" in cmd
                else ""
            )

        jobs = [self.job("7"), self.job("8", user="v")]
        with mock.patch.object(report, "slack_id", lambda *a: "UU"), mock.patch.object(report, "run", slurm_answer), \
                mock.patch("sys.stderr"):  # fmt: skip
            report.act({"idle": jobs}, dict(self.CFG), slack, {}, NOW, [])
        self.assertEqual(order[0], "scancel", order)
        self.assertNotIn("scancel", order[order.index("dm") :], "every cancel before the first DM")

    def test_a_job_id_now_of_another_person_is_not_cancelled(self):
        """Slurm's ids start again (a new controller state): the job the rule judged is
        named by its owner too, and another person's job with its id is refused."""

        def slurm_answer(*cmd):
            return job_reply(cmd[-1], "RUNNING", user="someone-else", **HELD) if "--json" in cmd else ""

        failures = []
        with mock.patch.object(report, "slack_id", lambda *a: "UU"), \
                mock.patch.object(report, "run", side_effect=slurm_answer) as run:  # fmt: skip
            done = report.act({"idle": [self.job("7")]},
                              dict(self.CFG), mock.Mock(token="t"), {}, NOW, failures)  # fmt: skip
        self.assertEqual(done, [])
        self.assertNotIn("scancel", [c.args[0] for c in run.call_args_list])
        self.assertEqual(failures, ["7 is not cancelled: it is someone-else's, not u's"])


class WeeklyTests(unittest.TestCase):
    """The weekly summary: GPU-hours held and idle per person, the top by
    GPU-hours named as text; a person over both thresholds for repeat_weeks weeks running is
    reported to the administrators, with their numbers and what to do."""

    CFG = {**REPORT, "repeat_weeks": 2, "repeat_idle_gpu_hours": 50, "repeat_idle_share": 0.5}

    class Prom:
        def query(self, expr, at=None):
            if at not in (None, report.last_week()[1]):  # all of it on the week's last day
                return []
            idle = "<=" in expr
            values = {"alice": 40 if idle else 100, "bob": 90 if idle else 120, "carol": 0 if idle else 30}
            # count_over_time answers in minutes; the figures below are hours.
            return [{"metric": {"user": u}, "value": [0, str(v * 60)]} for u, v in values.items()]

    def test_the_summary_lists_the_top_by_gpu_hours_mentioning_no_one(self):
        """The weekly summary mentions no one; it names the top people
        by GPU-hours, as plain names, each with their idle share. No
        list ranked by idle hours."""
        rows = report.collect_week(self.Prom(), 0)
        self.assertEqual([r["user"] for r in rows], ["bob", "alice", "carol"], "the most held first")
        text, blocks = report.render_week(rows, 5, top=2, now=12 * 86400)
        self.assertIn("GPU hours 250h, idle 130h (52%)", text)
        self.assertEqual(blocks[0]["text"]["text"], ":bar_chart: Weekly GPU usage  1970-01-05 ~ 1970-01-11")
        self.assertTrue(text.startswith("Weekly GPU usage 1970-01-05 ~ 1970-01-11: "), text)
        body = rich.read([b for b in blocks if b["type"] not in ("header", "context")])
        self.assertIn("*GPU hours*\n250h", body, "the label names the measure, the value the hours")
        self.assertIn("*Idle GPU hours*\n130h (52%)", body)
        top = body[body.index(cards.TOP_TITLE) :]
        self.assertEqual(
            [line.split() for line in top.splitlines()[3:5]],
            [["bob", "120h", "-", "75%"], ["alice", "100h", "-", "40%"]],
        )
        self.assertNotIn("GPU시간", body + text, "one unit, hours, under a label that names GPUs")
        self.assertNotIn("유휴 시간 상위", body)
        self.assertNotIn("<@", str(blocks) + text, "no mention")
        self.assertEqual([b for b in blocks if b["type"] == "context"], [], "no small print")
        self.assertEqual(report.util_at_most(0), "0%", "nothing is under 0%")
        self.assertEqual(report.util_at_most(5), "5% 이하")

    def test_each_period_is_the_calendars_whenever_the_run_comes(self):
        """Half-open from midnight to midnight: right after it, late, or tried again a day on."""
        minute = report.dates.minute
        said = lambda span: tuple(map(minute, span))  # noqa: E731
        at = lambda *when: report.datetime(*when).timestamp()  # noqa: E731
        week = ("2026-12-21 00:00", "2026-12-28 00:00")
        for now in (at(2026, 12, 28), at(2026, 12, 28, 0, 10), at(2026, 12, 29, 3), at(2027, 1, 3, 23, 59)):
            self.assertEqual(said(report.last_week(now)), week, minute(now))
            self.assertIn("Weekly GPU usage 2026-12-21 ~ 2026-12-27: ", report.render_week([], 5, now=now)[0])
        self.assertEqual(said(report.last_week(at(2027, 1, 4)))[0], week[1])
        for now in (at(2027, 1, 1), at(2027, 1, 1, 0, 15), at(2027, 1, 31, 23, 59)):
            self.assertEqual(said(report.last_month(now)), ("2026-12-01 00:00", "2027-01-01 00:00"))
        for now in (at(2027, 1, 1), at(2027, 1, 1, 0, 5), at(2027, 1, 1, 23, 59)):
            self.assertEqual(said(report.last_day(now)), ("2026-12-31 00:00", "2027-01-01 00:00"))
        self.assertEqual(said(report.day_window("2026-12-31")), ("2026-12-31 00:00", "2027-01-01 00:00"))

    def test_the_weeks_message_is_kept_by_the_day_its_week_ended(self):
        """A run that came a day late made a second message, of seven other days."""
        kept = []
        with tempfile.TemporaryDirectory() as d, mock.patch.object(report, "client", lambda *_: None), \
                mock.patch.object(report, "keep", lambda s, c, key, *a, **k: kept.append(key) or {"channel": "C", "ts": "1"}), \
                mock.patch.object(report, "pin_newest", lambda *a: None), \
                mock.patch.object(report, "Prometheus", lambda *a, **k: self.Prom()):  # fmt: skip
            cfg = {**CONFIG, **self.CFG, "channel": "#s", "sources": [], "state_file": f"{d}/state.json"}
            for when in ((2026, 12, 28, 0, 10), (2026, 12, 29, 3, 0)):
                with mock.patch.object(
                    report.time, "time", lambda now=report.datetime(*when).timestamp(): now
                ):
                    report.weekly(cfg, mock.Mock(dry_run=False, to=None))
            weeks = json.loads(Path(f"{d}/weekly.json").read_text())["weeks"]
        self.assertEqual(kept, [f"{report.WEEK_KEY} 2026-12-28"] * 2)
        self.assertEqual([report.dates.minute(w["end"]) for w in weeks["bob"]], ["2026-12-28 00:00"])

    def test_no_message_shows_a_qos_the_site_does_not_have(self):
        """Slurm's own `normal`, taken away on a site that names its QoS, stood in its reports
        for weeks: a past job's hours stay, under a plain name."""
        rows = [
            {"user": "a", "gpu_type": "t1", "qos": q, "held": 10.0, "idle": 1.0} for q in ("batch", "normal")
        ]
        with mock.patch.object(report.order, "site_qos", return_value=("batch",)):
            shown = rich.read(report.render_week(rows, 5)[1])
        self.assertNotIn("normal", shown)
        self.assertRegex(shown, r"User +Total +GPU +batch +earlier +Idle\na +20h +t1 +10h +10h +10%")
        self.assertIn("normal", rich.read(report.render_week(rows, 5)[1]), "a site that names none")
        shown = rich.read(report.render_week([{**r, "qos": ""} for r in rows], 5)[1])
        self.assertNotIn("QoS", shown, "a cluster without one")
        self.assertRegex(shown, r"User +Total +GPU +Idle\na +20h +t1 +10%")

    def test_a_streak_of_heavy_weeks_is_reported_and_a_rerun_replaces_its_week(self):
        weeks = {}
        heavy = [{"user": "bob", "held": 120.0, "idle": 90.0}]
        report.remember_week(weeks, heavy, 0)
        self.assertEqual(report.repeaters(weeks, self.CFG), [])
        report.remember_week(weeks, heavy, 0)  # the same week run again
        self.assertEqual(len(weeks["bob"]), 1)
        report.remember_week(weeks, heavy, 7 * 86400)
        self.assertEqual(report.repeaters(weeks, self.CFG), ["bob"])
        report.remember_week(weeks, [], 14 * 86400)  # a week without jobs breaks it
        self.assertEqual(report.repeaters(weeks, self.CFG), [])
        text, blocks = report.render_repeaters(["bob"], {"bob": weeks["bob"][:2]}, [], self.CFG)
        self.assertIn("bob", text)
        shown = rich.read(blocks)
        self.assertIn("\nTo do\n", shown)
        self.assertIn("- week 1: 90 idle of 120 GPU-hours", shown)
        self.assertIn("2 weeks running, each with over 50 idle GPU-hours and 50% of the hours held", shown)

    def test_the_weeks_are_kept_in_one_order(self):
        """A set's order is another in every run: the same weeks gave another file each time."""
        weeks, rows = {}, [{"user": f"u{n}", "held": 1.0, "idle": 0.0} for n in (5, 3, 9, 1, 7, 2)]
        report.remember_week(weeks, rows, 0)
        self.assertEqual(list(weeks), ["u1", "u2", "u3", "u5", "u7", "u9"])

    def test_the_notice_of_repeaters_asks_slurm_for_the_jobs_alone(self):
        """A node list no line of it reads failed the notice while Slurm was slow."""
        asked = []

        def load(kind, *_):
            asked.append(kind)
            return {"jobs": []}

        now = 11 * 86400
        week = {"end": int(report.last_week(now)[1]), "held": 120.0, "idle": 90.0}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(report, "load", load):
            Path(f"{d}/weekly.json").write_text(json.dumps({"weeks": {"bob": [week, week]}}))
            cfg = {**CONFIG, **self.CFG, "admin_channel": "#a", "state_file": f"{d}/state.json"}
            report.repeated_idle(mock.Mock(), cfg, mock.Mock(dry_run=False, to=None), {}, now)
        self.assertEqual(asked, ["jobs_detail"])


class OutsideSlurm(unittest.TestCase):
    """Where people use GPUs outside Slurm (gpu_outside_mode off), that use is counted
    beside the jobs' (rules/slurm.yml user_device:outside_gpu_util_ratio:max)."""

    ROWS = [
        {"user": "a", "gpu_type": "a40", "qos": "high", "held": 10.0, "idle": 1.0},
        {"user": "b", "gpu_type": "a40", "qos": report.OUTSIDE_SLURM, "held": 30.0, "idle": 6.0},
    ]

    def test_the_hours_count_it_and_a_share_of_another_cluster_does_not(self):
        self.assertIn("or user_device:outside_gpu_util_ratio:max", report.held_util())
        self.assertNotIn("user_device", report.held_util('account=~"t1"'))

    def test_the_label_the_rule_gave_before_reads_as_the_name(self):
        class Prom:
            def query(self, expr, at=None):
                old = {"user": "b", "gpu_type": "a40", "qos": report.RETIRED_OUTSIDE_SLURM[1]}
                new = {**old, "qos": report.OUTSIDE_SLURM}
                return [{"metric": old, "value": [0, "120"]}, {"metric": new, "value": [0, "180"]}]

        rows = report.collect_hours(Prom(), 5, 0, 3600)
        self.assertEqual([(r["qos"], r["held"]) for r in rows], [(report.OUTSIDE_SLURM, 5.0)])

    def test_the_rule_labels_it_as_the_report_reads_it(self):
        rules = (ROLES / "prometheus/files/rules/slurm.yml").read_text()
        self.assertIn("- record: user_device:outside_gpu_util_ratio:max", rules)
        self.assertIn(f'"qos", "{report.OUTSIDE_SLURM}", "", ""', rules)

    def test_the_totals_keep_the_jobs_and_say_it_apart(self):
        text, blocks = report.render_period("weekly", self.ROWS, 5, "2026-12-10 - 2026-12-17")
        shown = rich.read(blocks)
        self.assertIn("GPU hours 10h", text)
        self.assertIn("Unmanaged GPU hours 30h outside Slurm (20% idle)", text)
        self.assertIn("GPU job users", shown)
        self.assertIn("*GPU job users*\n1\n", shown, "the jobs' people alone")
        self.assertRegex(shown, r"\nb +30h .* 30h +20%\n", "the top list counts both")
        self.assertIn("     unmanaged    30h", shown)
        text, _ = report.render_period("weekly", self.ROWS[:1], 5, "2026-12-10 - 2026-12-17")
        self.assertNotIn("Unmanaged", text, "said only where there is any")

    def test_a_servers_page_says_both(self):
        text, blocks = report.source_page("node01", self.ROWS, {"held": 1, "configured": 8, "outside": 3})
        shown = rich.read(blocks)
        self.assertEqual(text, "node01: 40h")
        for fact in (
            "1/8",
            "Unmanaged GPUs",
            "GPU hours",
            "10h",
            "3 outside Slurm",
            "30h outside Slurm (20% idle)",
        ):
            self.assertIn(fact, shown)


if __name__ == "__main__":
    unittest.main()
