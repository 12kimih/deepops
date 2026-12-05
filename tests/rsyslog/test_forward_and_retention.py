"""roles/rsyslog_client's forward action and roles/rsyslog_server's expiry of the client
logs, as rsyslogd and systemd-tmpfiles read them.

The forward action has a queue of its own: a bare omfwd action over TCP lost or held up
the node's lines while the log server was away (a reboot, a maintenance window). The
rendered file is checked by a copy of the host's rsyslogd (outside its AppArmor profile).

The client logs expire by modification time only: under tmpfiles' default age-by
(abcmABM) a read renews an entry (its access time), and on the log server no day folder
went in the 90 days the role promised (2026-12). Run by the host's systemd-tmpfiles on
a scratch tree. Each part is skipped where its program is not installed."""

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
from ansible_yaml import load, render, role_defaults  # noqa: E402

RSYSLOGD = shutil.which("rsyslogd") or "/usr/sbin/rsyslogd"
TMPFILES = shutil.which("systemd-tmpfiles")
DAY = 86400


def forward_file(**overrides):
    variables = {
        **role_defaults("rsyslog_client"),
        "ansible_managed": "Ansible managed",
        "rsyslog_client_tcp_host": "logs.example.com",
        "rsyslog_client_forward_files": {"slurmd": "/var/log/slurm/slurmd.log"},
        **overrides,
    }
    return render((ROOT / "roles/rsyslog_client/templates/99-forward-syslog.conf").read_text(), variables)


def expiry_line():
    """The tmpfiles rule roles/rsyslog_server writes, rendered from its task."""
    tasks = load("roles/rsyslog_server/tasks/present.yml")
    task = next(t for t in tasks if t.get("name") == "Expire old client logs")
    content = render(task["copy"]["content"], role_defaults("rsyslog_server"))
    return next(line for line in content.splitlines() if line and not line.startswith("#"))


@unittest.skipUnless(Path(RSYSLOGD).exists(), "rsyslogd is not installed")
class ForwardQueue(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / "spool").mkdir()
        self.rsyslogd = self.tmp / "rsyslogd"
        shutil.copy(RSYSLOGD, self.rsyslogd)

    def check(self, text):
        (self.tmp / "forward.conf").write_text(text)
        (self.tmp / "rsyslog.conf").write_text(
            f'global(workDirectory="{self.tmp}/spool")\n$IncludeConfig {self.tmp}/forward.conf\n'
        )
        return subprocess.run(
            [self.rsyslogd, "-N1", "-f", self.tmp / "rsyslog.conf"], capture_output=True, text=True
        )

    def test_rsyslogd_takes_the_rendered_file(self):
        done = self.check(forward_file())
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_a_parameter_rsyslogd_does_not_know_is_refused(self):
        done = self.check(
            forward_file().replace('queue.saveOnShutdown="on"', 'queue.saveOnShutdown="on" queue.nosuch="1"')
        )
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("queue.nosuch", done.stderr)

    def test_the_queue_spills_to_disk_bounded_and_retries_for_ever(self):
        text = forward_file()
        for want in ('queue.filename="deepops_forward"', 'queue.maxDiskSpace="1g"', 'queue.saveOnShutdown="on"',
                     'action.resumeRetryCount="-1"', 'queue.timeoutEnqueue="0"'):  # fmt: skip
            self.assertIn(want, text)


@unittest.skipUnless(TMPFILES, "systemd-tmpfiles is not installed")
class ClientLogExpiry(unittest.TestCase):
    """An old day folder whose file someone read today."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        old = time.time() - 200 * DAY
        self.root = self.tmp / "deepops-hosts"
        for host, day in (("node1", "old"), ("node1", "today"), ("gone", "old")):
            folder = self.root / host / day
            folder.mkdir(parents=True)
            (folder / "syslog.log").write_text("line\n")
        for path in (self.root / "node1/old/syslog.log", self.root / "node1/old",
                     self.root / "gone/old/syslog.log", self.root / "gone/old", self.root / "gone"):  # fmt: skip
            os.utime(path, (time.time(), old))  # read today, last written 200 days ago

    def clean(self, rule):
        conf = self.tmp / "rule.conf"
        conf.write_text(rule.replace("/var/log/deepops-hosts", str(self.root)) + "\n")
        done = subprocess.run([TMPFILES, "--clean", conf], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*"))

    def test_the_roles_rule_ages_by_modification_only(self):
        self.assertRegex(expiry_line(), r"^e /var/log/deepops-hosts - - - mM:\d+d$")

    def test_what_was_last_written_long_ago_goes_though_read_today(self):
        self.assertEqual(self.clean(expiry_line()), ["node1", "node1/today", "node1/today/syslog.log"])

    def test_counting_access_kept_it(self):
        """The trap: access counted (as tmpfiles' default does), a read keeps it all."""
        rule = re.sub(r"mM:", "amAM:", expiry_line())
        self.assertIn("node1/old/syslog.log", self.clean(rule))


if __name__ == "__main__":
    unittest.main()
