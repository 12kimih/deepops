"""A person whose directory account the password policy locked (ldap_server_password_policy:
pwdLockout, slapo-ppolicy(5)) still logs in by SSH key: the lock is the server refusing
their binds, and a key login never binds as them. sshd checks the key itself and asks
PAM only for the account phase, where pam_sss asks SSSD's access provider. The role's
sssd.conf, rendered, is read here for what that provider consults.

sssd-ldap(5), SSSD 2.9: ldap_access_order "lockout: use account locking. If set, this
option denies access in case that ldap attribute 'pwdAccountLockedTime' is present";
"ppolicy: use account locking. If set, this option denies access in case that ldap
attribute 'pwdAccountLockedTime' is present and has value of '000001010000Z' or
represents any time in the past"; "pwd_expire_policy_reject - user is denied to log in"
and "pwd_expire_policy_renew - user is prompted to change their password immediately"
when the password has expired, which a locked person cannot do. "Default: filter".
"expire: use ldap_account_expire_policy", whose "shadow: use the value of
ldap_user_shadow_expire" reads the account's expiry only."""

import configparser
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import render, role_variables  # noqa: E402

# What the access provider may consult: none reads the password policy's state.
NEVER_THE_LOCK = {"filter", "expire", "pwd_expire_policy_warn", "authorized_service", "host", "rhost"}
# What sssd-ldap(5) says refuses a locked account, or one whose password it cannot use.
THE_LOCK = {"lockout", "ppolicy", "pwd_expire_policy_reject", "pwd_expire_policy_renew"}


def domain():
    variables = {
        **role_variables("sssd_client"),
        "ansible_managed": "test",
        "ldap_uri": "ldap://ldap.example.internal",
        "ldap_suffix": "dc=example,dc=internal",
        "ldap_ca_file": "/etc/ldap/ca.crt",
        "ldap_reader_passwords": {"sssd": "secret"},
    }
    text = render((ROOT / "roles/sssd_client/templates/sssd.conf.j2").read_text(), variables)
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(text)
    return parser[f"domain/{variables['sssd_client_domain']}"]


def consulted(section):
    """The ldap_access_order values the access provider applies ("filter" when unset)."""
    if section.get("access_provider") != "ldap":
        return set()
    return {v.strip() for v in section.get("ldap_access_order", "filter").split(",") if v.strip()}


class KeyLogin(unittest.TestCase):
    def test_the_access_provider_never_reads_the_lock(self):
        section = domain()
        self.assertEqual(section["access_provider"], "ldap")
        values = consulted(section)
        self.assertEqual(values, {"expire"})
        self.assertFalse(values & THE_LOCK, "a locked account would lose its key logins")
        self.assertLessEqual(values, NEVER_THE_LOCK)
        self.assertEqual(section["ldap_account_expire_policy"], "shadow")

    def test_the_check_refuses_each_value_that_reads_the_lock(self):
        for value in sorted(THE_LOCK):
            section = {"access_provider": "ldap", "ldap_access_order": f"expire, {value}"}
            self.assertTrue(consulted(section) & THE_LOCK, value)
            self.assertFalse(consulted(section) <= NEVER_THE_LOCK, value)


if __name__ == "__main__":
    unittest.main()
