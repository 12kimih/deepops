"""roles/fail2ban's web jail (fail2ban_web): refused passwords at the web gateway counted
toward the same ban as SSH's, read from the installed fail2ban itself: the jail the role's
drop-in makes (fail2ban-client --dp on a copy of the packaged configuration) and the lines
its filter counts (fail2ban-regex).

LOG is what nginx 1.24 wrote with roles/web_gateway's site in front of Grafana 13.4
(tests/web-gateway runs them); only the addresses (to RFC 5737's) and the time were
changed. The forged case sent X-Forwarded-For, X-Real-IP, a user agent shaped like a log
line and a request line holding a quote."""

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

ROLE = ROOT / "roles/fail2ban"
PACKAGED = Path("/etc/fail2ban")
CLIENT = shutil.which("fail2ban-client")
REGEX = shutil.which("fail2ban-regex")
FILTER = ROLE / "files/deepops-web.conf"
WRONG, RIGHT, FORGED, LIMITED = "192.0.2.10", "192.0.2.12", "192.0.2.13", "192.0.2.14"
LOG = """\
192.0.2.10 - - [13/Dec/2026:10:00:39 +0000] "GET /login HTTP/1.1" 200 36118 "-" "Mozilla/5.0"
192.0.2.10 - - [13/Dec/2026:10:00:40 +0000] "POST /login HTTP/2.0" 401 94 "-" "Mozilla/5.0"
192.0.2.10 - - [13/Dec/2026:10:00:41 +0000] "POST /login HTTP/1.1" 401 94 "-" "Mozilla/5.0"
192.0.2.10 - - [13/Dec/2026:10:00:42 +0000] "POST /login?redirectTo=%2F HTTP/1.1" 401 94 "-" "Mozilla/5.0"
192.0.2.12 - - [13/Dec/2026:10:00:43 +0000] "POST /login HTTP/1.1" 200 41 "-" "Mozilla/5.0"
192.0.2.12 - - [13/Dec/2026:10:00:44 +0000] "GET /api/live/ws HTTP/1.1" 401 102 "-" "Mozilla/5.0"
192.0.2.13 - - [13/Dec/2026:10:00:45 +0000] "POST /login HTTP/1.1" 401 94 "-" "192.0.2.97 - - [01/Jan/2026:00:00:00 +0000] \\x22POST /login HTTP/1.1\\x22 401 1"
192.0.2.13 - - [13/Dec/2026:10:00:46 +0000] "GET /x\\x22POST /login HTTP/1.1" 404 10 "-" "-"
192.0.2.14 - - [13/Dec/2026:10:00:47 +0000] "POST /login HTTP/1.1" 429 162 "-" "Mozilla/5.0"
"""


def drop_in(log):
    variables = {
        **role_variables("fail2ban"),
        "ansible_managed": "test",
        "fail2ban_ignoreip": ["198.51.100.0/24"],
        "fail2ban_settings": {"bantime": -1, "findtime": "1h", "maxretry": 4},
        "fail2ban_web_log": log,
    }
    return render((ROLE / "templates/deepops.local.j2").read_text(), variables)


def web_log(on, gateway):
    """fail2ban_web_log as the role's vars compute it."""
    variables = {
        **role_variables("fail2ban"),
        "fail2ban_web": on,
        "deepops_components": {"web_gateway": gateway},
    }
    return render("{{ fail2ban_web_log }}", variables)


class Setting(unittest.TestCase):
    def test_the_jail_reads_the_gateways_access_log_where_the_gateway_is(self):
        self.assertEqual(web_log(True, "present"), "/var/log/nginx/access.log")
        self.assertEqual(web_log(True, "absent"), "")
        self.assertEqual(web_log(False, "present"), "")


@unittest.skipUnless(
    CLIENT and REGEX and (PACKAGED / "jail.conf").is_file(), "fail2ban is not installed here"
)
class Jail(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.conf = self.dir / "fail2ban"
        shutil.copytree(PACKAGED, self.conf, ignore=shutil.ignore_patterns("*.local"))
        shutil.copy(FILTER, self.conf / "filter.d/deepops-web.conf")
        self.log = self.dir / "web_access.log"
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

    def test_the_web_jail_takes_sshds_settings_from_one_place(self):
        jails = self.jails(str(self.log))
        sshd, web = jails["sshd"], jails["web"]
        for option in ("bantime", "findtime", "maxretry", "addignoreip"):
            self.assertEqual(web[option], sshd[option], option)
        self.assertEqual(web["bantime"], [["-1"]])
        self.assertIn("198.51.100.0/24", web["addignoreip"][0])
        self.assertIn("127.0.0.1/8", web["addignoreip"][0])
        self.assertEqual(web["addlogpath"], [[str(self.log), "head"]])
        self.assertNotIn("addjournalmatch", web)
        actions = subprocess.run([CLIENT, "-c", str(self.conf), "--dp"], capture_output=True, text=True,
                                 timeout=bounds.CHILD).stdout  # fmt: skip
        self.assertIn("['add', 'web', 'auto']", actions, "the file backend, not the journal")
        self.assertEqual(actions.count("['type', 'custom']"), 2, "both jails ban from the whole host")

    def test_off_there_is_no_web_jail(self):
        self.assertNotIn("web", self.jails(""))

    def counted(self):
        out = subprocess.run([REGEX, "--out", "row", str(self.log), str(self.conf / "filter.d/deepops-web.conf")],
                             capture_output=True, text=True, check=True, timeout=bounds.CHILD).stdout  # fmt: skip
        counts = {}
        for address in re.findall(r"^\['([^']+)'", out, re.MULTILINE):
            counts[address] = counts.get(address, 0) + 1
        return counts

    def test_each_refused_password_counts_once_for_the_connections_address(self):
        self.assertEqual(
            self.counted(), {WRONG: 3, FORGED: 1}, "a sign-in and a try the gateway stopped count nothing"
        )


if __name__ == "__main__":
    unittest.main()
