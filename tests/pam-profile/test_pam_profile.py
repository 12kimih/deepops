"""roles/pam_profile: a PAM profile is judged by the file and by pam-auth-update's own
record (debconf libpam-runtime/profiles), which every later pam-auth-update rewrites the
files from. 2026-12-02: pam_systemd, turned off on the compute nodes by an old hand edit,
was off in common-session but on in the record; the role read the file only, so it never
recorded the choice, and break_glass's pam-auth-update put pam_systemd back on every
node: SSH logins left their jobs' cgroups."""

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

spec = importlib.util.spec_from_file_location("pam_filter", ROOT / "plugins/filter/pam.py")
pam = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pam)

SHOWN = """  libpam-runtime/override: false
* libpam-runtime/profiles: unix, sss, systemd, capability
"""

PLAY = """
- hosts: localhost
  gather_facts: false
  roles:
    - role: pam_profile
      vars:
        pam_profile_name: systemd
        pam_profile_enabled: {enabled}
        pam_profile_module: pam_systemd.so
        pam_profile_file: {file}
"""

FAKE_SHOW = """#!/bin/sh
cat "$FAKE_DIR/record"
"""
# pam-auth-update as it behaves: rewrites the file from the record, the change recorded.
FAKE_UPDATE = """#!/bin/sh
echo "$@" >> "$FAKE_DIR/calls"
case "$*" in
  *--disable*) printf '  libpam-runtime/profiles: unix\\n' > "$FAKE_DIR/record"
               printf 'session required pam_unix.so\\n' > "$FAKE_DIR/common-session" ;;
  *--enable*)  printf '  libpam-runtime/profiles: unix, systemd\\n' > "$FAKE_DIR/record"
               printf 'session optional pam_systemd.so\\n' > "$FAKE_DIR/common-session" ;;
esac
"""


class Recorded(unittest.TestCase):
    def test_the_record_is_read_as_debconf_shows_it(self):
        self.assertEqual(pam.pam_profiles_recorded(SHOWN), ["unix", "sss", "systemd", "capability"])
        self.assertEqual(pam.pam_profiles_recorded("  libpam-runtime/override: false\n"), [])
        self.assertEqual(pam.pam_profiles_recorded(""), [])


class Role(unittest.TestCase):
    def run_role(self, record, file_line, enabled):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(d)])
        (d / "record").write_text(record)
        (d / "common-session").write_text(file_line + "\n")
        bin_dir = d / "bin"
        bin_dir.mkdir()
        for name, body in (("debconf-show", FAKE_SHOW), ("pam-auth-update", FAKE_UPDATE)):
            (bin_dir / name).write_text(body)
            (bin_dir / name).chmod(0o755)
        (d / "play.yml").write_text(PLAY.format(enabled=str(enabled).lower(), file=d / "common-session"))
        env = unrecorded.env(
            PATH=f"{bin_dir}:{os.environ['PATH']}", FAKE_DIR=str(d), ANSIBLE_CONFIG=str(ROOT / "ansible.cfg"),
            ANSIBLE_LOCALHOST_WARNING="false", ANSIBLE_INVENTORY_UNPARSED_WARNING="false",
        )  # fmt: skip
        done = subprocess.run(
            [str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,", "-c", "local",
             "-e", f"ansible_python_interpreter={sys.executable}", str(d / "play.yml")],
            env=env, cwd=ROOT, capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        calls = (d / "calls").read_text().split("\n") if (d / "calls").exists() else []
        return [c for c in calls if c], (d / "record").read_text()

    def test_off_in_the_file_but_on_in_the_record_is_recorded_off(self):
        calls, record = self.run_role("  libpam-runtime/profiles: unix, systemd\n", "# pam_systemd.so", False)
        self.assertEqual(calls, ["--force --disable systemd"])
        self.assertNotIn("systemd", pam.pam_profiles_recorded(record))

    def test_off_in_both_is_left_alone(self):
        calls, _ = self.run_role("  libpam-runtime/profiles: unix\n", "session required pam_unix.so", False)
        self.assertEqual(calls, [])

    def test_on_in_the_file_is_turned_off(self):
        calls, _ = self.run_role(
            "  libpam-runtime/profiles: unix, systemd\n", "session optional pam_systemd.so", False
        )
        self.assertEqual(calls, ["--force --disable systemd"])

    def test_on_wanted_and_on_in_both_is_left_alone(self):
        calls, _ = self.run_role(
            "  libpam-runtime/profiles: unix, systemd\n", "session optional pam_systemd.so", True
        )
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
