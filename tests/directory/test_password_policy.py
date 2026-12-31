"""roles/ldap_server's password policy (ldap_server_password_policy, slapo-ppolicy(5)) on a
real slapd: the role's own cn=config entries and tree (its ldap_tree module, through
tasks/directory.yml) applied to a throwaway server (tests/lib/throwaway_slapd.py), then
binds and password changes against it.

slapo-ppolicy(5), OpenLDAP 2.6: "If pwdLockout is set (its value is "TRUE"), the user will
not be allowed to attempt to authenticate to the directory after there have been a
specified number of consecutive failed bind attempts"; pwdLockoutDuration "contains the
number of seconds during which the password cannot be used to authenticate"; with
pwdCheckQuality two (2) "the server will check the syntax, and if the server is unable
to check the syntax it will return an error refusing the password"; pwdMinLength is "the
minimum length in bytes". "During password update, an identity with manage access to
the userPassword attribute is considered a password administrator", for whom ppolicy.c
skips the quality checks (ppolicy_modify: `if (is_pwdadmin) goto do_modify;`).

The durations are short here (seconds); the site's are minutes."""

import concurrent.futures
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
import bounds  # noqa: E402
import host_guard  # noqa: E402
import throwaway_slapd  # noqa: E402
from cluster_tools import shadow_mirror  # noqa: E402

SUFFIX = "dc=example,dc=internal"
ALICE = f"uid=alice,ou=people,{SUFFIX}"
SSSD = f"cn=sssd,ou=services,{SUFFIX}"
READER_PASSWORD = "reader-secret-0"
LOCKOUT = 2
POLICY = {
    "pwdLockout": True,
    "pwdMaxFailure": 10,
    "pwdLockoutDuration": LOCKOUT,
    "pwdFailureCountInterval": 60,
    "pwdCheckQuality": 2,
    "pwdMinLength": 8,
}
TASKS = f"""
    - name: Build the refused passwords
      ansible.builtin.import_tasks: {ROOT}/roles/ldap_server/tasks/refused_passwords.yml
    - name: Configure the server
      ldap_tree:
        entries: "{{{{ ldap_server_config }}}}"
    - name: Fill the directory
      ansible.builtin.import_tasks: {ROOT}/roles/ldap_server/tasks/replication.yml
"""


def variables(policy, **extra):
    return {
        **extra,
        "people": {"alice": {"uid": 1001}},
        "directory_groups_all": [],
        "directory_netgroups": [],
        "ldap_reader_passwords": {"sssd": READER_PASSWORD},
        "people_home_root": "/home",
        "people_default_shell": "/bin/bash",
        "directory_groups_exclusive": True,
        "directory_allow_empty": [],
        "people_login_ends": {},
        "ldap_server_password_policy": policy,
        "break_glass_password": "",
    }


def recap(done):
    return next(line for line in done.stdout.splitlines() if line.startswith("localhost") and "ok=" in line)


WHY = throwaway_slapd.missing()


class Server:
    """A throwaway slapd the role configured with POLICY; alice's password set by the
    operator (root's local identity, a password administrator)."""

    policy = POLICY

    @classmethod
    def extra(cls):
        """Further variables of the role's run."""
        return {}

    @classmethod
    def setUpClass(cls):
        cls.server = throwaway_slapd.Slapd(SUFFIX).__enter__()
        cls.addClassCleanup(cls.server.__exit__, None, None, None)
        cls.first = cls.server.play(TASKS, variables(cls.policy, **cls.extra()))
        cls.second = cls.server.play(TASKS, variables(cls.policy, **cls.extra()))

    def setUp(self):
        self.password = "Alice-start-1"
        self.server.run(
            "ldappasswd", "-Q", "-Y", "EXTERNAL", "-H", self.server.ldapi, "-s", self.password, ALICE
        )

    def bind(self, dn, password):
        """ldapwhoami's exit code: 0 bound, 49 invalid credentials (a locked account too)."""
        return self.server.run("ldapwhoami", "-x", "-H", self.server.ldapi, "-D", dn, "-w", password,
                               check=False).returncode  # fmt: skip

    def change(self, new, old=None):
        """alice changes her own password (the password modify operation, as SSSD sends
        passwd's change); the completed process."""
        return self.server.run("ldappasswd", "-x", "-H", self.server.ldapi, "-D", ALICE, "-w", old or self.password,
                               "-a", old or self.password, "-s", new, check=False)  # fmt: skip


@unittest.skipIf(WHY, WHY)
class Policy(Server, unittest.TestCase):
    def test_the_role_applies_it_once(self):
        self.assertIn("changed=2", recap(self.first))
        self.assertIn("changed=0", recap(self.second), "a second run has nothing to do")

    def test_the_policy_entry_holds_the_declared_values(self):
        out = self.server.run("ldapsearch", "-Q", "-LLL", "-Y", "EXTERNAL", "-H", self.server.ldapi,
                              "-b", f"ou=policies,{SUFFIX}", "(objectClass=pwdPolicy)").stdout  # fmt: skip
        entries = {e.splitlines()[0]: e.splitlines() for e in out.strip().split("\n\n")}
        people = entries[f"dn: cn=people,ou=policies,{SUFFIX}"]
        services = entries[f"dn: cn=services,ou=policies,{SUFFIX}"]
        for line in ("pwdLockout: TRUE", "pwdMaxFailure: 10", f"pwdLockoutDuration: {LOCKOUT}",
                     "pwdFailureCountInterval: 60", "pwdCheckQuality: 2", "pwdMinLength: 8"):  # fmt: skip
            self.assertIn(line, people)
        self.assertEqual(
            [line for line in services if line.startswith("pwd")], ["pwdAttribute: userPassword"]
        )

    def test_a_password_the_operator_gave_is_changed_before_anything_else(self):
        def looks(password):
            return self.server.run("ldapsearch", "-x", "-H", self.server.ldapi, "-D", ALICE, "-w", password, "-LLL",
                                   "-s", "base", "-b", ALICE, "uid", check=False)  # fmt: skip

        refused = looks(self.password)
        self.assertEqual(refused.returncode, 50, refused.stderr)
        self.assertIn("modify password", refused.stderr)
        self.assertEqual(self.bind(ALICE, self.password), 0, "the bind itself says it alone")
        self.assertEqual(self.change("Her-own-pass-1").returncode, 0)
        self.assertEqual(looks("Her-own-pass-1").returncode, 0)
        again = self.server.play(TASKS, variables(self.policy, **self.extra()))
        self.assertIn("changed=0", recap(again))
        self.assertEqual(looks("Her-own-pass-1").returncode, 0, "a deploy asks nobody who chose their own")

    def test_the_mirrors_change_takes_the_mark_off(self):
        """directory-shadow-mirror writes a person's own hash (cluster_tools.shadow_mirror)."""
        hashed = subprocess.run(["openssl", "passwd", "-6", "Her-old-pass-1"], capture_output=True, text=True,
                                check=True, timeout=bounds.CHILD).stdout.strip()  # fmt: skip
        ldif = shadow_mirror.ldif([("alice", f"{{CRYPT}}{hashed}")], SUFFIX, "pwdReset")
        self.server.run("ldapmodify", "-Q", "-Y", "EXTERNAL", "-H", self.server.ldapi, input=ldif)
        done = self.server.run("ldapsearch", "-x", "-H", self.server.ldapi, "-D", ALICE, "-w", "Her-old-pass-1", "-LLL",
                               "-s", "base", "-b", ALICE, "uid", check=False)  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_the_tenth_failed_bind_in_a_row_locks_until_the_duration_passes(self):
        for _ in range(9):
            self.assertEqual(self.bind(ALICE, "wrong-password"), 49)
        self.assertEqual(
            self.bind(ALICE, self.password), 0, "nine failures do not lock; a success resets them"
        )
        for _ in range(10):
            self.assertEqual(self.bind(ALICE, "wrong-password"), 49)
        self.assertEqual(self.bind(ALICE, self.password), 49, "locked: the right password fails too")
        time.sleep(LOCKOUT + 1)
        self.assertEqual(self.bind(ALICE, self.password), 0, "the lock lifts by itself")

    def test_failures_from_many_clients_at_once_each_count(self):
        # One mistyped become password on a play of N hosts: each host's SSSD binds once,
        # all within a second, over a connection of its own. pwdFailureTime keeps
        # "the timestamps of each of the consecutive authentication failures"
        # (slapo-ppolicy(5)) to the microsecond, and nothing in it tells clients apart.
        env = {"LDAPTLS_CACERT": str(self.server.ca), "PATH": os.environ["PATH"]}

        def typo(_):
            return subprocess.run(["ldapwhoami", "-x", "-ZZ", "-H", self.server.ldap, "-D", ALICE, "-w", "typo"],
                                  capture_output=True, env=env, timeout=bounds.CHILD).returncode  # fmt: skip

        with concurrent.futures.ThreadPoolExecutor(9) as pool:
            self.assertEqual(list(pool.map(typo, range(9))), [49] * 9)
        times = self.server.run("ldapsearch", "-Q", "-LLL", "-Y", "EXTERNAL", "-H", self.server.ldapi, "-b", ALICE,
                                "-s", "base", "pwdFailureTime").stdout.count("pwdFailureTime:")  # fmt: skip
        self.assertEqual(times, 9, "nine hosts at once are nine failures")
        self.assertEqual(typo(0), 49)
        self.assertEqual(self.bind(ALICE, self.password), 49, "the tenth locks")
        time.sleep(LOCKOUT + 1)
        self.assertEqual(self.bind(ALICE, self.password), 0)

    def test_a_new_password_shorter_than_eight_bytes_is_refused(self):
        short = self.change("Short-7")
        self.assertNotEqual(short.returncode, 0)
        self.assertIn("Constraint violation (19)", short.stdout)
        self.assertIn("Password fails quality checking policy", short.stdout)
        self.assertEqual(self.bind(ALICE, self.password), 0, "the old one stays")
        self.assertEqual(self.change("Eight-ok").returncode, 0)
        self.assertEqual(self.bind(ALICE, "Eight-ok"), 0)

    def test_a_hash_a_user_sends_is_refused(self):
        hashed = subprocess.run(["openssl", "passwd", "-6", "Some-long-password"], capture_output=True, text=True,
                                check=True, timeout=bounds.CHILD).stdout.strip()  # fmt: skip
        ldif = f"dn: {ALICE}\nchangetype: modify\nreplace: userPassword\nuserPassword: {{CRYPT}}{hashed}\n"
        done = self.server.run("ldapmodify", "-x", "-H", self.server.ldapi, "-D", ALICE, "-w", self.password,
                               input=ldif, check=False)  # fmt: skip
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("Constraint violation", done.stderr)

    def test_the_operator_may_set_any_password(self):
        done = self.server.run("ldappasswd", "-Q", "-Y", "EXTERNAL", "-H", self.server.ldapi, "-s", "short", ALICE,
                               check=False)  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.bind(ALICE, "short"), 0)

    def test_the_read_only_accounts_never_lock(self):
        for _ in range(12):
            self.assertEqual(self.bind(SSSD, "wrong-password"), 49)
        self.assertEqual(self.bind(SSSD, READER_PASSWORD), 0)


@unittest.skipIf(WHY, WHY)
class NoPolicy(Server, unittest.TestCase):
    """An empty policy: none of its checks applies."""

    policy = {}

    def test_failures_never_lock_and_any_length_passes(self):
        for _ in range(11):
            self.assertEqual(self.bind(ALICE, "wrong-password"), 49)
        self.assertEqual(self.bind(ALICE, self.password), 0)
        self.assertEqual(self.change("short").returncode, 0)


# slapd-contrib's check module: where the package installs it, or a copy taken from the
# package (dpkg-deb -x) where it is not installed.
PPM = os.environ.get("DEEPOPS_TEST_PPM", "/usr/lib/ldap/ppm.so")
PACKER = shutil.which("cracklib-packer", path="/usr/sbin:/usr/bin:/sbin")
NO_PPM = WHY or (
    "" if os.path.isfile(PPM) and PACKER else "needs slapd-contrib's ppm.so and cracklib-runtime"
)
REFUSED = "dragonfly\nsunshine\nletmein123\n"


class Refusing(Server):
    @classmethod
    def extra(cls):
        listed = cls.server.dir / "refused.txt"
        listed.write_text(REFUSED)
        return {
            "ldap_server_refused_passwords": str(listed),
            "ldap_server_refused_dictionary": str(cls.server.dir / "refused-passwords"),
            "ldap_server_ppm": PPM,
            "ansible_env": {"PATH": host_guard.path("/usr/sbin:/usr/bin:/sbin:/bin")},
        }


@unittest.skipIf(NO_PPM, NO_PPM)
class RefusedPasswords(Refusing, unittest.TestCase):
    """ldap_server_refused_passwords: slapm-ppm(5) with cracklib, the list as its dictionary."""

    def test_the_role_builds_it_once(self):
        self.assertIn("changed=4", recap(self.first), "the list, the dictionary, the module, the tree")
        self.assertIn("changed=0", recap(self.second))
        self.assertTrue((self.server.dir / "refused-passwords.pwd").is_file())

    def test_a_listed_password_and_its_variants_are_refused(self):
        for new in ("sunshine", "DRAGONFLY", "Dragonfly1!", "dragonfly12", "1dragonfly", "ylfnogard"):
            done = self.change(new)
            self.assertNotEqual(done.returncode, 0, new)
            self.assertIn("Constraint violation (19)", done.stdout, new)
        self.assertEqual(self.bind(ALICE, self.password), 0, "the old one stays")

    def test_cracklib_refuses_runs_and_repeats_on_its_own(self):
        for new in ("abcdefgh", "12345678", "aaaabbbb"):
            self.assertNotEqual(self.change(new).returncode, 0, new)

    def test_a_password_the_list_does_not_hold_passes(self):
        # cracklib's variants stop short of four digits added (cracklib-check, 2.9.6).
        self.assertEqual(self.change("dragonfly2026").returncode, 0)
        self.assertEqual(self.change("Quiet-Harbor-71", old="dragonfly2026").returncode, 0)
        self.assertEqual(self.bind(ALICE, "Quiet-Harbor-71"), 0)

    def test_the_operator_is_never_checked(self):
        done = self.server.run("ldappasswd", "-Q", "-Y", "EXTERNAL", "-H", self.server.ldapi, "-s", "sunshine", ALICE,
                               check=False)  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)


@unittest.skipIf(NO_PPM, NO_PPM)
class RefusedPasswordsOff(Refusing, unittest.TestCase):
    """The setting emptied again: the module, its configuration and the files go."""

    def test_switched_off_a_listed_password_passes_again(self):
        off = dict(self.extra(), ldap_server_refused_passwords="")
        done = self.server.play(TASKS, variables(POLICY, **off))
        self.assertIn("changed=3", recap(done), done.stdout)
        self.assertFalse(any(self.server.dir.glob("refused-passwords.*")))
        config = self.server.run("ldapsearch", "-Q", "-LLL", "-Y", "EXTERNAL", "-H", self.server.ldapi, "-b",
                                 "cn=config", "(olcPPolicyCheckModule=*)", "dn").stdout  # fmt: skip
        self.assertEqual(config.strip(), "")
        self.assertEqual(self.change("sunshine").returncode, 0)


if __name__ == "__main__":
    unittest.main()
