#!/usr/bin/env python3
"""The accounting database's name was written three times: slurmdbd.conf's StorageLoc
(roles/slurm defaults), the database user's grant (roles/slurm controller.yml) and the
database roles/slurm_backup dumps. A site changing one left the grant on another
database or the backup dumping one slurmdbd does not use. slurm_accounting_database
(roles/slurm_paths) is the one name; StorageLoc is computed from it."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "plugins" / "filter"))
from ansible_yaml import load, render, role_defaults, role_variables, same_name  # noqa: E402
from repo_scan import tracked  # noqa: E402
from slurm_conf import slurm_settings  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


class AccountingDatabase(unittest.TestCase):
    def test_every_reader_takes_the_one_name(self):
        name = role_defaults("slurm_paths")["slurm_accounting_database"]
        values = {**role_variables("slurm"), "slurm_accounting_database": "site_acct"}
        self.assertEqual(render(values["_slurm_dbd_conf_computed"]["StorageLoc"], values), "site_acct")
        self.assertNotIn("StorageLoc", role_defaults("slurm")["slurm_dbd_conf_defaults"])
        grant = next(
            t
            for t in load("roles/slurm/tasks/controller.yml")
            if same_name(t.get("name"), "Setup slurm db user")
        )
        self.assertEqual(render(grant["mariadb_user"]["priv"], values), "*.*:USAGE/site_acct.*:ALL")
        backup = (ROOT / "roles/slurm_backup/tasks/present.yml").read_text()
        self.assertIn("'database': slurm_accounting_database", backup)
        self.assertNotIn("slurm_backup_database", role_defaults("slurm_backup"))
        written = [
            str(p.relative_to(ROOT))
            for p in tracked("roles/*.yml", "roles/*.j2")
            if name in p.read_text() and "retired_settings" not in str(p)
        ]
        self.assertEqual(written, ["roles/slurm_paths/defaults/main.yml"])

    def test_a_site_storage_loc_is_refused(self):
        with self.assertRaises(Exception):
            slurm_settings(
                [{}, {"StorageLoc": "other"}], "slurmdbd.conf", fixed={"StorageLoc": "slurm_acct_db"}
            )


if __name__ == "__main__":
    unittest.main()
