"""cluster_tools.rolling_updates: the compute nodes' monthly update through Slurm's own
reboot, one node at a time (owner 2026-12-03). A fake Slurm stands in for scontrol."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import rolling_updates as ru  # noqa: E402

REASON = "deepops rolling update"
NOW = 1_800_000_000


class FakeSlurm:
    """Nodes as {name: {state, reason, boot}}; reboots asked for, in order."""

    def __init__(self, nodes):
        self.nodes, self.reboots = nodes, []

    def node(self, name):
        n = self.nodes[name]
        return {
            "state": set(n.get("state", {"IDLE"})),
            "reason": n.get("reason", ""),
            "boot": n.get("boot", 0),
        }

    def reboot(self, name, reason):
        self.reboots.append((name, reason))
        self.nodes[name].update(state={"IDLE", "DRAIN", "REBOOT_REQUESTED"}, reason=reason)


class Round(unittest.TestCase):
    def setUp(self):
        self.slurm = FakeSlurm({n: {"state": {"MIXED"}, "boot": NOW - 86400} for n in ("g1", "g2", "g3")})
        self.state = ru.start({}, ["g1", "g2", "g3"], NOW)

    def move(self, at=NOW):
        self.state, said = ru.step(self.state, self.slurm, REASON, at)
        return said

    def back(self, name, at, **node):
        self.slurm.nodes[name].update({"state": {"IDLE"}, "reason": "", "boot": at, **node})

    def test_one_node_at_a_time_until_each_is_back(self):
        self.move()
        self.assertEqual(self.slurm.reboots, [("g1", f"{REASON} {ru.round_of(NOW)}")])
        self.move(NOW + 3600)
        self.assertEqual(len(self.slurm.reboots), 1, "no second node while g1 is in the round")
        self.slurm.nodes["g1"]["state"] = {"DOWN", "REBOOT_ISSUED"}
        self.move(NOW + 7200)
        self.assertEqual(len(self.slurm.reboots), 1, "still rebooting")
        self.back("g1", NOW + 7300)
        self.move(NOW + 10800)
        self.assertEqual(self.state["done"], ["g1"])
        self.assertEqual([r[0] for r in self.slurm.reboots], ["g1", "g2"], "then the next")

    def test_a_node_drained_by_someone_else_is_skipped_and_named(self):
        self.slurm.nodes["g1"].update(state={"IDLE", "DRAIN"}, reason="bad fan [admin]")
        said = self.move()
        self.assertEqual(self.state["skipped"], [{"node": "g1", "reason": "bad fan [admin]"}])
        self.assertEqual([r[0] for r in self.slurm.reboots], ["g2"])
        self.assertIn("g1: skipped", said[0])

    def test_a_node_that_does_not_come_back_stops_the_round(self):
        self.move()
        self.back("g1", NOW + 600, state={"IDLE", "DRAIN"}, reason="NHC: check_nv_gpu_count: 7 of 8 GPUs")
        said = self.move(NOW + 3600)
        self.assertEqual(self.state["failed"]["node"], "g1")
        self.assertIn("the round stops", said[0])
        self.move(NOW + 7200)
        self.assertEqual([r[0] for r in self.slurm.reboots], ["g1"], "nothing more this round")
        self.assertIn('rolling_updates_failed{node="g1"', ru.metrics(self.state, NOW))

    def test_a_reboot_slurm_gave_up_on_stops_the_round(self):
        self.move()
        self.slurm.nodes["g1"].update(state={"DOWN"}, reason="reboot timed out")
        self.move(NOW + 3600)
        self.assertEqual(self.state["failed"], {"node": "g1", "reason": "reboot timed out"})

    def test_back_but_not_yet_resumed_waits(self):
        self.move()
        self.back("g1", NOW + 600, state={"IDLE", "DRAIN"}, reason=f"{REASON} {ru.round_of(NOW)}")
        self.move(NOW + 900)
        self.assertEqual((self.state["done"], self.state["failed"]), ([], None))

    def test_a_new_start_keeps_a_round_under_way_and_replaces_a_stopped_one(self):
        self.move()
        self.assertIs(ru.start(self.state, ["g1", "g2", "g3"], NOW + 86400 * 31), self.state)
        self.state["failed"] = {"node": "g1", "reason": "x"}
        fresh = ru.start(self.state, ["g1", "g2", "g3"], NOW + 86400 * 31)
        self.assertEqual((fresh["pending"], fresh["failed"]), (["g1", "g2", "g3"], None))


class Parse(unittest.TestCase):
    def test_a_scontrol_line(self):
        line = ("NodeName=g1 Arch=x86_64 CoresPerSocket=32 State=IDLE+DRAIN+REBOOT_REQUESTED ThreadsPerCore=1 "
                "BootTime=2027-01-15T08:00:00 SlurmdStartTime=2027-01-15T08:01:00 "
                "Reason=deepops rolling update 2027-01 [root@2027-01-15T09:00:00] Comment=(null)")  # fmt: skip
        node = ru.parse_node(line)
        self.assertEqual(node["state"], {"IDLE", "DRAIN", "REBOOT_REQUESTED"})
        self.assertEqual(node["reason"], "deepops rolling update 2027-01")
        self.assertGreater(node["boot"], 0)
        self.assertEqual(ru.parse_node("NodeName=g2 State=DOWN*+REBOOT_ISSUED BootTime=None")["state"],
                         {"DOWN", "REBOOT_ISSUED"})  # fmt: skip


class Main(unittest.TestCase):
    def test_start_step_status_write_state_and_metrics(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d, "cfg.json")
            cfg.write_text(json.dumps({"nodes": ["g1"], "reason": REASON, "state": f"{d}/state.json",
                                       "textfile": f"{d}/rolling-updates.prom"}))  # fmt: skip
            slurm = FakeSlurm({"g1": {"state": {"IDLE"}}})
            self.assertEqual(ru.main(["x", str(cfg), "start"], slurm, NOW), 0)
            self.assertEqual(ru.main(["x", str(cfg), "step"], slurm, NOW), 0)
            self.assertEqual(slurm.reboots[0][0], "g1")
            prom = Path(d, "rolling-updates.prom").read_text()
            self.assertIn('rolling_updates_node{node="g1",state="current"} 1', prom)
            self.assertEqual(ru.main(["x", str(cfg), "bogus"]), 2)


if __name__ == "__main__":
    unittest.main()
