"""roles/sssd_client lets sssd read each network interface's type under the
distribution's AppArmor profile, through the profile's own local include. Ubuntu loads
that profile in complain mode, where every access it does not list is an audit line: a
login node whose containers came and went wrote 1,200 of them in six hours into the
kernel log (2026-12-06). The rules are read by AppArmor's own parser where it is
installed, without loading anything."""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load  # noqa: E402

VARS = yaml.safe_load((ROOT / "roles/sssd_client/vars/main.yml").read_text())
RULES = VARS["_sssd_client_apparmor_rules"]
PARSER = shutil.which("apparmor_parser", path="/usr/sbin:/sbin:/usr/bin")


class Rules(unittest.TestCase):
    def test_they_cover_the_reads_the_kernel_logged(self):
        self.assertEqual(RULES.splitlines(), ["/sys/devices/**/net/*/type r,"])

    def test_they_go_in_the_profiles_own_include_between_marks(self):
        tasks = {t["name"]: t for t in load("roles/sssd_client/tasks/present.yml")}
        edit = tasks["Let sssd read each network interface's type (AppArmor)"]["blockinfile"]
        self.assertEqual(edit["path"], "{{ _sssd_client_apparmor_local }}")
        self.assertEqual(VARS["_sssd_client_apparmor_local"], "/etc/apparmor.d/local/usr.sbin.sssd")
        self.assertIn("roles/sssd_client", edit["marker"])
        self.assertIn("edit:' ~ _sssd_client_apparmor_local", VARS["sssd_client_items"])

    @unittest.skipUnless(PARSER, "apparmor_parser is not installed here")
    def test_apparmor_reads_them(self):
        def parse(rules):
            with tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / "local").mkdir()
                (Path(tmp) / "local/usr.sbin.sssd").write_text(
                    "# BEGIN DeepOps\n" + rules + "# END DeepOps\n"
                )
                (Path(tmp) / "usr.sbin.sssd").write_text(
                    "/usr/sbin/sssd {\n  #include <local/usr.sbin.sssd>\n}\n"
                )
                # -Q: nothing is loaded; -K: no cache; -S: the compiled policy to stdout.
                return subprocess.run(
                    [PARSER, "-Q", "-K", "-S", "--base", tmp, "-I", tmp, f"{tmp}/usr.sbin.sssd"],
                    capture_output=True, check=False,
                )  # fmt: skip

        read = parse(RULES)
        self.assertEqual(read.returncode, 0, read.stderr.decode(errors="replace"))
        self.assertNotEqual(
            parse("/sys/devices/**/net/*/type rx q,\n").returncode, 0, "the parser does refuse"
        )


if __name__ == "__main__":
    unittest.main()
