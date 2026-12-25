"""roles/break_glass: every session a last-resort account opens is
written to node_exporter's textfile directory by a PAM session hook, which never blocks
a login; BreakGlassLogin (severity info) records it. Run with the rendered command and
PAM's environment, no PAM needed."""

import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import jinja2

ROOT = Path(__file__).resolve().parents[2]
ROLE = ROOT / "roles" / "break_glass"
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load  # noqa: E402
from repo_scan import tracked  # noqa: E402


def render(name, **values):
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(ROLE / "templates"), trim_blocks=True)
    env.filters["quote"] = shlex.quote
    return env.get_template(name).render(ansible_managed="managed", **values)


class Session(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.prom = self.tmp / "prom"
        self.prom.mkdir()
        self.cmd = self.tmp / "break-glass-session"
        self.cmd.write_text(render("break-glass-session.j2", break_glass_users=["user", "spare"], deepops_system_path=os.environ["PATH"],
                                   node_exporter_prom_dir=str(self.prom), sshd_door_keys_dir=str(self.tmp)))  # fmt: skip
        (self.tmp / "user").write_text("ssh-rsa AAAAone kim@laptop\nssh-rsa AAAAtwo lee@desk 2026\n")
        self.cmd.chmod(0o755)

    def run_as(self, user, **pam):
        env = {"PATH": os.environ["PATH"], "PAM_USER": user, "PAM_TYPE": "open_session", **pam}
        return subprocess.run([str(self.cmd)], env=env, capture_output=True, text=True)

    def test_a_last_resort_session_is_written(self):
        done = self.run_as("user", PAM_SERVICE="login", PAM_TTY="tty2")
        self.assertEqual(done.returncode, 0)
        text = (self.prom / "break-glass-user.prom").read_text()
        self.assertRegex(
            text,
            r'break_glass_session_timestamp_seconds\{user="user",service="login",tty="tty2",rhost="",how="",traced="no"\} \d+\n',
        )
        self.assertEqual(
            sorted(p.name for p in self.prom.iterdir()), ["break-glass-user.prom"], "no temporary left"
        )

    def test_a_session_whose_person_is_on_record_is_traced(self):
        """Only someone's own sudo and the host-based hop: a shared password, a key, root's
        or the account's own sudo, or no word from sshd alerts. Each kind in its own file,
        so a traced session never hides one that is not."""
        cases = (
            ({"PAM_SERVICE": "sudo", "PAM_RUSER": "kim"}, "sudo by kim", "yes"),
            ({"PAM_SERVICE": "sshd", "SSH_AUTH_INFO_0": "hostbased ssh-ed25519 AAAA"}, "hostbased", "yes"),
            ({"PAM_SERVICE": "sudo", "PAM_RUSER": "user"}, "sudo by user", "no"),
            ({"PAM_SERVICE": "sudo", "PAM_RUSER": "root"}, "sudo by root", "no"),
            ({"PAM_SERVICE": "sudo"}, "sudo by unknown", "no"),
            ({"PAM_SERVICE": "su", "PAM_RUSER": "kim"}, "", "no"),
            ({"PAM_SERVICE": "sshd", "SSH_AUTH_INFO_0": "password"}, "password", "no"),
            (
                {"PAM_SERVICE": "sshd", "SSH_AUTH_INFO_0": "publickey ssh-rsa AAAAtwo"},
                "key lee@desk 2026",
                "no",
            ),
            ({"PAM_SERVICE": "sshd", "SSH_AUTH_INFO_0": "publickey ssh-rsa AAAAnone"}, "key ", "no"),
            ({"PAM_SERVICE": "sshd"}, "", "no"),
        )
        for pam, how, traced in cases:
            with self.subTest(pam=pam):
                for old in self.prom.iterdir():
                    old.unlink()
                self.assertEqual(self.run_as("user", **pam).returncode, 0)
                [file] = self.prom.iterdir()
                self.assertEqual(file.name, f"break-glass-user{'-traced' if traced == 'yes' else ''}.prom")
                self.assertIn(f'how="{how}",traced="{traced}"}} ', file.read_text())

    def test_anyone_else_writes_nothing(self):
        for user in ("alice", "use", "user2"):
            self.assertEqual(self.run_as(user, PAM_SERVICE="sshd").returncode, 0)
        self.assertEqual(list(self.prom.iterdir()), [])

    def test_roots_cron_session_says_the_hook_runs(self):
        """No login and a hook that no longer runs looked the same: root's hourly cron
        session, through the same PAM line, writes the heartbeat and no session."""
        for service in ("cron", "su"):  # Debian's cron, and the RHEL family's job by su
            (self.prom / "break-glass-hook.prom").unlink(missing_ok=True)
            self.assertEqual(self.run_as("root", PAM_SERVICE=service).returncode, 0)
            self.assertEqual([p.name for p in self.prom.iterdir()], ["break-glass-hook.prom"], service)
            text = (self.prom / "break-glass-hook.prom").read_text()
            self.assertRegex(text, r"(?m)^break_glass_hook_last_success_timestamp_seconds \d+$")
        for user, service in (("root", "sshd"), ("alice", "cron")):
            (self.prom / "break-glass-hook.prom").unlink(missing_ok=True)
            self.run_as(user, PAM_SERVICE=service)
            self.assertEqual(list(self.prom.iterdir()), [], (user, service))

    def test_a_label_cannot_break_the_metric(self):
        self.run_as("spare", PAM_SERVICE="sshd", PAM_RHOST='a"b\\c\nd')
        self.assertIn('rhost="abcd"', (self.prom / "break-glass-spare.prom").read_text())

    def test_a_failed_write_never_blocks_the_login(self):
        self.prom.chmod(0o500)
        try:
            self.assertEqual(self.run_as("user", PAM_SERVICE="sshd").returncode, 0)
        finally:
            self.prom.chmod(0o700)


class Role(unittest.TestCase):
    def test_the_hook_is_optional_and_on_session_open(self):
        profile = render("pam-profile.j2", _break_glass_command="/usr/local/libexec/break-glass-session")
        [line] = [li for li in profile.splitlines() if "pam_exec" in li]
        self.assertTrue(line.strip().startswith("optional"), line)
        self.assertIn("type=open_session", line)
        self.assertIn(
            " seteuid ", line, "su and sudo open a session as the caller, who may not write the metric"
        )
        self.assertIn("|| exit 0", line)

    def test_the_accounts_come_from_the_roster_role(self):
        shared = load("roles/people_defaults/defaults/main.yml")
        self.assertIn("people_with_role('break_glass')", shared["people_break_glass"])
        defaults = load("roles/break_glass/defaults/main.yml")
        self.assertEqual(defaults["break_glass_users"], "{{ people_break_glass }}")

    def test_the_report_goes_with_its_switch_and_the_account_stays(self):
        """break_glass_report_sessions false keeps the accounts (their check stays) and
        takes the session hook away."""
        import jinja2

        defaults = load("roles/break_glass/defaults/main.yml")
        self.assertIs(defaults["break_glass_report_sessions"], True)
        expr = load("roles/break_glass/vars/main.yml")["_break_glass_reporting"]
        env = jinja2.Environment()
        for users, report, want in (([], True, "False"), (["v"], True, "True"), (["v"], False, "False")):
            got = env.from_string(expr.replace("| bool", "")).render(
                break_glass_users=users, break_glass_report_sessions=report
            )
            self.assertEqual(got, want, (users, report))
        tasks = (ROOT / "roles/break_glass/tasks/main.yml").read_text()
        self.assertIn("when: _break_glass_reporting | bool", tasks)
        self.assertIn("when: not _break_glass_reporting | bool", tasks)

    def test_the_last_resort_accounts_are_written_once(self):
        """roles/break_glass, roles/sshd, roles/root_access and roles/ldap_server each wrote
        the roster's role break_glass: one of them changed alone would let one role act on
        accounts the others do not know."""
        readers = {
            "roles/break_glass/defaults/main.yml": "break_glass",
            "roles/sshd/defaults/main.yml": "sshd",
            "roles/ldap_server/tasks/directory.yml": "ldap_server",
        }
        # The one proof, for each that takes another way in away.
        for path in ("roles/root_access/tasks/absent.yml", "playbooks/utilities/retire-local-accounts.yml"):
            self.assertIn("tasks_from: last_resort", (ROOT / path).read_text(), path)
            self.assertNotIn("break-glass-check", (ROOT / path).read_text(), path)
        for path, role in readers.items():
            self.assertIn("people_break_glass", (ROOT / path).read_text(), path)
            meta = (ROOT / "roles" / role / "meta/main.yml").read_text()
            self.assertIn("role: people_defaults", meta, role)
        written = [
            str(path.relative_to(ROOT))
            for path in tracked("roles/*.yml", "roles/*.j2")
            if "people_with_role('break_glass')" in path.read_text()
        ]
        self.assertEqual(written, ["roles/people_defaults/defaults/main.yml"])


if __name__ == "__main__":
    unittest.main()
