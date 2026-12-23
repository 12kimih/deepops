"""Whether Prometheus and Alertmanager took a reload: one check for both
(roles/container_service tasks/reloaded.yml, plugins/filter/config_reload.py).

SIGHUP succeeds whether or not the file is taken. Prometheus's check once asked its own
TSDB for prometheus_config_last_reload_successful, which answers with the last scrape,
from before the reload: a refused configuration passed.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402
from ansible_yaml import load, render, role_defaults, same_name  # noqa: E402

GAUGES = "{0}_config_last_reload_successful {1}\n{0}_config_last_reload_success_timestamp_seconds {2}\n"


class Filter(unittest.TestCase):
    def setUp(self):
        self.filters = in_tree.load("plugins/filter/config_reload.py")

    def test_a_reload_counts_once_a_later_load_worked(self):
        state = self.filters.config_reload_state
        for prefix in ("prometheus", "alertmanager"):
            with self.subTest(prefix):
                self.assertEqual(state(GAUGES.format(prefix, 1, "1.7965e+09"), 1796400000, prefix), "taken")
                self.assertEqual(state(GAUGES.format(prefix, 1, "1.7964e+09"), 1796400000, prefix), "not yet")
                self.assertEqual(state(GAUGES.format(prefix, 0, "1.7964e+09"), 1796400000, prefix), "refused")
                self.assertEqual(state("", 0, prefix), "not yet")
                self.assertEqual(self.filters.config_last_load("", prefix), 0)
                self.assertEqual(self.filters.config_last_load(GAUGES.format(prefix, 1, "12"), prefix), 12)
        # One service's gauges never answer for the other's.
        self.assertEqual(state(GAUGES.format("alertmanager", 1, "2"), 1, "prometheus"), "not yet")


class Roles(unittest.TestCase):
    def check(self, role, path):
        [task] = [t for t in load(path) if same_name(t.get("name"), f"Check {role} took the configuration")]
        self.assertEqual(task["include_role"], {"name": "container_service", "tasks_from": "reloaded"})
        return task["vars"]["container_service_reload"]

    def test_each_reads_its_live_metrics_against_the_load_before_its_ask(self):
        for role, path, port in (
            ("Prometheus", "roles/prometheus/tasks/present.yml", "prometheus_port"),
            ("Alertmanager", "roles/alertmanager/tasks/reloaded.yml", "alertmanager_port"),
        ):
            with self.subTest(role):
                reload = self.check(role, path)
                prefix = role.lower()
                paths = role_defaults("prometheus_paths")
                formats = {
                    f"{prefix}_url_format": render(
                        paths[f"{prefix}_url_format"], {port: 9, "alertmanager_clustered": False}
                    )
                }
                self.assertEqual(render(reload["url"], formats), "http://localhost:9/metrics")
                self.assertEqual(reload["prefix"], prefix)
                self.assertEqual(reload["before"], f"{{{{ {prefix}_reload_asked }}}}")
                handlers = load(f"roles/{prefix}/handlers/main.yml")
                [note] = [h for h in handlers if f"{prefix}_reload_asked" in h.get("set_fact", {})]
                self.assertIn(
                    f"config_last_load('{prefix}')",
                    note["set_fact"][f"{prefix}_reload_asked"],
                )
                # Read before the ask: the handlers run in the order written.
                names = [h["name"] for h in handlers]
                self.assertLess(names.index(note["name"]), names.index(f"Reload {prefix}"))

    def test_the_shared_check_waits_for_a_load_after_the_ask(self):
        read, check = load("roles/container_service/tasks/reloaded.yml")
        self.assertIn("== 'taken'", read["until"])
        self.assertEqual(check["assert"]["that"], "_state == 'taken'")
