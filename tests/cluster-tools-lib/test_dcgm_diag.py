"""cluster_tools.dcgm_diag: dcgmi diag once per GPU model. dcgmi is a stand-in; nothing
is run."""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import dcgm_diag as dd  # noqa: E402
from cluster_tools.exits import CannotRun  # noqa: E402

# dcgmi discovery -l's table, as DCGM 4 prints it, on a host of two models.
DISCOVERY = """3 GPUs found (Active).
+--------+----------------------------------------------------------------------+
| GPU ID | Device Information                                                   |
+--------+----------------------------------------------------------------------+
| 0      | Name: Model A                                                        |
|        | PCI Bus ID: 00000000:1B:00.0                                         |
|        | Device UUID: GPU-00000000-0000-0000-0000-000000000000                |
+--------+----------------------------------------------------------------------+
| 1      | Name: Model A                                                        |
|        | PCI Bus ID: 00000000:1C:00.0                                         |
+--------+----------------------------------------------------------------------+
| 2      | Name: Model B                                                        |
|        | PCI Bus ID: 00000000:3D:00.0                                         |
+--------+----------------------------------------------------------------------+
0 NvSwitches found.
+-----------+----------------------------------------------------------------------+
| Switch ID | Device Information                                                   |
+-----------+----------------------------------------------------------------------+
"""


class Groups(unittest.TestCase):
    def test_one_group_per_model_in_order(self):
        self.assertEqual(dd.groups(DISCOVERY), [("Model A", [0, 1]), ("Model B", [2])])

    def test_nothing_found(self):
        self.assertEqual(dd.groups("Error: unable to establish a connection"), [])


class Runs(unittest.TestCase):
    def runner(self, results):
        calls = []

        def run(argv):
            calls.append(argv)
            if argv[1] == "discovery":
                return 0, DISCOVERY, ""
            return results.pop(0)

        return calls, run

    def test_each_model_its_own_run_with_the_same_arguments(self):
        calls, run = self.runner([(0, "A ok\n", ""), (0, "B ok\n", "")])
        status, out = dd.diag("unix:///run/x.sock", 1, False, run)
        self.assertEqual(status, 0)
        self.assertEqual(
            calls[1:],
            [
                ["dcgmi", "diag", "--host", "unix:///run/x.sock", "-r", "1", "-i", "0,1"],
                ["dcgmi", "diag", "--host", "unix:///run/x.sock", "-r", "1", "-i", "2"],
            ],
        )
        self.assertIn("== Model B: GPUs 2 (exit 0)", out)

    def test_the_power_test_aims_one_watt_under_the_lowest_enforced_limit(self):
        # 2026-12-24: DCGM's own target for a model was its limit, and the test refused it.
        def run(argv):
            calls.append(argv)
            if argv[0] == "nvidia-smi":
                return 0, "Model A, 450.00\nModel A, 400.00\nModel B, [N/A]\n", ""
            return (0, DISCOVERY, "") if argv[1] == "discovery" else (0, "ok\n", "")

        calls = []
        dd.diag("", 3, False, run)
        diags = [c for c in calls if c[1] == "diag"]
        self.assertEqual(diags[0][-2:], ["-p", "targeted_power.target_power=399"])
        self.assertNotIn("-p", diags[1])
        calls.clear()
        dd.diag("", 2, False, run)
        self.assertFalse([c for c in calls if c[0] == "nvidia-smi" or "-p" in c])

    def test_a_limit_of_no_number_leaves_dcgms_own_target(self):
        for limit in ("nan", "inf", "[N/A]", ""):
            with self.subTest(limit=limit):
                listing = f"Model A, 400\nModel A, {limit}\nModel B, 300\n"
                self.assertEqual(dd.power_limits(listing), {"Model B": 300})

    def test_a_failed_run_is_the_exit_status_and_json_holds_each_run(self):
        calls, run = self.runner([(0, '{"tests": []}', ""), (226, "not json", "")])
        status, out = dd.diag("", 2, True, run)
        self.assertEqual(status, 226)
        self.assertEqual(calls[1][-1], "-j")
        data = json.loads(out)
        self.assertEqual([g["exit"] for g in data["groups"]], [0, 226])
        self.assertEqual(data["groups"][0]["result"], {"tests": []})
        self.assertEqual(data["groups"][1]["result"], "not json")

    def test_no_gpu_found_fails(self):
        with self.assertRaises(CannotRun):
            dd.diag("", 1, False, lambda argv: (255, "", "unable to connect"))


if __name__ == "__main__":
    unittest.main()
