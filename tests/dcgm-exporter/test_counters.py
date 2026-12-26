"""roles/nvidia-dcgm-exporter/files/dcgm-exporter-counters.py: the exporter is restarted
where a GPU's profiling counters stand still under work (2026-12-26: 25 hours of a GPU's
jobs were told as computing nothing), and nowhere else."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "counters", ROOT / "roles/nvidia-dcgm-exporter/files/dcgm-exporter-counters.py"
)
counters = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(counters)


def page(**gpus):
    """The exporter's page for {g0: (utilisation, engine, share of the memory)}."""
    lines = ["# HELP DCGM_FI_DEV_GPU_UTIL_RATIO GPU utilization"]
    for name, (util, engine, held) in gpus.items():
        labels = f'gpu="{name[1:]}",UUID="GPU-0",modelName="NVIDIA X",hostname="node1"'
        fields = {
            counters.UTIL: util,
            counters.ENGINE: engine,
            counters.USED: held * 48e9,
            counters.SIZE: 48e9,
        }
        lines += [f"{f}{{{labels}}} {v}" for f, v in fields.items() if v is not None]
    return "\n".join(lines) + "\n"


STOPPED, WORKS, IDLE = (0.97, 0, 0.5), (0.97, 0.9, 0.5), (0, 0, 0.5)


class Watch(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.state = str(Path(d.name, "state.json"))
        self.now, self.restarts = 1_000_000.0, []

    def look(self, text):
        answer = mock.MagicMock()
        answer.__enter__.return_value.read.return_value = text.encode()
        with (
            mock.patch.object(counters.urllib.request, "urlopen", return_value=answer),
            mock.patch.object(counters.time, "time", return_value=self.now),
            mock.patch.object(counters.subprocess, "run", side_effect=lambda a, **_: self.restarts.append(a)),
            mock.patch("builtins.print"),
        ):
            self.assertEqual(counters.main(["x", "http://localhost/metrics", "e.service", self.state]), 0)
        self.now += 300

    def test_counters_that_stand_still_under_work_restart_the_exporter(self):
        for _ in range(2):
            self.look(page(g0=WORKS, g3=STOPPED))
        self.assertEqual(self.restarts, [], "one look decides nothing")
        self.look(page(g0=WORKS, g3=STOPPED))
        self.assertEqual(self.restarts, [["systemctl", "try-restart", "e.service"]])

    def test_a_job_between_two_programs_does_not_start_the_count_anew(self):
        for text in (page(g0=STOPPED), page(g0=IDLE), page(g0=STOPPED), page(g0=IDLE), page(g0=STOPPED)):
            self.look(text)
        self.assertEqual(len(self.restarts), 1)

    def test_an_engine_that_ran_once_works(self):
        for text in (page(g0=STOPPED), page(g0=STOPPED), page(g0=WORKS), page(g0=STOPPED), page(g0=STOPPED)):
            self.look(text)
        self.assertEqual(self.restarts, [])

    def test_a_restart_that_did_not_help_waits(self):
        for _ in range(int(counters.AGAIN / 300) + 2):
            self.look(page(g0=STOPPED))
        self.assertEqual(len(self.restarts), 1)
        for _ in range(3):
            self.look(page(g0=STOPPED))
        self.assertEqual(len(self.restarts), 2)

    def test_idle_empty_and_unprofiled_gpus_restart_nothing(self):
        for _ in range(6):
            # The second: NVML's figure stays up after a job ended, and nothing holds memory.
            self.look(page(g0=IDLE, g1=(1, 0, 0.01), g2=(0.9, None, 0.5)))
        self.assertEqual(self.restarts, [])

    def test_a_gpu_in_instances_works_where_one_does(self):
        half = page(g0=STOPPED) + page(g0=WORKS)
        for _ in range(4):
            self.look(half)
        self.assertEqual(self.restarts, [])

    def test_no_answer_and_a_damaged_state_are_no_fault(self):
        Path(self.state).write_text("{")
        for _ in range(3):
            self.look(page(g0=STOPPED))
        self.assertEqual(len(self.restarts), 1)
        self.assertEqual(json.loads(Path(self.state).read_text())["looks"], {})
        with (
            mock.patch.object(counters.urllib.request, "urlopen", side_effect=OSError("refused")),
            mock.patch("builtins.print"),
        ):
            self.assertEqual(counters.main(["x", "http://localhost/metrics", "e.service", self.state]), 0)

    def test_the_fields_are_the_ones_the_exporter_is_told_to_give(self):
        rows = (ROOT / "roles/nvidia-dcgm-exporter/files/dcgm-custom-metrics.csv").read_text().splitlines()
        given = {r.split(",")[0].strip() for r in rows if not r.startswith("#")}
        self.assertLessEqual({counters.UTIL, counters.ENGINE, counters.USED, counters.SIZE}, given)


if __name__ == "__main__":
    unittest.main()
