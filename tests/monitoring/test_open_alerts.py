"""The overview's table of open alerts goes by severity, then by host in the site's order, then
the longest open first: the value its query sorts by, worked out by Prometheus."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

import promtool_runner

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/dashboards"))
import cluster_overview  # noqa: E402

# (severity, name, host, when it began), as the table must have them.
ROWS = [
    ("critical", "Down", "node2", 1_700_000_500),
    ("critical", "Disk", "node10", 1_700_000_100),
    ("critical", "Heat", "node10", 1_700_000_200),
    ("critical", "Rules", "", 1_600_000_000),
    ("warning", "Disk", "node2", 1_500_000_000),
    ("warning", "Site", "", 1_500_000_000),
]


class OpenAlerts(unittest.TestCase):
    def test_the_value_the_table_goes_by(self):
        series, samples = [], []
        for host, place in (("node2", 1), ("node10", 2)):
            series.append((f'deepops_host_order{{for_host="{host}",place="00{place}"}}', place))
        for severity, name, host, began in reversed(ROWS):
            labels = f'alertname="{name}",severity="{severity}"' + (f',host="{host}"' if host else "")
            series.append((f'ALERTS{{alertstate="firing",{labels},gpu="0"}}', 1))
            series.append((f'ALERTS{{alertstate="firing",{labels},gpu="1"}}', 1))
            series.append((f'ALERTS_FOR_STATE{{{labels},gpu="0"}}', began + 50))
            series.append((f'ALERTS_FOR_STATE{{{labels},gpu="1"}}', began))
        for severity, name, host, began in ROWS:
            place = {"node2": 1, "node10": 2, "": 999}[host]
            samples.append(((severity == "warning") * 10**13 + place * 10**10 + began, severity, name, host))
        self.assertEqual([s[1:] for s in sorted(samples)], [r[:3] for r in ROWS])
        test = {
            "evaluation_interval": "1m",
            "tests": [{
                "interval": "1m",
                "input_series": [{"series": s, "values": f"{v} {v}"} for s, v in series],
                "promql_expr_test": [{
                    "expr": cluster_overview.open_alerts(),
                    "eval_time": "1m",
                    "exp_samples": [
                        {"labels": f'{{alertname="{n}",severity="{s}"' + (f',host="{h}"' if h else "") + "}",
                         "value": value}
                        for value, s, n, h in samples
                    ],
                }],
            }],
        }  # fmt: skip
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "tests.yml")
            path.write_text(json.dumps(test))
            result = promtool_runner.run(["test", "rules", str(path)], cwd=tmp)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
