"""roles/fail2ban's portal jail (fail2ban_portal): failed password logins at the web
portal counted toward the same ban as SSH's, read from the installed fail2ban itself:
the jail the role's drop-in makes (fail2ban-client --dp on a copy of the packaged
configuration) and the lines its filter counts (fail2ban-regex).

LOG is real: Apache 2.4.58 with the OOD portal's Dex proxy (ProxyPreserveHost,
ProxyAddHeaders, ProxyPass /dex) and ondemand-dex 2.45.1.2 with the role's LDAP connector
against a throwaway slapd, run unprivileged on loopback, one connection's address per
case; only the addresses (to RFC 5737's), the port and the time were changed. Dex
answered 401 to a wrong password, an unknown user and a locked account's right one, and
303 to a login. The forged case sent X-Forwarded-For, X-Real-IP, a user agent shaped like
a log line and a login name holding another address: Apache logged the connection's own
address first (%h), and the user agent only escaped inside its quotes."""

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
from ansible_yaml import render, role_variables  # noqa: E402

sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402
import yaml_load  # noqa: E402

ROLE = ROOT / "roles/fail2ban"
PACKAGED = Path("/etc/fail2ban")
CLIENT = shutil.which("fail2ban-client")
REGEX = shutil.which("fail2ban-regex")
FILTER = ROLE / "files/deepops-portal.conf"
WRONG, UNKNOWN, RIGHT, FORGED, LOCKED = "192.0.2.10", "192.0.2.11", "192.0.2.12", "192.0.2.13", "192.0.2.15"
LOG = """\
192.0.2.10 - - [01/Dec/2026:10:00:39 +0000] "GET /dex/auth?client_id=portal&redirect_uri=http%3A%2F%2Fportal.example.org%2Foidc&response_type=code&scope=openid+profile&state=st HTTP/1.1" 302 2067 "-" "-"
192.0.2.10 - - [01/Dec/2026:10:00:39 +0000] "GET /dex/auth/ldap?client_id=portal&redirect_uri=http%3A%2F%2Fportal.example.org%2Foidc&response_type=code&scope=openid+profile&state=st HTTP/1.1" 302 306 "-" "-"
192.0.2.10 - - [01/Dec/2026:10:00:39 +0000] "POST /dex/auth/ldap/login?back=&state=wc6hkgx6i44v4vtoeh7kbq4fi HTTP/1.1" 401 2866 "-" "-"
192.0.2.10 - - [01/Dec/2026:10:00:39 +0000] "GET /dex/auth?client_id=portal&redirect_uri=http%3A%2F%2Fportal.example.org%2Foidc&response_type=code&scope=openid+profile&state=st HTTP/1.1" 302 2067 "-" "-"
192.0.2.10 - - [01/Dec/2026:10:00:39 +0000] "GET /dex/auth/ldap?client_id=portal&redirect_uri=http%3A%2F%2Fportal.example.org%2Foidc&response_type=code&scope=openid+profile&state=st HTTP/1.1" 302 306 "-" "-"
192.0.2.10 - - [01/Dec/2026:10:00:39 +0000] "POST /dex/auth/ldap/login?back=&state=fyqxws5exygkzf4354pjq7os2 HTTP/1.1" 401 2866 "-" "-"
192.0.2.10 - - [01/Dec/2026:10:00:39 +0000] "GET /dex/auth?client_id=portal&redirect_uri=http%3A%2F%2Fportal.example.org%2Foidc&response_type=code&scope=openid+profile&state=st HTTP/1.1" 302 2067 "-" "-"
192.0.2.10 - - [01/Dec/2026:10:00:39 +0000] "GET /dex/auth/ldap?client_id=portal&redirect_uri=http%3A%2F%2Fportal.example.org%2Foidc&response_type=code&scope=openid+profile&state=st HTTP/1.1" 302 306 "-" "-"
192.0.2.10 - - [01/Dec/2026:10:00:39 +0000] "POST /dex/auth/ldap/login?back=&state=d7m22jznb62t67fhmmulfyxj2 HTTP/1.1" 401 2866 "-" "-"
192.0.2.11 - - [01/Dec/2026:10:00:39 +0000] "GET /dex/auth?client_id=portal&redirect_uri=http%3A%2F%2Fportal.example.org%2Foidc&response_type=code&scope=openid+profile&state=st HTTP/1.1" 302 2067 "-" "-"
192.0.2.11 - - [01/Dec/2026:10:00:39 +0000] "GET /dex/auth/ldap?client_id=portal&redirect_uri=http%3A%2F%2Fportal.example.org%2Foidc&response_type=code&scope=openid+profile&state=st HTTP/1.1" 302 306 "-" "-"
192.0.2.11 - - [01/Dec/2026:10:00:39 +0000] "POST /dex/auth/ldap/login?back=&state=xjyq3crupb7kinio5s4gywlw3 HTTP/1.1" 401 2868 "-" "-"
192.0.2.12 - - [01/Dec/2026:10:00:39 +0000] "GET /dex/auth?client_id=portal&redirect_uri=http%3A%2F%2Fportal.example.org%2Foidc&response_type=code&scope=openid+profile&state=st HTTP/1.1" 302 2067 "-" "-"
192.0.2.12 - - [01/Dec/2026:10:00:39 +0000] "GET /dex/auth/ldap?client_id=portal&redirect_uri=http%3A%2F%2Fportal.example.org%2Foidc&response_type=code&scope=openid+profile&state=st HTTP/1.1" 302 306 "-" "-"
192.0.2.12 - - [01/Dec/2026:10:00:39 +0000] "POST /dex/auth/ldap/login?back=&state=tvpnf5x4xcskomdq7jffzniu3 HTTP/1.1" 303 193 "-" "-"
192.0.2.13 - - [01/Dec/2026:10:00:39 +0000] "GET /dex/auth?client_id=portal&redirect_uri=http%3A%2F%2Fportal.example.org%2Foidc&response_type=code&scope=openid+profile&state=st HTTP/1.1" 302 2067 "-" "192.0.2.97 - - [01/Jan/2026:00:00:00 +0000] \"POST /dex/auth/ldap/login HTTP/1.1\" 401 1 \"-\" \"x\""
192.0.2.13 - - [01/Dec/2026:10:00:39 +0000] "GET /dex/auth/ldap?client_id=portal&redirect_uri=http%3A%2F%2Fportal.example.org%2Foidc&response_type=code&scope=openid+profile&state=st HTTP/1.1" 302 306 "-" "192.0.2.97 - - [01/Jan/2026:00:00:00 +0000] \"POST /dex/auth/ldap/login HTTP/1.1\" 401 1 \"-\" \"x\""
192.0.2.13 - - [01/Dec/2026:10:00:39 +0000] "POST /dex/auth/ldap/login?back=&state=dckywx6gm7gfvhpl2peunpqzj HTTP/1.1" 401 2902 "-" "192.0.2.97 - - [01/Jan/2026:00:00:00 +0000] \"POST /dex/auth/ldap/login HTTP/1.1\" 401 1 \"-\" \"x\""
192.0.2.15 - - [01/Dec/2026:10:00:40 +0000] "GET /dex/auth?client_id=portal&redirect_uri=http%3A%2F%2Fportal.example.org%2Foidc&response_type=code&scope=openid+profile&state=st HTTP/1.1" 302 2067 "-" "-"
192.0.2.15 - - [01/Dec/2026:10:00:40 +0000] "GET /dex/auth/ldap?client_id=portal&redirect_uri=http%3A%2F%2Fportal.example.org%2Foidc&response_type=code&scope=openid+profile&state=st HTTP/1.1" 302 306 "-" "-"
192.0.2.15 - - [01/Dec/2026:10:00:40 +0000] "POST /dex/auth/ldap/login?back=&state=bavso4476r3iuydn2aqbrsrc4 HTTP/1.1" 401 2866 "-" "-"
"""


def drop_in(log):
    variables = {
        **role_variables("fail2ban"),
        "ansible_managed": "test",
        "fail2ban_ignoreip": ["198.51.100.0/24"],
        "fail2ban_settings": {"bantime": -1, "findtime": "3d", "maxretry": 5},
        "fail2ban_portal_log": log,
    }
    return render((ROLE / "templates/deepops.local.j2").read_text(), variables)


def portal_log(on, portal_state):
    """fail2ban_portal_log as the role's vars compute it."""
    variables = {
        **role_variables("fail2ban"),
        "fail2ban_portal": on,
        "deepops_components": {"open_ondemand": portal_state},
        "open_ondemand_servername": "portal.example.org",
    }
    return render("{{ fail2ban_portal_log }}", variables)


class Setting(unittest.TestCase):
    def test_off_by_default(self):
        self.assertFalse(role_variables("fail2ban")["fail2ban_portal"])

    def test_the_jail_reads_the_portals_access_log_where_the_portal_is(self):
        self.assertEqual(portal_log(True, "present"), "/var/log/apache2/portal.example.org_access_ssl.log")
        self.assertEqual(portal_log(True, "absent"), "")
        self.assertEqual(portal_log(False, "present"), "")


@unittest.skipUnless(
    CLIENT and REGEX and (PACKAGED / "jail.conf").is_file(), "fail2ban is not installed here"
)
class Jail(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.conf = self.dir / "fail2ban"
        shutil.copytree(PACKAGED, self.conf, ignore=shutil.ignore_patterns("*.local"))
        shutil.copy(FILTER, self.conf / "filter.d/deepops-portal.conf")
        self.log = self.dir / "portal_access.log"
        self.log.write_text(LOG)

    def jails(self, log):
        """{jail: {option: [values]}} of the configuration with the role's drop-in."""
        (self.conf / "jail.d/deepops.local").write_text(drop_in(log))
        dump = subprocess.run([CLIENT, "-c", str(self.conf), "--dp"], capture_output=True, text=True, check=True,
                              timeout=bounds.CHILD).stdout  # fmt: skip
        found = {}
        for line in dump.splitlines():
            words = re.findall(r"'((?:[^'\\]|\\.)*)'", line)
            if len(words) >= 3 and words[0] == "set":
                found.setdefault(words[1], {}).setdefault(words[2], []).append(words[3:])
        return found

    def test_the_portal_jail_takes_sshds_settings_from_one_place(self):
        jails = self.jails(str(self.log))
        sshd, portal = jails["sshd"], jails["portal"]
        for option in ("bantime", "findtime", "maxretry", "addignoreip"):
            self.assertEqual(portal[option], sshd[option], option)
        self.assertEqual(portal["bantime"], [["-1"]])
        self.assertIn("198.51.100.0/24", portal["addignoreip"][0])
        self.assertIn("127.0.0.1/8", portal["addignoreip"][0])
        self.assertEqual(portal["addlogpath"], [[str(self.log), "head"]])
        self.assertNotIn("addjournalmatch", portal)
        actions = subprocess.run([CLIENT, "-c", str(self.conf), "--dp"], capture_output=True, text=True,
                                 timeout=bounds.CHILD).stdout  # fmt: skip
        self.assertIn("['add', 'portal', 'auto']", actions, "the file backend, not the journal")
        self.assertEqual(actions.count("['type', 'allports']"), 2, "both jails ban from every port")

    def test_off_there_is_no_portal_jail(self):
        self.assertNotIn("portal", self.jails(""))

    def counted(self):
        out = subprocess.run([REGEX, "--out", "row", str(self.log), str(self.conf / "filter.d/deepops-portal.conf")],
                             capture_output=True, text=True, check=True, timeout=bounds.CHILD).stdout  # fmt: skip
        counts = {}
        for address in re.findall(r"^\['([^']+)'", out, re.MULTILINE):
            counts[address] = counts.get(address, 0) + 1
        return counts

    def test_each_refused_login_counts_once_for_its_address(self):
        counts = self.counted()
        self.assertEqual(counts.get(WRONG), 3, "three wrong passwords")
        self.assertEqual(counts.get(UNKNOWN), 1)
        self.assertEqual(counts.get(LOCKED), 1, "a locked account's right password fails like a wrong one")

    def test_a_login_counts_nothing(self):
        self.assertNotIn(RIGHT, self.counted())

    def test_a_forged_address_counts_for_the_connection_only(self):
        counts = self.counted()
        self.assertEqual(counts.get(FORGED), 1)
        self.assertEqual(set(counts), {WRONG, UNKNOWN, FORGED, LOCKED})


class RemoteipGuard(unittest.TestCase):
    """The role's own guard tasks, run on localhost with the module's path moved."""

    def run_guard(self, log, remoteip_present, login="ldap", platform_known=True):
        tasks = yaml_load.load((ROLE / "tasks/present.yml").read_text(encoding="utf-8"))
        block = next(t for t in tasks if t.get("name") == "Prepare the portal jail")
        guard = {"name": block["name"], "when": block["when"], "block": block["block"][:4]}
        with tempfile.TemporaryDirectory() as d:
            remoteip = Path(d) / "remoteip.load"
            if remoteip_present:
                remoteip.write_text("LoadModule remoteip_module /usr/lib/apache2/modules/mod_remoteip.so\n")
            given = {"fail2ban_portal_log": log, "fail2ban_apache_remoteip": str(remoteip) if platform_known else "",
                     "open_ondemand_login": login}  # fmt: skip
            play = [{"hosts": "localhost", "gather_facts": False, "vars": given, "tasks": [guard]}]
            (Path(d) / "play.yml").write_text(json.dumps(play))
            env = unrecorded.env(ANSIBLE_STDOUT_CALLBACK="default", ANSIBLE_LOCALHOST_WARNING="false",
                                 ANSIBLE_INVENTORY_UNPARSED_WARNING="false")  # fmt: skip
            done = subprocess.run([str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,", "-c",
                                   "local", str(Path(d) / "play.yml")], env=env, capture_output=True, text=True,
                                  timeout=unrecorded.TIMEOUT, cwd=ROOT)  # fmt: skip
        return done.returncode, done.stdout + done.stderr

    def test_apache_without_remoteip_passes(self):
        rc, out = self.run_guard("/var/log/apache2/portal_access_ssl.log", False)
        self.assertEqual(rc, 0, out)
        self.assertIn("ok=4", out)
        self.assertEqual(self.run_guard("/var/log/apache2/portal_access_ssl.log", False, "ldap")[0], 0)

    def test_a_portal_without_a_password_is_refused(self):
        """2026-12-09: the portal moved to Slack's sign-in and the jail stayed, counting
        nothing, its texts still promising a ban for wrong portal passwords."""
        rc, out = self.run_guard("/var/log/apache2/portal_access_ssl.log", False, "slack")
        self.assertNotEqual(rc, 0, out)
        self.assertIn("signs in with slack", out)

    def test_a_platform_without_the_portals_apache_is_refused(self):
        """Rocky Linux: roles/open_ondemand is not ported there, and its httpd loads
        mod_remoteip by default, so the module's file would say nothing."""
        rc, out = self.run_guard("/var/log/apache2/portal_access_ssl.log", False, platform_known=False)
        self.assertNotEqual(rc, 0, out)
        self.assertIn("no Apache paths", out)

    def test_apache_with_remoteip_is_refused(self):
        rc, out = self.run_guard("/var/log/apache2/portal_access_ssl.log", True)
        self.assertNotEqual(rc, 0, out)
        self.assertIn("mod_remoteip on", out)

    def test_without_the_portal_jail_nothing_is_checked(self):
        rc, out = self.run_guard("", True)
        self.assertEqual(rc, 0, out)
        self.assertIn("skipped=4", out)


if __name__ == "__main__":
    unittest.main()
