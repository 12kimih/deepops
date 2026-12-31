"""cluster_tools.rolling_updates: the compute nodes' monthly update through Slurm's own
reboot, one node at a time; a node with nothing to do is not drained
and the node whose jobs end soonest goes first. A fake Slurm stands
in for the cluster, a table for Prometheus."""

import io
import json
import math
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import config, slurm  # noqa: E402
from cluster_tools import rolling_updates as ru  # noqa: E402

FIXTURE = Path(__file__).resolve().parents[1] / "cluster-tools/fixtures/slurm-25.11/nodes.json"
REASON = "deepops rolling update"
NOW = 1_800_000_000
HOUR = 3600
PROGRAM = "/usr/local/libexec/deepops-reboot"
ARMED = {"reboot_program": PROGRAM, "resume_timeout": 3600}


def numbered(*numbers):
    """The records of jobs of these numbers, none of an array or a heterogeneous job."""
    none = {"set": False, "infinite": False, "number": 0}
    return [{"job_id": n, "array_job_id": none, "array_task_id": none, "het_job_id": none} for n in numbers]


class FakeSlurm:
    """A cluster as {name: {state, reason, boot}} and {name: when its jobs end}; the
    reboots asked for, in order."""

    def __init__(self, table, job_ends=None, settings=None):
        self.table, self.job_ends, self.reboots = table, job_ends or {}, []
        self.low, self.requeued, self.refused = {}, [], ""  # {node: [records of jobs that may be requeued]}
        self.conf = settings or {"RebootProgram": PROGRAM, "ResumeTimeout": 3600}

    def settings(self):
        return dict(self.conf)

    def nodes(self):
        return {
            name: {"state": list(n.get("state", ["IDLE"])), "reason": n.get("reason", ""), "boot": n.get("boot", 0)}
            for name, n in self.table.items()
        }  # fmt: skip

    def jobs(self, requeue=()):
        return dict(self.job_ends), dict(self.low) if requeue else {}

    def requeue(self, jobs):
        if self.refused:
            raise slurm.Error(self.refused)
        self.requeued.append([slurm.address(j) for j in jobs])
        self.low = {n: left for n, own in self.low.items() if (left := [i for i in own if i not in jobs])}

    def reboot(self, name, reason):
        self.reboots.append((name, reason))
        self.table[name].update(state=["IDLE", "DRAIN", "REBOOT_REQUESTED"], reason=reason)


DAY = 86400


class FakeDiagnosis:
    """The nodes held, diagnosed and freed; RESULTS {node: its record}, REFUSED: why no
    node can be held."""

    def __init__(self, results=None, refused=""):
        self.results, self.refused, self.calls = results or {}, refused, []
        self.freed = lambda name: None

    def hold(self, name, end, now):
        self.calls.append(("hold", name, end))
        return not self.refused, self.refused

    def run(self, name):
        self.calls.append(("run", name))
        return self.results.get(name) or {"result": "pass", "failed": [], "why": ""}

    def release(self, name):
        self.calls.append(("release", name))
        self.freed(name)


def measured(pending=0, reboot=0, apt_ok=1, at=NOW - HOUR, lists=NOW - 6 * HOUR, lists_max_age=3 * DAY):
    return {"pending": pending, "reboot": reboot, "apt_ok": apt_ok, "measured": at,
            "lists": lists, "lists_max_age": lists_max_age}  # fmt: skip


class Round(unittest.TestCase):
    """The round; with nothing known of the nodes' updates every node is taken."""

    def setUp(self):
        self.slurm = FakeSlurm({n: {"state": ["MIXED"], "boot": NOW - 86400} for n in ("g1", "g2", "g3")})
        self.state = ru.start({}, ["g1", "g2", "g3"], NOW)
        self.facts = None  # {host: facts}; None: Prometheus gave no answer
        self.diagnosis = None

    def move(self, at=NOW):
        self.state, said, self.refused = ru.step(
            self.state, self.slurm, REASON, at, lambda: (self.facts, "no answer"), ARMED,
            diagnosis=self.diagnosis,
        )  # fmt: skip
        return said

    def back(self, name, at, **node):
        self.slurm.table[name].update({"state": ["IDLE"], "reason": "", "boot": at, **node})

    def taken(self):
        return [r[0] for r in self.slurm.reboots]

    def test_one_node_at_a_time_until_each_is_back(self):
        self.move()
        self.assertEqual(self.slurm.reboots, [("g1", f"{REASON} {ru.round_of(NOW)}")])
        self.move(NOW + 3600)
        self.assertEqual(len(self.slurm.reboots), 1, "no second node while g1 is in the round")
        self.slurm.table["g1"]["state"] = ["DOWN", "REBOOT_ISSUED"]
        self.move(NOW + 7200)
        self.assertEqual(len(self.slurm.reboots), 1, "still rebooting")
        self.back("g1", NOW + 7300)
        self.move(NOW + 10800)
        self.assertEqual(self.state["done"], ["g1"])
        self.assertEqual(self.taken(), ["g1", "g2"], "then the next")

    def test_a_request_taken_without_an_answer_is_found_again(self):
        """2026-12-07: scontrol gave up after slurmctld had taken the request. The state did
        not know the node, the next step took it for one out of service and asked for
        another beside it."""
        kept = []

        def move(reaches):
            def reboot(name, why):
                if reaches:
                    self.slurm.table[name].update(state=["MIXED", "DRAIN", "REBOOT_REQUESTED"], reason=why)
                raise ru.slurm.Failed("scontrol: no answer in 20 s")

            with mock.patch.object(self.slurm, "reboot", reboot), self.assertRaises(ru.slurm.Failed):
                ru.step(self.state, self.slurm, REASON, NOW, lambda: (None, "no answer"), ARMED, kept.append)
            self.state = json.loads(json.dumps(kept[-1]))

        move(reaches=False)
        self.move(NOW + 600)
        self.assertEqual(
            (self.taken(), self.state["current"]["node"]), (["g1"], "g1"), "never taken: asked again"
        )
        self.setUp()
        move(reaches=True)
        self.move(NOW + 600)
        self.assertEqual((self.taken(), self.state["current"]["node"]), ([], "g1"), "in progress: no other")
        self.assertEqual(self.state["pending"], ["g2", "g3"])
        self.back("g1", NOW + 900)
        self.move(NOW + 1200)
        self.assertEqual((self.state["done"], self.taken()), (["g1"], ["g2"]))

    def test_a_node_whose_reboot_was_not_taken_is_freed_of_its_hold(self):
        """Refused by Slurm, or the step killed between the hold and the request: the node
        stayed in its MAINT reservation, until its jobs' end and more (30 days for a job
        without one), was passed over for it, and another was asked for beside it."""
        self.diagnosis = FakeDiagnosis()
        for killed in ("the hold", "the request"):
            with self.subTest(killed=killed):
                self.setUp()
                self.diagnosis, kept = FakeDiagnosis(), []
                fails = mock.Mock(side_effect=slurm.Failed("scontrol: Requested nodes are busy"))
                holds = self.diagnosis.hold

                def cut(name, end, now, holds=holds):
                    holds(name, end, now)
                    raise slurm.Failed("cut short")

                where = (
                    (self.diagnosis, "hold", cut) if killed == "the hold" else (self.slurm, "reboot", fails)
                )
                with mock.patch.object(*where), self.assertRaises(slurm.Failed):
                    ru.step(self.state, self.slurm, REASON, NOW, lambda: (None, "no answer"), ARMED,
                            lambda state, kept=kept: kept.append(json.dumps(state)), self.diagnosis)  # fmt: skip
                self.state = json.loads(kept[-1])
                self.slurm.table["g1"]["state"] = ["MIXED", "MAINTENANCE", "RESERVED"]
                self.diagnosis.freed = lambda name: self.slurm.table[name].update(state=["MIXED"])
                self.assertIn("g1: its reboot was not taken", self.move(NOW + HOUR))
                self.assertEqual(
                    self.diagnosis.calls, [("hold", "g1", 0), ("release", "g1"), ("hold", "g1", 0)]
                )
                self.assertEqual(self.taken(), ["g1"], "the same node, and no other beside it")

    def test_a_node_done_is_kept_before_the_next_is_looked_for(self):
        self.diagnosis, kept = FakeDiagnosis(), []
        self.move()
        self.back("g1", NOW + 600)
        with mock.patch.object(self.slurm, "settings", side_effect=slurm.Failed("no answer")), self.assertRaises(slurm.Failed):  # fmt: skip
            ru.step(self.state, self.slurm, REASON, NOW + HOUR, lambda: (None, ""), ARMED,
                    lambda state: kept.append(json.dumps(state)), self.diagnosis)  # fmt: skip
        self.state = json.loads(kept[-1])
        self.assertEqual((self.state["done"], self.state["current"]), (["g1"], None))
        self.move(NOW + 2 * HOUR)
        self.assertEqual([c for c in self.diagnosis.calls if c[0] == "run"], [("run", "g1")], "once")

    def test_a_node_that_does_not_come_back_stops_the_round(self):
        self.move()
        self.back("g1", NOW + 600, state=["IDLE", "DRAIN"], reason="NHC: check_nv_gpu_count: 7 of 8 GPUs")
        said = self.move(NOW + 3600)
        self.assertEqual(self.state["failed"]["node"], "g1")
        self.assertIn("the round stops", said[0])
        self.move(NOW + 7200)
        self.assertEqual(self.taken(), ["g1"], "nothing more this round")
        self.assertIn('rolling_updates_failed{node="g1"', ru.metrics(self.state, NOW))

    def test_a_node_is_held_before_its_reboot_and_diagnosed_once_it_is_back(self):
        """No node was idle at the weekly pass for months, so none was ever diagnosed."""
        self.diagnosis = FakeDiagnosis()
        self.slurm.job_ends = {"g1": NOW + 60, "g2": NOW + 120, "g3": NOW + 180}
        self.move()
        self.assertEqual(self.diagnosis.calls, [("hold", "g1", NOW + 60)])
        self.move(NOW + 3600)
        self.assertEqual(len(self.diagnosis.calls), 1, "nothing while it is away")
        self.back("g1", NOW + 4000)
        said = self.move(NOW + 7200)
        self.assertEqual(self.diagnosis.calls[1:], [("run", "g1"), ("hold", "g2", NOW + 120)])
        self.assertIn("g1: GPU diagnosis: pass", said)
        self.assertEqual(self.state["done"], ["g1"])

    def test_gpus_that_fail_after_the_update_stop_the_round(self):
        # What the update installed may be the cause: the next node would fail the same way.
        self.diagnosis = FakeDiagnosis({"g1": {"result": "fail", "failed": ["memory"], "why": ""}})
        self.move()
        self.back("g1", NOW + 600)
        self.move(NOW + 3600)
        self.assertEqual(
            self.state["failed"], {"node": "g1", "reason": "its GPUs failed their diagnosis (memory)"}
        )
        self.assertEqual(self.taken(), ["g1"])

    def test_a_node_that_cannot_be_held_or_diagnosed_goes_on(self):
        self.diagnosis = FakeDiagnosis(refused="Requested nodes are busy")
        said = self.move()
        self.assertIn("g1: not held for its GPU diagnosis: Requested nodes are busy", said)
        self.back("g1", NOW + 600)
        self.move(NOW + 3600)
        self.assertNotIn(("run", "g1"), self.diagnosis.calls)
        self.diagnosis = FakeDiagnosis({"g2": {"result": "error", "failed": [], "why": "no host engine"}})
        self.state["current"]["held"] = True
        self.back("g2", NOW + 4000)
        said = self.move(NOW + 7200)
        self.assertIn("g2: GPU diagnosis: error (no host engine)", said)
        self.assertEqual(self.state["done"], ["g1", "g2"])

    def test_a_node_that_does_not_come_back_is_freed(self):
        self.diagnosis = FakeDiagnosis()
        self.move()
        self.back("g1", NOW + 600, state=["DOWN"], reason="Not responding")
        self.move(NOW + 3600)
        self.assertEqual(self.diagnosis.calls[1:], [("release", "g1")])

    def test_a_diagnosis_that_went_in_the_middle_of_a_round_ends_no_step(self):
        """The state says the node is held: without the config each step ended in a traceback."""
        self.diagnosis = ru.Diagnosis("")
        for left in ("asking", "current"):
            with self.subTest(left=left):
                self.setUp()
                self.diagnosis = ru.Diagnosis("")
                node = {"node": "g1", "issued": NOW, "why": "x", "held": True}
                self.state[left] = node
                if left == "current":
                    self.state["pending"].remove("g1")
                    self.back("g1", NOW + 600)
                said = self.move(NOW + HOUR)
                self.assertIn("no diagnosis is deployed here" if left == "current" else "not taken", said[0])

    def test_no_diagnosis_where_its_component_is_not_deployed(self):
        for path in ("", "/nonexistent/gpu-diag-idle.json"):
            self.assertEqual(ru.Diagnosis(path).hold("g1", 0, NOW), (False, ""))

    def test_a_reboot_slurm_gave_up_on_stops_the_round(self):
        # slurmctld appends to the round's reason (set_node_reason) and keeps the drain.
        self.move()
        late = f"{REASON} {ru.round_of(NOW)} : reboot issued : reboot timed out"
        self.slurm.table["g1"].update(state=["DOWN", "DRAIN"], reason=late)
        said = self.move(NOW + 3600)
        self.assertEqual(
            self.state["failed"],
            {"node": "g1", "reason": f"{late}: it did not register again within ResumeTimeout"},
        )
        self.assertIn("the round stops", said[0])
        self.assertEqual(self.taken(), ["g1"])

    def test_a_node_returned_to_service_without_its_reboot_stops_the_round(self):
        # After ResumeTimeout, ReturnToService=2 returns a node that answers a
        # registration request to service, rebooted or not (node_mgr.c).
        self.move()
        self.slurm.table["g1"].update(state=["IDLE"], reason="")
        self.move(NOW + 3600)
        self.assertEqual(
            self.state["failed"], {"node": "g1", "reason": "in service again without having rebooted"}
        )

    def test_a_late_reboot_seen_only_once_back_counts(self):
        self.move()
        self.back("g1", NOW + 5000, reason=f"{REASON} {ru.round_of(NOW)} : reboot issued : reboot timed out")
        self.move(NOW + 7200)
        self.assertEqual((self.state["done"], self.state["failed"]), (["g1"], None))

    def test_no_node_is_asked_for_on_another_reboot_program(self):
        self.slurm.conf = {"RebootProgram": "/bin/systemctl reboot", "ResumeTimeout": 900}
        said = self.move()
        self.assertEqual(self.taken(), [])
        self.assertEqual(self.state["pending"], ["g1", "g2", "g3"], "the round waits, nothing lost")
        self.assertEqual(len(self.refused), 2)
        self.assertIn("RebootProgram is /bin/systemctl reboot, not " + PROGRAM, said[0])
        self.assertIn("ResumeTimeout is 900 s, less than the 3600 s", said[1])
        self.slurm.conf = {"RebootProgram": PROGRAM, "ResumeTimeout": 3600}
        self.move(NOW + HOUR)
        self.assertEqual(self.taken(), ["g1"])

    def test_a_node_in_the_round_is_still_watched_while_unarmed(self):
        self.move()
        self.back("g1", NOW + 600)
        self.slurm.conf = {"RebootProgram": "", "ResumeTimeout": 60}
        self.move(NOW + HOUR)
        self.assertEqual((self.state["done"], self.taken()), (["g1"], ["g1"]))

    def test_the_reboot_settings_as_scontrol_lists_them(self):
        show = "RebootProgram           = /bin/systemctl reboot\nResumeTimeout           = 900 sec\n"
        self.assertEqual(
            ru.reboot_settings(show), {"RebootProgram": "/bin/systemctl reboot", "ResumeTimeout": 900}
        )
        self.assertEqual(
            ru.reboot_settings("RebootProgram = (null)\nResumeTimeout = INFINITE\n"),
            {"RebootProgram": "", "ResumeTimeout": math.inf},
        )
        self.assertEqual(ru.unarmed({}, {"RebootProgram": PROGRAM, "ResumeTimeout": 9999})[0][:30],
                         "its config names no reboot_pro")  # fmt: skip

    def test_a_node_slurm_no_longer_knows_stops_the_round(self):
        self.move()
        del self.slurm.table["g1"]
        self.move(NOW + 3600)
        self.assertEqual(self.state["failed"], {"node": "g1", "reason": "not a node Slurm knows"})

    def test_back_but_not_yet_resumed_waits(self):
        self.move()
        self.back("g1", NOW + 600, state=["IDLE", "DRAIN"], reason=f"{REASON} {ru.round_of(NOW)}")
        self.move(NOW + 900)
        self.assertEqual((self.state["done"], self.state["failed"]), ([], None))

    def test_a_new_start_keeps_a_round_under_way_and_replaces_a_stopped_one(self):
        self.move()
        self.assertIs(ru.start(self.state, ["g1", "g2", "g3"], NOW + 86400 * 31), self.state)
        self.state["failed"] = {"node": "g1", "reason": "x"}
        fresh = ru.start(self.state, ["g1", "g2", "g3"], NOW + 86400 * 31)
        self.assertEqual((fresh["pending"], fresh["failed"]), (["g1", "g2", "g3"], None))

    # --- a node out of service ---------------------------------------------------

    def test_a_node_drained_by_someone_else_is_passed_over_and_named(self):
        self.slurm.table["g1"].update(state=["IDLE", "DRAIN"], reason="bad fan")
        said = self.move()
        self.assertEqual(self.taken(), ["g2"])
        self.assertEqual(self.state["pending"], ["g1", "g3"], "still in the round")
        self.assertEqual(self.state["passed_over"], {"g1": "out of service (bad fan)"})
        self.assertIn("g1: passed over for now, out of service (bad fan)", said)

    def test_a_node_back_in_service_while_the_round_runs_is_taken(self):
        self.slurm.table["g1"].update(state=["IDLE", "DRAIN"], reason="bad fan")
        self.move()
        self.back("g2", NOW + 600)
        self.slurm.table["g1"].update(state=["IDLE"], reason="")
        self.move(NOW + HOUR)
        self.assertEqual(self.taken(), ["g2", "g1"])
        self.assertEqual(self.state["passed_over"], {})

    def test_a_node_still_out_when_the_round_ends_is_skipped_and_named(self):
        self.slurm.table["g1"].update(state=["IDLE", "DRAIN"], reason="bad fan")
        for i, name in enumerate(("g2", "g3")):
            self.move(NOW + i * HOUR)
            self.back(name, NOW + i * HOUR + 600)
        said = self.move(NOW + 2 * HOUR)
        self.assertEqual(self.state["skipped"], [{"node": "g1", "reason": "bad fan"}])
        self.assertEqual((self.state["pending"], self.state["current"]), ([], None))
        self.assertIn("g1: skipped, out of service (bad fan)", said)
        self.assertIn('rolling_updates_node{node="g1",state="skipped"} 1', ru.metrics(self.state, NOW))

    def test_a_state_without_a_reason_is_named_by_its_state(self):
        for state, said in ((["DOWN", "NOT_RESPONDING"], "down+not_responding"),
                            (["IDLE", "MAINTENANCE"], "idle+maintenance"),
                            (["IDLE", "REBOOT_REQUESTED"], "idle+reboot_requested"),
                            (["SOMETHING_NEW"], "something_new")):  # fmt: skip
            self.assertEqual(ru.out_of_service({"state": state, "reason": ""}), said)
        for state in (["IDLE"], ["MIXED", "PLANNED"], ["ALLOCATED", "RESERVED"]):
            self.assertEqual(ru.out_of_service({"state": state, "reason": ""}), "")

    def test_a_pending_node_slurm_does_not_know_is_out(self):
        self.state["pending"].insert(0, "g0")
        self.move()
        self.assertEqual(self.taken(), ["g1"])
        self.assertEqual(self.state["passed_over"], {"g0": "out of service (not a node Slurm knows)"})

    # --- a node with nothing to do -----------------------------------------------

    def test_a_node_with_no_package_and_no_reboot_is_not_drained(self):
        self.facts = {"g1": measured(), "g2": measured(pending=3), "g3": measured(reboot=1)}
        said = self.move()
        self.assertEqual(self.taken(), ["g2"])
        self.assertEqual(self.state["current"]["why"], "3 packages pending")
        self.assertEqual(self.state["passed_over"], {"g1": "no package pending, no reboot asked for"})
        self.assertIn("g1: passed over for now, no package pending, no reboot asked for", said)
        self.back("g2", NOW + 600)
        self.facts["g2"] = measured()
        self.move(NOW + HOUR)
        self.assertEqual(self.taken(), ["g2", "g3"])
        self.assertEqual(self.state["current"]["why"], "a reboot asked for")
        self.back("g3", NOW + HOUR + 600)
        self.facts["g3"] = measured()
        said = self.move(NOW + 2 * HOUR)
        self.assertEqual(self.taken(), ["g2", "g3"], "g1 was never asked to reboot")
        self.assertEqual((self.state["up_to_date"], self.state["skipped"]), (["g1"], []))
        self.assertEqual((self.state["pending"], self.state["passed_over"]), ([], {}))
        self.assertIn("g1: up to date (no package pending, no reboot asked for)", said)
        self.assertIn('rolling_updates_nodes{state="up_to_date"} 1', ru.metrics(self.state, NOW))
        self.assertNotIn('node="g1"', ru.metrics(self.state, NOW), "up to date is not skipped")

    def test_an_update_published_while_the_round_runs_still_reaches_the_node(self):
        self.facts = {"g1": measured(), "g2": measured(pending=3), "g3": measured()}
        self.move()
        self.back("g2", NOW + 600)
        self.facts = {"g1": measured(), "g2": measured(), "g3": measured(pending=1)}
        self.move(NOW + HOUR)
        self.assertEqual(self.taken(), ["g2", "g3"])

    def test_a_round_where_every_node_is_level_ends_at_its_first_step(self):
        self.facts = {n: measured() for n in ("g1", "g2", "g3")}
        self.move()
        self.assertEqual(self.taken(), [])
        self.assertEqual(self.state["up_to_date"], ["g1", "g2", "g3"])
        fresh = ru.start(self.state, ["g1", "g2", "g3"], NOW + 86400 * 31)
        self.assertEqual(fresh["pending"], ["g1", "g2", "g3"], "the next month begins afresh")

    # --- what cannot be read is never "nothing to do" -------------------------------

    def test_without_an_answer_from_prometheus_every_node_is_taken_and_told_why(self):
        self.facts = None
        said = self.move()
        self.assertEqual(self.taken(), ["g1"])
        self.assertIn("its updates unknown (no answer): taken as pending", said[0])
        self.assertEqual(self.state["current"]["why"], "its updates unknown (no answer): taken as pending")

    def test_a_node_without_a_sample_is_taken(self):
        self.facts = {"g2": measured(), "g3": measured()}
        self.move()
        self.assertEqual(self.taken(), ["g1"])
        self.assertIn("no apt_ok, lists, lists_max_age, measured, pending, reboot in Prometheus",
                      self.state["current"]["why"])  # fmt: skip

    def test_a_partial_stale_or_failed_measurement_is_unknown(self):
        whole = measured()
        for facts, why in (
            ({k: v for k, v in whole.items() if k != "reboot"}, "no reboot in Prometheus"),
            ({k: v for k, v in whole.items() if k != "pending"}, "no pending in Prometheus"),
            (measured(apt_ok=0), "could not plan the upgrade"),
            (measured(at=NOW - ru.FRESH - 1), "measured 2 days ago"),
            # an older os-updates-metrics on the node exports neither fact of its lists
            ({k: v for k, v in whole.items() if not k.startswith("lists")}, "no lists, lists_max_age in"),
            ({k: v for k, v in whole.items() if k != "lists_max_age"}, "no lists_max_age in Prometheus"),
        ):
            todo, said = ru.judge(facts, "", NOW)
            self.assertTrue(todo, why)
            self.assertIn(why, said)
            self.assertIn("taken as pending", said)
        self.assertEqual(ru.judge(measured(at=NOW - ru.FRESH), "", NOW)[0], False, "fresh at the bound")

    def test_package_lists_past_their_declared_age_are_unknown_whatever_apt_counted(self):
        # apt plans with success from lists of any age: 0 pending and apt_ok 1 from lists
        # a node could not refresh for a month say nothing.
        self.assertEqual(
            ru.judge(measured(lists=NOW - 30 * DAY), "", NOW),
            (True, "its updates unknown (package lists last refreshed 30 days ago, over the declared 3): "
                   "taken as pending"),
        )  # fmt: skip
        self.assertEqual(
            ru.judge(measured(lists=0), "", NOW),
            (True, "its updates unknown (no refresh of its package lists on record): taken as pending"),
        )
        self.assertEqual(ru.judge(measured(lists=NOW - 3 * DAY), "", NOW)[0], False, "within it at the bound")
        self.assertEqual(ru.judge(measured(lists=NOW - 5 * DAY, lists_max_age=7 * DAY), "", NOW)[0], False,
                         "the age is the node's own declared one")  # fmt: skip
        self.facts = {"g1": measured(lists=NOW - 30 * DAY), "g2": measured(), "g3": measured()}
        self.move()
        self.assertEqual(self.taken(), ["g1"], "taken, not passed over as up to date")
        self.assertIn("package lists last refreshed 30 days ago", self.state["current"]["why"])
        self.assertEqual(ru.judge(measured(pending=58, reboot=1), "", NOW),
                         (True, "58 packages pending, a reboot asked for"))  # fmt: skip

    # --- the order ---------------------------------------------------------------------

    def test_the_node_whose_jobs_end_soonest_goes_first(self):
        self.slurm.job_ends = {"g1": NOW + 50 * HOUR, "g2": NOW + 5 * HOUR, "g3": NOW + 20 * HOUR}
        said = self.move()
        self.assertEqual(self.taken(), ["g2"])
        self.assertIn("its jobs end within 5 h", said[0])
        self.back("g2", NOW + 6 * HOUR)
        self.slurm.job_ends = {"g1": NOW + 50 * HOUR, "g2": NOW + 90 * HOUR, "g3": NOW + 70 * HOUR}
        self.move(NOW + 7 * HOUR)
        self.assertEqual(self.taken(), ["g2", "g1"], "read again at each pick, not once a round")

    def test_an_idle_node_first_a_job_without_an_end_last_equals_in_the_configured_order(self):
        self.slurm.job_ends = {"g1": math.inf, "g2": NOW + 5 * HOUR}
        said = self.move()
        self.assertEqual(self.taken(), ["g3"])
        self.assertIn("no job on it", said[0])
        self.back("g3", NOW + 600)
        self.slurm.job_ends = {"g1": NOW + 9 * HOUR, "g2": NOW + 9 * HOUR}
        self.move(NOW + HOUR)
        self.assertEqual(self.taken(), ["g3", "g1"])
        self.back("g1", NOW + HOUR + 600)
        self.slurm.job_ends = {"g2": math.inf}
        said = self.move(NOW + 2 * HOUR)
        self.assertIn("a job on it has no end", said[1])

    def requeueing(self, at=NOW):
        cfg = {**ARMED, "requeue_qos": ["low"]}
        facts = lambda: (None, "no answer")  # noqa: E731
        self.state, said, _ = ru.step(self.state, self.slurm, REASON, at, facts, cfg)
        return said

    def test_jobs_of_a_qos_named_are_requeued_once_no_other_is_left(self):
        """Before that their GPUs would idle beside the jobs still waited for."""
        self.slurm.job_ends = {"g1": NOW + 5 * HOUR, "g2": NOW + 9 * HOUR, "g3": NOW + 9 * HOUR}
        self.slurm.low = {"g1": numbered(7, 8), "g2": numbered(9)}
        said = self.requeueing()
        self.assertEqual((self.taken(), self.slurm.requeued), (["g1"], []), said)
        self.requeueing(NOW + HOUR)
        self.assertEqual(self.slurm.requeued, [])
        del self.slurm.job_ends["g1"]
        self.assertEqual(self.requeueing(NOW + 6 * HOUR), ["g1: jobs 7, 8 requeued"])
        self.assertEqual(self.slurm.requeued, [["7", "8"]], "and no other node's")
        self.assertEqual(self.requeueing(NOW + 7 * HOUR), [])

    def test_a_node_with_only_such_jobs_is_as_an_idle_one(self):
        self.slurm.job_ends = {"g1": NOW + HOUR, "g3": NOW + HOUR}
        self.slurm.low = {"g2": numbered(9)}
        said = self.requeueing()
        self.assertEqual((self.taken(), self.slurm.requeued), (["g2"], [["9"]]))
        self.assertEqual(said[1], "g2: jobs 9 requeued")

    def test_a_requeue_slurm_refuses_is_asked_again(self):
        self.slurm.low = {"g1": numbered(7)}
        self.slurm.refused = "Job/step already completing or completed"
        said = self.requeueing()
        self.assertIn("g1: jobs 7 not requeued: Job/step already completing or completed", said)
        self.slurm.refused = ""
        self.assertEqual(self.requeueing(NOW + HOUR), ["g1: jobs 7 requeued"])

    def test_without_such_a_qos_every_job_is_waited_for(self):
        self.slurm.low = {"g1": numbered(7)}
        self.move()
        self.move(NOW + HOUR)
        self.assertEqual(self.slurm.requeued, [])

    def test_the_order_is_among_the_nodes_with_something_to_do(self):
        self.facts = {"g1": measured(pending=1), "g2": measured(), "g3": measured(pending=1)}
        self.slurm.job_ends = {"g1": NOW + 9 * HOUR, "g3": NOW + 3 * HOUR}  # g2 idle and level
        self.move()
        self.assertEqual(self.taken(), ["g3"])

    def test_nothing_is_read_of_updates_or_jobs_while_a_node_is_in_the_round(self):
        self.move()
        asked = []
        self.slurm.jobs = lambda requeue: asked.append("jobs") or ({}, {})
        ru.step(
            self.state, self.slurm, REASON, NOW + HOUR, lambda: asked.append("facts") or (None, ""), ARMED
        )
        self.assertEqual(asked, [])


class SlurmJson(unittest.TestCase):
    """What the round reads of Slurm's JSON (cluster_tools.slurm)."""

    def test_a_node_record(self):
        record = {"name": "g1", "state": ["IDLE", "DRAIN", "REBOOT_REQUESTED"],
                  "reason": "deepops rolling update 2027-01",
                  "boot_time": {"set": True, "infinite": False, "number": NOW}}  # fmt: skip
        self.assertEqual(ru.node_of(record), {"state": ["IDLE", "DRAIN", "REBOOT_REQUESTED"],
                                              "reason": "deepops rolling update 2027-01", "boot": NOW})  # fmt: skip
        never = {**record, "boot_time": {"set": False, "infinite": False, "number": 0}}
        self.assertEqual(ru.node_of(never)["boot"], 0)

    def test_a_release_without_the_boot_time_is_refused_by_name(self):
        """Read as zero, no reboot would ever be seen to end."""
        reply = json.loads(FIXTURE.read_text())
        del reply["nodes"][0]["boot_time"]
        with (
            mock.patch.object(slurm, "run", return_value=json.dumps(reply)),
            mock.patch.object(slurm, "shared", return_value=None),
            self.assertRaisesRegex(slurm.SchemaError, "nodes lack boot_time"),
        ):
            ru.Slurm().nodes()

    def test_the_end_of_each_nodes_jobs(self):
        def job(state, nodes, end):
            return {
                "job_state": [state],
                "nodes": nodes,
                "end_time": {"set": True, "infinite": False, "number": end},
            }

        jobs = [
            job("RUNNING", "g1", NOW + 100),
            job("RUNNING", "g[1-2]", NOW + 300),
            job("SUSPENDED", "g2", NOW + 500),
            job("PENDING", "", 0),
            job("COMPLETED", "g3", NOW - 5),
            {"job_state": ["RUNNING"], "nodes": "g4"},  # a release without end_time: no end known
            {
                "job_state": ["RUNNING"],
                "nodes": "g5",
                "end_time": {"set": True, "infinite": True, "number": 0},
            },
        ]
        self.assertEqual(slurm.job_ends(jobs),
                         {"g1": NOW + 300, "g2": NOW + 500, "g4": math.inf, "g5": math.inf})  # fmt: skip

    def test_which_jobs_a_round_waits_for(self):
        def job(number, qos, nodes="g1", state="RUNNING", **more):
            end = {"set": True, "infinite": False, "number": NOW + number}
            return {"job_id": number, "qos": qos, "nodes": nodes, "job_state": [state], "end_time": end,
                    "requeue": True, "batch_flag": True, **more}  # fmt: skip

        jobs = [
            job(1, "high"), job(2, "low", "g[1-2]"), job(3, "low", "g3", requeue=False),
            job(4, "low", "g4", batch_flag=False), job(5, "low", "", "PENDING"), job(6, "low", "g2"),
            job(7, "low", "g5", het_job_id={"set": True, "infinite": False, "number": 7}),
        ]  # fmt: skip
        with mock.patch.object(slurm, "load", return_value={"jobs": jobs}):
            ends, back = ru.Slurm().jobs(["low"])
            self.assertEqual(ends, {"g1": NOW + 1, "g3": NOW + 3, "g4": NOW + 4, "g5": NOW + 7})
            self.assertEqual(back, {"g1": [jobs[1]], "g2": [jobs[1], jobs[5]]})
            self.assertEqual(ru.Slurm().jobs()[1], {})
        with mock.patch.object(slurm, "run") as run:
            of = lambda n: {"set": True, "infinite": False, "number": n}  # noqa: E731
            task = numbered(6)[0] | {"array_job_id": of(6), "array_task_id": of(0)}
            slurm.requeue([*numbered(2), task], run)
        run.assert_called_once_with("scontrol", "requeue", "2,6_0")  # 6 alone is the whole array

    def test_the_reboot_is_slurms_own_with_the_rounds_reason(self):
        with mock.patch.object(slurm, "run") as run:
            ru.Slurm().reboot("g1", "deepops rolling update 2027-01")
        run.assert_called_once_with("scontrol", "reboot", "ASAP", "nextstate=RESUME",
                                    "reason=deepops rolling update 2027-01", "g1")  # fmt: skip


class Facts(unittest.TestCase):
    """The update facts read from Prometheus (cluster_tools.prometheus)."""

    def rows(self, *series):
        return [{"metric": {"__name__": name, **labels}, "value": [NOW, str(value)]}
                for name, labels, value in series]  # fmt: skip

    def read(self, rows):
        with mock.patch.object(ru.Prometheus, "query", return_value=rows) as query:
            out = ru.read_facts("http://metrics:9090")
        query.assert_called_once_with(ru.FACTS_QUERY)
        return out

    def test_one_query_gives_every_hosts_facts(self):
        facts, why = self.read(self.rows(
            ("os_updates_pending_packages", {"host": "g1", "kind": "all"}, 58),
            ("os_updates_reboot_required", {"host": "g1"}, 1),
            ("os_updates_apt_ok", {"host": "g1"}, 1),
            ("os_updates_metrics_timestamp_seconds", {"host": "g1"}, NOW - 60),
            ("os_updates_lists_last_success_timestamp_seconds", {"host": "g1"}, NOW - 90),
            ("os_updates_lists_max_age_seconds", {"host": "g1"}, 3 * DAY),
            ("os_updates_reboot_required", {"instance": "g2:9100"}, 0),
        ))  # fmt: skip
        self.assertEqual(why, "")
        self.assertEqual(facts, {"g1": measured(pending=58, reboot=1, at=NOW - 60, lists=NOW - 90),
                                 "g2": {"reboot": 0}})  # fmt: skip

    def test_a_node_that_boots_an_image_has_its_image_to_boot_and_nothing_else(self):
        """It is upgraded in its image: it publishes no pending packages, and a round took
        each such node for unknown and rebooted it every month."""
        facts, _ = self.read(self.rows(
            *((ru.IMAGE, {"node": n, "image": "rocky-9", "host": "head"}, 1) for n in ("n1", "n2", "n3")),
            (ru.REPORTS, {"host": "n1", "digest": "new"}, 1),
            (ru.REPORTS, {"host": "n2", "digest": "old"}, 1),
            (ru.BEHIND, {"host": "n2", "image": "rocky-9", "digest": "new"}, 1),
            ("os_updates_pending_packages", {"host": "n1", "kind": "all"}, 7),
        ))  # fmt: skip
        self.assertEqual(
            ru.judge(facts["n1"], "", NOW), (False, "it runs the last build of its image rocky-9")
        )
        self.assertEqual(ru.judge(facts["n2"], "", NOW), (True, "an earlier build of its image rocky-9"))
        todo, why = ru.judge(facts["n3"], "", NOW)
        self.assertTrue(todo)
        self.assertIn("which build of its image rocky-9 it runs is unknown", why)
        self.assertNotIn("head", facts, "the server that says it is not the node it is about")

    def test_the_query_takes_the_whole_upgrades_count_only(self):
        self.assertIn('kind=~"all|"', ru.FACTS_QUERY)
        for name in (*ru.FACTS, ru.IMAGE, ru.BEHIND, ru.REPORTS):
            self.assertIn(name, ru.FACTS_QUERY)

    def test_a_host_two_targets_report_reads_at_its_worse_value(self):
        facts, _ = self.read(self.rows(
            ("os_updates_pending_packages", {"host": "g1", "instance": "a", "kind": "all"}, 0),
            ("os_updates_pending_packages", {"host": "g1", "instance": "b", "kind": "all"}, 4),
            ("os_updates_apt_ok", {"host": "g1", "instance": "a"}, 1),
            ("os_updates_apt_ok", {"host": "g1", "instance": "b"}, 0),
            ("os_updates_metrics_timestamp_seconds", {"host": "g1", "instance": "a"}, NOW),
            ("os_updates_metrics_timestamp_seconds", {"host": "g1", "instance": "b"}, NOW - 9),
            ("os_updates_reboot_required", {"host": "g1", "instance": "a"}, "NaN"),
        ))  # fmt: skip
        self.assertEqual(facts, {"g1": {"pending": 4, "apt_ok": 0, "measured": NOW - 9}})

    def test_no_prometheus_or_no_answer_is_said_not_raised(self):
        self.assertEqual(ru.read_facts(""), (None, "no Prometheus set"))
        with mock.patch.object(ru.Prometheus, "query", side_effect=ru.PrometheusError("http://x: refused")):
            self.assertEqual(ru.read_facts("http://x"), (None, "http://x: refused"))


class Main(unittest.TestCase):
    def config(self, d, **more):
        cfg = Path(d, "cfg.json")
        cfg.write_text(json.dumps({"nodes": ["g1", "g2"], "reason": REASON, "state": f"{d}/state.json",
                                   "textfile": f"{d}/rolling-updates.prom", **ARMED, **more}))  # fmt: skip
        return str(cfg)

    def test_start_step_status_write_state_and_metrics(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = self.config(d)
            cluster = FakeSlurm(
                {"g1": {"state": ["IDLE"]}, "g2": {"state": ["IDLE", "DRAIN"], "reason": "bad fan"}}
            )
            self.assertEqual(ru.main(["x", cfg, "start"], cluster, NOW), 0)
            self.assertEqual(
                ru.main(["x", cfg, "step"], cluster, NOW, lambda: ({"g1": measured(pending=2)}, "")), 0
            )
            self.assertEqual(cluster.reboots[0][0], "g1")
            prom = Path(d, "rolling-updates.prom").read_text()
            self.assertIn('rolling_updates_node{node="g1",state="current"} 1', prom)
            self.assertIn('rolling_updates_nodes{state="up_to_date"} 0', prom)
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(ru.main(["x", cfg, "status"]), 0)
            shown = json.loads(out.getvalue())
            self.assertEqual(
                shown["current"]["why"], "2 packages pending", "status says why a node was taken"
            )
            self.assertEqual(shown["passed_over"], {"g2": "out of service (bad fan)"}, "and why one was not")
            self.assertEqual(ru.main(["x", cfg, "bogus"]), 2)

    def test_a_damaged_state_file_is_no_round_and_a_start_begins_one(self):
        """Cut short by a full disk or a power cut (it was not synced), it ended every step and
        every start in a traceback."""
        for text in ("", '{"round": "2027-', "[]", "null", "\x00" * 40):
            with self.subTest(text=text), tempfile.TemporaryDirectory() as d:
                cfg, path = self.config(d), Path(d, "state.json")
                path.write_text(text)
                cluster, err = (
                    FakeSlurm({"g1": {"state": ["IDLE"]}, "g2": {"state": ["IDLE"]}}),
                    io.StringIO(),
                )
                with mock.patch("sys.stderr", err), redirect_stdout(io.StringIO()):
                    for command in ("status", "check"):
                        self.assertEqual(ru.main(["x", cfg, command], cluster, NOW), 0)
                    self.assertEqual((path.read_text(), list(Path(d).glob("*.bad.*"))), (text, []))
                    self.assertEqual(ru.main(["x", cfg, "step"], cluster, NOW, lambda: (None, "")), 0)
                    self.assertEqual(cluster.reboots, [], "which node was in progress is not known")
                    self.assertEqual(ru.main(["x", cfg, "start"], cluster, NOW), 0)
                self.assertIn("no round is under way", err.getvalue())
                self.assertEqual(json.loads(path.read_text())["pending"], ["g1", "g2"])
                self.assertEqual([p.read_text() for p in Path(d).glob("state.json.bad.*")], [text])

    def test_check_and_start_refuse_another_reboot_program(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = self.config(d)
            plain = FakeSlurm({"g1": {"state": ["IDLE"]}}, settings={"RebootProgram": "/bin/systemctl reboot",
                                                                     "ResumeTimeout": 900})  # fmt: skip
            err = io.StringIO()
            with mock.patch("sys.stderr", err):
                self.assertEqual(ru.main(["x", cfg, "check"], plain, NOW), 1)
                self.assertEqual(ru.main(["x", cfg, "start"], plain, NOW), 1)
            self.assertIn("not armed: slurmctld's RebootProgram is /bin/systemctl reboot", err.getvalue())
            self.assertFalse(Path(d, "state.json").exists(), "no round begun")
            self.assertEqual(ru.main(["x", cfg, "check"], FakeSlurm({}), NOW), 0)
            self.assertEqual(
                ru.main(["x", self.config(d, reboot_program=""), "check"], FakeSlurm({}), NOW), 1
            )

    def test_a_step_reads_prometheus_where_the_config_names_it(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = self.config(d, prometheus_url="http://metrics:9090")
            cluster = FakeSlurm({"g1": {"state": ["IDLE"]}, "g2": {"state": ["IDLE"]}})
            ru.main(["x", cfg, "start"], cluster, NOW)
            with mock.patch.object(ru, "read_facts", return_value=({"g2": measured(reboot=1)}, "")) as read:
                self.assertEqual(ru.main(["x", cfg, "step"], cluster, NOW), 0)
            read.assert_called_once_with("http://metrics:9090")
            self.assertEqual([r[0] for r in cluster.reboots], ["g1"], "g1 has no sample: taken as pending")

    def test_a_state_file_of_before_the_fourth_state_still_moves_on(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = self.config(d)
            Path(d, "state.json").write_text(json.dumps({
                "round": "2027-01", "started": NOW, "pending": ["g1", "g2"], "done": [], "skipped": [],
                "current": None, "failed": None}))  # fmt: skip
            cluster = FakeSlurm({"g1": {"state": ["IDLE"]}, "g2": {"state": ["IDLE"]}})
            self.assertEqual(
                ru.main(["x", cfg, "step"], cluster, NOW, lambda: ({"g1": measured(), "g2": measured()}, "")),
                0,
            )
            self.assertEqual(json.loads(Path(d, "state.json").read_text())["up_to_date"], ["g1", "g2"])

    def test_a_start_waits_for_a_step_under_way_and_the_round_is_kept(self):
        """2026-12-10: the start and the step timers each loaded, acted on and saved the
        state with nothing between them. A step that read last month's finished round
        before a start ran whole saved that copy after it: this month's round was lost
        (or, the other way round, the node just asked to reboot dropped, and two drained).
        Each holds the state from its load to its save."""
        with tempfile.TemporaryDirectory() as d:
            cfg = self.config(d)
            ru.save(f"{d}/state.json", {"round": "2026-11", "started": 1, "pending": [], "passed_over": {},
                                        "done": ["g1", "g2"], "up_to_date": [], "skipped": [],
                                        "current": None, "failed": None})  # fmt: skip
            reading, go_on = threading.Event(), threading.Event()

            class Slow(FakeSlurm):
                def nodes(self):  # the step has read the state and asks Slurm
                    reading.set()
                    go_on.wait(10)
                    return super().nodes()

            table = {"g1": {"state": ["IDLE"]}, "g2": {"state": ["IDLE"]}}
            stepping = threading.Thread(target=ru.main, args=(["x", cfg, "step"], Slow(table), NOW))
            starting = threading.Thread(target=ru.main, args=(["x", cfg, "start"], FakeSlurm(table), NOW))
            with redirect_stdout(io.StringIO()):
                stepping.start()
                self.assertTrue(reading.wait(10))
                starting.start()
                starting.join(0.5)
                self.assertTrue(starting.is_alive(), "the start waits for the step's save")
                go_on.set()
                stepping.join(10)
                starting.join(10)
            state = ru.load(f"{d}/state.json")
            self.assertEqual((state["round"], state["pending"]), (ru.round_of(NOW), ["g1", "g2"]))

    def test_the_config_takes_the_prometheus_url_and_the_retired_scontrol(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertNotIn("scontrol", ru.load_config(self.config(d, scontrol="/usr/bin/scontrol")))
            self.assertEqual(ru.load_config(self.config(d, prometheus_url=""))["prometheus_url"], "")
            with self.assertRaises(config.ConfigError):
                ru.load_config(self.config(d, prometheus_url=9090))


if __name__ == "__main__":
    unittest.main()
