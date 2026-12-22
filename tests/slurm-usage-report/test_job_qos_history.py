"""scripts/slurm/job_qos_history.py: the QoS of past jobs, as OpenMetrics to backfill."""

import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import usage_report  # noqa: E402

spec = importlib.util.spec_from_file_location("job_qos_history", ROOT / "scripts/slurm/job_qos_history.py")
history = importlib.util.module_from_spec(spec)
spec.loader.exec_module(history)


class Prom:
    """Prometheus' range answer: {(job, user, account): [times]}, those in the range."""

    def __init__(self, series):
        self.series, self.asked = series, []

    def get(self, path, query, start, end, step):
        self.asked.append((start, end))
        result = [
            {"metric": dict(zip(("job_id", "user", "account"), job)),
             "values": [[t, "1"] for t in times if start <= t <= end]}
            for job, times in self.series.items()
        ]  # fmt: skip
        return {"status": "success", "data": {"result": [r for r in result if r["values"]]}}


A, B = ("1", "a", "t"), ("2", "b", "t")


class History(unittest.TestCase):
    def test_each_sample_has_the_qos_of_the_run_then(self):
        runs = {A: ((0, 100, "low"), (240, 0, "high"))}
        got = list(history.samples(Prom({A: [60, 120, 240, 300]}), 0, 360, lambda jobs, s, e: runs))
        self.assertEqual([(labels[3], begun, at) for labels, begun, at in got],
                         [("low", 0, 60), ("low", 0, 120), ("high", 240, 240), ("high", 240, 300)])  # fmt: skip

    def test_a_job_the_accounting_does_not_name_is_left_out(self):
        got = list(
            history.samples(Prom({A: [60], B: [60]}), 0, 120, lambda jobs, s, e: {B: ((0, 0, "low"),)})
        )
        self.assertEqual(got, [((*B, "low"), 0, 60)])

    def test_the_days_are_asked_one_by_one_and_no_minute_twice(self):
        prom = Prom({A: [0, 86340, 86400]})
        got = list(history.samples(prom, 0, 2 * 86400, lambda jobs, s, e: {A: ((0, 0, "low"),)}))
        self.assertEqual(prom.asked, [(0, 86340), (86400, 172740)])
        self.assertEqual([at for _, _, at in got], [0, 86340, 86400])

    def test_the_text_is_openmetrics_of_the_series_the_report_reads(self):
        name = usage_report.JOB_QOS_HISTORY
        lines = list(history.text([((*A, "low"), 5, 60)]))
        self.assertEqual(lines[1], f"# TYPE {name} gauge")
        self.assertEqual(lines[2], name + '{job_id="1",user="a",account="t",qos="low"} 5 60')
        self.assertEqual(lines[-1], "# EOF")
        self.assertIn(f'(1, {name}{{account="t"}})', usage_report.held_util('account="t"'))

    def test_the_history_counts_only_while_the_job_held_its_gpus(self):
        """2026-12-22: a backfilled series outlived each job by the lookback, and ten
        messages' hours grew by one."""
        self.assertIn(
            '> bool 0) and on (job_id) slurm_gpu_allocated{account="t"})',
            usage_report.held_util('account="t"'),
        )


if __name__ == "__main__":
    unittest.main()
