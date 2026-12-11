"""roles/ara_server brings the database's schema to the installed ARA before every start
(ara-manage migrate, ExecStartPre), and a changed ARA version restarts the server.

ARA's upgrade notes ask to "run ara-manage migrate after updating ara where the server
runs from". The recorder sends through the server whenever it answers, so the offline
client, which migrates, never ran: after an update that brings a migration, results
would fail to record. ara-manage refuses to run when ARA_SETTINGS names a file that is
missing, which is why the unit leaves it to its default (ARA_BASE_DIR/settings.yaml,
written by ARA when missing).

The migration is run here on a scratch database in a temporary directory: built by the
environment's ARA, taken back one migration, then brought forward. Skipped where the
environment has no ARA."""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
UNIT = (ROOT / "roles/ara_server/templates/deepops-ara.service.j2").read_text()
MANAGE = Path(sys.executable).parent / "ara-manage"


class Unit(unittest.TestCase):
    def test_the_schema_is_migrated_after_the_move_and_before_the_server(self):
        lines = [line for line in UNIT.splitlines() if line.startswith(("ExecStartPre=", "ExecStart="))]
        self.assertIn("{{ _ara_server_adopt }}", lines[0])
        self.assertEqual(lines[1], "ExecStartPre={{ _ara_server_venv }}/bin/ara-manage migrate")
        self.assertTrue(lines[2].startswith("ExecStart="))

    def test_settings_are_left_to_their_default(self):
        self.assertNotRegex(UNIT, r"(?m)^Environment=ARA_SETTINGS")

    def test_the_unit_names_the_ara_version(self):
        self.assertIn("{{ ara_server_version }}", UNIT)


@unittest.skipUnless(MANAGE.exists(), "no ara-manage in this environment")
class Migrate(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.base)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("ARA_")}
        self.env["ARA_BASE_DIR"] = str(self.base)

    def manage(self, *args, env=None):
        done = subprocess.run([MANAGE, *args], env=env or self.env, capture_output=True, text=True)
        return done.returncode, done.stdout + done.stderr

    def test_an_older_schema_is_brought_forward_then_nothing_is_left_to_apply(self):
        rc, out = self.manage("migrate")
        self.assertEqual(rc, 0, out)
        self.assertTrue((self.base / "ansible.sqlite").exists())
        self.assertTrue((self.base / "settings.yaml").exists(), "ARA writes its default settings")
        rc, out = self.manage("showmigrations", "api")
        last = re.findall(r"\[X\] (\S+)", out)[-1]
        previous = re.findall(r"\[X\] (\S+)", out)[-2]
        rc, out = self.manage("migrate", "api", previous)
        self.assertEqual(rc, 0, out)
        rc, out = self.manage("showmigrations", "api")
        self.assertIn(f"[ ] {last}", out, "taken back to an older schema")
        rc, out = self.manage("migrate")
        self.assertEqual(rc, 0, out)
        self.assertIn(f"Applying api.{last}... OK", out)
        rc, out = self.manage("migrate")
        self.assertEqual(rc, 0, out)
        self.assertIn("No migrations to apply.", out)

    def test_a_settings_file_named_but_missing_stops_it(self):
        env = {**self.env, "ARA_SETTINGS": str(self.base / "settings.yaml")}
        rc, out = self.manage("migrate", env=env)
        self.assertNotEqual(rc, 0)
        self.assertIn("settings file", out)


if __name__ == "__main__":
    unittest.main()
