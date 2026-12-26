"""roles/sssd_client restarted sssd (the handler) on whatever the template wrote: a
configuration sssd refuses stopped every directory login on the host. sssctl, from
sssd-tools the role installs first, now reads the candidate before it is installed:
`sssctl config-check -c <file> -s <snippet dir>` (SSSD 2.9, src/tools/sssctl/
sssctl_config.c) returns non-zero on a file it cannot read or whose owner and mode are
not root:root 0600, and on any issue its validators or the snippet merge report. Without
-s the snippets are looked for beside the candidate (a temporary file), where the
missing directory alone is such an issue. SSSD 2.13 (Rocky Linux 10) and 2.12 (Ubuntu
26.04) run as their own user and take root:sssd 0640 too (src/util/sss_ini.c,
access_check_file), which their unit makes /etc/sssd at every start."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load, render, role_variables  # noqa: E402

TASKS = load("roles/sssd_client/tasks/present.yml")
SSSCTL = shutil.which("sssctl", path="/usr/sbin:/sbin:/usr/bin")


def task(name):
    return next(t for t in TASKS if t.get("name") == name)


class Validate(unittest.TestCase):
    def test_the_candidate_is_checked_with_the_snippets_sssd_merges(self):
        write = task("Configure SSSD")["template"]
        self.assertEqual(write["validate"], "sssctl config-check -c %s -s /etc/sssd/conf.d")
        # The owner and mode sssctl requires are the template's, set on the candidate first:
        # root's alone, and readable by the group of the user sssd runs as where it runs as
        # one (sssd.service User=sssd on Rocky Linux 10 and Ubuntu 26.04).
        for distribution, version, wanted in (("Ubuntu", "24.04", ("root", "0600")), ("Ubuntu", "26.04", ("sssd", "0640")),
                                              ("Rocky", "9.9", ("root", "0600")), ("Rocky", "10.3", ("sssd", "0640"))):  # fmt: skip
            with self.subTest(distribution=distribution, version=version):
                facts = {"ansible_facts": {"distribution": distribution, "distribution_version": version}}
                variables = {**role_variables("sssd_client"), **facts}
                self.assertEqual(write["owner"], "root")
                self.assertEqual(
                    (render(write["group"], variables), render(write["mode"], variables)), wanted
                )

    def test_who_logs_in_to_some_hosts_only_is_asked_for_where_someone_is(self):
        template = (ROOT / "roles/sssd_client/templates/sssd.conf.j2").read_text()
        for people, order in (({"erin": {"uid": 1}}, "expire"),
                              ({"erin": {"uid": 1}, "finn": {"uid": 2, "hosts": ["srv5"]}}, "filter, expire")):  # fmt: skip
            text = render(template, {**role_variables("sssd_client"), "ansible_managed": "test", "people": people,
                                     "inventory_hostname": "srv1", "ldap_uri": "ldap://x", "ldap_suffix": "dc=x",
                                     "ldap_ca_file": "/x", "ansible_facts": {"os_family": "Debian"}})  # fmt: skip
            self.assertIn(f"ldap_access_order = {order}\n", text)
            self.assertEqual("ldap_access_filter = (|(!(host=*))(host=srv1))" in text, order != "expire")

    def test_sssctl_is_installed_before_the_configuration(self):
        names = [t.get("name") for t in TASKS]
        self.assertLess(names.index("Install SSSD"), names.index("Configure SSSD"))
        self.assertIn("sssd-tools", (ROOT / "roles/sssd_client/vars/main.yml").read_text())

    @unittest.skipUnless(SSSCTL and os.geteuid() == 0 and Path("/etc/sssd/conf.d").is_dir(),
                         "sssctl, root and /etc/sssd/conf.d")  # fmt: skip
    def test_sssctl_takes_what_the_role_renders(self):
        variables = {**role_variables("sssd_client"), "ansible_managed": "test",
                     "ldap_uri": "ldap://ldap.example.internal", "ldap_suffix": "dc=example,dc=internal",
                     "ldap_ca_file": "/etc/ldap/ca.crt", "ldap_reader_passwords": {"sssd": "secret"},
                     "people": {"finn": {"uid": 1, "hosts": ["srv5"]}}, "inventory_hostname": "srv1"}  # fmt: skip
        text = render((ROOT / "roles/sssd_client/templates/sssd.conf.j2").read_text(), variables)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "sssd.conf")
            path.write_text(text)
            path.chmod(0o600)
            done = subprocess.run([SSSCTL, "config-check", "-c", str(path), "-s", "/etc/sssd/conf.d"],
                                  capture_output=True, text=True)  # fmt: skip
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            path.write_text(text + "\n[domain/broken]\nid_provider = nonsense\nno_such_option = 1\n")
            done = subprocess.run([SSSCTL, "config-check", "-c", str(path), "-s", "/etc/sssd/conf.d"],
                                  capture_output=True, text=True)  # fmt: skip
            self.assertNotEqual(done.returncode, 0, done.stdout)


if __name__ == "__main__":
    unittest.main()
