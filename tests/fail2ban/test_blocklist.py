"""roles/fail2ban's declared ban list (fail2ban_blocklist_file) and the servers never
banned (known_servers), run through the installed fail2ban itself: a server of its own on a
copy of the packaged configuration, the ban action writing to a file.

A log whose lines have no date is read by fail2ban from its end on a host without its
database (1.0.2, found 2026-12-13: not one address banned), so each line has its day; and a
changed list is read again from its start, its first line being new."""

import ast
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
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
import bounds  # noqa: E402
import in_tree  # noqa: E402
from ansible_yaml import render, role_variables  # noqa: E402
from cluster_tools import bans  # noqa: E402

declared = in_tree.load("plugins/filter/fail2ban.py")
ROLE = ROOT / "roles/fail2ban"
PACKAGED = Path("/etc/fail2ban")
CLIENT, SERVER = shutil.which("fail2ban-client"), shutil.which("fail2ban-server")
SERVERS = {
    "lab-a": {"a-cluster": {"login": "198.51.100.1", "gpu1": ["198.51.100.2", "2001:db8::2"]}},
    "lab-b": {"b-cluster": {"hub": "198.51.100.3"}},
}
LIST = """\
# by hand
2025-03-04 192.0.2.9 login vnc
2024-01-02 192.0.2.7   login sshd

2026-12-13 2001:db8::5
"""


class Declarations(unittest.TestCase):
    def test_each_address_of_the_servers_has_its_label(self):
        self.assertEqual(
            [(s["address"], s["label"]) for s in declared.server_labels(SERVERS)],
            [("198.51.100.1", "lab-a/a-cluster/login"), ("198.51.100.2", "lab-a/a-cluster/gpu1"),
             ("2001:db8::2", "lab-a/a-cluster/gpu1"), ("198.51.100.3", "lab-b/b-cluster/hub")],
        )  # fmt: skip
        self.assertEqual(declared.server_labels({}), [])
        for bad in ({"a": {"b": {"c": "192.0.2.0/24"}}}, {"a": {"b": {"c d": "192.0.2.1"}}},
                    {"a": {"b": {"c": "192.0.2.1", "d": "192.0.2.1"}}}):  # fmt: skip
            with self.subTest(servers=bad), self.assertRaises(ValueError):
                declared.server_labels(bad)

    def test_the_list_is_oldest_first_and_every_wrong_line_is_named(self):
        self.assertEqual(
            declared.blocklist(LIST),
            ["2024-01-02 192.0.2.7 login sshd", "2025-03-04 192.0.2.9 login vnc", "2026-12-13 2001:db8::5"],
        )
        wrong = "192.0.2.1\n2026-13-01 192.0.2.2\n2026-01-01 192.0.2.0/24\n2026-01-01 198.51.100.1\n"
        wrong += "2026-01-01 192.0.2.3\n2026-01-01 192.0.2.3\n"
        with self.assertRaises(ValueError) as caught:
            declared.blocklist(wrong, ["198.51.100.0/24"])
        said = str(caught.exception)
        self.assertEqual(re.findall(r"line (\d):", said), ["1", "2", "3", "4", "6"])

    def test_a_ban_the_declarations_rule_out_is_lifted(self):
        banned = "[{'sshd': ['192.0.2.1', '198.51.100.3']}, {'web': []}, {'blocklist': ['192.0.2.7', '192.0.2.8']}]"
        self.assertEqual(
            declared.bans_ruled_out(banned, ["198.51.100.3"], ["2024-01-02 192.0.2.7 login"]),
            [
                {"jail": "sshd", "addresses": ["198.51.100.3"]},
                {"jail": "blocklist", "addresses": ["192.0.2.8"]},
            ],
        )
        self.assertEqual(declared.bans_ruled_out("", [], []), [])

    def test_a_banned_network_is_read_too(self):
        # `fail2ban-client set JAIL banip 198.51.100.0/24`, by hand, failed every later deploy.
        banned = "[{'sshd': ['192.0.2.0/24', '198.51.100.0/24', '2001:db8::/32']}]"
        self.assertEqual(
            declared.bans_ruled_out(banned, ["198.51.100.3", "2001:db9::1"], []),
            [{"jail": "sshd", "addresses": ["198.51.100.0/24"]}],
        )

    def test_the_jails_name_is_one(self):
        self.assertEqual(declared.BLOCKLIST, bans.BLOCKLIST)
        self.assertIn(f"[{bans.BLOCKLIST}]", (ROLE / "templates/deepops.local.j2").read_text())


@unittest.skipUnless(
    CLIENT and SERVER and (PACKAGED / "jail.conf").is_file(), "fail2ban is not installed here"
)
class Jail(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.conf, self.list = self.dir / "fail2ban", self.dir / "list"
        shutil.copytree(PACKAGED, self.conf, ignore=shutil.ignore_patterns("*.local", "defaults-debian.conf"))
        shutil.copy(ROLE / "files/deepops-blocklist.conf", self.conf / "filter.d")
        (self.conf / "action.d/note.conf").write_text("[Definition]\nactionban = true\nactionunban = true\n")
        source = self.dir / "declared"
        source.write_text(LIST)
        self.variables = {
            **role_variables("network_defaults"),
            **role_variables("fail2ban"),
            "ansible_managed": "test",
            "known_servers": SERVERS,
            "fail2ban_ignoreip": ["203.0.113.0/24"],
            "fail2ban_settings": {
                "bantime": "10m",
                "bantime.increment": True,
                "findtime": "1h",
                "maxretry": 4,
            },
            "fail2ban_web_log": "",
            "fail2ban_blocklist_file": str(source),
            "fail2ban_blocklist": str(self.list),
        }
        self.drop_in = render((ROLE / "templates/deepops.local.j2").read_text(), self.variables)
        # sshd's jail reads the journal and nothing here bans for real.
        ours = self.drop_in.replace("[sshd]\nenabled = true", "[sshd]\nenabled = false")
        (self.conf / "jail.d/deepops.local").write_text(
            re.sub(r"(?m)^banaction = .*$", "action = note", ours)
        )

    def write(self, *entries):
        entries = declared.blocklist("\n".join(entries))
        self.list.write_text(render((ROLE / "templates/blocklist.j2").read_text(),
                                    {"fail2ban_blocklist_entries": entries, "ansible_managed": "test"}))  # fmt: skip

    def client(self, *words):
        done = subprocess.run([CLIENT, "-c", str(self.conf), "-s", str(self.dir / "s"), *words],
                              capture_output=True, text=True, timeout=bounds.CHILD)  # fmt: skip
        return done.stdout.strip()

    def start(self, database):
        (self.conf / "fail2ban.local").write_text(
            f"[Definition]\ndbfile = {self.dir / database}\nlogtarget = {self.dir / 'log'}\n"
        )
        subprocess.run([SERVER, "-b", "-c", str(self.conf), "-s", str(self.dir / "s"), "-p", str(self.dir / "pid")],
                       capture_output=True, timeout=bounds.CHILD, check=True)  # fmt: skip
        self.addCleanup(self.client, "stop")

    def stop(self):
        self.client("stop")
        self.until(lambda: not (self.dir / "pid").exists())

    def until(self, true, seconds=30):
        end = time.monotonic() + seconds
        while not true():
            if time.monotonic() > end:
                self.fail((self.dir / "log").read_text()[-2000:] if (self.dir / "log").exists() else "no log")
            time.sleep(0.1)

    def banned(self):
        said = self.client("get", "blocklist", "banned")
        return set(ast.literal_eval(said)) if said.startswith("[") else set()

    def test_the_list_holds_through_a_start_a_change_and_an_empty_database(self):
        many = [f"2025-05-05 192.0.2.{i} many" for i in range(10, 60)]
        want = {"192.0.2.7", "2001:db8::5", *(m.split()[1] for m in many)}
        # 203.0.113.9 and 198.51.100.3 are exempt: refused by the role's filter, and by the
        # jail where a list got them past it.
        self.write(
            "2024-01-02 192.0.2.7",
            "2024-01-03 203.0.113.9",
            "2024-01-03 198.51.100.3",
            *many,
            "2026-12-13 2001:db8::5",
        )
        self.start("db")
        self.until(lambda: self.banned() == want)
        self.assertEqual(self.client("get", "blocklist", "bantime"), "-1")
        self.assertIn("192.0.2.7 \t2024-01-02", self.client("get", "blocklist", "banip", "--with-time"))
        self.client("unban", "192.0.2.20")
        self.stop()
        self.start("db")
        self.until(lambda: self.banned() == want - {"192.0.2.20"})
        self.write("2024-01-02 192.0.2.7", "2024-06-01 192.0.2.99 new", *many, "2026-12-13 2001:db8::5")
        self.until(lambda: self.banned() == want | {"192.0.2.99"})
        self.stop()
        self.start("empty")
        self.until(lambda: self.banned() == want | {"192.0.2.99"})

    def test_the_drop_in_names_whose_each_exempt_address_is(self):
        self.assertIn("# 198.51.100.2 lab-a/a-cluster/gpu1\n", self.drop_in)
        self.assertIn("\nignoreip = 127.0.0.1/8 ::1 203.0.113.0/24 198.51.100.1 198.51.100.2 2001:db8::2 198.51.100.3\n",
                      self.drop_in)  # fmt: skip
        off = render((ROLE / "templates/deepops.local.j2").read_text(),
                     {**self.variables, "fail2ban_blocklist_file": "", "known_servers": {}})  # fmt: skip
        self.assertNotIn("blocklist", off)
        self.assertIn("\n[DEFAULT]\nignoreip = 127.0.0.1/8 ::1 203.0.113.0/24\n", off)


if __name__ == "__main__":
    unittest.main()
