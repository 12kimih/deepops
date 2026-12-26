"""roles/pam_profile: a PAM profile is judged by the file and by pam-auth-update's own
record (debconf libpam-runtime/profiles), which every later pam-auth-update rewrites the
files from. 2026-12-02: pam_systemd, turned off on the compute nodes by an old hand edit,
was off in common-session but on in the record; the role read the file only, so it never
recorded the choice, and break_glass's pam-auth-update put pam_systemd back on every
node: SSH logins left their jobs' cgroups."""

import importlib.util
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

spec = importlib.util.spec_from_file_location("pam_filter", ROOT / "plugins/filter/pam.py")
pam = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pam)

SHOWN = """  libpam-runtime/override: false
* libpam-runtime/profiles: unix, sss, systemd, capability
"""

PLAY = """
- hosts: localhost
  gather_facts: false
  roles:
    - role: pam_profile
      vars:
        pam_profile_name: systemd
        pam_profile_enabled: {enabled}
        pam_profile_module: pam_systemd.so
        pam_profile_stack: session
        _pam_profile_writer: pam-auth-update
        _pam_profile_file: {dir}/common-session
        deepops_pam_configs_dir: {dir}/configs
"""

FAKE_SHOW = """#!/bin/sh
cat "$FAKE_DIR/record"
"""
# pam-auth-update as it behaves: rewrites the file from the record, the change recorded.
FAKE_UPDATE = """#!/bin/sh
echo "$@" >> "$FAKE_DIR/calls"
case "$*" in
  *--disable*) printf '  libpam-runtime/profiles: unix\\n' > "$FAKE_DIR/record"
               printf 'session required pam_unix.so\\n' > "$FAKE_DIR/common-session" ;;
  *--enable*)  printf '  libpam-runtime/profiles: unix, systemd\\n' > "$FAKE_DIR/record"
               printf 'session optional pam_systemd.so\\n' > "$FAKE_DIR/common-session" ;;
esac
"""


class Recorded(unittest.TestCase):
    def test_the_record_is_read_as_debconf_shows_it(self):
        self.assertEqual(pam.pam_profiles_recorded(SHOWN), ["unix", "sss", "systemd", "capability"])
        self.assertEqual(pam.pam_profiles_recorded("  libpam-runtime/override: false\n"), [])
        self.assertEqual(pam.pam_profiles_recorded(""), [])


class Held(unittest.TestCase):
    PROFILE = ("Name: x\nAccount-Type: Additional\nAccount:\n\t[success=ok default=bad]\tpam_exec.so quiet /g account\n"
               "Session-Type: Additional\nSession:\n\toptional\tpam_exec.so quiet /g session\n")  # fmt: skip
    ACCOUNT = "account\t[success=1 new_authtok_reqd=done default=ignore]\tpam_unix.so \naccount\t[success=ok default=bad]\tpam_exec.so quiet /g account\n"
    SESSION = "# a comment\nsession\toptional\t\t\tpam_exec.so quiet /g session \n"

    def test_every_line_in_its_stack(self):
        held = {"account": self.ACCOUNT, "session": self.SESSION}
        self.assertTrue(pam.pam_profile_held(self.PROFILE, held))
        self.assertFalse(
            pam.pam_profile_held(self.PROFILE, {**held, "session": self.SESSION.replace("quiet ", "")})
        )
        self.assertFalse(pam.pam_profile_held(self.PROFILE, {"account": self.ACCOUNT}))

    def test_the_distributions_own_stacks_are_not_judged(self):
        primary = (
            "Name: Unix\nAuth-Type: Primary\nAuth:\n\t[success=end default=ignore]\tpam_unix.so nullok\n"
        )
        self.assertTrue(pam.pam_profile_held(primary, {}))
        self.assertTrue(pam.pam_profile_held("", {}))


# authselect's sssd profile, its stacks' lines as it ships them (1.2.6), shortened.
SSSD = {
    "password-auth": (
        "auth        required                                     pam_env.so\n"
        "auth        sufficient                                   pam_unix.so nullok\n"
        "auth        [default=1 ignore=ignore success=ok]         pam_localuser.so\n"
        "account     required                                     pam_unix.so\n"
        "account     sufficient                                   pam_localuser.so"
        '                                       {exclude if "with-files-access-provider"}\n'
        "account     [default=bad success=ok user_unknown=ignore] pam_sss.so\n"
        "-session    optional                                     pam_systemd.so\n"
        "session     required                                     pam_unix.so\n"
    ),
}
PROFILE = """Name: Report each session (roles/break_glass)
Default: no
Priority: 0
Session-Interactive-Only: yes
Session-Type: Additional
Session:
\toptional\tpam_exec.so quiet type=open_session /bin/sh -c [exec /x]
"""
TAKES = ["session pam_systemd.so", "account pam_localuser.so"]


class Authselect(unittest.TestCase):
    """custom/deepops is the base's files with each change behind a feature; tried
    against authselect itself in the pam_profile scenario (molecule)."""

    def test_every_feature_off_is_the_base(self):
        composed = pam.authselect_profile(SSSD, {"deepops-x": PROFILE}, TAKES)["password-auth"]
        strip = lambda text: re.sub(r' \{(include|exclude) if "(with-deepops-x|without-[^"]+)"\}', "", text)  # noqa: E731
        lines = [line for line in strip(composed).splitlines() if "pam_exec" not in line]
        self.assertEqual("\n".join(lines) + "\n", SSSD["password-auth"])

    def test_each_change_is_behind_its_feature(self):
        composed = pam.authselect_profile(SSSD, {"deepops-x": PROFILE}, TAKES)["password-auth"].splitlines()
        self.assertTrue(composed[-1].startswith("session     optional"))
        self.assertTrue(composed[-1].endswith('{include if "with-deepops-x"}'), "last in its stack")
        self.assertIn('pam_systemd.so {exclude if "without-session-pam_systemd"}', composed[6])
        self.assertIn('{exclude if "without-account-pam_localuser"}', composed[4])
        self.assertNotIn("without", composed[2], "only the account stack's pam_localuser line")

    def test_the_features_it_names(self):
        composed = pam.authselect_profile(SSSD, {"deepops-x": PROFILE}, TAKES)
        named = pam.authselect_deepops_features(composed, ["deepops-x"], TAKES + ["auth pam_faildelay.so"])
        self.assertEqual(
            named, ["with-deepops-x", "without-session-pam_systemd", "without-account-pam_localuser"]
        )
        self.assertEqual(pam.authselect_feature("systemd", "session /usr/lib64/security/pam_systemd.so"),
                         "without-session-pam_systemd")  # fmt: skip

    def test_what_it_refuses(self):
        with self.assertRaisesRegex(ValueError, "only Additional"):
            pam.authselect_profile(SSSD, {"p": "Session-Type: Primary\nSession:\n\trequired\tpam_x.so\n"})
        with self.assertRaisesRegex(ValueError, "<stack> <module>"):
            pam.authselect_profile(SSSD, {}, ["pam_systemd.so"])
        with self.assertRaisesRegex(ValueError, "no password stack"):
            pam.authselect_profile(
                SSSD, {"p": "Password-Type: Additional\nPassword:\n\trequired\tpam_x.so\n"}
            )


# authselect's minimal profile (1.2.6), the base of a node that reads no directory: no
# pam_localuser account line.
MINIMAL = {
    "password-auth": (
        "auth        required                                     pam_env.so\n"
        "auth        sufficient                                   pam_unix.so nullok\n"
        "account     required                                     pam_unix.so\n"
        "-session    optional                                     pam_systemd.so\n"
        "session     required                                     pam_unix.so\n"
    ),
}


class BaseSwitch(unittest.TestCase):
    """roles/sssd_client turns Debian's sss profile on through roles/pam_profile; on the
    RHEL family that is authselect's sssd profile as custom/deepops's base. A node whose
    pam_slurm_adopt wants pam_localuser's account line out had it out already on the
    minimal base (no such line); the sssd base has the line, and it must stay out, or
    every local user's SSH login would skip pam_slurm_adopt until the Slurm play ran."""

    def takes(self, base):
        return pam.authselect_deepops_features(pam.authselect_profile(base, {}, TAKES), [], TAKES)

    def test_a_line_the_old_base_lacked_stays_out_on_the_new(self):
        carried = [f for f in self.takes(SSSD) if f not in self.takes(MINIMAL)]
        self.assertEqual(carried, ["without-account-pam_localuser"])
        self.assertEqual(self.takes(MINIMAL), ["without-session-pam_systemd"])

    def test_no_base_before_carries_nothing(self):
        self.assertEqual(self.takes({}), [])

    def test_sss_is_the_sssd_base(self):
        variables = yaml.safe_load((ROOT / "roles/pam_profile/vars/main.yml").read_text())
        self.assertEqual(variables["_pam_profile_authselect_bases"], {"sss": "sssd"})


class Role(unittest.TestCase):
    def run_role(self, record, file_line, enabled, profile=None):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(d)])
        (d / "record").write_text(record)
        (d / "common-session").write_text(file_line + "\n")
        (d / "configs").mkdir()
        if profile:
            (d / "configs/systemd").write_text(profile)
        bin_dir = d / "bin"
        bin_dir.mkdir()
        for name, body in (("debconf-show", FAKE_SHOW), ("pam-auth-update", FAKE_UPDATE)):
            (bin_dir / name).write_text(body)
            (bin_dir / name).chmod(0o755)
        (d / "play.yml").write_text(PLAY.format(enabled=str(enabled).lower(), dir=d))
        env = unrecorded.env(
            PATH=f"{bin_dir}:{os.environ['PATH']}", FAKE_DIR=str(d), ANSIBLE_CONFIG=str(ROOT / "ansible.cfg"),
            ANSIBLE_LOCALHOST_WARNING="false", ANSIBLE_INVENTORY_UNPARSED_WARNING="false",
        )  # fmt: skip
        done = subprocess.run(
            [str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,", "-c", "local",
             "-e", f"ansible_python_interpreter={sys.executable}", str(d / "play.yml")],
            env=env, cwd=ROOT, capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        calls = (d / "calls").read_text().split("\n") if (d / "calls").exists() else []
        return [c for c in calls if c], (d / "record").read_text()

    def test_off_in_the_file_but_on_in_the_record_is_recorded_off(self):
        calls, record = self.run_role("  libpam-runtime/profiles: unix, systemd\n", "# pam_systemd.so", False)
        self.assertEqual(calls, ["--force --disable systemd"])
        self.assertNotIn("systemd", pam.pam_profiles_recorded(record))

    def test_off_in_both_is_left_alone(self):
        calls, _ = self.run_role("  libpam-runtime/profiles: unix\n", "session required pam_unix.so", False)
        self.assertEqual(calls, [])

    def test_on_in_the_file_is_turned_off(self):
        calls, _ = self.run_role(
            "  libpam-runtime/profiles: unix, systemd\n", "session optional pam_systemd.so", False
        )
        self.assertEqual(calls, ["--force --disable systemd"])

    def test_on_wanted_and_on_in_both_is_left_alone(self):
        calls, _ = self.run_role(
            "  libpam-runtime/profiles: unix, systemd\n", "session optional pam_systemd.so", True
        )
        self.assertEqual(calls, [])

    def test_a_profile_changed_since_it_was_written_is_written_again(self):
        """2026-12-26: an option added to a profile would never have reached a host that
        had the profile on: the module was there and the record said on."""
        profile = "Name: x\nDefault: yes\nSession-Type: Additional\nSession:\n\toptional\tpam_systemd.so{}\n"
        on = "  libpam-runtime/profiles: unix, systemd\n"
        for option, expected in (("", []), (" debug", ["--force --enable systemd"])):
            with self.subTest(option=option):
                calls, _ = self.run_role(
                    on, "session\toptional\tpam_systemd.so ", True, profile.format(option)
                )
                self.assertEqual(calls, expected)


if __name__ == "__main__":
    unittest.main()
