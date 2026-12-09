"""roles/sshd sets aside every drop-in it did not write. On RHEL that takes 50-redhat.conf
(UsePAM yes, the system crypto policy's include); on an Ubuntu cloud image
60-cloudimg-settings.conf (PasswordAuthentication no): the host lost PAM or turned
passwords on, reported but not refused. Now the settings with the drop-ins in place and
after are compared (`sshd -T`), and a change to how sshd lets people in is refused
(the rescue puts every file back) unless the site's drop-in sets the same."""

import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load  # noqa: E402

spec = importlib.util.spec_from_file_location("sshd", ROOT / "plugins/filter/sshd.py")
sshd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sshd)
lost = sshd.sshd_auth_lost

# sshd -T as it prints them (lower-case keys), the parts the comparison reads.
BASE = ["port 22", "usepam yes", "passwordauthentication no", "kbdinteractiveauthentication no",
        "permitrootlogin prohibit-password", "pubkeyauthentication yes",
        "authorizedkeysfile .ssh/authorized_keys .ssh/authorized_keys2",
        "ciphers aes256-gcm@openssh.com,chacha20-poly1305@openssh.com", "acceptenv LANG", "acceptenv LC_*",
        "x11forwarding yes"]  # fmt: skip


def without(*changes):
    out = list(BASE)
    for change in changes:
        key = change.split()[0]
        out = [line for line in out if line.split()[0] != key]
        if change.split()[1:]:
            out.append(change)
    return out


class AuthLost(unittest.TestCase):
    def test_nothing_changed(self):
        self.assertEqual(lost(BASE, list(reversed(BASE))), [])
        # Not about the way in: X11 forwarding, accepted variables.
        self.assertEqual(lost(BASE, without("x11forwarding no", "acceptenv")), [])

    def test_the_cloud_images_password_switch(self):
        self.assertEqual(
            lost(BASE, without("passwordauthentication yes")), ["passwordauthentication no -> yes"]
        )

    def test_rhels_pam_and_crypto_policy(self):
        got = lost(BASE, without("usepam no", "ciphers chacha20-poly1305@openssh.com,aes128-ctr"))
        self.assertEqual([line.split()[0] for line in got], ["usepam", "ciphers"])

    def test_root_login_only_towards_yes(self):
        self.assertEqual(
            lost(BASE, without("permitrootlogin yes")), ["permitrootlogin prohibit-password -> yes"]
        )
        self.assertEqual(lost(BASE, without("permitrootlogin no")), [])

    def test_a_key_setting_either_way(self):
        self.assertEqual(len(lost(BASE, without("authorizedkeysfile .ssh/authorized_keys"))), 1)
        self.assertEqual(len(lost(BASE, without("pubkeyauthentication no"))), 1)


class Role(unittest.TestCase):
    def test_the_check_runs_between_the_writes_and_the_apply(self):
        [manage] = [
            t
            for t in load("roles/sshd/tasks/main.yml")
            if t.get("name") == "Manage the OpenSSH server's settings"
        ]
        outer = next(
            t for t in manage["block"] if t.get("name") == "Write, check and apply the configuration"
        )
        inner = next(t for t in outer["block"] if t.get("name") == "Write and check the configuration")
        names = [t.get("name") for t in inner["block"]]
        self.assertLess(names.index("Put back the package's own sshd_config (Debian family)"),
                        names.index("Read the settings with the drop-ins to set aside"))  # fmt: skip
        self.assertLess(names.index("Read the settings with the drop-ins to set aside"),
                        names.index("Set aside the drop-ins this role did not write"))  # fmt: skip
        self.assertEqual(names[-1], "Refuse to set aside a drop-in the way in rests on")
        refuse = inner["block"][-1]
        self.assertIn(
            "sshd_with_foreign.stdout_lines | sshd_auth_lost(sshd_after.stdout_lines)",
            refuse["vars"]["_lost"],
        )
        # A refusal is the block's failure: its rescue puts every file back.
        self.assertEqual(inner["rescue"][0]["name"], "Put the previous configuration back")


if __name__ == "__main__":
    unittest.main()
