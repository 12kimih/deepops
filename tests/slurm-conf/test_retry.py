#!/usr/bin/env python3
"""Every daemon a cluster stands on is started again for as long as it fails: after a power
cut of the whole room each one starts before its address, its switch or its peers are
there. The packages' units start it once: the scheduler stayed down for seven hours after
one, and the gateway, the directory and the clock had the same unit (roles/service_retry)."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load, render, role_defaults  # noqa: E402

HOSTS = {
    "controller": ((True, True, False), {"slurmctld", "slurmdbd"}),
    "node": ((False, False, True), {"slurmd"}),
    "login": ((False, False, False), {"sackd"}),
    "one server": ((True, True, True), {"slurmctld", "slurmdbd", "slurmd"}),
}
# Who includes the role, and the unit its task names.
USERS = {
    "roles/nginx/tasks/main.yml": "nginx.service",
    "roles/deepops_chrony/tasks/present.yml": "{{ chrony_service_name }}.service",
    "roles/ldap_server/tasks/openldap.yml": "slapd.service",
    "roles/ldap_server/tasks/dirsrv.yml": "{{ ldap_server_unit }}",
    "roles/slurm/tasks/munge.yml": "munge.service",
    "roles/slurm/tasks/controller.yml": "mariadb.service",
    "roles/slurm/tasks/service-files.yml": "{{ _daemon.key }}.service",
}


class Retry(unittest.TestCase):
    def test_each_host_retries_the_daemons_it_runs(self):
        slurm = load("roles/slurm/vars/main.yml")
        for host, (kinds, runs) in HOSTS.items():
            with self.subTest(host=host):
                facts = dict(zip(("is_controller", "is_dbd_host", "is_compute"), kinds, strict=True))
                on = {d for d, when in slurm["_slurm_daemons"].items() if str(render(when, facts)) == "True"}
                self.assertEqual(on, runs)

    def test_the_claim_names_each_dropin(self):
        slurm = load("roles/slurm/vars/main.yml")
        facts = {"is_controller": True, "is_dbd_host": True, "is_compute": False, "is_db_host": True, "is_login_node": False,
                 "slurm_dbd_on_lease": False, "slurm_fix_shm": False, "slurm_repo_dir": "/apps/.slurm-repo",
                 "ansible_facts": {"os_family": "Debian"}}  # fmt: skip
        files = [i for i in render(slurm["slurm_items"], {**slurm, **facts}) if i.endswith("-retry.conf")]
        units = ("slurmctld", "slurmdbd", "munge", "mariadb")
        self.assertEqual(
            files, [f"file:/etc/systemd/system/{u}.service.d/20-deepops-retry.conf" for u in units]
        )

    def test_each_service_has_it_before_it_starts(self):
        for path, unit in USERS.items():
            with self.subTest(path=path):
                tasks = load(path)
                at = [i for i, t in enumerate(tasks) if t.get("vars", {}).get("service_retry_unit") == unit]
                self.assertEqual(len(at), 1)
                starts = [
                    i for i, t in enumerate(tasks) if (t.get("systemd_unit") or {}).get("state") == "started"
                ]
                self.assertTrue(all(at[0] < i for i in starts))

    def test_the_dropin_never_gives_up(self):
        (task,) = load("roles/service_retry/tasks/main.yml")
        for version in (0, 252, 254, 257):
            with self.subTest(systemd=version):
                facts = {"ansible_facts": {"systemd": {"version": version}} if version else {}}
                lines = render(
                    task["vars"]["_text"], {**role_defaults("deepops_paths"), **facts}
                ).splitlines()
                self.assertLess(lines.index("StartLimitIntervalSec=0"), lines.index("[Service]"))
                self.assertGreater(lines.index("Restart=on-failure"), lines.index("[Service]"))
                self.assertIn("RestartSec=10s", lines)
                newer = {"RestartSteps=5", "RestartMaxDelaySec=5min"}
                self.assertEqual(newer & set(lines), newer if version >= 254 else set())
                self.assertNotIn("", lines[lines.index("[Service]") :])


if __name__ == "__main__":
    unittest.main()
