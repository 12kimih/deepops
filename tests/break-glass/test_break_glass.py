"""roles/break_glass (owner 2026-12-02): every session a last-resort account opens is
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
        self.cmd.write_text(render("break-glass-session.j2", break_glass_users=["user", "spare"],
                                   node_exporter_prom_dir=str(self.prom)))  # fmt: skip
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
            r'break_glass_session_timestamp_seconds\{user="user",service="login",tty="tty2",rhost=""\} \d+\n',
        )
        self.assertEqual(
            sorted(p.name for p in self.prom.iterdir()), ["break-glass-user.prom"], "no temporary left"
        )

    def test_anyone_else_writes_nothing(self):
        for user in ("alice", "use", "user2"):
            self.assertEqual(self.run_as(user, PAM_SERVICE="sshd").returncode, 0)
        self.assertEqual(list(self.prom.iterdir()), [])

    def test_roots_cron_session_says_the_hook_runs(self):
        """No login and a hook that no longer runs looked the same: root's hourly cron
        session, through the same PAM line, writes the heartbeat and no session."""
        self.assertEqual(self.run_as("root", PAM_SERVICE="cron").returncode, 0)
        self.assertEqual([p.name for p in self.prom.iterdir()], ["break-glass-hook.prom"])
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
        self.assertIn("|| exit 0", line)

    def test_the_accounts_come_from_the_roster_role(self):
        defaults = load("roles/break_glass/defaults/main.yml")
        self.assertIn("people_with_role('break_glass')", defaults["break_glass_users"])


if __name__ == "__main__":
    unittest.main()
