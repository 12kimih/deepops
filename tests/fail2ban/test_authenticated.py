"""roles/fail2ban: a login sshd refuses after its credentials were accepted is no failure.

OpenSSH logs a refusal by PAM's account stage (a limit, pam_slurm_adopt, nologin) as
"Failed password" before "Access denied ... by PAM account configuration" (auth2.c
userauth_finish), and the sshd filter counts that line as a wrong password: one person's
client reconnecting in a loop past roles/ssh_rate's limit banned their address for good
(2026-12-15). The account stage marks the sshd process first (the role's PAM profile runs
fail2ban-authenticated mark), and the sshd jail's ignorecommand lets a failure of a
marked process go, once.

Proven here: the mark and its use (the process, the time, used up), the jail's
ignorecommand as fail2ban reads it from the role's drop-in, and as fail2ban's own code
fills its tags and runs it. The real sshd, PAM and fail2ban together are
tests/fail2ban/test_pam.py (a container)."""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
from ansible_yaml import render, role_variables  # noqa: E402

ROLE = ROOT / "roles/fail2ban"
PACKAGED = Path("/etc/fail2ban")
CLIENT = shutil.which("fail2ban-client")
# fail2ban's own Python, which runs the jail's commands.
SYSTEM_PYTHON = "/usr/bin/python3"


def has_fail2ban_code():
    if not Path(SYSTEM_PYTHON).is_file():
        return False
    probe = subprocess.run([SYSTEM_PYTHON, "-I", "-c", "import fail2ban.server.action"],
                           capture_output=True, timeout=bounds.CHILD)  # fmt: skip
    return probe.returncode == 0


class Mark(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.marks = self.dir / "marks"
        self.script = self.dir / "fail2ban-authenticated"
        variables = {**role_variables("fail2ban"), "ansible_managed": "test",
                     "_fail2ban_authenticated_dir": str(self.marks)}  # fmt: skip
        self.script.write_text(render((ROLE / "templates/fail2ban-authenticated.j2").read_text(), variables))
        self.script.chmod(0o755)

    def run_script(self, *args, service="sshd"):
        env = {**os.environ, "PAM_SERVICE": service}
        return subprocess.run([str(self.script), *args], env=env, capture_output=True, text=True,
                              timeout=bounds.CHILD).returncode  # fmt: skip

    def excused(self, pid, when):
        return self.run_script("excused", f"host sshd[{pid}]: ", f"{when:.6f}")

    def test_sshds_process_is_marked_and_its_failure_excused_once(self):
        # This process runs the script, as sshd's runs pam_exec's child.
        self.assertEqual(self.run_script("mark"), 0)
        self.assertTrue((self.marks / str(os.getpid())).is_file())
        self.assertEqual(self.excused(os.getpid(), time.time()), 0)
        self.assertEqual(self.excused(os.getpid(), time.time()), 1, "a mark excuses one failure")
        self.assertFalse((self.marks / str(os.getpid())).exists())

    def test_another_service_is_never_marked(self):
        self.assertEqual(self.run_script("mark", service="su"), 0)
        self.assertFalse(self.marks.exists())

    def test_only_a_failure_just_after_the_mark_is_excused(self):
        self.assertEqual(self.run_script("mark"), 0)
        mark = self.marks / str(os.getpid())
        now = time.time()
        os.utime(mark, (now - 30, now - 30))
        self.assertEqual(self.excused(os.getpid(), now), 1, "a mark of an earlier login")
        os.utime(mark, (now + 5, now + 5))
        self.assertEqual(self.excused(os.getpid(), now), 1, "a failure before the mark")
        os.utime(mark, (now, now))
        self.assertEqual(self.excused(os.getpid() + 1, now), 1, "another process")
        self.assertEqual(self.excused(os.getpid(), now), 0)

    def test_old_marks_go_at_the_next_mark(self):
        self.marks.mkdir()
        old = self.marks / "1"
        old.touch()
        os.utime(old, (time.time() - 3600, time.time() - 3600))
        self.assertEqual(self.run_script("mark"), 0)
        self.assertFalse(old.exists())

    def test_what_is_no_connection_or_time_counts(self):
        self.assertEqual(self.run_script("mark"), 0)
        for args in (["excused", "host sshd: ", str(time.time())], ["excused", f"host sshd[{os.getpid()}]: ", ""],
                     ["excused", f"host sshd[{os.getpid()}]: ", "soon"], ["excused"]):  # fmt: skip
            self.assertEqual(self.run_script(*args), 1, args)
        self.assertEqual(self.run_script(), 2)

    def test_a_mark_that_cannot_be_made_still_succeeds(self):
        self.marks.write_text("not a directory")
        self.assertEqual(self.run_script("mark"), 0)

    @unittest.skipUnless(CLIENT and (PACKAGED / "jail.conf").is_file() and has_fail2ban_code(),
                         "fail2ban is not installed here")  # fmt: skip
    def test_the_jails_ignorecommand_as_fail2ban_reads_fills_and_runs_it(self):
        conf = self.dir / "fail2ban"
        shutil.copytree(PACKAGED, conf, ignore=shutil.ignore_patterns("*.local"))
        variables = {**role_variables("network_defaults"), **role_variables("fail2ban"), "ansible_managed": "test",
                     "fail2ban_ignoreip": ["198.51.100.0/24"], "fail2ban_web_log": "",
                     "_fail2ban_authenticated": str(self.script)}  # fmt: skip
        (conf / "jail.d/deepops.local").write_text(
            render((ROLE / "templates/deepops.local.j2").read_text(), variables)
        )
        dump = subprocess.run([CLIENT, "-c", str(conf), "--dp"], capture_output=True, text=True, check=True,
                              timeout=bounds.CHILD).stdout  # fmt: skip
        commands = re.findall(r"\['set', 'sshd', 'ignorecommand', '((?:[^'\\]|\\.)*)'\]", dump)
        self.assertEqual(len(commands), 1, dump)
        command = commands[0]
        self.assertEqual(command, f'{self.script} excused "<F-MLFID>" <time>')
        self.assertEqual(self.run_script("mark"), 0)
        # As filter.py _inIgnoreIPList: its tags filled by CommandAction.replaceDynamicTags
        # (a value with a bracket becomes a shell variable), run with success codes 0 and 1,
        # and the failure let go when the code is 0.
        runner = """import sys
from fail2ban.server.action import CommandAction
command, mlfid, when = sys.argv[1:]
cmd = CommandAction.replaceDynamicTags(command, {"time": float(when), "F-*": {"mlfid": mlfid}})
ok, code = CommandAction.executeCmd(cmd, success_codes=(0, 1))
print("ignored" if ok and code == 0 else "counted")
"""

        def fail2ban_says(pid):
            out = subprocess.run([SYSTEM_PYTHON, "-I", "-c", runner, command, f"master sshd[{pid}]: ", f"{time.time():.6f}"],
                                 capture_output=True, text=True, check=True, cwd=self.dir, timeout=bounds.CHILD)  # fmt: skip
            return out.stdout.strip()

        # The runner is this process's child, the script its grandchild: the mark is
        # this process's, as the script made it above.
        self.assertEqual(fail2ban_says(os.getpid()), "ignored")
        self.assertEqual(fail2ban_says(os.getpid()), "counted", "used up")
        self.assertEqual(fail2ban_says(os.getpid() + 1), "counted")


if __name__ == "__main__":
    unittest.main()
