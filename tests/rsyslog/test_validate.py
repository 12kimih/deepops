"""roles/rsyslog_defaults' rsyslog_validate: a drop-in is checked as rsyslogd will read
it, inside the whole configuration. 2026-12-02: the client's forward file, checked
alone, failed on imfile's "no working directory", which rsyslog.conf sets
($WorkDirectory); every host's rsyslog-client run stopped there.

The command runs as Ansible runs a `validate:` (shlex-split, %s the candidate, the
destination after it), its /etc paths moved to a scratch root and rsyslogd a copy of the
host's binary (outside its AppArmor profile, which reads only /etc/rsyslog*). Skipped
where rsyslogd is not installed."""

import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
VALIDATE = yaml.safe_load((ROOT / "roles/rsyslog_defaults/defaults/main.yml").read_text())["rsyslog_validate"]
RSYSLOGD = shutil.which("rsyslogd") or "/usr/sbin/rsyslogd"

# The host's rsyslog.conf, moved to the scratch root: its globals, then the drop-ins.
MAIN = """global(workDirectory="{root}/spool")
$IncludeConfig {root}/rsyslog.d/*.conf
"""
FORWARD = """action(type="omfwd" Target="127.0.0.1" Port="514" Protocol="tcp")
module(load="imfile")
ruleset(name="files") { stop }
input(type="imfile" File="/var/log/x.log" Tag="x" Ruleset="files")
"""


@unittest.skipUnless(Path(RSYSLOGD).exists(), "rsyslogd is not installed")
class Validate(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / "rsyslog.d").mkdir()
        (self.tmp / "spool").mkdir()
        (self.tmp / "rsyslog.conf").write_text(MAIN.format(root=self.tmp))
        self.rsyslogd = self.tmp / "rsyslogd"
        shutil.copy(RSYSLOGD, self.rsyslogd)

    def check(self, text, dest="/etc/rsyslog.d/99-forward-syslog.conf"):
        candidate = self.tmp / "candidate"
        candidate.write_text(text)
        command = (VALIDATE.replace("/etc/rsyslog.d", str(self.tmp / "rsyslog.d"))
                   .replace("/etc/rsyslog.conf", str(self.tmp / "rsyslog.conf"))
                   .replace("rsyslogd -N1", f"{self.rsyslogd} -N1")
                   .replace("%s", str(candidate)))  # fmt: skip
        dest = dest.replace("/etc/rsyslog.d", str(self.tmp / "rsyslog.d"))
        return subprocess.run([*shlex.split(command), dest], capture_output=True, text=True)

    def test_the_main_files_globals_apply(self):
        done = self.check(FORWARD)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("working or state file directory", done.stderr)

    def test_alone_it_failed(self):
        """The old check: the candidate as the only configuration."""
        candidate = self.tmp / "alone.conf"
        candidate.write_text(FORWARD)
        done = subprocess.run([self.rsyslogd, "-N1", "-f", candidate], capture_output=True, text=True)
        self.assertIn("working or state file directory", done.stderr)

    def test_a_broken_file_is_refused_and_nothing_is_left(self):
        done = self.check('action(type="nosuchmodule")\n')
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual([p.name for p in (self.tmp / "rsyslog.d").iterdir()], [], "the scratch copy goes")

    def test_another_drop_in_is_read_with_it(self):
        """A name another drop-in defines is known to the candidate."""
        (self.tmp / "rsyslog.d/10-other.conf").write_text(
            'ruleset(name="other") { action(type="omfile" file="/dev/null") }\n'
        )
        self.assertEqual(self.check("call other\n").returncode, 0)
        self.assertNotEqual(self.check("call missing\n").returncode, 0)


if __name__ == "__main__":
    unittest.main()
