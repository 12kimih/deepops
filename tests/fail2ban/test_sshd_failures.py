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
counts on its own line. An account sshd's policy refuses (AllowUsers, DenyUsers,
AllowGroups, DenyGroups) is no failure. Skipped where fail2ban is not installed."""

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

ROLE = ROOT / "roles/fail2ban"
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
Dec  6 10:04:01 host sshd[1005]: User bob from 192.0.2.14 not allowed because listed in DenyUsers
Dec  6 10:04:01 host sshd[1005]: Connection closed by invalid user bob 192.0.2.14 port 50026 [preauth]
Dec  6 10:04:02 host sshd[1006]: User bob from 192.0.2.14 not allowed because not listed in AllowUsers
Dec  6 10:04:03 host sshd[1007]: User bob from 192.0.2.14 not allowed because none of user's groups are listed in AllowGroups
Dec  6 10:04:04 host sshd[1008]: User bob from 192.0.2.14 not allowed because a group is listed in DenyGroups
Dec  6 10:04:05 host sshd[1009]: User bob from 192.0.2.14 not allowed because not in any group
Dec  6 10:05:01 host sshd[1010]: User carol from 192.0.2.15 not allowed because not listed in AllowUsers
Dec  6 10:05:02 host sshd[1010]: Failed password for invalid user carol from 192.0.2.15 port 50027 ssh2
"""
AGENT, AGENT_THEN_KEY, PASSWORDS, INVALID = "192.0.2.10", "192.0.2.11", "192.0.2.12", "192.0.2.13"
# Refused by sshd's policy alone; refused, then a password asked.
POLICY, POLICY_THEN_PASSWORD = "192.0.2.14", "192.0.2.15"


def drop_in(count_auth_limit):
    variables = {
        **role_variables("network_defaults"),
        **role_variables("fail2ban"),
        "ansible_managed": "test",
        "fail2ban_ignoreip": ["198.51.100.0/24"],
        "fail2ban_settings": {"bantime": -1, "findtime": "1h", "maxretry": 4},
        "fail2ban_sshd_count_auth_limit": count_auth_limit,
        "fail2ban_web_log": "",
    }
    return render((ROLE / "templates/deepops.local.j2").read_text(), variables)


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
        (self.conf / "jail.d/deepops.local").write_text(drop_in(count_auth_limit))
        dump = subprocess.run(
            [CLIENT, "-c", str(self.conf), "--dp"],
            capture_output=True,
            text=True,
            check=True,
            timeout=bounds.CHILD,
        )
        found = []
        for line in dump.stdout.splitlines():
            if "'sshd', 'addignoreregex'" in line:
                found += re.findall(r"'((?:[^'\\]|\\.)*)'", line.partition("'addignoreregex',")[2])
        return [r.encode().decode("unicode_escape") for r in found]

    def counted(self, ignoreregex):
        """{address: failures} the packaged sshd filter counts in LOG."""
        argv = [REGEX, "--out", "row", str(self.log), str(self.conf / "filter.d/sshd.conf")]
        if ignoreregex:
            argv.append("|".join(f"(?:{r})" for r in ignoreregex))
        out = subprocess.run(argv, capture_output=True, text=True, check=True,
                             timeout=bounds.CHILD).stdout  # fmt: skip
        counts = {}
        for address in re.findall(r"^\['([^']+)'", out, re.MULTILINE):
            counts[address] = counts.get(address, 0) + 1
        return counts

    def test_the_default_counts_an_agents_extra_keys(self):
        self.assertTrue(role_variables("fail2ban")["fail2ban_sshd_count_auth_limit"])
        ignoreregex = self.ignored(True)
        self.assertEqual(len(ignoreregex), 1, "the policy refusals alone")
        counts = self.counted(ignoreregex)
        self.assertEqual(counts.get(AGENT), 1, "the connection that ran out of MaxAuthTries")
        self.assertEqual(counts.get(PASSWORDS), 3)

    def test_off_an_agents_keys_count_nothing_and_passwords_still_count(self):
        ignoreregex = self.ignored(False)
        self.assertEqual(len(ignoreregex), 3)
        counts = self.counted(ignoreregex)
        self.assertNotIn(AGENT, counts)
        self.assertEqual(counts.get(PASSWORDS), 2, "each wrong password, the limit's line not")
        self.assertEqual(counts.get(INVALID), 2, "an unknown user's key and name")

    def test_a_policy_refusal_is_no_failure_and_a_password_after_it_still_is(self):
        """AllowUsers, DenyUsers, AllowGroups, DenyGroups (auth.c allowed_user): the
        filter counts each refusal; the jail ignores them, never the password after."""
        self.assertEqual(self.counted([]).get(POLICY), 5, "what the filter alone counts")
        for setting in (True, False):
            counts = self.counted(self.ignored(setting))
            self.assertNotIn(POLICY, counts)
            self.assertEqual(counts.get(POLICY_THEN_PASSWORD), 1)

    def test_refused_keys_before_the_right_one_never_count(self):
        for setting in (True, False):
            self.assertNotIn(AGENT_THEN_KEY, self.counted(self.ignored(setting)))


if __name__ == "__main__":
    unittest.main()
