"""plugins/callback/become_check.py: a sudo password given with -K is tried once, on one
host, before any other host tries it.

Real ansible-playbook runs against stand-ins: an ssh that runs the command here, and a
sudo that keeps, per host, what it was asked and each password it was sent.
"""

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

BIN = Path(sys.executable).parent
PLUGIN = ROOT / "plugins" / "callback" / "become_check.py"
RIGHT, WRONG = "right-Passw0rd", "wrong-Passw0rd"

SSH = """#!/usr/bin/env python3
import os, sys
if len(sys.argv) < 5:  # ansible asking whether this ssh knows ControlPersist
    sys.exit(0)
host, command = sys.argv[-2:]
if os.path.exists(f"{os.environ['FAKE']}/{host}.down"):
    print(f"ssh: connect to host {host} port 22: No route to host", file=sys.stderr)
    sys.exit(255)
os.environ["FAKE_HOST"] = host
os.execvp("sh", ["sh", "-c", command])
"""

# As sudo does: -n never asks, a cached login counts unless -k, NOPASSWD asks nobody.
SUDO = f"""#!/usr/bin/env python3
import os, sys
base = f"{{os.environ['FAKE']}}/{{os.environ.get('FAKE_HOST', 'controller')}}"
def note(line):
    with open(base + ".log", "a") as f:
        f.write(line + "\\n")
args, prompt, flags = sys.argv[1:], "", ""
while args and args[0].startswith("-"):
    flag = args.pop(0)
    if flag == "-p":
        prompt = args.pop(0)
    elif flag == "-u":
        args.pop(0)
    else:
        flags += flag[1:]
free = os.path.exists(base + ".nopasswd") or (os.path.exists(base + ".cached") and "k" not in flags)
if not free and "n" in flags:
    note("asked")
    sys.exit("sudo: a password is required")
if not free:
    while True:
        sys.stderr.write(prompt)
        sys.stderr.flush()
        given = sys.stdin.buffer.raw.readline().decode().rstrip("\\n")
        if not given:
            sys.exit("sudo: no password was provided")
        note("password " + ("right" if given == {RIGHT!r} else "wrong"))
        if given == {RIGHT!r}:
            break
        sys.stderr.write("Sorry, try again.\\n")
if os.path.exists(base + ".notsudoer"):
    sys.exit("user is not in the sudoers file.")
note("ran")
os.execvp(args[0], args)
"""

PLAY = """
- hosts: {hosts}
  gather_facts: false
  become: {become}
  connection: {connection}
  tasks:
    - ansible.builtin.raw: "true"
      tags: [some]
"""


class BecomeCheck(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.dir)])
        (self.dir / "callbacks").mkdir()
        (self.dir / "callbacks" / "become_check.py").symlink_to(PLUGIN)
        for name, text in (("ssh", SSH), ("sudo", SUDO)):
            (self.dir / name).write_text(text)
            (self.dir / name).chmod(0o755)
        self.fake = self.dir / "hosts"
        self.fake.mkdir()
        self.env = {
            **unrecorded.env(),
            "HOME": str(self.dir),
            "FAKE": str(self.fake),
            "ANSIBLE_CONFIG": str(ROOT / "ansible.cfg"),
            "ANSIBLE_CALLBACK_PLUGINS": str(self.dir / "callbacks"),
            "ANSIBLE_SSH_EXECUTABLE": str(self.dir / "ssh"),
            "PATH": f"{self.dir}:{os.environ['PATH']}",
        }
        self.inventory = self.dir / "inventory"
        self.inventory.write_text("n1\nn2\nn3\n")

    def state(self, host, what):
        (self.fake / f"{host}.{what}").touch()

    def run_play(self, password, *args, plays=None, binary="ansible-playbook"):
        """A run given PASSWORD for sudo, or none."""
        command = [str(BIN / binary), "-i", str(self.inventory), *args]
        if binary == "ansible-playbook":
            play = self.dir / "play.yml"
            play.write_text("".join(plays or [self.play()]))
            command.append(str(play))
        if password is not None:  # as -K, read from standard input instead of a terminal
            command += ["--become-password-file", "-"]
        run = subprocess.run(
            command,
            env=self.env,
            input=password or "",
            capture_output=True,
            text=True,
            timeout=unrecorded.TIMEOUT,
        )
        self.assertNotIn(password or "Passw0rd", run.stdout + run.stderr)
        self.said = re.sub(r"\s+", " ", run.stdout + run.stderr)[-3000:]
        return run

    @staticmethod
    def play(hosts="all", become="true", connection="ssh"):
        return PLAY.format(hosts=hosts, become=become, connection=connection)

    def log(self, host):
        path = self.fake / f"{host}.log"
        return path.read_text().splitlines() if path.exists() else []

    def passwords(self):
        return [
            line for host in ("n1", "n2", "n3", "controller") for line in self.log(host) if "password" in line
        ]

    def test_a_wrong_password_is_tried_once_on_one_host_and_stops_the_run(self):
        for args in ((), ("--check",), ("-vvvvv",), ("--tags", "some")):
            with self.subTest(args=args):
                for old in self.fake.iterdir():
                    old.unlink()
                run = self.run_play(WRONG, *args)
                self.assertEqual(run.returncode, 4, self.said)
                self.assertIn(
                    "n1 refused the sudo password: it was mistyped, or the account is locked", self.said
                )
                self.assertEqual(self.passwords(), ["password wrong"])
                self.assertEqual((self.log("n2"), self.log("n3")), ([], []))
                self.assertNotIn("TASK [", run.stdout)

    def test_a_right_password_is_tried_once_more_than_the_run_does(self):
        run = self.run_play(RIGHT, plays=[self.play(), self.play()])
        self.assertEqual(run.returncode, 0, self.said)
        self.assertEqual(self.log("n1"), ["asked", "password right", "ran"] + ["password right", "ran"] * 2)
        self.assertEqual(self.log("n2"), ["password right", "ran"] * 2)
        self.assertNotIn("become_check", run.stdout + run.stderr)

    def test_a_cached_login_does_not_make_a_wrong_password_pass(self):
        self.state("n1", "cached")
        self.assertEqual(self.run_play(WRONG).returncode, 4, self.said)
        self.assertEqual(self.passwords(), ["password wrong"])

    def test_a_cached_login_does_not_count_where_the_inventory_sets_the_flags(self):
        self.state("n1", "cached")
        self.inventory.write_text(
            "[all]\nn1\nn2\n[all:vars]\nansible_become_flags='-H -S'\nansible_become=true\n"
        )
        self.assertEqual(self.run_play(WRONG, plays=[self.play(become="true")]).returncode, 4, self.said)
        self.assertEqual(self.passwords(), ["password wrong"])

    def test_hosts_that_want_no_password_or_are_down_leave_the_answer_to_another(self):
        self.state("n1", "nopasswd")
        self.state("n2", "down")
        self.assertEqual(self.run_play(WRONG).returncode, 4, self.said)
        self.assertIn("n3 refused the sudo password", self.said)
        self.assertEqual(self.passwords(), ["password wrong"])

    def test_a_fleet_that_wants_no_password_runs(self):
        for host in ("n1", "n2", "n3"):
            self.state(host, "nopasswd")
        self.assertEqual(self.run_play(WRONG, plays=[self.play(), self.play()]).returncode, 0, self.said)
        self.assertEqual(self.passwords(), [])
        self.assertEqual(self.log("n1"), ["ran"] * 3)  # asked once in the run, whatever its plays

    def test_a_failure_that_is_not_a_refused_password_is_left_to_the_run(self):
        self.state("n1", "notsudoer")
        run = self.run_play(RIGHT)
        self.assertNotIn("refused the sudo password", self.said)
        self.assertIn("TASK [", run.stdout)
        self.assertEqual(self.log("n2"), ["password right", "ran"])

    def test_the_controller_and_plays_that_do_not_become_are_never_asked(self):
        run = self.run_play(
            WRONG,
            plays=[self.play("localhost", "false", "local"), self.play(become="false")],
        )
        self.assertEqual(run.returncode, 0, self.said)
        self.assertEqual(list(self.fake.iterdir()), [])
        run = self.run_play(WRONG, plays=[self.play("localhost", "false", "local"), self.play()])
        self.assertEqual(run.returncode, 4, self.said)
        self.assertEqual(self.log("controller"), [])

    def test_a_host_with_a_password_of_its_own_is_not_sent_the_typed_one_first(self):
        self.inventory.write_text(f"n1 ansible_become_password={RIGHT}\nn2\nn3\n")
        self.assertEqual(self.run_play(WRONG).returncode, 4, self.said)
        self.assertEqual((self.log("n1"), self.log("n2")), ([], ["asked", "password wrong"]))

    def test_an_ad_hoc_command_is_proven_too(self):
        run = self.run_play(WRONG, "all", "-b", "-m", "raw", "-a", "true", binary="ansible")
        self.assertEqual(run.returncode, 4, self.said)
        self.assertEqual(self.passwords(), ["password wrong"])

    def test_no_password_a_listing_and_a_syntax_check_ask_nobody(self):
        for host in ("n1", "n2", "n3"):
            self.state(host, "nopasswd")
        self.assertEqual(self.run_play(None).returncode, 0, self.said)
        self.assertEqual(self.log("n1"), ["ran"])
        for option in ("--list-hosts", "--syntax-check"):
            self.assertEqual(self.run_play(None, option).returncode, 0, self.said)
        self.assertEqual(self.log("n1"), ["ran"])


if __name__ == "__main__":
    unittest.main()
