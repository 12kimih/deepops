"""roles/open_ondemand gives OOD's generator the portal's access log
(open_ondemand_access_log, as logroot and accesslog in ood_portal.yml), which fail2ban's
portal jail reads (fail2ban_portal). The generator writes CustomLog "<logroot>/<accesslog>"
(ood-portal-generator view.rb log_filename); the default is the name it gives on its own,
so a portal deployed before the setting keeps its Apache config byte for byte. Run with
the installed generator where OOD is installed."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
from ansible_yaml import render, role_variables  # noqa: E402

GENERATE = Path("/opt/ood/ood-portal-generator/bin/generate")
SITE = {
    "ansible_managed": "test",
    "open_ondemand_servername": "portal.example.org",
    "open_ondemand_oidc_crypto_passphrase": "test-passphrase",
    "open_ondemand_dex_connectors": [{"type": "ldap", "id": "ldap", "name": "Test", "config": {}}],
    "open_ondemand_host_regex": "(node1)",
}


def portal_yml(**site):
    variables = {**role_variables("open_ondemand"), **SITE, **site}
    return yaml.safe_load(
        render((ROOT / "roles/open_ondemand/templates/ood_portal.yml.j2").read_text(), variables)
    )


class Declared(unittest.TestCase):
    def test_the_generator_gets_the_declared_log(self):
        config = portal_yml()
        self.assertEqual((config["logroot"], config["accesslog"]),
                         ("/var/log/apache2", "portal.example.org_access_ssl.log"))  # fmt: skip
        config = portal_yml(open_ondemand_access_log="/var/log/apache2/portal.log")
        self.assertEqual(config["accesslog"], "portal.log")


@unittest.skipUnless(GENERATE.is_file(), "OOD's portal generator is not installed here")
class Generated(unittest.TestCase):
    def generate(self, config):
        # The Dex client secret is a file only root reads; a given one is used instead.
        config["dex"]["client_secret"] = "test-secret"
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "ood_portal.yml").write_text(yaml.safe_dump(config))
            subprocess.run([str(GENERATE), "-c", f"{d}/ood_portal.yml", "-o", f"{d}/portal.conf", "-d", f"{d}/dex.yaml"],
                           check=True, capture_output=True, timeout=bounds.CHILD)  # fmt: skip
            return (Path(d) / "portal.conf").read_text()

    def test_the_default_changes_nothing_the_generator_writes(self):
        config = portal_yml()
        declared = self.generate(dict(config, dex=dict(config["dex"])))
        del config["logroot"], config["accesslog"]
        self.assertEqual(declared, self.generate(config))
        self.assertIn('CustomLog "/var/log/apache2/portal.example.org_access_ssl.log" combined', declared)

    def test_the_only_logout_is_the_roles(self):
        conf = self.generate(portal_yml(open_ondemand_port=8443))
        redirects = [
            line.strip() for line in conf.splitlines() if line.strip().startswith('Redirect "/logout"')
        ]
        page = "https%3A%2F%2Fportal.example.org%3A8443%2Fpublic%2Fsigned-out.html"
        self.assertEqual(redirects, [f'Redirect "/logout" "/oidc?logout={page}"'])

    def test_another_log_is_where_apache_writes(self):
        conf = self.generate(portal_yml(open_ondemand_access_log="/var/log/apache2/portal.log"))
        self.assertIn('CustomLog "/var/log/apache2/portal.log" combined', conf)


if __name__ == "__main__":
    unittest.main()
