"""cluster_tools.gpu_diag_idle: which node a look takes or reserves, how a run is judged, and
what each outcome does to the node. dcgmi is a stand-in, and Slurm one that keeps nodes,
jobs and reservations by slurmctld's own rules (Cluster); nothing is run."""

import contextlib
import functools
import io
import json
import os
import random
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import gpu_diag_idle as gd  # noqa: E402
from cluster_tools import slurm  # noqa: E402

FIXTURES = ROOT / "tests/cluster-tools/fixtures/slurm-25.11"
NOW = 1_800_000_000
HOUR = 3600
CFG = {"level": 2, "timeouts": {"1": 600, "2": 1200}, "period_days": 7,
       "reserved_nodes": 1, "overdue_days": 28, "drain_on_failure": True, "reservation_prefix": "gpu-diag"}  # fmt: skip


def node(name, state=("IDLE",), gres="gpu:a10:8(S:0-1)", reservation="", **more):
    return {"name": name, "state": list(state), "gres": gres, "reservation": reservation, **more}


def config(d, **more):
    """CFG with its files under D."""
    return {**CFG, "textfile_dir": f"{d}/prom", "textfile": "gpu-diag.prom", "metrics_file": f"{d}/keep/gpu-diag.prom",
            "state_file": f"{d}/state.json", "raw_dir": f"{d}/raw", **more}  # fmt: skip


def number(n):
    return {"set": True, "infinite": n is None, "number": n or 0}


# dcgmi diag -j as NVIDIA documents it, and as its source writes it.
def docs_shape(status):
    return json.dumps({"category": "Integration", "tests": [
        {"name": "pcie", "results": [{"entity_group": "GPU", "entity_id": 0, "status": "Pass"}]},
        {"name": "memory", "results": [{"entity_group": "GPU", "entity_id": 0, "status": status},
                                       {"entity_group": "GPU", "entity_id": 1, "status": "Pass"}]}]})  # fmt: skip


def source_shape(status):
    return json.dumps({"DCGM Diagnostic": {"version": "4.4", "test_categories": [
        {"category": "Hardware", "tests": [{"name": "diagnostic", "results": [{"entity_id": 0, "status": status}],
                                            "test_summary": {"status": status}}]}]}})  # fmt: skip


@functools.lru_cache(maxsize=None)
def recorded(name):
    return json.loads((FIXTURES / f"{name}.json").read_text())


class Cluster:
    """Slurm as the looks see it: whole nodes of 8 GPUs, the jobs on them and the reservations,
    each change taken or refused as slurmctld does (Slurm 26.11.1 src/slurmctld/reservation.c):
    a reservation is neither made nor moved over a running job that may end after its start
    (create_resv, update_resv: _job_overlap, ESLURM_NODES_BUSY), one that has begun keeps its
    start (ESLURM_RSV_ALREADY_STARTED), PURGE_COMP ends it once it stood that long without a
    job of its own (job_resv_check), and a job starts only where it ends before every
    reservation it does not name (job_test_resv). The records are the recorded fixtures', so
    they hold every field cluster_tools.slurm asks for."""

    def __init__(self, *names, now=NOW):
        self.now, self.jobs, self.holds, self.calls, self.diagnosed = now, {}, {}, [], []
        self.nodes = {n: {"flags": set(), "reason": "", "boot": now - 90 * gd.DAY} for n in names}
        self.verdicts, self.seconds, self.next_id = {}, 300, 1

    # what the site does

    def submit(self, name, limit, gpus=8, ends_after=None):
        """A job of GPUS GPUs for at most LIMIT seconds on NAME, which really ends after
        ENDS_AFTER: its id, or None where Slurm would not start it now."""
        used = sum(j["gpus"] for j in self.jobs.values() if j["node"] == name)
        end = self.now + limit if limit else None
        if used + gpus > 8 or self.nodes[name]["flags"] or any(
            r["node"] == name and r["start"] < (end or float("inf")) and self.now < r["end"] for r in self.holds.values()
        ):  # fmt: skip
            return None
        self.next_id += 1
        self.jobs[self.next_id] = {"node": name, "end": end, "gpus": gpus,
                                   "done": self.now + (ends_after or limit or 10**9)}  # fmt: skip
        return self.next_id

    def pass_time(self, seconds):
        self.now += seconds
        self.jobs = {i: j for i, j in self.jobs.items() if j["done"] > self.now}
        self.holds = {n: r for n, r in self.holds.items()
                      if self.now < r["end"] and not (r["purge"] and self.now - r["start"] >= r["purge"])}  # fmt: skip

    # what Slurm answers

    def inside(self, name):
        return next(
            (r for r, hold in self.holds.items() if hold["node"] == name and hold["start"] <= self.now), ""
        )

    def state(self, name):
        used = sum(j["gpus"] for j in self.jobs.values() if j["node"] == name)
        base = "IDLE" if not used else "ALLOCATED" if used == 8 else "MIXED"
        return [
            base,
            *sorted(self.nodes[name]["flags"]),
            *(["MAINTENANCE", "RESERVED"] if self.inside(name) else []),
        ]

    def busy_after(self, name, start):
        return any(j["node"] == name and (j["end"] is None or j["end"] > start) for j in self.jobs.values())

    def reply(self, kind, names):
        fixture = recorded("jobs" if kind == "reservations" else kind)
        meta = fixture["meta"]
        if kind == "nodes":
            records = [{**fixture["nodes"][0], "name": n, "state": self.state(n), "reason": self.nodes[n]["reason"],
                        "gres": "gpu:a10:8(S:0-1)", "reservation": self.inside(n), "boot_time": number(self.nodes[n]["boot"])}
                       for n in self.nodes if not names or n in names]  # fmt: skip
        elif kind == "jobs":
            records = [{**fixture["jobs"][0], "job_id": i, "job_state": ["RUNNING"], "nodes": j["node"],
                        "end_time": number(j["end"])} for i, j in self.jobs.items()]  # fmt: skip
        else:
            records = [{"name": n, "node_list": r["node"], "start_time": number(r["start"]), "end_time": number(r["end"])}
                       for n, r in self.holds.items()]  # fmt: skip
        return json.dumps({"meta": meta, "errors": [], kind: records})

    def when(self, text):
        return self.now if text == "now" else int(time.mktime(time.strptime(text, "%Y-%m-%dT%H:%M:%S")))

    def run(self, *cmd):
        if cmd[:4] == ("scontrol", "--all", "--json", "show"):
            return self.reply(cmd[4], cmd[5:])
        self.calls.append(cmd)
        args = dict(a.split("=", 1) for a in cmd[2:] if "=" in a)
        if cmd[1] == "delete":
            if self.holds.pop(args["ReservationName"], None) is None:
                raise slurm.Failed("scontrol: Reservation deletion failure: Requested reservation is invalid")
        elif cmd[1] == "create":
            start, flags = self.when(args["StartTime"]), args["Flags"].split(",")
            purge = next((int(f.split("=")[1]) * 60 for f in flags if f.startswith("PURGE_COMP=")), 0)
            if "IGNORE_JOBS" not in flags and self.busy_after(args["Nodes"], start):
                raise slurm.Failed("scontrol: Error creating the reservation: Requested nodes are busy")
            self.holds[args["ReservationName"]] = {"node": args["Nodes"], "start": start, "purge": purge,
                                                   "end": start + int(args["Duration"]) * 60}  # fmt: skip
        elif "ReservationName" in args:
            hold, start = self.holds[args["ReservationName"]], self.when(args["StartTime"])
            if hold["start"] <= self.now:
                raise slurm.Failed("scontrol: Error updating the reservation: Reservation already started")
            if self.busy_after(hold["node"], start):
                raise slurm.Failed("scontrol: Error updating the reservation: Requested nodes are busy")
            hold["end"] += start - hold["start"]
            hold["start"] = start
        else:
            self.nodes[args["nodename"]].update(flags={"DRAIN"}, reason=args["reason"])
        return ""

    def step(self, *cmd, timeout):
        args = dict(a.split("=", 1) for a in cmd[1:] if a.startswith("--") and "=" in a)
        name = args["--nodelist"]
        assert self.inside(name) == args["--reservation"], "a diagnosis outside its reservation"
        assert not [j for j in self.jobs.values() if j["node"] == name], "a diagnosis beside a job"
        # Its time limit must fit in what is left of the reservation, or the job never starts.
        assert self.now + int(args["--time"]) * 60 <= self.holds[args["--reservation"]]["end"]
        self.diagnosed.append((name, self.now))
        status = (self.verdicts.get(name) or ["Pass"]).pop(0) if self.verdicts.get(name) else "Pass"
        self.now += self.seconds
        return {"Pass": 0, "Fail": 226}.get(status, 1), docs_shape(status) if status != "Error" else "", ""

    # a look at it

    @contextlib.contextmanager
    def stood_in(self):
        clock = types.SimpleNamespace(time=lambda: self.now, strftime=time.strftime, localtime=time.localtime)
        with (
            mock.patch.object(slurm, "run", self.run),
            mock.patch.object(slurm, "step", self.step),
            mock.patch.object(gd, "time", clock),
            mock.patch.dict(os.environ, {slurm.SHARE_ENV: ""}),
        ):
            yield

    def look(self, cfg, **more):
        """The lines of one look."""
        said = []
        with self.stood_in():
            gd.run_look(cfg, log=lambda text, **k: said.append(text), **more)
        return said


class Choosing(unittest.TestCase):
    def test_every_gpu_of_the_node_is_requested(self):
        self.assertEqual(gd.node_gres(node("a")), "gpu:a10:8")
        self.assertEqual(gd.node_gres(node("b", gres="gpu:b10:7(S:0-1)")), "gpu:b10:7")
        self.assertEqual(gd.node_gres(node("c", gres="")), "")

    def test_a_node_is_empty_only_without_a_job_and_outside_any_reservation_but_ours(self):
        for state, reservation, ours, want in (
            (["IDLE"], "", "", True),
            (["IDLE", "PLANNED"], "", "", True),  # kept free for a job that still waits for other nodes
            (["IDLE", "COMPLETING"], "", "", False),
            (["IDLE", "DRAIN"], "", "", False),
            (["IDLE", "POWERED_DOWN"], "", "", False),
            (["MIXED"], "", "", False),
            (["IDLE", "MAINTENANCE", "RESERVED"], "gpu-diag-a", "gpu-diag-a", True),
            (["ALLOCATED", "MAINTENANCE", "RESERVED"], "gpu-diag-a", "gpu-diag-a", False),
            (["IDLE", "MAINTENANCE", "RESERVED"], "window", "gpu-diag-a", False),
            (["IDLE", "RESERVED"], "deadline", "", False),
        ):
            with self.subTest(state=state, reservation=reservation):
                self.assertIs(gd.empty(node("a", state, reservation=reservation), ours), want)

    def test_a_node_is_left_alone_while_someone_or_something_else_has_it(self):
        for state, more, why in (
            (["MIXED"], {}, ""),
            (["IDLE", "PLANNED"], {}, ""),
            (["MIXED", "DRAIN"], {"reason": "fan"}, "fan"),
            (["DOWN"], {}, "down"),
            (["ALLOCATED", "REBOOT_REQUESTED"], {"reason": "update"}, "update"),
            (["IDLE", "POWERED_DOWN"], {}, "idle+powered_down"),
            (["ALLOCATED", "RESERVED"], {"reservation": "deadline"}, "in the reservation deadline"),
            (["ALLOCATED", "MAINTENANCE"], {}, "in the reservation (not named)"),
        ):
            with self.subTest(state=state):
                self.assertEqual(gd.away(node("a", state, **more)), why)

    def test_when_a_diagnosis_is_due(self):
        a, day = node("a", boot_time=number(NOW - 30 * gd.DAY)), gd.DAY
        for record, want, why in (
            ({}, True, "never diagnosed"),
            ({"result": "pass", "diagnosed": NOW - 6 * day}, False, "lately"),
            ({"result": "pass", "diagnosed": NOW - 7 * day}, True, "a period ago"),
            ({"result": "pass", "diagnosed": NOW - 31 * day}, True, "before its last boot"),
            (
                {"result": "fail", "diagnosed": NOW - day, "drained": True},
                True,
                "back from the drain of a failure",
            ),
            ({"result": "fail", "diagnosed": NOW - day, "drained": False}, False, "a failure only reported"),
            (
                {"result": "error", "attempted": NOW - HOUR, "diagnosed": 0},
                False,
                "could not run an hour ago",
            ),
            ({"result": "error", "attempted": NOW - day, "diagnosed": 0}, True, "could not run a day ago"),
        ):
            with self.subTest(why):
                self.assertIs(gd.due(a, record, CFG, NOW), want)
        booted = node("a", boot_time=number(NOW - 60))
        self.assertTrue(gd.due(booted, {"result": "pass", "diagnosed": NOW - HOUR}, CFG, NOW), "booted since")
        self.assertTrue(
            gd.due(booted, {"result": "error", "attempted": NOW - HOUR, "diagnosed": 0}, CFG, NOW)
        )


class Verdict(unittest.TestCase):
    def test_a_failed_test_is_the_gpus_verdict_in_either_shape(self):
        self.assertEqual(gd.verdict(226, docs_shape("Fail")), ("fail", ["memory"], ""))
        self.assertEqual(gd.verdict(226, source_shape("Fail")), ("fail", ["diagnostic"], ""))

    def test_a_clean_pass(self):
        self.assertEqual(gd.verdict(0, docs_shape("Pass")), ("pass", [], ""))
        self.assertEqual(gd.verdict(0, "progress text\n" + source_shape("Pass")), ("pass", [], ""))
        self.assertEqual(gd.verdict(0, docs_shape("Skip"))[0], "pass")

    def test_anything_else_is_the_tools_problem(self):
        unreachable = json.dumps(
            {"DCGM Diagnostic": {"version": "4.4", "runtime_error": "Unable to connect"}}
        )
        for rc, out, why in (
            (235, unreachable, "Unable to connect"), (1, "Error: no JSON", "unreadable"), (0, "{}", "no test results"),
            (226, docs_shape("Pass"), "without a failed test"), (0, "{not json", "unreadable"),
            # a status in another spelling, or none, is never read as a pass
            (0, docs_shape("FAIL"), "'FAIL' is neither"), (0, source_shape("fail"), "'fail' is neither"),
            (0, docs_shape("Warn"), "'Warn' is neither"), (0, docs_shape(""), "'' is neither"),
        ):  # fmt: skip
            with self.subTest(out=out[:30]):
                result, failed, reason = gd.verdict(rc, out)
                self.assertEqual((result, failed), ("error", []))
                self.assertIn(why, reason)


class Node(unittest.TestCase):
    """diagnose(): the Slurm calls each outcome makes, the node held already."""

    def run_node(self, outputs, cfg=CFG, now=None):
        """NOW: the node as it is read again before a drain (as it was when none)."""
        calls, runs = [], iter(outputs)

        def fake_slurm(*cmd):
            calls.append(cmd[:3])
            return ""

        def fake_step(*cmd, timeout):
            calls.append((cmd[0],))
            rc, out = next(runs)
            return rc, out, ""

        with (
            mock.patch.object(gd.slurm, "run", fake_slurm),
            mock.patch.object(gd.slurm, "step", fake_step),
            mock.patch.object(gd.slurm, "load", lambda kind, *names: {"nodes": [now or node("n1")]}),
        ):
            rec = gd.diagnose(node("n1"), "gpu-diag-n1", cfg, log=lambda *a, **k: None)
        return rec, calls

    def test_a_reason_set_by_someone_else_meanwhile_is_never_written_over(self):
        drained = {**node("n1", ("IDLE", "DRAIN")), "reason": "RMA 1234"}
        rec, calls = self.run_node([(226, docs_shape("Fail"))] * 2, now=drained)
        self.assertEqual((rec["result"], rec["drained"]), ("fail", False))
        self.assertIn("another reason now (RMA 1234)", rec["why"])
        self.assertNotIn(("scontrol", "update", "nodename=n1"), calls)
        # its own reason, of an earlier diagnosis, is the tool's to write again
        ours = {**node("n1", ("IDLE", "DRAIN")), "reason": "gpu-diag: pcie"}
        rec, calls = self.run_node([(226, docs_shape("Fail"))] * 2, now=ours)
        self.assertEqual(calls[-1], ("scontrol", "update", "nodename=n1"))

    def test_failed_twice_drains_with_its_own_reason(self):
        rec, calls = self.run_node([(226, docs_shape("Fail"))] * 2)
        self.assertEqual((rec["result"], rec["failed"], rec["drained"]), ("fail", ["memory"], True))
        self.assertEqual(calls.count(("srun",)), 2, "confirmed by one rerun")
        self.assertIn(("scontrol", "delete", "ReservationName=gpu-diag-n1"), calls)
        self.assertEqual(
            calls[-1], ("scontrol", "update", "nodename=n1"), "drained after the reservation goes"
        )

    def test_failed_then_passed_is_flaky_and_stays_in_service(self):
        rec, calls = self.run_node([(226, docs_shape("Fail")), (0, docs_shape("Pass"))])
        self.assertEqual((rec["result"], rec["failed"], rec["drained"]), ("flaky", ["memory"], False))
        self.assertNotIn(("scontrol", "update", "nodename=n1"), calls)

    def test_a_tool_error_never_drains(self):
        rec, calls = self.run_node([(235, json.dumps({"runtime_error": "Unable to connect"}))])
        self.assertEqual((rec["result"], rec["drained"]), ("error", False))
        self.assertEqual(calls.count(("srun",)), 1)
        self.assertNotIn(("scontrol", "update", "nodename=n1"), calls)
        self.assertIn(("scontrol", "delete", "ReservationName=gpu-diag-n1"), calls)

    def test_a_failure_whose_rerun_cannot_run_is_an_error_not_a_drain(self):
        rec, calls = self.run_node([(226, docs_shape("Fail")), (1, "Error")])
        self.assertEqual((rec["result"], rec["drained"]), ("error", False))
        self.assertIn("failed (memory)", rec["why"])

    def test_without_drain_on_failure_a_confirmed_failure_only_reports(self):
        rec, calls = self.run_node([(226, docs_shape("Fail"))] * 2, cfg={**CFG, "drain_on_failure": False})
        self.assertEqual((rec["result"], rec["drained"]), ("fail", False))
        self.assertNotIn(("scontrol", "update", "nodename=n1"), calls)

    def test_the_hold_and_the_job(self):
        with mock.patch.object(gd.slurm, "run") as run:
            gd.reserve("n1", CFG, NOW + HOUR, NOW)
        start = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(NOW + HOUR))
        # No IGNORE_JOBS: a job that may still run must make it fail.
        run.assert_called_once_with(
            "scontrol", "create", "reservation", "ReservationName=gpu-diag-n1", "Nodes=n1", f"StartTime={start}",
            "Duration=60", "Users=root", "Flags=MAINT,PURGE_COMP=15")  # fmt: skip
        job = gd.diag_args("n1", "gpu-diag-n1", "gpu:b10:7", 2, 1200)
        for arg in (
            "--reservation=gpu-diag-n1",
            "--nodelist=n1",
            "--exclusive",
            "--gres=gpu:b10:7",
            "--time=20",
        ):
            self.assertIn(arg, job)
        self.assertEqual(job[-5:], ["dcgmi", "diag", "-r", "2", "-j"])
        sock = gd.diag_args("n1", "gpu-diag-n1", "gpu:b10:7", 2, 1200, "unix:///run/x/s.sock")
        self.assertEqual(sock[-7:], ["dcgmi", "diag", "--host", "unix:///run/x/s.sock", "-r", "2", "-j"])
        program = gd.diag_args("n1", "gpu-diag-n1", "gpu:b10:7", 2, 1200, "", "/usr/local/sbin/dcgm-diag")
        self.assertEqual(program[-4:], ["/usr/local/sbin/dcgm-diag", "-r", "2", "-j"])

    def test_the_runs_of_two_models_are_judged_together(self):
        def run(model, status):
            return {
                "name": model,
                "gpus": "0",
                "exit": 0,
                "result": {"tests": [{"name": "memory", "results": [{"status": status}]}]},
            }

        both = json.dumps({"groups": [run("A", "Pass"), run("B", "Pass")]})
        self.assertEqual(gd.verdict(0, both)[0], "pass")
        one = json.dumps({"groups": [run("A", "Pass"), run("B", "Fail")]})
        self.assertEqual(gd.verdict(1, one)[:2], ("fail", ["memory"]))


class Look(unittest.TestCase):
    """run_look over a Slurm that keeps its own rules (Cluster)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.cfg = config(self.dir)

    def state(self):
        return json.loads(Path(self.cfg["state_file"]).read_text())

    def metrics(self):
        return Path(self.dir, "prom/gpu-diag.prom").read_text()

    def kept(self, **ages):
        """Each node of AGES last diagnosed that many days ago."""
        gd.keep(self.cfg, {"looked": 0, "seen": {}, "reserved": {}, "nodes": {
            n: {"result": "pass", "failed": [], "why": "", "drained": False, "attempted": NOW - days * gd.DAY,
                "diagnosed": NOW - days * gd.DAY} for n, days in ages.items()}})  # fmt: skip

    def test_an_idle_node_is_diagnosed_one_a_look_the_oldest_first(self):
        c = Cluster("fresh", "old", "never", "busy")
        self.kept(fresh=2, old=9, busy=3)
        c.submit("busy", 5 * HOUR)
        c.look(self.cfg)
        self.assertEqual([n for n, _ in c.diagnosed], ["never"])
        c.look(self.cfg)
        c.look(self.cfg)
        self.assertEqual([n for n, _ in c.diagnosed], ["never", "old"], "busy is not due")
        self.assertEqual(c.holds, {}, "each hold is gone after")

    def test_each_outcome_is_kept_and_published(self):
        c = Cluster("bad", "good")
        c.verdicts = {"bad": ["Fail", "Fail"]}
        c.look(self.cfg)
        c.look(self.cfg)
        text = self.metrics()
        self.assertEqual(text, Path(self.cfg["metrics_file"]).read_text())
        self.assertIn('gpu_diag_idle_result{node="bad",result="fail",tests="memory",drained="yes"} 1', text)
        self.assertIn('gpu_diag_idle_result{node="good",result="pass",tests="",drained="no"} 1', text)
        self.assertIn(f"gpu_diag_idle_last_success_timestamp_seconds{{}} {c.now}", text)
        self.assertIn(f"gpu_diag_idle_overdue_after_seconds{{}} {28 * gd.DAY}", text)
        self.assertEqual(c.nodes["bad"]["reason"], "gpu-diag: memory")
        self.assertTrue(os.path.exists(f"{self.dir}/raw/bad.json"), "the raw output is kept")
        # Repaired and resumed, it is diagnosed again at once.
        c.nodes["bad"].update(flags=set(), reason="")
        c.look(self.cfg)
        self.assertEqual(c.diagnosed[-1][0], "bad")
        self.assertEqual(self.state()["nodes"]["bad"]["result"], "pass")

    def test_a_busy_node_is_reserved_from_its_last_jobs_end_and_its_jobs_run_on(self):
        c = Cluster("late", "soon")
        jobs = [c.submit("late", 9 * HOUR), c.submit("soon", 5 * HOUR, 4), c.submit("soon", 2 * HOUR, 4)]
        said = c.look(self.cfg)
        self.assertEqual({n: r["start"] for n, r in c.holds.items()}, {"gpu-diag-soon": NOW + 5 * HOUR})
        self.assertIn("gpu-diag-idle: soon: reserved for its diagnosis from", said[0])
        self.assertIn(f'reserved_from_seconds{{node="soon"}} {NOW + 5 * HOUR}', self.metrics())
        self.assertEqual(sorted(c.jobs), sorted(jobs))
        c.pass_time(2 * HOUR)
        self.assertIsNone(c.submit("soon", 4 * HOUR, 4), "it would still run when the hold begins")
        self.assertIsNotNone(c.submit("soon", 3 * HOUR, 4), "it ends by then")
        for _ in range(36):
            c.pass_time(300)
            c.look(self.cfg)
        self.assertEqual(c.diagnosed[0], ("soon", NOW + 5 * HOUR))
        c.look(self.cfg)
        self.assertIn("gpu-diag-late", c.holds, "then the next in line")
        self.assertIn(jobs[0], c.jobs)

    def test_the_hold_is_moved_up_as_jobs_end_early(self):
        c = Cluster("a")
        c.submit("a", 48 * HOUR, 4, ends_after=HOUR)
        c.submit("a", 6 * HOUR, 4, ends_after=2 * HOUR)
        c.look(self.cfg)
        self.assertEqual(c.holds["gpu-diag-a"]["start"], NOW + 48 * HOUR)
        c.pass_time(HOUR)
        c.look(self.cfg)
        self.assertEqual(c.holds["gpu-diag-a"]["start"], NOW + 6 * HOUR)
        c.pass_time(HOUR)
        c.look(self.cfg)
        self.assertEqual(c.diagnosed, [("a", NOW + 2 * HOUR)], "empty: not left idle until the hold's start")

    def test_a_job_that_lands_between_the_look_and_the_hold_keeps_its_node(self):
        """What Slurm refuses is never forced: the next look sees the job."""
        c = Cluster("a")
        real, landed = c.run, []

        def run(*cmd):
            if cmd[1] in ("create", "update") and not landed:
                landed.append(c.submit("a", 3 * HOUR))
            return real(*cmd)

        with mock.patch.object(c, "run", run):
            said = c.look(self.cfg)
        self.assertEqual((c.diagnosed, c.holds, list(c.jobs)), ([], {}, landed))
        self.assertIn("Slurm refused to reserve it", said[0])
        self.assertEqual(self.state()["nodes"], {}, "no try of the node's own")
        c.look(self.cfg)
        self.assertEqual(c.holds["gpu-diag-a"]["start"], NOW + 3 * HOUR)
        # and the same when a held node is found empty
        c.pass_time(3 * HOUR - 600)
        c.jobs.clear()
        landed.clear()
        real_submit = c.submit
        with (
            mock.patch.object(c, "run", run),
            mock.patch.object(c, "submit", lambda n, _: real_submit(n, 300)),
        ):
            c.look(self.cfg)
        self.assertEqual((c.diagnosed, list(c.jobs)), ([], landed))
        c.pass_time(300)
        c.look(self.cfg)
        self.assertEqual(len(c.diagnosed), 1)

    def test_no_more_nodes_are_reserved_than_the_setting_says(self):
        c = Cluster("a", "b", "c")
        for i, n in enumerate(c.nodes):
            c.submit(n, (i + 1) * HOUR)
        c.look({**self.cfg, "reserved_nodes": 0})
        self.assertEqual(c.holds, {})
        c.look({**self.cfg, "reserved_nodes": 2})
        self.assertEqual(sorted(c.holds), ["gpu-diag-a", "gpu-diag-b"])
        c.look({**self.cfg, "reserved_nodes": 2})
        self.assertEqual(sorted(c.holds), ["gpu-diag-a", "gpu-diag-b"])

    def test_a_node_whose_jobs_always_end_later_gets_its_turn_all_the_same(self):
        """By the end of the jobs alone the nodes free soonest, due again every period, went
        first each time, and one with longer jobs was never reached (a trial over 16 nodes)."""
        for waited, first in ((9, "soon"), (13, "late")):
            with self.subTest(waited=waited):
                c = Cluster("soon", "late")
                self.kept(soon=8, late=waited)
                c.submit("soon", HOUR)
                c.submit("late", 4 * gd.DAY)
                c.look(self.cfg)
                self.assertEqual(list(c.holds), [f"gpu-diag-{first}"])

    def test_a_node_no_end_is_known_for_is_never_reserved(self):
        c = Cluster("a")
        c.submit("a", None)
        c.look(self.cfg)
        self.assertEqual(c.holds, {})
        self.assertIn("no time limit", c.look(self.cfg, only="a")[0])

    def test_other_reservations_are_kept_clear_of(self):
        """MAINT overlaps them without a word from Slurm."""
        c = Cluster("idle", "busy")
        c.submit("busy", 2 * HOUR)
        for n, start in (("idle", NOW + 600), ("busy", NOW + 2 * HOUR + 600)):
            c.holds[f"window-{n}"] = {"node": n, "start": start, "end": start + 8 * HOUR, "purge": 0}
        c.look(self.cfg)
        self.assertEqual((c.calls, c.diagnosed), ([], []))
        del c.holds["window-busy"]
        c.look(self.cfg)
        self.assertIn("gpu-diag-busy", c.holds)
        # one made over the hold since: the node is freed for it
        c.holds["window"] = {"node": "busy", "start": NOW + HOUR, "end": NOW + 9 * HOUR, "purge": 0}
        self.assertIn("the reservation window has it", c.look(self.cfg)[0])
        self.assertNotIn("gpu-diag-busy", c.holds)

    def test_a_held_node_taken_out_for_another_reason_is_freed_and_the_next_one_reserved(self):
        for flags in ({"DRAIN"}, {"DOWN"}, {"DRAIN", "REBOOT_REQUESTED"}):
            with self.subTest(flags=flags):
                c = Cluster("a", "b")
                c.submit("a", HOUR)
                c.submit("b", 2 * HOUR)
                c.look(self.cfg)
                c.nodes["a"].update(flags=flags, reason="fan")
                c.look(self.cfg)
                self.assertEqual(sorted(c.holds), ["gpu-diag-b"])
                self.assertEqual(c.nodes["a"], {**c.nodes["a"], "flags": flags, "reason": "fan"})

    def test_a_look_cut_short_or_a_controller_restart_leaves_a_hold_the_next_look_finds(self):
        c = Cluster("a")
        c.submit("a", HOUR)
        c.look(self.cfg)
        os.unlink(self.cfg["state_file"])  # nothing of it is remembered here
        c.pass_time(HOUR)
        with mock.patch.object(c, "step", side_effect=KeyboardInterrupt), mock.patch.object(gd, "release"):
            with self.assertRaises(KeyboardInterrupt):
                c.look(self.cfg)
        self.assertIn("gpu-diag-a", c.holds)
        c.look(self.cfg)
        self.assertEqual([n for n, _ in c.diagnosed], ["a"])
        self.assertEqual(c.holds, {})

    def test_with_the_program_gone_slurm_frees_the_node_by_itself(self):
        c = Cluster("a")
        c.submit("a", HOUR)
        c.look(self.cfg)
        c.pass_time(HOUR + gd.PURGE_MINUTES * 60)
        self.assertIsNotNone(c.submit("a", 100 * HOUR))

    def test_a_diagnosis_that_cannot_run_frees_the_node_and_is_left_for_a_day(self):
        """A hung diagnosis among them: its job ends at its time limit, the call soon after."""
        c = Cluster("a")
        c.verdicts = {"a": ["Error"]}
        c.look(self.cfg)
        self.assertEqual((c.holds, c.nodes["a"]["flags"]), ({}, set()))
        self.assertIn('result="error"', self.metrics())
        c.look(self.cfg)
        self.assertEqual(len(c.diagnosed), 1)
        c.pass_time(gd.RETRY)
        c.look(self.cfg)
        self.assertEqual(len(c.diagnosed), 2)

    def test_slurm_that_does_not_answer_ends_the_look_without_a_word_of_success(self):
        c = Cluster("a")
        with mock.patch.object(c, "run", side_effect=slurm.Failed("scontrol: no answer")):
            with self.assertRaises(slurm.Error):
                c.look(self.cfg)
        self.assertFalse(os.path.exists(self.cfg["state_file"]))

    def test_one_node_named_is_taken_whenever_it_was_diagnosed(self):
        c = Cluster("a", "b", "c")
        self.kept(a=1, b=1)
        c.submit("a", HOUR)
        self.assertIn(
            "a: waits for its jobs, reserved from", c.look({**self.cfg, "reserved_nodes": 0}, only="a")[-1]
        )
        self.assertEqual((sorted(c.holds), c.diagnosed), (["gpu-diag-a"], []))
        c.look(self.cfg, only="b")
        self.assertEqual([n for n, _ in c.diagnosed], ["b"])
        self.assertIn("c", self.state()["seen"], "the others are not forgotten")
        self.assertIn("a", self.state()["reserved"])
        with self.assertRaises(gd.CannotRun):
            c.look(self.cfg, only="nosuch")
        c.nodes["c"].update(flags={"DRAIN"}, reason="fan")
        self.assertIn("left alone: fan", c.look(self.cfg, only="c")[0])

    def test_a_damaged_state_file_is_set_aside_and_the_looks_go_on(self):
        """Cut short, or of another shape: each look and each publish ended in a traceback, and
        no node was diagnosed again until somebody removed the file by hand."""
        whole = {"result": "pass", "failed": [], "attempted": NOW - gd.DAY, "diagnosed": NOW - gd.DAY}
        damaged = {
            '{"looked": 1, "nod': set(),
            "": set(),
            "\x00" * 64: set(),
            "[]": set(),
            "null": set(),
            '{"nodes": []}': set(),
            '{"seen": 3, "nodes": {"whole": %s}}' % json.dumps(whole): {"whole"},
            '{"looked": "then"}': set(),
            '{"looked": NaN}': set(),
            json.dumps({"nodes": {"whole": whole, "other": {"diagnosed": NOW}}}): {"whole"},
            json.dumps({"nodes": {"whole": whole, "other": "pass"}}): {"whole"},
            json.dumps({"nodes": {"other": {**whole, "diagnosed": "then"}}}): set(),
            json.dumps({"nodes": {"other": {**whole, "failed": [3]}}}): set(),
            json.dumps({"seen": {"other": None}, "reserved": {"other": "soon"}}): set(),
        }
        for text, known in damaged.items():
            with self.subTest(text=text), tempfile.TemporaryDirectory() as d:
                cfg, said = config(d), io.StringIO()
                state = Path(cfg["state_file"])
                state.write_text(text)
                with contextlib.redirect_stderr(said):
                    gd.publish(cfg, gd.read_state(cfg))
                self.assertEqual(state.read_text(), text, "a reader without the lock moves nothing")
                self.assertIn(f"{state}: ", said.getvalue())
                c = Cluster("whole", "other")
                with contextlib.redirect_stderr(said):
                    c.look(cfg)
                self.assertEqual([n for n, _ in c.diagnosed], ["other"])
                self.assertEqual(set(json.loads(state.read_text())["nodes"]), known | {"other"})
                aside = [p.read_text() for p in state.parent.glob(state.name + ".bad.*")]
                self.assertEqual(aside, [text], "what it held can be read back")
                self.assertIn("set aside as ", said.getvalue())

    def test_a_dry_run_leaves_a_damaged_state_file_as_it_is(self):
        state = Path(self.cfg["state_file"])
        state.write_text("{")
        with contextlib.redirect_stderr(io.StringIO()):
            Cluster("a").look(self.cfg, dry_run=True)
        self.assertEqual((state.read_text(), list(state.parent.glob("*.bad.*"))), ("{", []))

    def test_a_dry_run_changes_nothing(self):
        c = Cluster("idle", "busy")
        c.submit("busy", HOUR)
        said = "\n".join(c.look(self.cfg, dry_run=True))
        self.assertIn("busy: dry run: would reserve", said)
        self.assertIn("idle: dry run: would diagnose it", said)
        self.assertEqual((c.calls, c.diagnosed, os.path.exists(self.cfg["state_file"])), ([], [], False))

    def test_a_node_waits_from_when_it_was_first_seen_and_a_removed_one_is_forgotten(self):
        c = Cluster("a", "b")
        for n in c.nodes:
            c.submit(n, None)
        c.look(self.cfg)
        since = f'gpu_diag_idle_node_waiting_since_seconds{{node="a"}} {NOW}'
        self.assertIn(since, self.metrics())
        c.pass_time(gd.DAY)
        del c.nodes["b"]
        c.look(self.cfg)
        self.assertIn(since, self.metrics())
        self.assertNotIn('node="b"', self.metrics())

    def test_a_cluster_that_is_never_idle_is_diagnosed_whole_and_no_job_is_touched(self):
        """Every node busy at every look: the weekly pass over idle nodes ran for weeks and
        diagnosed nothing. Jobs of every size and length refill each GPU the moment it is
        free, for six weeks."""
        rng, c = random.Random(7), Cluster("a", "b", "c", "d")
        longest, started, looks = 3 * gd.DAY, {}, 0
        self.enterContext(c.stood_in())
        self.enterContext(mock.patch.object(os, "fsync"))  # thousands of looks' state files
        while c.now < NOW + 42 * gd.DAY:
            for n in c.nodes:
                for _ in range(6):
                    limit = rng.randint(1, longest // HOUR) * HOUR
                    job = c.submit(n, limit, rng.choice((1, 2, 4, 8)), int(limit * rng.uniform(0.2, 1)))
                    if job:
                        started[job] = c.now
            running = dict(c.jobs)
            gd.run_look(self.cfg, log=lambda *a, **k: None)
            self.assertEqual(c.jobs, running, "a look ends no job")
            looks += 1
            c.pass_time(600)
        for n in c.nodes:
            times = [NOW, *(t for name, t in c.diagnosed if name == n), c.now]
            gaps = [(b - a) / gd.DAY for a, b in zip(times, times[1:])]
            # period_days, the longest limit any other may go before it by, and every turn.
            self.assertLess(max(gaps), 7 + 3 + 4 * 3, n)
            self.assertGreaterEqual(len(times), 4, n)
        self.assertGreater(looks, 5000)


class Held(unittest.TestCase):
    def test_a_node_held_since_before_its_reboot_is_diagnosed_and_kept_beside_the_others(self):
        """The monthly update's: its hold has a name of its own, so no look takes it for one
        between jobs, and the other records stay."""
        with tempfile.TemporaryDirectory() as d:
            cfg, c = config(d), Cluster("n1")
            other = {
                "result": "pass",
                "failed": [],
                "why": "",
                "drained": False,
                "attempted": 5,
                "diagnosed": 5,
            }
            gd.keep(cfg, {"looked": 7, "seen": {"other": 5}, "reserved": {}, "nodes": {"other": other}})
            c.submit("n1", HOUR)
            with c.stood_in():
                gd.hold_for_reboot("n1", cfg, 3600)
            self.assertIn("Flags=MAINT,IGNORE_JOBS", c.calls[-1])
            self.assertIn("Duration=105", c.calls[-1], "the wait, two runs and a margin")
            self.assertEqual(list(c.holds), ["gpu-diag-update-n1"])
            c.pass_time(HOUR)
            with c.stood_in():
                rec = gd.diagnose_held("n1", cfg)
            self.assertEqual((rec["result"], c.holds), ("pass", {}))
            state = json.loads(Path(cfg["state_file"]).read_text())
            self.assertEqual((sorted(state["nodes"]), state["looked"]), (["n1", "other"], 7))

    def test_a_look_leaves_a_node_the_update_holds(self):
        with tempfile.TemporaryDirectory() as d:
            c = Cluster("n1")
            with c.stood_in():
                gd.hold_for_reboot("n1", config(d), 3600)
            calls = len(c.calls)
            c.look(config(d))
            self.assertEqual((len(c.calls), c.diagnosed), (calls, []))


class Config(unittest.TestCase):
    def test_a_config_no_look_could_run_with_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "c.json")
            path.write_text(json.dumps(config(d)))
            gd.load_config(path)
            newer = ("reserved_nodes", "overdue_days")
            earlier = {k: v for k, v in config(d, budget_seconds=9).items() if k not in newer}
            path.write_text(json.dumps(earlier))
            cfg = gd.load_config(path)
            self.assertEqual((cfg["reserved_nodes"], cfg["overdue_days"]), (0, 28), "reserves none, as then")
            for wrong in (
                {"level": 3},
                {"period_days": 0},
                {"overdue_days": 7},
                {"reserved_nodes": -1},
            ):
                with self.subTest(wrong=wrong), self.assertRaises(gd.config.ConfigError):
                    path.write_text(json.dumps(config(d, **wrong)))
                    gd.load_config(path)


if __name__ == "__main__":
    unittest.main()
