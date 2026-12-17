"""roles/rsyslog_client proves the forward end to end, and never runs on the log server.

rsyslogd running said nothing of the forward: a refused port or a sender the server does
not allow queued every line on the client, and the play passed. The client now logs a
line of its own and waits for it in the server's tree. The Kubernetes deploy's log
server, a control plane host, is in k8s_cluster too and forwarded its own lines to
itself."""

import datetime
import importlib.util
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load, render, role_defaults  # noqa: E402

spec = importlib.util.spec_from_file_location("components", ROOT / "plugins/filter/components.py")
components = importlib.util.module_from_spec(spec)
spec.loader.exec_module(components)
REGISTRY = yaml.safe_load((ROOT / "roles/deploy_defaults/vars/main.yml").read_text())[
    "deepops_component_registry"
]
VARS = yaml.safe_load((ROOT / "roles/rsyslog_client/vars/main.yml").read_text())


class Probe(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)

    def find(self, line):
        script = render(VARS["rsyslog_client_probe_find"], {})
        return subprocess.run(["sh", "-c", script, "sh", str(self.tmp), line], capture_output=True).returncode

    def put(self, host, day, text):
        path = self.tmp / host / day / "syslog.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def test_the_line_is_found_in_the_days_file_of_any_host(self):
        today = datetime.date.today()
        line = "deepops-forward-check n1 20261210T010203.000001"
        self.assertEqual(self.find(line), 1, "nothing filed yet")
        self.put("n1", (today - datetime.timedelta(days=3)).isoformat(), line + "\n")
        self.assertEqual(self.find(line), 1, "an old day's file is not read")
        self.put("node-1", today.isoformat(), f"Dec 10 01:02:03 n1 deepops-forward-check: {line}\n")
        self.assertEqual(self.find(line), 0)
        self.assertEqual(self.find("deepops-forward-check n1 2026.*"), 1, "fixed text, not a pattern")

    def test_the_role_waits_for_it_on_the_server_it_forwards_to(self):
        [check] = [
            t
            for t in load("roles/rsyslog_client/tasks/present.yml")
            if t.get("name") == "Check a line reaches the log server"
        ]
        # An include its condition gates: a skipped task's delegate_to is resolved all the same.
        self.assertEqual(check["include_tasks"], "forward_check.yml")
        names = {t["name"]: t for t in load("roles/rsyslog_client/tasks/forward_check.yml")}
        wait = names["Wait for the line on the log server"]
        self.assertEqual(wait["delegate_to"], "{{ rsyslog_client_tcp_host }}")
        self.assertIn("{{ rsyslog_log_file_path }}", wait["command"]["argv"])
        self.assertEqual(
            names["Stop if the line never arrived"]["assert"]["that"], "_rsyslog_client_arrived.rc == 0"
        )
        self.assertEqual(
            role_defaults("rsyslog_client")["rsyslog_log_file_path"],
            role_defaults("rsyslog_server")["rsyslog_log_file_path"],
            "one tree, named once",
        )


class TheServerIsFound(unittest.TestCase):
    """The address had an empty default and the template wrote an empty file for it: a
    cluster whose config lacked the line had every client installed and forwarding
    nothing (2026-12-16)."""

    def test_the_default_is_where_the_log_server_runs(self):
        default = load("roles/rsyslog_client/defaults/main.yml")["rsyslog_client_tcp_host"]
        self.assertIn(
            "component_hosts(groups, 'rsyslog_server', deepops_component_removals, clusters=slurm_clusters) | first",
            default,
        )

    def test_a_client_without_a_server_is_refused_before_anything_is_installed(self):
        first = load("roles/rsyslog_client/tasks/present.yml")[0]
        self.assertEqual(first["assert"]["that"], "rsyslog_client_tcp_host | length > 0")
        template = (ROOT / "roles/rsyslog_client/templates/99-forward-syslog.conf").read_text()
        self.assertNotIn("if rsyslog_client_tcp_host", template)


class NotOnTheServer(unittest.TestCase):
    def test_the_log_server_forwards_to_no_one(self):
        groups = {
            "kube_control_plane": ["cp1", "cp2"],
            "k8s_cluster": ["cp1", "cp2", "w1"],
            "slurm-master": ["m1"],
            "slurm-node": ["m1", "n1"],
            "slurm-cluster": ["m1", "n1", "l1"],  # l1: a login node
        }
        switches = {"slurm_enable_rsyslog_server": True, "kube_enable_rsyslog_server": True,
                    "slurm_enable_rsyslog_client": True, "kube_enable_rsyslog_client": True}  # fmt: skip
        reg = {
            name: {
                **REGISTRY[name],
                "rules": [{**r, "switch": render(r["switch"], switches)} for r in REGISTRY[name]["rules"]],
            }
            for name in ("rsyslog_server", "rsyslog_client")
        }
        state = {
            h: components.components_desired(reg, groups, h) for h in ("cp1", "cp2", "w1", "m1", "n1", "l1")
        }
        self.assertEqual([h for h, s in state.items() if s["rsyslog_server"] == "present"], ["cp1", "m1"])
        self.assertEqual(
            [h for h, s in state.items() if s["rsyslog_client"] == "present"], ["cp2", "w1", "n1", "l1"]
        )
        self.assertTrue(components.check({"a": {"rules": [], "not_with": ["nosuch"]}}))


if __name__ == "__main__":
    unittest.main()
