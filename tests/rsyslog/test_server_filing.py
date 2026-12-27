"""roles/rsyslog_server files each remote line under the host it came from, never the
host name the line claims, and bounds what one host's file of one day may hold.

The listener filed lines under the message's HOSTNAME, which any sender writes: a login
user or a job could add lines to any host's logs and make a directory per name. The
rendered listener runs here in a copy of the host's rsyslogd (outside its AppArmor
profile), as this user, on a loopback port, writing under a temporary directory; a
sender claiming another host's name is filed under its own. Skipped where rsyslogd is
not installed."""

import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import render, role_defaults  # noqa: E402

RSYSLOGD = shutil.which("rsyslogd") or "/usr/sbin/rsyslogd"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(Path(RSYSLOGD).exists(), "rsyslogd is not installed")
class Filing(unittest.TestCase):
    def start(self, **overrides):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / "spool").mkdir()
        self.port = free_port()
        values = {
            **role_defaults("rsyslog_server"),
            "ansible_managed": "Ansible managed",
            "rsyslog_allowed_senders": [],
            "rsyslog_server_senders": 10,
            "rsyslog_server_tcp_port": self.port,
            "rsyslog_log_file_path": str(self.tmp / "hosts"),
            "rsyslog_server_calls_dir": str(self.tmp / "calls"),
            **overrides,
        }
        listen = render((ROOT / "roles/rsyslog_server/templates/01-deepops-listen.conf").read_text(), values)
        # Loopback only, for the test.
        listen = listen.replace(f'port="{self.port}"', f'port="{self.port}" address="127.0.0.1"')
        (self.tmp / "listen.conf").write_text(listen)
        (self.tmp / "rsyslog.conf").write_text(
            f'global(workDirectory="{self.tmp}/spool")\n$IncludeConfig {self.tmp}/listen.conf\n'
        )
        rsyslogd = self.tmp / "rsyslogd"
        shutil.copy(RSYSLOGD, rsyslogd)
        check = subprocess.run(
            [rsyslogd, "-N1", "-f", self.tmp / "rsyslog.conf"], capture_output=True, text=True
        )
        self.assertEqual(check.returncode, 0, check.stderr)
        log = open(self.tmp / "rsyslogd.log", "w")
        self.addCleanup(log.close)
        proc = subprocess.Popen(
            [rsyslogd, "-n", "-f", self.tmp / "rsyslog.conf", "-i", self.tmp / "pid"],
            stdout=log, stderr=subprocess.STDOUT,
        )  # fmt: skip
        self.addCleanup(proc.wait)
        self.addCleanup(proc.terminate)
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=1).close()
                break
            except OSError:
                time.sleep(0.1)

    def send(self, lines):
        with socket.create_connection(("127.0.0.1", self.port)) as s:
            for line in lines:
                s.sendall(f"<13>Dec  6 10:00:00 {line}\n".encode())
        time.sleep(1.5)  # omfile writes behind

    def files(self):
        root = self.tmp / "hosts"
        return {str(p.relative_to(root)).split("/")[0]: p for p in root.rglob("syslog.log")}

    def test_a_line_goes_under_its_peer_not_the_name_it_claims(self):
        self.start()
        self.send(["node9 kernel: a line naming another host"])
        files = self.files()
        self.assertNotIn("node9", files)
        (peer,) = files
        self.assertEqual(peer, socket.gethostbyaddr("127.0.0.1")[0].split(".")[0])
        self.assertIn("node9 kernel: a line naming another host", next(iter(files.values())).read_text())

    def test_one_hosts_day_file_stops_growing_past_its_bound(self):
        self.start(rsyslog_server_file_max_size="2k")
        self.send([f"node9 flood: line {i} " + "x" * 80 for i in range(200)])
        (path,) = self.files().values()
        self.assertLess(path.stat().st_size, 8192, "bounded, give or take rsyslog's write buffer")

    def test_every_host_of_a_large_cluster_keeps_its_connection(self):
        """imtcp takes 200 sessions unless told otherwise, and from 8.2604 on drops the next."""
        self.start(rsyslog_server_senders=60)
        links = []
        self.addCleanup(lambda: [s.close() for s in links])
        for i in range(230):
            links.append(socket.create_connection(("127.0.0.1", self.port)))
            links[-1].sendall(f"<13>Dec  6 10:00:00 node{i} app: line of {i}\n".encode())
        deadline, said = time.monotonic() + 20, ""
        while time.monotonic() < deadline and said.count("app: line of") < 230:
            time.sleep(0.5)
            said = "".join(p.read_text() for p in self.files().values())
        self.assertEqual(said.count("app: line of"), 230)


if __name__ == "__main__":
    unittest.main()
