"""A tool's own default of a figure is the setting's: a config written without the key acted
on another one (login_leftovers ended a multiplexer after 14 days, the setting said 30)."""

import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import login_leftovers, login_load, submit_holds, usage_report  # noqa: E402

DEFAULTS = yaml.safe_load((ROOT / "roles/deploy_defaults/defaults/main.yml").read_text())


class Defaults(unittest.TestCase):
    def test_each_threshold_is_its_settings(self):
        for prefix, tool in (("login_leftovers", login_leftovers), ("login_load", login_load)):
            for name, figure in tool.THRESHOLDS.items():
                setting = f"{prefix}_{name}"
                setting = {"login_load_size_seconds": "login_load_tree_size_seconds"}.get(setting, setting)
                with self.subTest(setting=setting):
                    self.assertEqual(figure, DEFAULTS[setting])
        self.assertEqual(submit_holds.MAX_AGE, DEFAULTS["submit_holds_max_age"])

    def test_a_long_query_waits_for_prometheus_to_say_it_is_too_long(self):
        bound = yaml.safe_load((ROOT / "roles/prometheus/defaults/main.yml").read_text())[
            "prometheus_query_timeout"
        ]
        self.assertEqual(bound, "1m")
        self.assertTrue(60 < usage_report.PERIOD_TIMEOUT <= 90, "no longer than Prometheus itself answers")


if __name__ == "__main__":
    unittest.main()
