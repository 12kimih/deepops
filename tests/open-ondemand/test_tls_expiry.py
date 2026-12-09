"""roles/open_ondemand publishes the portal certificate's expiry through roles/tls_expiry,
the collector every role's certificates share, not a script and units of its own: the
same metric names (open_ondemand_tls_cert_not_after_seconds, _readable) that
roles/prometheus' rules alert on, one way for every certificate."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import ROOT, condition, load, render, role_variables  # noqa: E402

ROLE = "roles/open_ondemand"


def items(metrics):
    v = role_variables("open_ondemand")
    return render(v["open_ondemand_items"], {**v, "deepops_cache_dir": "/c", "open_ondemand_tls_dir": "/t",
                                             "open_ondemand_session_dir": "/s", "open_ondemand_login": "ldap",
                                             "open_ondemand_cluster_name": "c", "open_ondemand_tls_metrics": metrics})  # fmt: skip


class SharedCollector(unittest.TestCase):
    def test_the_portal_declares_its_certificate_to_the_shared_collector(self):
        (task,) = load(f"{ROLE}/tasks/tls_metrics.yml")
        self.assertEqual(task["include_role"], {"name": "tls_expiry"})
        v = role_variables("open_ondemand")
        self.assertEqual(task["vars"]["tls_expiry_service"], "open_ondemand", "the metric names' first part")
        self.assertEqual(render(task["vars"]["tls_expiry_cert"], v), "/etc/ssl/open-ondemand/fullchain.pem")
        self.assertTrue(condition(task["when"], {"open_ondemand_tls_metrics": True}))
        self.assertFalse(condition(task["when"], {"open_ondemand_tls_metrics": False}))

    def test_no_collector_of_its_own(self):
        self.assertFalse((ROOT / ROLE / "files/open-ondemand-tls-metrics").exists())
        for metrics in (True, False):
            self.assertFalse(
                [i for i in items(metrics) if "tls-metrics" in i or "open_ondemand_tls.prom" in i]
            )

    def test_the_declaration_goes_with_the_component_or_the_switch(self):
        tls_dir = role_variables("open_ondemand")["tls_expiry_dir"]
        self.assertIn(f"file:{tls_dir}/open_ondemand.json", items(True))
        self.assertNotIn(f"file:{tls_dir}/open_ondemand.json", items(False))
        for path in ("absent.yml", "present.yml"):
            refresh = [t for t in load(f"{ROLE}/tasks/{path}")
                       if t.get("include_role") == {"name": "tls_expiry", "tasks_from": "refresh"}]  # fmt: skip
            self.assertEqual(len(refresh), 1, f"{path} publishes the expiry without the portal's")


if __name__ == "__main__":
    unittest.main()
