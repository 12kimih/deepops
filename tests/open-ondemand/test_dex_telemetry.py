"""roles/open_ondemand: Dex's telemetry on loopback. OOD's generator writes 0.0.0.0:5558
into Dex's config.yaml with no setting for it (ood-portal-generator dex.rb), so the role
starts Dex with --telemetry-addr, which replaces the file's value (dex serve.go,
applyConfigOverrides), through a drop-in that repeats the package's ExecStart. The role's
own guard runs here against the package's unit as shipped (ondemand-dex 2.45.1.2) and
against one that starts Dex another way."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import unrecorded  # noqa: E402
import yaml_load  # noqa: E402
from ansible_yaml import render  # noqa: E402

CONFIG = "roles/open_ondemand/tasks/config.yml"
# /usr/lib/systemd/system/ondemand-dex.service of ondemand-dex 2.45.1.2, as shipped.
UNIT = """[Unit]
Description=OnDemand Dex - A federated OpenID Connect provider packaged for OnDemand
After=network-online.target multi-user.target
Wants=network-online.target

[Service]
SyslogIdentifier=ondemand-dex
WorkingDirectory=/usr/share/ondemand-dex
ExecStart=/usr/sbin/ondemand-dex serve /etc/ood/dex/config.yaml
User=ondemand-dex
Group=ondemand-dex

[Install]
WantedBy=multi-user.target
"""


def role_vars():
    found = {}
    for path in ("roles/open_ondemand/defaults/main.yml", "roles/open_ondemand/vars/main.yml"):
        found.update(yaml_load.load((ROOT / path).read_text(encoding="utf-8")))
    return found


def named(name):
    tasks = yaml_load.load((ROOT / CONFIG).read_text(encoding="utf-8"))
    return next(t for t in tasks if t.get("name") == name)


class Guard(unittest.TestCase):
    def run_guard(self, unit_text):
        v = role_vars()
        with tempfile.TemporaryDirectory() as d:
            unit = Path(d) / "ondemand-dex.service"
            unit.write_text(unit_text)
            play = [{"hosts": "localhost", "gather_facts": False,
                     "vars": {"open_ondemand_dex_exec": v["open_ondemand_dex_exec"],
                              "open_ondemand_dex_unit_file": str(unit)},
                     "tasks": [named("Read how the ondemand-dex package starts Dex"),
                               named("Require the start command the telemetry drop-in repeats")]}]  # fmt: skip
            (Path(d) / "play.yml").write_text(json.dumps(play))
            env = unrecorded.env(ANSIBLE_STDOUT_CALLBACK="default", ANSIBLE_LOCALHOST_WARNING="false",
                                 ANSIBLE_INVENTORY_UNPARSED_WARNING="false", ANSIBLE_CONFIG=str(ROOT / "ansible.cfg"))  # fmt: skip
            done = subprocess.run([str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,", "-c",
                                   "local", str(Path(d) / "play.yml")], env=env, capture_output=True, text=True,
                                  timeout=unrecorded.TIMEOUT, cwd=ROOT)  # fmt: skip
        return done.returncode, done.stdout + done.stderr

    def test_the_shipped_unit_passes(self):
        rc, out = self.run_guard(UNIT)
        self.assertEqual(rc, 0, out)

    def test_a_unit_that_starts_dex_another_way_is_refused(self):
        rc, out = self.run_guard(
            UNIT.replace("serve /etc/ood/dex/config.yaml", "serve --x /etc/ood/dex/config.yaml")
        )
        self.assertNotEqual(rc, 0, out)
        self.assertIn("set open_ondemand_dex_exec", out)


class DropIn(unittest.TestCase):
    def test_it_repeats_the_package_command_with_a_loopback_telemetry_address(self):
        v = role_vars()
        task = named("Serve Dex's telemetry on {{ open_ondemand_dex_telemetry_addr }}")
        content = render(task["systemd_dropin"]["content"], v)
        lines = [ln for ln in content.splitlines() if ln and not ln.startswith("#")]
        self.assertEqual(lines, [
            "[Service]", "ExecStart=",
            "ExecStart=/usr/sbin/ondemand-dex serve /etc/ood/dex/config.yaml --telemetry-addr 127.0.0.1:5558",
        ])  # fmt: skip
        self.assertEqual(render(task["systemd_dropin"]["path"], v),
                         "/etc/systemd/system/ondemand-dex.service.d/deepops-telemetry.conf")  # fmt: skip
        self.assertIn("Restart ondemand-dex", task["notify"])
        items = render(v["open_ondemand_items"], {**v, "deepops_cache_dir": "/c", "open_ondemand_tls_dir": "/t",
                                                   "open_ondemand_session_dir": "/s", "open_ondemand_login": "ldap", "open_ondemand_cluster_name": "c", "node_exporter_prom_dir": "/p",
                                                   "open_ondemand_tls_metrics": False})  # fmt: skip
        self.assertIn("file:/etc/systemd/system/ondemand-dex.service.d/deepops-telemetry.conf", items)
        self.assertIn("dir:/etc/systemd/system/ondemand-dex.service.d", items)


if __name__ == "__main__":
    unittest.main()
