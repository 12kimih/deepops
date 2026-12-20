"""cluster_tools.gpu_live: what each GPU does now, read from Prometheus keyed by Slurm's
index (sq's GPU view shows it: tests/cluster-tools/test_sq.py, LiveGpuTests)."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import gpu_live  # noqa: E402


def sample(value, **labels):
    return {"metric": labels, "value": [1_800_000_000, str(value)]}


class FakePrometheus:
    def __init__(self, by_expr):
        self.by_expr, self.asked = by_expr, []

    def query(self, expr):
        self.asked.append(expr)
        return self.by_expr.get(expr, [])


ANSWERS = {
    gpu_live.SERIES["busy"]: [
        sample(0.42, host="g1", device="nvidia0"),
        sample(0, host="g1", device="nvidia1"),
    ],
    gpu_live.SERIES["memory"]: [sample(2**30, host="g1", device="nvidia0")],
    gpu_live.SERIES["capacity"]: [sample(48 * 2**30, host="g1", device="nvidia0")],
    gpu_live.SERIES["temperature"]: [sample(61, host="g1", device="nvidia0")],
    gpu_live.SERIES["slowdown"]: [sample(87, host="g1", device="nvidia0")],
    gpu_live.SERIES["power"]: [
        sample(210.4, host="g1", device="nvidia0"),
        sample("NaN", host="g1", device="x"),
    ],
    gpu_live.OUTSIDE: [
        sample(2**30, host="g1", device="nvidia1", user="kim", process="python"),
        sample(3 * 2**30, host="g1", device="nvidia1", user="lee", process="vllm"),
        sample(1, host="other", device="nvidia0", user="park", process="a"),
    ],
}


class Read(unittest.TestCase):
    def test_figures_by_host_and_slurms_index(self):
        gpus = gpu_live.read(FakePrometheus(ANSWERS))
        self.assertEqual(gpus[("g1", 0)], {"busy": 0.42, "memory": 2**30, "capacity": 48 * 2**30,
                                           "power": 210.4, "temperature": 61, "slowdown": 87,
                                           "outside": []})  # fmt: skip
        self.assertEqual([p["user"] for p in gpus[("g1", 1)]["outside"]], ["lee", "kim"], "largest first")
        self.assertIsNone(gpus[("g1", 1)]["memory"], "no series: unknown, not 0")
        self.assertNotIn(("g1", "x"), gpus, "a label that is no Slurm device is left out")

    def test_a_dcgm_field_is_keyed_as_the_recorded_series(self):
        self.assertIn("DCGM_FI_DEV_GPU_TEMP_CELSIUS", gpu_live.SERIES["temperature"])
        self.assertIn("host_gpu:dcgm_slurm_device:info", gpu_live.SERIES["temperature"])

    def test_only_the_hosts_asked_for(self):
        self.assertEqual({k[0] for k in gpu_live.read(FakePrometheus(ANSWERS), hosts=["g1"])}, {"g1"})

    def test_no_url_no_client(self):
        self.assertIsNone(gpu_live.api_for(""))
        self.assertEqual(gpu_live.api_for("http://m:9090").timeout, gpu_live.TIMEOUT)


if __name__ == "__main__":
    unittest.main()
