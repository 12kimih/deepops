"""roles/fail2ban: what the sshd jail counts toward a ban, read from the installed
fail2ban itself: the jail the role's drop-in makes (fail2ban-client --dp on a copy of
the packaged configuration) and the lines its filter counts (fail2ban-regex), for the
log lines OpenSSH writes (auth.c auth_log and auth_maxtries_exceeded, packet.c
ssh_packet_disconnect).

An SSH agent offers its keys one after another: each refused key is "Failed publickey"
for a valid user, which the filter's publickey parameter (nofail, its default) never
counts. An agent with more keys than MaxAuthTries ends the connection with "maximum
authentication attempts exceeded", which the filter counts in every mode;
fail2ban_sshd_count_auth_limit false ignores it, while each wrong password still
counts on its own line. Skipped where fail2ban is not installed."""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[2]
ROLE = ROOT / "roles/fail2ban"
DEFAULTS = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
PACKAGED = Path("/etc/fail2ban")
CLIENT = shutil.which("fail2ban-client")
REGEX = shutil.which("fail2ban-regex")
SSHD_FILTER = PACKAGED / "filter.d/sshd.conf"

# One connection each, as OpenSSH 9.6 logs it (documentation addresses, RFC 5737).
LOG = """\
Dec  6 10:00:01 host sshd[1001]: Failed publickey for alice from 192.0.2.10 port 50022 ssh2: ED25519 SHA256:AAAA
Dec  6 10:00:01 host sshd[1001]: Failed publickey for alice from 192.0.2.10 port 50022 ssh2: RSA SHA256:BBBB
Dec  6 10:00:02 host sshd[1001]: error: maximum authentication attempts exceeded for alice from 192.0.2.10 port 50022 ssh2 [preauth]
Dec  6 10:00:02 host sshd[1001]: Disconnecting authenticating user alice 192.0.2.10 port 50022: Too many authentication failures [preauth]
Dec  6 10:01:01 host sshd[1002]: Failed publickey for alice from 192.0.2.11 port 50023 ssh2: ED25519 SHA256:AAAA
Dec  6 10:01:02 host sshd[1002]: Accepted publickey for alice from 192.0.2.11 port 50023 ssh2: ED25519 SHA256:CCCC
Dec  6 10:02:01 host sshd[1003]: Failed password for alice from 192.0.2.12 port 50024 ssh2
Dec  6 10:02:02 host sshd[1003]: Failed password for alice from 192.0.2.12 port 50024 ssh2
Dec  6 10:02:03 host sshd[1003]: error: maximum authentication attempts exceeded for alice from 192.0.2.12 port 50024 ssh2 [preauth]
Dec  6 10:03:01 host sshd[1004]: Invalid user mallory from 192.0.2.13 port 50025
Dec  6 10:03:01 host sshd[1004]: Failed publickey for invalid user mallory from 192.0.2.13 port 50025 ssh2: ED25519 SHA256:AAAA
"""
AGENT, AGENT_THEN_KEY, PASSWORDS, INVALID = "192.0.2.10", "192.0.2.11", "192.0.2.12", "192.0.2.13"


def render(count_auth_limit, door=0):
    env = jinja2.Environment(keep_trailing_newline=True)
    env.filters["bool"] = bool
    text = (ROLE / "templates/deepops.local.j2").read_text()
    return env.from_string(text).render(
        ansible_managed="test",
        fail2ban_ignoreip=["198.51.100.0/24"],
        fail2ban_settings={"bantime": -1, "findtime": "3d", "maxretry": 5},
        fail2ban_sshd_count_auth_limit=count_auth_limit,
        fail2ban_portal_log="",
        sshd_door_port=door,
    )


@unittest.skipUnless(CLIENT and REGEX and SSHD_FILTER.is_file(), "fail2ban is not installed here")
class SshdJail(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.conf = self.dir / "fail2ban"
        # The package's files only: a host's own jail.local and *.local are not the role's.
        shutil.copytree(PACKAGED, self.conf, ignore=shutil.ignore_patterns("*.local"))
        self.log = self.dir / "auth.log"
        self.log.write_text(LOG)

    def ignored(self, count_auth_limit):
        """The sshd jail's ignoreregex lines with the role's drop-in in place."""
        (self.conf / "jail.d/deepops.local").write_text(render(count_auth_limit))
        dump = subprocess.run(
            [CLIENT, "-c", str(self.conf), "--dp"], capture_output=True, text=True, check=True
        )
        found = []
        for line in dump.stdout.splitlines():
            if "'sshd', 'addignoreregex'" in line:
                found += re.findall(r"'((?:[^'\\]|\\.)*)'", line.partition("'addignoreregex',")[2])
        return [r.encode().decode("unicode_escape") for r in found]

    def ban(self, door):
        """What the sshd jail's action runs, with the role's drop-in in place."""
        (self.conf / "jail.d/deepops.local").write_text(render(True, door))
        argv = [CLIENT, "-c", str(self.conf), "--dp"]
        out = subprocess.run(argv, capture_output=True, text=True, check=True).stdout
        return out.partition("['set', 'sshd', 'addaction'")[2].partition("['start'")[0]

    def test_a_ban_closes_every_port_but_the_last_resort_door(self):
        self.assertIn("meta l4proto", self.ban(0))
        with_door = self.ban(2222)
        self.assertNotIn("meta l4proto", with_door)
        self.assertRegex(with_door, r"dport.*1:2221,2223:65535")

    def counted(self, ignoreregex):
        """{address: failures} the packaged sshd filter counts in LOG."""
        argv = [REGEX, "--out", "row", str(self.log), str(self.conf / "filter.d/sshd.conf")]
        if ignoreregex:
            argv.append("|".join(f"(?:{r})" for r in ignoreregex))
        out = subprocess.run(argv, capture_output=True, text=True, check=True).stdout
        counts = {}
        for address in re.findall(r"^\['([^']+)'", out, re.MULTILINE):
            counts[address] = counts.get(address, 0) + 1
        return counts

    def test_the_default_counts_an_agents_extra_keys(self):
        self.assertTrue(DEFAULTS["fail2ban_sshd_count_auth_limit"])
        ignoreregex = self.ignored(True)
        self.assertEqual(ignoreregex, [])
        counts = self.counted(ignoreregex)
        self.assertEqual(counts.get(AGENT), 1, "the connection that ran out of MaxAuthTries")
        self.assertEqual(counts.get(PASSWORDS), 3)

    def test_off_an_agents_keys_count_nothing_and_passwords_still_count(self):
        ignoreregex = self.ignored(False)
        self.assertEqual(len(ignoreregex), 2)
        counts = self.counted(ignoreregex)
        self.assertNotIn(AGENT, counts)
        self.assertEqual(counts.get(PASSWORDS), 2, "each wrong password, the limit's line not")
        self.assertEqual(counts.get(INVALID), 2, "an unknown user's key and name")

    def test_refused_keys_before_the_right_one_never_count(self):
        for setting in (True, False):
            self.assertNotIn(AGENT_THEN_KEY, self.counted(self.ignored(setting)))


if __name__ == "__main__":
    unittest.main()
