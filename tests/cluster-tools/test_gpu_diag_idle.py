#!/usr/bin/env python3
"""gpu-diag-idle's look over the busy cluster of scenario.py, read through the fake scontrol
as the command reads the real one: what a dry run says it would do."""

import json
import tempfile
import time
import unittest
from pathlib import Path

import common
import scenario


class DryRun(unittest.TestCase):
    def look(self, *args, limits=None, reservations=()):
        """The lines of `gpu-diag-idle run CONFIG --dry-run ARGS`, each running job ending in
        LIMITS[its node] hours (none: no time limit)."""
        with tempfile.TemporaryDirectory() as d:
            scenario.write(d)
            jobs = Path(d, "jobs.json")
            data = json.loads(jobs.read_text())
            for job in data["jobs"]:
                hours = (limits or {}).get(job["nodes"])
                job["end_time"] = {"set": True, "infinite": hours is None,
                                   "number": int(time.time() + (hours or 0) * 3600)}  # fmt: skip
            jobs.write_text(json.dumps(data))
            Path(d, "reservations.json").write_text(
                json.dumps({"meta": data["meta"], "reservations": list(reservations)})
            )
            config = Path(d, "config.json")
            config.write_text(json.dumps({
                "level": 2, "timeouts": {"2": 1200}, "period_days": 7, "reserved_nodes": 1, "hostengine": "", "program": "dcgmi",
                "overdue_days": 28, "drain_on_failure": True, "reservation_prefix": "gpu-diag", "textfile_dir": d,
                "textfile": "x.prom", "metrics_file": f"{d}/kept.prom", "state_file": f"{d}/state/state.json",
                "raw_dir": f"{d}/raw"}))  # fmt: skip
            r = common.run_tool("gpu_diag_idle", "run", str(config), "--dry-run", *args, env={"FIXTURES": d})
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertFalse(Path(d, "x.prom").exists(), "a dry run publishes nothing")
            return r.stdout.replace("gpu-diag-idle: ", "").splitlines()

    def test_the_busy_node_free_soonest_is_reserved_and_an_idle_one_diagnosed(self):
        said = self.look(limits={"gpu1": 30, "gpu2": 9, "gpu4": 1, "gpu6": 20})
        self.assertEqual(said[0], "gpu2: dry run: would reserve")  # gpu4 is drained
        self.assertEqual(said[2:], ["gpu3: dry run: would reserve", "gpu3: dry run: would diagnose it"])

    def test_nodes_whose_jobs_have_no_end_are_not_waited_for(self):
        self.assertEqual(self.look()[0], "gpu3: dry run: would reserve")

    def test_one_node_named_says_why_it_waits_or_is_left_alone(self):
        self.assertIn(
            "waits for its jobs, reserved from", self.look("--node", "gpu1", limits={"gpu1": 30})[-2]
        )
        self.assertIn("gpu4: left alone: ", self.look("--node", "gpu4")[0])


if __name__ == "__main__":
    unittest.main()
