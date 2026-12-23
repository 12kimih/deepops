#!/usr/bin/env python3
"""Every Slurm daemon a host runs is started again for as long as it fails: after a power
cut of the whole room each one starts before its address, its switch or its controller is
there. The packages' units start it once: the scheduler stayed down for seven hours after
one (roles/slurm/tasks/service-files.yml, deepops_service_retry)."""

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


class Retry(unittest.TestCase):
    def test_each_host_retries_the_daemons_it_runs(self):
        slurm = load("roles/slurm/vars/main.yml")
        for host, (kinds, runs) in HOSTS.items():
            with self.subTest(host=host):
                facts = dict(zip(("is_controller", "is_dbd_host", "is_compute"), kinds, strict=True))
                on = {d for d, when in slurm["_slurm_daemons"].items() if str(render(when, facts)) == "True"}
                self.assertEqual(on, runs)
                self.assertLessEqual(on, set(slurm["_slurm_retry_dropins"]))

    def test_the_dropin_never_gives_up(self):
        name = "Start a Slurm daemon again for as long as it fails"
        task = next(t for t in load("roles/slurm/tasks/service-files.yml") if t["name"] == name)
        lines = render(task["vars"]["_text"], role_defaults("deepops_paths")).splitlines()
        self.assertLess(lines.index("StartLimitIntervalSec=0"), lines.index("[Service]"))
        self.assertGreater(lines.index("Restart=on-failure"), lines.index("[Service]"))
        self.assertIn("RestartMaxDelaySec=5min", lines)


if __name__ == "__main__":
    unittest.main()
