"""roles/log_search's feed, run by a copy of the host's rsyslogd (outside its AppArmor
profile) as this user, behind roles/rsyslog_server's own listener, into a stand-in
VictoriaLogs (tests/lib/fake_victorialogs.py): every line reaches the search with its
fields, whatever its sender wrote in it, and one kept waiting by a search that is away is in
its file at once and in the search later. Skipped where rsyslogd or its Elasticsearch
output (rsyslog-elasticsearch) is not installed; roles/log_search/molecule runs it on every
platform."""

import re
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
import fake_victorialogs  # noqa: E402
from ansible_yaml import render, role_variables  # noqa: E402

RSYSLOGD = shutil.which("rsyslogd") or "/usr/sbin/rsyslogd"
OUTPUT = [p for top in ("/usr/lib64", "/usr/lib/x86_64-linux-gnu", "/usr/lib/aarch64-linux-gnu")
          for p in Path(top, "rsyslog").glob("omelasticsearch.so")]  # fmt: skip
PASSWORD = "feed-Pass_1"
FEED = ROOT / "roles/log_search/templates/00-deepops-log-search.conf.j2"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def variables(**more):
    return {**role_variables("rsyslog_server"), **role_variables("log_search"), "ansible_managed": "test",
            "ansible_facts": {"os_family": "Debian"}, "groups": {"all": ["h1"]},
            "log_search_password": PASSWORD, "log_search_forward_files": {},
            "rsyslog_allowed_senders": [], **more}  # fmt: skip


def template(path, values):
    return render((ROOT / "roles" / path).read_text(), values)


@unittest.skipUnless(Path(RSYSLOGD).exists() and OUTPUT, "rsyslogd or rsyslog-elasticsearch is not installed")
class Feed(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.port, self.search = free_port(), free_port()
        for sub in ("spool", "calls"):
            (self.tmp / sub).mkdir()
        self.rsyslogd = self.tmp / "rsyslogd"
        shutil.copy(RSYSLOGD, self.rsyslogd)
        self.start_rsyslog()

    def start_rsyslog(self, **more):
        v = variables(rsyslog_server_tcp_port=self.port, rsyslog_log_file_path=str(self.tmp / "hosts"),
                      rsyslog_server_calls_dir=str(self.tmp / "calls"), log_search_port=self.search, **more)  # fmt: skip
        feed = render(FEED.read_text(), v)
        # Tried again at once, for the test.
        feed = feed.replace('action.resumeInterval="5"', 'action.resumeInterval="1"')
        listen = template("rsyslog_server/templates/01-deepops-listen.conf", v)
        listen = listen.replace(f'port="{self.port}"', f'port="{self.port}" address="127.0.0.1"')
        (self.tmp / "calls/log-search.conf").write_text(render("call {{ _log_search_ruleset }}\n", v))
        main = self.tmp / "rsyslog.conf"
        main.write_text(f'global(workDirectory="{self.tmp}/spool")\n{feed}\n{listen}\n')
        check = subprocess.run([self.rsyslogd, "-N1", "-f", main], capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stderr)
        log = open(self.tmp / "rsyslogd.log", "a")
        self.addCleanup(log.close)
        self.proc = subprocess.Popen([self.rsyslogd, "-n", "-f", main, "-i", self.tmp / "pid"],
                                     stdout=log, stderr=subprocess.STDOUT)  # fmt: skip
        self.addCleanup(self.proc.wait)
        self.addCleanup(self.proc.terminate)
        self.until(self.listening)

    def listening(self):
        try:
            socket.create_connection(("127.0.0.1", self.port), timeout=1).close()
            return True
        except OSError:
            return False

    def until(self, ready, seconds=60):
        end = time.monotonic() + seconds
        while not ready():
            if time.monotonic() > end:
                self.fail((self.tmp / "rsyslogd.log").read_text()[-3000:])
            time.sleep(0.1)

    def send(self, *lines):
        with socket.create_connection(("127.0.0.1", self.port)) as s:
            s.sendall(b"".join(line if isinstance(line, bytes) else line.encode() for line in (
                line + (b"\n" if isinstance(line, bytes) else "\n") for line in lines)))  # fmt: skip

    def filed(self):
        return "".join(p.read_text(errors="replace") for p in (self.tmp / "hosts").rglob("syslog.log"))

    def test_a_line_arrives_with_its_fields(self):
        with fake_victorialogs.Server(PASSWORD, self.search) as logs:
            self.send("<38>2026-12-26T01:02:03.123456+09:00 claimed sshd[42]: Accepted publickey for alice")
            self.until(lambda: logs.lines)
        (line,) = logs.lines
        peer = socket.gethostbyaddr("127.0.0.1")[0].split(".")[0]
        self.assertEqual(line, {
            "_time": "2026-12-26T01:02:03.123456+09:00", "_msg": "Accepted publickey for alice", "host": peer,
            "app_name": "sshd", "proc_id": "42", "level": "info", "facility": "auth",
            "claimed_host": "claimed", "tag": "", "_stream": f'{{host="{peer}",app_name="sshd"}}'})  # fmt: skip

    def test_no_sender_keeps_a_batch_out(self):
        """VictoriaLogs refuses a whole batch for one line it cannot read, so a line written
        to break its form would hide the lines sent with it."""
        odd = ['<38>Dec 26 10:00:00 h a"b}[1]: n1', '<38>Dec 26 10:00:00 h x\\",y="1: n2 "q" \\ back', "n3 no header",
               "<38>Dec 26 10:00:00 h : n4 no tag", b"<38>Dec 26 10:00:00 h x: n5 \xff\xfe\x01 bytes",
               '<38>Dec 26 10:00:00 h {"_time":"x"}: n6', "<38>Dec 26 10:00:00 h x: n7 " + "y" * 7000]  # fmt: skip
        with fake_victorialogs.Server(PASSWORD, self.search) as logs:
            self.send(*odd, "<38>Dec 26 10:00:00 h last: n8")
            self.until(lambda: len(logs.lines) >= 8)
            self.assertEqual(logs.refused, 0)
        words = ("claimed_host", "app_name", "_msg")
        whole = [" ".join(" ".join(line[k] for k in words).split()) for line in logs.lines]
        self.assertEqual({re.search(r"n\d", text)[0] for text in whole}, {f"n{i}" for i in range(1, 9)})
        self.assertIn("n3 no header", " ".join(whole), "no word of a line without a header is missing")

    def sent_while_away(self, count):
        self.send(*(f"<38>Dec 26 10:00:00 h app: away {i}." for i in range(count)))
        self.until(lambda: self.filed().count("away ") == count)

    def test_a_search_away_holds_no_line_back_and_loses_none(self):
        self.sent_while_away(3000)
        with fake_victorialogs.Server(PASSWORD, self.search) as logs:
            self.until(lambda: len({line["_msg"] for line in logs.lines}) == 3000, 120)

    def test_the_queue_outlives_a_restart_but_for_the_batch_in_hand(self):
        """rsyslog gives up the batch it was trying to send (the feed's comment says why)."""
        self.sent_while_away(3000)
        self.proc.terminate()
        self.proc.wait(timeout=60)
        self.assertTrue(list((self.tmp / "spool").glob("deepops_log_search.0*")))
        self.start_rsyslog()
        batch = int(re.search(r'dequeueBatchSize="(\d+)"', FEED.read_text())[1])
        with fake_victorialogs.Server(PASSWORD, self.search) as logs:
            self.until(lambda: len({line["_msg"] for line in logs.lines}) >= 3000 - 2 * batch, 120)

    def test_a_search_that_refuses_holds_no_line_back(self):
        with fake_victorialogs.Server("another", self.search) as logs:
            self.sent_while_away(3000)
            self.until(lambda: logs.refused)
            self.assertEqual(logs.lines, [])


if __name__ == "__main__":
    unittest.main()
