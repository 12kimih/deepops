"""roles/open_ondemand names Apache's server: the portal's one name
(open_ondemand_servername) in the role's server-wide settings, so Apache never works its
name out from the host's. A host named without a domain made it warn at every start and
at the portal's daily reload (AH00558, 2026-12-06). Where apache2 is installed, the
settings are read by Apache itself."""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import render  # noqa: E402

TEMPLATE = ROOT / "roles/open_ondemand/templates/apache-server.conf.j2"
APACHE = shutil.which("apache2", path="/usr/sbin:/usr/bin")
MODULES = Path("/usr/lib/apache2/modules")


def settings(name="portal.example.org"):
    return render(TEMPLATE.read_text(), {"ansible_managed": "managed", "open_ondemand_servername": name})


class ServerName(unittest.TestCase):
    def test_the_settings_name_the_server_as_the_portal(self):
        lines = [line.split() for line in settings().splitlines() if line and not line.startswith("#")]
        self.assertIn(["ServerName", "portal.example.org"], lines)
        self.assertEqual([line[0] for line in lines].count("ServerName"), 1)

    @unittest.skipUnless(
        APACHE and (MODULES / "mod_mpm_event.so").exists() and (MODULES / "mod_authz_core.so").exists(),
        "apache2 is not installed here",
    )
    def test_apache_reads_them_without_guessing_its_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "server.conf").write_text(settings())
            (Path(tmp) / "apache2.conf").write_text(
                f"ServerRoot {tmp}\nPidFile {tmp}/pid\nErrorLog {tmp}/error.log\n"
                f"LoadModule mpm_event_module {MODULES}/mod_mpm_event.so\n"
                f"LoadModule authz_core_module {MODULES}/mod_authz_core.so\n"
                f"Listen 127.0.0.1:65500\nInclude {tmp}/server.conf\n"
            )
            read = subprocess.run(
                [APACHE, "-t", "-f", f"{tmp}/apache2.conf"], capture_output=True, text=True, check=False
            )
        self.assertEqual(read.returncode, 0, read.stderr)
        self.assertNotIn("AH00558", read.stdout + read.stderr)


if __name__ == "__main__":
    unittest.main()
