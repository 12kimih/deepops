"""Unit tests for the Slurm usage report, cluster_tools.usage_report (no cluster needed)."""

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROLES = Path(__file__).resolve().parents[2] / "roles"
sys.path.insert(0, str(ROLES / "cluster_tools_lib/files"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests/lib"))
from cluster_tools import cards, rich, slack, slurm  # noqa: E402
from cluster_tools import usage_report as report  # noqa: E402
from fake_slack import FakeDM  # noqa: E402
from slurm_reply import job_reply  # noqa: E402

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
        # one Korean form for every message (owner 2026-12-03), never squeue's clock-like one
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

    def test_idle_needs_full_window_and_data_for_every_gpu(self):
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
        self.assertEqual([j["id"] for j in idle], ["all-idle"])
        self.assertEqual(jobs[3]["idle_gpus"], 1)

    def test_idle_since_is_kept_and_forgotten_when_no_longer_idle(self):
        state, j = {}, self.job("1", 7200, [("n", 0)])
        report.track_idle([j], state, now=10000, window=7200)
        self.assertEqual(state["1"], {"since": 2800, "warned": None, "notified": None, "seen": 10000})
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
        held = report.idle_for(jobs, mock.Mock(query=query), window, 0, reach)
        self.assertEqual(held, {"one": 9000, "two": 7900, "gap": 7200, "never": 10800, "young": 8000})
        state = {}
        report.track_idle(jobs, state, now=100000, window=window, held=held)
        self.assertEqual(state["one"]["since"], 91000)
        report.track_idle(jobs, state, now=103600, window=window, held=dict.fromkeys(held, window))
        self.assertEqual(state["one"]["since"], 91000, "a clock once started stays")

    def test_a_job_seen_late_still_has_its_warnings_time(self):
        cfg = {"idle_hours": 2, "cancel_after_hours": 6, "cancel_warn_hours": 1, "notify_medium": "slack"}
        self.assertEqual(report.idle_reach(cfg), 3 * 3600)
        self.assertEqual(report.idle_reach({**cfg, "cancel_after_hours": 3.5}), 2.5 * 3600)
        self.assertEqual(
            report.idle_reach({**cfg, "cancel_after_hours": 2, "notify_medium": "none"}), 3 * 3600
        )

    def test_a_record_no_run_saw_for_a_window_starts_afresh(self):
        # Runs failed for longer than the window: whether the job was busy meanwhile is
        # unknown, so its old since and warning must not cancel it at once.
        state, j = {}, self.job("1", 7200, [("n", 0)])
        state["1"] = {"since": 0, "notified": 100, "warned": 200, "seen": 1000}
        report.track_idle([j], state, now=1000 + 7201, window=7200)
        self.assertEqual(state["1"], {"since": 1001, "warned": None, "notified": None, "seen": 8201})
        old = {"1": {"since": 0, "notified": 100}}  # a record from before "seen" existed
        report.track_idle([j], old, now=5000, window=7200)
        self.assertIsNone(old["1"]["notified"])

    def test_a_persons_jobs_are_one_group_most_gpus_first(self):
        a, b = self.job("a", 7200, [("n", 0)]), self.job("b", 7200, [("n", 1), ("n", 2)])
        c = dict(self.job("c", 7200, [("n", 3)]), user="v")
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
                        "idle": False,
                        "idle_gpus": 0,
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
        # One noun for these jobs in the notification, the card and the thread (owner,
        # 2026-11-27).
        for shown in (text, rich.read(summary), rich.read(thread[0][1])):
            self.assertIn(report.IDLE_JOB, shown)
        self.assertIn(f"*{report.DOWN_TITLE}*", rich.read(summary))
        self.assertNotIn("<@", str(summary) + str(thread), "a record names, never mentions")
        # The time the card stands for, in its header (owner 2026-11-30: small print went unseen).
        when = report.datetime.fromtimestamp(data["now"])
        self.assertTrue(summary[0]["text"]["text"].endswith(f"{when:%Y-%m-%d %H:%M} 기준"), summary[0])
        self.assertNotIn("기준", rich.read(summary[1:]))

    def test_every_status_message_shows_gpu_hours_alike(self):
        """Owner 2026-12-03: the day message, the day's summary and the week each show the
        GPU-hours their window held by person (collect_hours: today so far, the day, the
        week), the same part, the same row ("260시간 (유휴 12%)"), the first cards.TOP;
        never GPUs held now, nor a list of idle hours alone."""
        from cluster_tools import cards

        rows = [
            {"user": f"u{i}", "held": float(h), "idle": h / 4}
            for i, h in enumerate((300, 9.5, 120, 0.02, 40, 70, 12))
        ]
        part = rich.read(report.hours_part(rows))
        self.assertEqual(part.splitlines(), [cards.TOP_TITLE, "- u0: GPU 300시간 (유휴 25%)", "- u2: GPU 120시간 (유휴 25%)",
                                             "- u5: GPU 70시간 (유휴 25%)", "- u4: GPU 40시간 (유휴 25%)",
                                             "- u6: GPU 12시간 (유휴 25%)"])  # fmt: skip
        self.assertEqual(len(part.splitlines()) - 1, cards.TOP)
        self.assertEqual(
            rich.read(report.hours_part([rows[1]])).splitlines()[1], "- u1: GPU 9.5시간 (유휴 25%)"
        )
        self.assertIn("GPU 잡 없음", rich.read(report.hours_part([rows[3]])), "0.0 hours is no row")

        def job(jid, user, gpus):
            return {"id": jid, "label": jid, "user": user, "runtime": 60, "gpus": [("g", i) for i in range(gpus)],
                    "gpu_type": "a10", "qos": "normal", "partition": "p", "util": 50.0, "mem_gib": 1.0,
                    "mem_known": 1, "idle": False, "idle_gpus": 0}  # fmt: skip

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
            {"user": "bob", "label": "프로세스 rsync", "gpus": []},
        ]
        self.assertEqual(cards.TITLES["cancelled"], "자동 취소 잡과 프로세스")
        self.assertIn("자동 취소 잡과 프로세스 2개 (alice, bob)", report.hour_line(data, ended))
        summary = rich.read(report.day_summary("2026-12-02", [report.day_sample(data, ended)])[1])
        self.assertIn("자동 취소 잡과 프로세스\n- alice: `9001`\n- bob: `프로세스 rsync`", summary)

    def test_a_days_window_is_its_midnights_or_now(self):
        start, end = report.day_window("2026-12-02")
        self.assertEqual(end - start, 86400)
        self.assertEqual(report.day_window("2026-12-02", start + 3600), (start, start + 3600))

    def test_hours_are_counted_over_the_window_at_its_end(self):
        asked = []

        class Prom:
            def query(self, expr, at=None):
                asked.append((expr, at))
                return [{"metric": {"user": "a"}, "value": [0, "60" if "<=" not in expr else "15"]}]

        rows = report.collect_hours(Prom(), 5, 1000, 1000 + 90 * 60)
        self.assertEqual(rows, [{"user": "a", "held": 60.0, "idle": 15.0}])
        self.assertTrue(all("[90m:1m]" in e and at == 1000 + 90 * 60 for e, at in asked), asked)
        self.assertIn("<= 0.05", asked[1][0])

    def test_every_pending_reason_is_shown(self):
        """The waiting jobs' reasons were cut to the two most common."""
        reasons = report.Counter({"Priority": 3, "Resources": 2, "QOSMaxGRESPerUser": 1})
        rows = rich.read(
            report.pending_section({"alice": {"jobs": 6, "gpus": 6, "reasons": reasons, "wait": 60}})
        )
        for reason in ("우선순위", "자원 부족", "QoS 사용자별 GPU 한도 도달"):
            self.assertIn(reason, rows, "each reason, in Korean (vocab.PENDING_REASON_KO)")

    def test_an_idle_job_leaves_everyone_in_the_per_person_table(self):
        """The per-person table lists every running GPU job, not the idle section's last
        owner's jobs (owner 2026-11-26: with one job leaving its GPUs idle, the thread showed only it)."""

        def gpu_job(jid, user, idle):
            return {"id": jid, "label": jid, "user": user, "runtime": 7200, "gpus": [("gpu1", int(jid))],
                    "gpu_type": "a10", "qos": "normal", "partition": "p", "util": 0.0 if idle else 80.0,
                    "mem_gib": 1.0, "mem_known": 1, "idle": idle, "idle_gpus": 1 if idle else 0}  # fmt: skip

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


CONFIG = {"channel": "#gpu", "idle_hours": 2, "idle_util_threshold": 1,
          "notice_repeat_hours": {"resource": 24}, "cancel_after_hours": 0, "prometheus_url": "",
          "slack_token": "t", "user_map": {"alice": "UALICE", "bob": "UBOB"}, "email_domain": "",
          "admin_channel": "#admin", "admin_mention": "",
          "repeat_idle_gpu_hours": 50, "repeat_idle_share": 0.5, "repeat_weeks": 2,
          "cancel_warn_hours": 1,
          "people": [], "holds_on": False, "stale_days": 60,
          "io_mounts": ["/home"], "io_share": 0.4, "io_minutes": 15, "io_busy": 0.9}  # fmt: skip


def idle_job(jid, user):
    return {"id": jid, "label": jid, "user": user, "gpus": [("gpu1", 0)], "gpu_type": "a10", "runtime": 9000,
            "qos": "normal", "partition": "p", "util": 0.0, "mem_gib": 1.0, "mem_known": 1, "idle": True,
            "idle_gpus": 1}  # fmt: skip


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
                    mock.patch.object(report, "pin_only", lambda *a: kept["pinned"].append(a[1:])), \
                    mock.patch.object(report, "append", append), \
                    mock.patch.object(report.time, "time", lambda: now), \
                    mock.patch.object(report, "Slack", Slack):  # fmt: skip
                codes.append(report.main())
        return dms, kept, codes

    def test_state_is_saved_when_a_notification_fails(self):
        idle = [idle_job("1", "alice"), idle_job("2", "bob")]
        with tempfile.TemporaryDirectory() as d:
            dms, _, codes = self.run_hours(d, [NOW], idle, fail={"UBOB"})
            self.assertEqual(codes, [1])
            state = json.loads(Path(f"{d}/state.json").read_text())
            # alice was told and is not told again next run; bob was not, so he is retried.
            self.assertEqual((state["idle"]["1"]["notified"], state["idle"]["1"]["missed"]), (NOW, {}))
            self.assertEqual(state["idle"]["2"]["notified"], NOW, "tried: the rule's clock runs")
            self.assertEqual(
                (list(state["idle"]["2"]["missed"]), list(state["told"])), (["notified"], ["alice"])
            )
            self.assertEqual([m for m, _ in dms].count("UALICE"), 1)
            dms, _, _ = self.run_hours(d, [NOW + 3600], idle, fail={"UBOB"})
            self.assertNotIn("UALICE", [m for m, _ in dms])
            self.assertEqual(Path(f"{d}/state.json").stat().st_mode & 0o777, 0o600)

    def test_one_message_a_day_a_record_an_hour_and_the_days_summary_after_midnight(self):
        """Decision 12 (2026-11-28): 24 posts a day became one message, edited hourly; each
        hour's full record is appended under it once and never touched again, the summary
        included (owner 2026-11-29: an edit never takes a record away)."""
        midnight = report.datetime.fromtimestamp(NOW).replace(hour=0, minute=0, second=0).timestamp()
        hours = [midnight + 3600 * h for h in (2, 3, 4)]
        with tempfile.TemporaryDirectory() as d:
            dms, kept, codes = self.run_hours(d, hours, [idle_job("1", "alice")])
            self.assertEqual(codes, [0, 0, 0])
            appended, pinned = kept.pop("appended"), kept.pop("pinned")
            self.assertEqual({p[:3] for p in pinned}, {("C", key, report.DAY_KEY) for key in kept},
                             "today's message pinned every run, the earlier days' pins taken off")  # fmt: skip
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
            self.assertEqual(
                [m for m, _ in dms], ["UALICE"], "told by DM, once (the resource tier, a day here)"
            )
            dms, kept2, _ = self.run_hours(d, [midnight + 86400 + 600], [idle_job("1", "alice")])
            summary = kept2[key][0]
            self.assertTrue(summary[0].startswith(f"{report.DAY_TITLE} "), summary[0])
            self.assertIn("GPU 최대", summary[0], "the day's summary, under the day message's own title")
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

        def query(expr):
            seen = "count_over_time(" in expr
            return [{"metric": {"host": "n", "gpu": str(i), "device": f"nvidia{i}"}, "value": [0, str(v if seen else 0)]}
                    for i, v in enumerate((120, 108, 107, 5))]  # fmt: skip

        self.assertEqual(
            report.collect_gpus(mock.Mock(query=query), 7200)["util_max"], {("n", 0): 0, ("n", 1): 0}
        )


class ConfigTests(unittest.TestCase):
    BASE = {"slack_token": "t", "channel": "#c", "prometheus_url": "", "idle_hours": 2,
            "idle_util_threshold": 0,
            "cancel_after_hours": 0, "user_map": {},
            "email_domain": "", "state_file": "/nonexistent", "admin_channel": "#admin", "admin_mention": "",
            "repeat_idle_gpu_hours": 50, "repeat_idle_share": 0.5, "repeat_weeks": 2,
            "cancel_warn_hours": 1,
            "people": ["alice"], "holds_on": False, "stale_days": 60,
            "io_mounts": ["/home"], "io_share": 0.4, "io_minutes": 15, "io_busy": 0.9}  # fmt: skip

    def load(self, **change):
        with tempfile.TemporaryDirectory() as d:
            Path(f"{d}/c.json").write_text(json.dumps(dict(self.BASE, **change)))
            return report.load_config(f"{d}/c.json")

    def test_a_config_written_before_the_io_notices_still_loads_and_tells_no_one(self):
        old = {k: v for k, v in self.BASE.items() if not k.startswith("io_")}
        with tempfile.TemporaryDirectory() as d:
            Path(f"{d}/c.json").write_text(json.dumps(old))
            cfg = report.load_config(f"{d}/c.json")
        self.assertEqual(cfg["io_mounts"], [])
        self.assertNotIn("io_share", cfg, "2026-12-09: the share is Prometheus' (io_report.judged_share)")

    def test_a_config_written_before_disk_time_still_loads(self):
        """Before 2026-12-01 io_mounts mapped each mount to its throughput and io_top_jobs
        picked a node's jobs: a host gets the package before its role rewrites the config."""
        cfg = self.load(io_mounts={"/home": {"read_bps": 100, "write_bps": 80}}, io_top_jobs=3)
        self.assertEqual(cfg["io_mounts"], ["/home"])
        self.assertNotIn("io_top_jobs", cfg)

    def test_a_config_with_the_retired_ways_to_tell_still_loads_and_ignores_them(self):
        """notify, disk_notify and disk_fill_mentions retired (decision 12), disk_fill and
        disk_fill_top (owner 2026-12-01): a host gets the package before its role rewrites
        the config."""
        cfg = self.load(notify=["mention"], disk_notify=["mention"], disk_fill_mentions=3, disk_fill=0.8,
                        disk_fill_top=5)  # fmt: skip
        self.assertNotIn("disk_fill", cfg)
        self.assertNotIn("disk_fill_top", cfg)

    def test_a_good_config_loads(self):
        self.assertEqual(self.load()["channel"], "#c")
        self.assertEqual(self.load(cancel_after_hours=24)["cancel_after_hours"], 24)

    def test_the_tier_table_replaces_each_tools_repeat(self):
        """Owner 2026-12-03: one table of tiers; a config still carrying the four repeats
        (written before its role was rerun) loads, and they are never read."""
        self.assertEqual(self.load()["notice_repeat_hours"], {}, "every tier's default")
        old = self.load(notify_repeat_hours=0, disk_repeat_days=7, io_repeat_hours=6, ssh_repeat_hours=24)
        self.assertFalse(
            {"notify_repeat_hours", "disk_repeat_days", "io_repeat_hours", "ssh_repeat_hours"} & set(old)
        )
        self.assertEqual(
            self.load(notice_repeat_hours={"resource": 2})["notice_repeat_hours"], {"resource": 2}
        )

    def test_each_mistake_is_named_before_anything_runs(self):
        for change, word in (({"idle_hours": "2"}, "idle_hours"),
                             ({"cancel_after_hours": 1}, "exceed"),
                             ({"cancel_after_hours": 12, "cancel_warn_hours": 10}, "cancel_warn_hours"),
                             ({"channel": None}, "channel"),
                             ({"notice_repeat_hours": {"resource": 0}}, "notice_repeat_hours"),
                             ({"notice_repeat_hours": {"daily": 1}}, "unknown tiers"),
                             ({"notice_repeat_hours": 1}, "notice_repeat_hours"), ({"people": "alice"}, "people"),
                             ({"io_minutes": 2}, "io_minutes"),
                             ({"io_busy": 0}, "io_busy"), ({"io_mounts": ["home"]}, "io_mounts")):  # fmt: skip
            with self.subTest(change=change), self.assertRaisesRegex(report.ConfigError, word):
                self.load(**change)

    def test_a_damaged_state_file_is_a_fresh_start(self):
        with tempfile.TemporaryDirectory() as d:
            for text in ("[1]", "{bad", '{"idle": [], "users": 3}',
                         '{"idle": {"1": {"since": "x"}, "2": {"since": 5, "notified": null},'
                         ' "3": {"since": 5}, "4": {"since": true, "notified": null}}}'):  # fmt: skip
                Path(f"{d}/s").write_text(text)
                state = report.load_state(f"{d}/s")
                self.assertEqual(set(state), {"idle", "told", "users", "day", "io_recorded"})
                self.assertEqual(state["day"], {})
                self.assertEqual(set(state["idle"]) - {"2"}, set())


def rich_text(call):
    """What a DM call (slack.dm(member, text, blocks, ...)) shows: its text and blocks."""
    return " ".join([str(a) for a in call.args[1:]])


class CancelTests(unittest.TestCase):
    """Cancelling: any job, batch or interactive, and only once its owner was told and
    warned in earlier runs; one warning per person for all their jobs about to go."""

    CFG = {"cancel_after_hours": 24, "channel": "#c", "idle_hours": 2,
           "idle_util_threshold": 0, "cancel_warn_hours": 1}  # fmt: skip

    def job(self, jid, notified, warned=None, user="u"):
        state = {"since": NOW - 30 * 3600, "notified": notified}
        if warned is not None:
            state["warned"] = warned
        return {"id": jid, "label": jid, "user": user, "gpus": [("n", 0)], "runtime": 9, "state": state}

    def run_act(self, jobs, due=(), member="UU", after=("CANCELLED", "COMPLETING"), **cfg):
        """AFTER: the state Slurm's record of a job shows once it was scancelled."""
        self.slack = mock.Mock()
        self.slack.post.return_value = "ts"
        self.told = {}
        report_data = {"idle": jobs, "due": list(due), "told": self.told}
        self.failures = []
        owners = {j["id"]: j["user"] for j in jobs}

        gone = set()

        def slurm_answer(*cmd):
            if cmd[0] == "scancel":
                gone.update(cmd[1:])
            if cmd[:4] != ("scontrol", "--json", "show", "jobs"):
                return ""
            return job_reply(cmd[-1], *(after if cmd[-1] in gone else ("RUNNING",)), user=owners.get(cmd[-1]))

        with mock.patch.object(report, "slack_id", lambda *a: member), \
                mock.patch.object(report, "run", side_effect=slurm_answer) as run, mock.patch("sys.stderr"):  # fmt: skip
            self.cancelled = report.act(
                report_data, dict(self.CFG, **cfg), self.slack, {}, NOW, self.failures
            )
        self.slurm_calls = [c.args for c in run.call_args_list]
        return [c.args[1] for c in run.call_args_list if c.args[0] == "scancel"]

    def test_warned_first_then_cancelled_in_a_later_run(self):
        j = self.job("7", NOW - 3600)
        self.assertEqual(self.run_act([j]), [], "told but not yet warned: warned now, not cancelled")
        self.assertEqual(j["state"]["warned"], NOW)
        self.assertEqual(self.run_act([self.job("7", NOW - 3600, warned=NOW - 600)]), ["7"])

    def test_one_warning_per_person_for_all_their_jobs(self):
        jobs = [self.job("7", NOW - 3600), self.job("8", NOW - 3600), self.job("9", NOW - 3600, user="v")]
        self.run_act(jobs)
        texts = [c.args[1] for c in self.slack.dm.call_args_list]
        self.assertEqual(len(texts), 2, "one DM to u, one to v")
        self.assertTrue(texts[0].startswith("자동 취소 예정 잡: 2개\n- `7`"), texts[0])

    def test_a_job_warned_this_run_is_not_in_its_reminder_too(self):
        """Owner 2026-12-01: no fact twice through two paths. A job due its warning and its
        owner due a reminder in the same run: the warning alone tells of it; a job of
        theirs not near its cancel is still in the reminder."""
        near = self.job("7", NOW - 3600)
        young = dict(self.job("8", NOW - 3600), state={"since": NOW - 3 * 3600, "notified": NOW - 3600})
        self.run_act([near, young], due=["u"])
        kinds = [c.kwargs["kind"] for c in self.slack.dm.call_args_list]
        self.assertEqual(sorted(kinds), ["idle", "idle-cancel-warning"])
        reminder = next(c for c in self.slack.dm.call_args_list if c.kwargs["kind"] == "idle")
        self.assertIn("`8`", rich_text(reminder))
        self.assertNotIn("`7`", rich_text(reminder))
        self.run_act([self.job("9", NOW - 3600)], due=["u"])
        self.assertEqual([c.kwargs["kind"] for c in self.slack.dm.call_args_list], ["idle-cancel-warning"])

    def test_marked_where_only_an_administrator_writes_then_cancelled(self):
        """The job's AdminComment carries the rule's mark before its scancel: the MailProg
        (job_notice) then sends no end notice of its own (owner 2026-12-01)."""
        from cluster_tools import vocab

        self.assertEqual(self.run_act([self.job("7", NOW - 3600, warned=NOW - 600)]), ["7"])
        self.assertEqual(self.slurm_calls, [("scontrol", "--json", "show", "jobs", "7"),
                                            ("scontrol", "update", "JobId=7",
                                             f"AdminComment={vocab.rule_cancel_comment('gpu-idle')}"),
                                            ("scancel", "7"), ("scontrol", "--json", "show", "jobs", "7")])  # fmt: skip
        self.assertTrue(vocab.rule_cancelled(vocab.rule_cancel_comment("gpu-idle")))
        self.assertFalse(vocab.rule_cancelled("a note of an admin"))

    def test_a_mark_that_fails_is_said_and_the_cancel_goes_on(self):
        def run(*cmd):
            if cmd[:2] == ("scontrol", "update"):
                raise slurm.Failed("scontrol: Access/permission denied")
            asked.append(cmd[0])
            state = "CANCELLED" if "scancel" in asked else "RUNNING"
            return job_reply(cmd[-1], state, user="u") if cmd[0] == "scontrol" else ""

        asked = []
        with mock.patch.object(report, "slack_id", lambda *a: "UU"), mock.patch.object(report, "run", run):
            failures = []
            done = report.act({"idle": [self.job("7", NOW - 3600, warned=NOW - 600)], "due": [], "told": {}},
                              dict(self.CFG), mock.Mock(), {}, NOW, failures)  # fmt: skip
        self.assertEqual([j["id"] for j in done], ["7"])
        self.assertTrue([f for f in failures if f.startswith("marking 7")], failures)

    def test_a_cancel_counts_only_once_slurms_record_says_cancelled(self):
        """scancel exits 0 for a job that had ended by itself or that Slurm does not
        know (Slurm 26.05.6 src/scancel/scancel.c, _cancel_job_id): the rule then says
        nothing was cancelled, and a job still running after it is a failure."""
        j = self.job("7", NOW - 3600, warned=NOW - 600)
        self.assertEqual(self.run_act([j], after=("COMPLETED",)), ["7"])
        self.assertEqual((self.cancelled, self.failures), ([], []), "ended by itself: no cancel, no DM")
        self.slack.dm.assert_not_called()
        self.run_act([dict(j)], after=())
        self.assertEqual((self.cancelled, self.failures), ([], []), "Slurm has no record of it")
        self.run_act([dict(j)], after=("RUNNING",))
        self.assertEqual(self.cancelled, [])
        self.assertEqual(self.failures, ["scancel 7 exited 0 and the job is RUNNING"])

    def test_a_cancel_whose_job_cannot_be_read_back_is_not_counted_and_is_said(self):
        def run(*cmd):
            asked.append(cmd[0])
            if cmd[:3] == ("scontrol", "--json", "show"):
                if "scancel" in asked:
                    raise slurm.Failed("scontrol: slurmctld does not answer")
                return job_reply(cmd[-1], "RUNNING", user="u")
            return ""

        asked = []
        with mock.patch.object(report, "slack_id", lambda *a: "UU"), mock.patch.object(report, "run", run):
            failures = []
            done = report.act({"idle": [self.job("7", NOW - 3600, warned=NOW - 600)], "due": [], "told": {}},
                              dict(self.CFG), mock.Mock(), {}, NOW, failures)  # fmt: skip
        self.assertEqual(done, [])
        self.assertTrue(failures and failures[0].startswith("reading 7 after its scancel"), failures)

    def test_batch_and_interactive_alike(self):
        batch = dict(self.job("7", NOW - 3600, warned=NOW - 600), interactive=False)
        self.assertEqual(self.run_act([batch]), ["7"])

    def test_a_cancel_is_told_to_its_owner_by_dm_and_named_in_no_channel(self):
        self.run_act(
            [self.job("7", NOW - 3600, warned=NOW - 600), self.job("8", NOW - 3600, warned=NOW - 600)]
        )
        self.assertEqual([j["id"] for j in self.cancelled], ["7", "8"])
        [dm] = self.slack.dm.call_args_list
        self.assertEqual(dm.kwargs["kind"], "idle-cancelled")
        self.assertIn("`7`", dm.args[1])
        self.slack.post.assert_not_called()

    def test_each_dm_states_the_criterion_the_measure_and_what_follows(self):
        """Owner 2026-12-05: a DM that judges a job says by which figures. The three
        steps share one frame: how many jobs, each with how long its GPUs have been idle
        by the rule's clock, the highest any reached in the window and when it goes,
        then the criteria the rule's settings give."""
        cfg = dict(self.CFG, cancel_after_hours=6, idle_util_threshold=5)
        job = dict(self.job("7", NOW - 3600), runtime=5 * 3600, util_peak=3.0,
                   state={"since": NOW - 3 * 3600 - 600, "notified": NOW - 3600})  # fmt: skip
        at = time.strftime("%H:%M", time.localtime(NOW + 3 * 3600 - 600))
        criteria = (
            "**기준**\n- GPU 유휴: 할당 GPU 모두 사용률 5% 이하로 2시간 넘게\n- 자동 취소: GPU 유휴 6시간"
        )
        measured = (
            "- `7`: GPU 1장, 5시간째 실행 중\n  - GPU 유휴: 3시간 10분째\n  - 최근 2시간 최대 사용률: 3%\n"
        )
        self.assertEqual(report.idle_text("notice", [job], cfg, NOW),
                         f"해당 잡: 1개\n{measured}  - 자동 취소 예정: {at} (유휴 지속 시)\n\n{criteria}")  # fmt: skip
        self.assertEqual(report.idle_text("warning", [job], cfg, NOW),
                         f"자동 취소 예정 잡: 1개\n{measured}  - 자동 취소 예정: {at} (유휴 지속 시)\n\n{criteria}")  # fmt: skip
        self.assertEqual(
            report.idle_text("cancelled", [job], cfg, NOW),
            "자동 취소된 잡: 1개\n- `7`: GPU 1장, 5시간 실행 후 취소\n  - GPU 유휴: 3시간 10분\n"
            f"  - 최근 2시간 최대 사용률: 3%\n\n{criteria}",
        )
        off = report.idle_text("notice", [job], dict(cfg, cancel_after_hours=0), NOW)
        self.assertNotIn("자동 취소", off, "no cancel, no word of one")
        self.assertEqual(rich.problems(rich.blocks(off)), [])

    def test_told_once_per_person_and_every_job_of_theirs_counts_as_told(self):
        jobs = [self.job("7", None), self.job("8", None)]
        self.run_act(jobs, due=["u"], cancel_after_hours=0)
        self.assertEqual(self.slack.dm.call_count, 1, "one DM for both jobs")
        self.assertEqual(self.told, {"u": NOW})
        self.assertEqual([j["state"]["notified"] for j in jobs], [NOW, NOW])

    def rounds(self, send, token="t"):
        """A job idle from NOW - 2 h under a cancel at 6 h warned 1 h ahead, a run an hour,
        each DM sent by SEND (None: delivered): (hours from NOW at which it was cancelled,
        [(hour, kind, untold)] of the DMs tried, the job's state)."""
        job = dict(self.job("7", None), state={"since": NOW - 2 * 3600, "notified": None})
        cancelled, tried, told = [], [], {}
        chat = mock.Mock(token=token)
        for hour in range(6):
            now = NOW + hour * 3600

            def dm(member, *_, kind, login, untold=False, hour=hour):
                tried.append((hour, kind, untold))
                if send:
                    raise send

            def slurm_answer(*cmd, hour=hour):
                if cmd[0] == "scancel":
                    cancelled.append(hour)
                return (
                    job_reply(cmd[-1], "CANCELLED" if cancelled else "RUNNING", user="u")
                    if cmd[1] == "--json"
                    else ""
                )

            chat.dm = dm
            with (
                mock.patch.object(report, "slack_id", lambda *a: "UU"),
                mock.patch.object(report, "run", slurm_answer),
            ):
                report.act({"idle": [job], "due": [] if "u" in told else ["u"], "told": told},
                           dict(self.CFG, cancel_after_hours=6), chat, {}, now, [])  # fmt: skip
            if cancelled:
                break
        return cancelled, tried, job["state"]

    def test_the_cancel_follows_the_notices_tried_whether_or_not_they_arrived(self):
        """Owner 2026-12-07: every automatic measure runs even when its notice could not be
        delivered. Slack away or the owner not linked to it: the notice and the warning
        are tried at the same hours, the cancel comes at the same hour, and the
        administrators' log of the last DM says the notices before it reached no one."""
        delivered = [(0, "idle", False), (3, "idle-cancel-warning", False), (4, "idle-cancelled", False)]
        self.assertEqual(self.rounds(None)[:2], ([4], delivered))
        for error in (
            report.NotDelivered("u is not linked", code="unlinked"),
            RuntimeError("Slack is away"),
            OSError("x"),
        ):
            with self.subTest(error=error):
                cancelled, tried, state = self.rounds(error)
                self.assertEqual(cancelled, [4])
                self.assertEqual([t for t in tried if t[1] != "idle"],
                                 [(3, "idle-cancel-warning", False), (4, "idle-cancelled", True)])  # fmt: skip
                self.assertEqual(
                    [t[0] for t in tried if t[1] == "idle"][:3], [0, 1, 2], "tried again each run"
                )
                self.assertEqual(
                    (state["notified"], state["warned"]), (NOW, NOW + 3 * 3600), "the first attempts"
                )

    def test_the_hourly_reminder_does_not_put_the_cancel_off(self):
        """2026-12-07: each reminder counted as the job's notice, so the notice was always of
        this run and no job was cancelled while its owner was reminded every hour."""
        job = dict(self.job("7", NOW - 4 * 3600, warned=NOW - 3600))
        self.assertEqual(self.run_act([job], due=["u"]), ["7"])
        self.assertEqual(
            [c.kwargs["kind"] for c in self.slack.dm.call_args_list], ["idle-cancelled"], "one DM"
        )

    def test_no_token_is_a_notice_missed_and_a_dry_run_none(self):
        """Without a token nothing can be sent: each notice counts as tried and missed
        (notices.attempt), so the cancel comes at its hour, and nothing is sent after it.
        A dry run tried nothing and records nothing."""
        cancelled, tried, state = self.rounds(None, "")
        self.assertEqual((cancelled, tried), ([4], []))
        self.assertEqual((state["notified"], state["warned"]), (NOW, NOW + 3 * 3600))
        self.assertEqual(state["missed"], {"notified": "off", "warned": "off"})
        cancelled, _, state = self.rounds(report.NotDelivered("printed", code="dry_run"), "t")
        self.assertEqual((cancelled, state["notified"], state.get("warned")), ([], None, None))

    def test_cancelled_once_its_warning_was_tried_in_an_earlier_run(self):
        """The warning alone holds a cancel back; the reminder, which repeats by its own
        tier (notice_repeat_hours), never does."""
        self.assertEqual(self.run_act([self.job("7", None, warned=NOW - 600)]), ["7"], "no reminder tried")
        self.assertEqual(self.run_act([self.job("7", NOW - 3600)]), [], "no warning tried")
        self.assertEqual(self.run_act([self.job("7", None)], cancel_warn_hours=0), ["7"], "no warning step")

    def test_a_reminder_tier_of_a_day_does_not_put_the_cancel_off(self):
        """A job warned at hour 3 of a cancel at hour 4 goes at hour 4, while its owner,
        reminded of another job ten minutes earlier, is not due a reminder for a day."""
        job = dict(self.job("7", None), state={"since": NOW - 2 * 3600, "notified": None})
        told, cancelled = {"u": NOW - 600}, []
        repeat = report.notices.repeat_seconds("gpu-idle", {"resource": 24})
        for hour in range(8):
            now = NOW + hour * 3600

            def slurm_answer(*cmd):
                if cmd[0] == "scancel":
                    cancelled.append(hour)
                return (
                    job_reply(cmd[-1], "CANCELLED" if cancelled else "RUNNING", user="u")
                    if cmd[1] == "--json"
                    else ""
                )

            due = report.notices.due(["u"], told, now, repeat, leeway=report.RUN_LEEWAY)
            with (
                mock.patch.object(report, "slack_id", lambda *a: "UU"),
                mock.patch.object(report, "run", slurm_answer),
            ):
                report.act({"idle": [job], "due": due, "told": told}, dict(self.CFG, cancel_after_hours=6),
                           mock.Mock(token="t"), {}, now, [])  # fmt: skip
            if cancelled:
                break
        self.assertEqual(cancelled, [4])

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
                job_reply(cmd[-1], "CANCELLED" if "scancel" in order else "RUNNING", user="u")
                if cmd[1] == "--json"
                else ""
            )

        jobs = [self.job("7", NOW - 3600, warned=NOW - 600), self.job("8", None)]
        jobs[1]["state"]["since"] = NOW - 23 * 3600  # due its warning this run
        with mock.patch.object(report, "slack_id", lambda *a: "UU"), mock.patch.object(report, "run", slurm_answer), \
                mock.patch("sys.stderr"):  # fmt: skip
            report.act({"idle": jobs, "due": ["u"], "told": {}}, dict(self.CFG), slack, {}, NOW, [])
        self.assertEqual(order[0], "scancel", order)
        self.assertIn("dm", order)

    def test_a_job_id_now_of_another_person_is_not_cancelled(self):
        """Slurm's ids start again (a new controller state): the job the rule judged is
        named by its owner too, and another person's job with its id is refused."""

        def slurm_answer(*cmd):
            return job_reply(cmd[-1], "RUNNING", user="someone-else") if cmd[1] == "--json" else ""

        failures = []
        with mock.patch.object(report, "slack_id", lambda *a: "UU"), \
                mock.patch.object(report, "run", side_effect=slurm_answer) as run:  # fmt: skip
            done = report.act({"idle": [self.job("7", NOW - 3600, warned=NOW - 600)], "due": [], "told": {}},
                              dict(self.CFG), mock.Mock(token="t"), {}, NOW, failures)  # fmt: skip
        self.assertEqual(done, [])
        self.assertNotIn("scancel", [c.args[0] for c in run.call_args_list])
        self.assertEqual(failures, ["7 is not cancelled: it is someone-else's, not u's"])


class WeeklyTests(unittest.TestCase):
    """The weekly summary: GPU-hours held and idle per person, the top by
    GPU-hours named as text; a person over both thresholds for repeat_weeks weeks running is
    reported to the administrators, with their numbers and what to do."""

    CFG = {"repeat_weeks": 2, "repeat_idle_gpu_hours": 50, "repeat_idle_share": 0.5}

    class Prom:
        def query(self, expr, at=None):
            idle = "<=" in expr
            values = {"alice": 40 if idle else 100, "bob": 90 if idle else 120, "carol": 0 if idle else 30}
            return [{"metric": {"user": u}, "value": [0, str(v)]} for u, v in values.items()]

    def test_the_summary_lists_the_top_by_gpu_hours_mentioning_no_one(self):
        """Owner, 2026-11-28: the weekly summary mentions no one; it names the top people
        by GPU-hours, as plain names, each with their idle share. Owner 2026-12-01: no
        list ranked by idle hours."""
        rows = report.collect_week(self.Prom(), 0)
        self.assertEqual([r["user"] for r in rows], ["bob", "alice", "carol"], "the most held first")
        text, blocks = report.render_week(rows, 5, top=2, now=7 * 86400)
        self.assertIn("GPU 할당 250시간, GPU 유휴 130시간 (52%)", text)
        self.assertEqual(
            blocks[0]["text"]["text"], ":bar_chart: 주간 GPU 사용 현황  1970-01-01 09:00 ~ 1970-01-08 09:00"
        )
        self.assertTrue(text.startswith("주간 GPU 사용 현황 1970-01-01 09:00 ~ 1970-01-08 09:00: "), text)
        body = rich.read([b for b in blocks if b["type"] not in ("header", "context")])
        self.assertIn("*GPU 할당 시간*\n250시간", body, "the label names the measure, the value the hours")
        self.assertIn("*GPU 유휴 시간*\n130시간 (52%)", body)
        top = body[body.index(cards.TOP_TITLE) :]
        self.assertEqual(
            top.splitlines()[1:3], ["- bob: GPU 120시간 (유휴 75%)", "- alice: GPU 100시간 (유휴 40%)"]
        )
        self.assertNotIn("GPU시간", body + text, "one unit, hours, under a label that names GPUs")
        self.assertNotIn("유휴 시간 상위", body)
        self.assertNotIn("<@", str(blocks) + text, "no mention")
        note = rich.read([b for b in blocks if b["type"] == "context"])
        self.assertIn("5% 이하", note, "the threshold the hours were counted at, not a fixed 0%")
        self.assertNotIn("멘션", note)
        self.assertEqual(report.util_at_most(0), "0%", "nothing is under 0%")
        self.assertEqual(report.util_at_most(5), "5% 이하")
        _, zero = report.render_week(rows, 0)
        self.assertNotIn("0% 이하", rich.read(zero))

    def test_a_streak_of_heavy_weeks_is_reported_and_a_rerun_replaces_its_week(self):
        weeks = {}
        heavy = [{"user": "bob", "held": 120.0, "idle": 90.0}]
        report.remember_week(weeks, heavy, 0)
        self.assertEqual(report.repeaters(weeks, self.CFG), [])
        report.remember_week(weeks, heavy, 3 * 86400)  # run again by hand the same week
        self.assertEqual(len(weeks["bob"]), 1)
        report.remember_week(weeks, heavy, 7 * 86400)
        self.assertEqual(report.repeaters(weeks, self.CFG), ["bob"])
        report.remember_week(weeks, [], 14 * 86400)  # a week without jobs breaks it
        self.assertEqual(report.repeaters(weeks, self.CFG), [])
        text, blocks = report.render_repeaters(["bob"], {"bob": weeks["bob"][:2]}, [], self.CFG)
        self.assertIn("bob", text)
        shown = rich.read(blocks)
        self.assertIn("What to do", shown)
        self.assertIn("- week 1: 90 idle of 120 GPU-hours", shown)
        self.assertIn("50 idle GPU-hours and 50%", rich.read(blocks[-1:]))


if __name__ == "__main__":
    unittest.main()
