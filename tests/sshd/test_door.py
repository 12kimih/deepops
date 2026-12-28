"""roles/sshd's last-resort door (sshd_door_port, roles/network_defaults): the drop-in as
the role renders it, checked by sshd itself (sshd -t, then sshd -T for a connection to
each port), with the package's own sshd_config after it as on a host; the door's keys
tasks run on localhost with the keys directory moved; and the roster's keys."""

import getpass
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import bounds  # noqa: E402
import in_tree  # noqa: E402
import unrecorded  # noqa: E402
from ansible_yaml import render, role_variables  # noqa: E402
from repo_scan import tracked  # noqa: E402
import controller_platform  # noqa: E402

people = in_tree.load("plugins/filter/people.py")
SSHD = shutil.which("sshd") or "/usr/sbin/sshd"
PACKAGE = Path("/usr/share/openssh/sshd_config")
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFakeFakeFakeFakeFakeFakeFakeFakeFakeFakeFake admin@laptop"
ROSTER = {
    "admin": {"uid": 1001, "roles": ["admin"], "ssh_keys": [KEY]},
    "user": {"uid": 1000, "roles": ["admin", "break_glass"]},
    "kim": {"uid": 1002, "roles": [], "ssh_keys": ["ssh-ed25519 AAAAkim kim@x"]},
}


def dropin(**site):
    variables = {**role_variables("sshd"), "ansible_managed": "test", "people": ROSTER, **site}
    template = (ROOT / "roles/sshd/templates/10-deepops.conf.j2").read_text()
    return render(template, variables)


class Roster(unittest.TestCase):
    def test_the_admins_keys_once_each(self):
        self.assertEqual(people.people_ssh_keys(ROSTER, "admin"), [KEY])

    def test_a_key_with_options_or_not_a_key_is_refused(self):
        roster = {"roles": {"admin": {}}, "people": {"a": {"uid": 1001, "ssh_keys": ['from="x" ' + KEY]}}}
        self.assertEqual(
            people.check(roster),
            ["people.a.ssh_keys: a list of OpenSSH public keys, one line each, no options"],
        )
        roster["people"]["a"]["ssh_keys"] = [KEY]
        self.assertEqual(people.check(roster), [])


class Defaults(unittest.TestCase):
    def lines(self, **site):
        return [line for line in dropin(**site).splitlines() if line.startswith("PerSourceMaxStartups")]

    def test_one_address_holds_ten_unauthenticated_connections_at_most(self):
        self.assertEqual(self.lines(), ["PerSourceMaxStartups 10"])

    def test_the_sites_value_wins_and_zero_writes_none(self):
        self.assertEqual(
            self.lines(sshd_settings={"PerSourceMaxStartups": "none"}), ["PerSourceMaxStartups none"]
        )
        self.assertEqual(self.lines(sshd_per_source_max_startups=0), [])


@unittest.skipUnless(
    os.access(SSHD, os.X_OK) and PACKAGE.is_file(), "needs OpenSSH's sshd and its package config"
)
class Rendered(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.dir / "hostkey")],
                       check=True, timeout=bounds.CHILD)  # fmt: skip

    def tearDown(self):
        self._tmp.cleanup()

    def config(self, text):
        (self.dir / "10-deepops.conf").write_text(text)
        main = [line for line in PACKAGE.read_text().splitlines() if not line.startswith("Include ")]
        (self.dir / "sshd_config").write_text(
            f"Include {self.dir}/10-deepops.conf\n" + "\n".join(main) + "\n"
        )
        return str(self.dir / "sshd_config")

    def sshd(self, config, *args):
        return subprocess.run([SSHD, "-f", config, "-h", str(self.dir / "hostkey"), *args],
                              capture_output=True, text=True, timeout=bounds.CHILD)  # fmt: skip

    def effective(self, config, port, user="user"):
        done = self.sshd(
            config, "-T", "-C", f"user={user},host=h,addr=192.0.2.1,laddr=192.0.2.2,lport={port}"
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        out = {}
        for line in done.stdout.splitlines():
            key, _, value = line.partition(" ")
            out.setdefault(key, []).append(value)
        return out

    def test_the_door_takes_keys_only_from_root_and_lets_in_the_last_resort_accounts_alone(self):
        config = self.config(dropin(sshd_ports=[22], sshd_door_port=2222))
        done = self.sshd(config, "-t")
        self.assertEqual(done.returncode, 0, done.stderr)
        door = self.effective(config, 2222)
        self.assertEqual(door["port"], ["22", "2222"])
        self.assertEqual(door["allowusers"], ["user"])
        self.assertEqual(door["authenticationmethods"], ["publickey"])
        self.assertEqual(door["passwordauthentication"], ["no"])
        self.assertEqual(door["kbdinteractiveauthentication"], ["no"])
        self.assertEqual(door["authorizedkeysfile"], ["/etc/ssh/door_keys/%u"])
        main = self.effective(config, 22)
        self.assertNotIn("allowusers", main, "the main port lets in whom it did")
        self.assertEqual(main["authorizedkeysfile"], ["/etc/ssh/door_keys/%u"], "the same keys on every port")
        other = self.effective(config, 22, user="kim")
        self.assertEqual(other["authorizedkeysfile"], [".ssh/authorized_keys .ssh/authorized_keys2"])

    def test_a_host_without_the_door_has_the_same_keys_and_keeps_its_ways_in(self):
        """The head node: its ports are everyone's, and the last-resort account has the
        administrators' keys there too."""
        config = self.config(dropin(sshd_ports=[22, 2222], sshd_settings={"PasswordAuthentication": True},
                                    sshd_hostbased_group="all"))  # fmt: skip
        for port in (22, 2222):
            main = self.effective(config, port)
            self.assertEqual(main["authorizedkeysfile"], ["/etc/ssh/door_keys/%u"])
            self.assertEqual(
                (main["passwordauthentication"], main["hostbasedauthentication"]), (["yes"], ["yes"])
            )
            self.assertNotIn("allowusers", main)
            self.assertEqual(
                self.effective(config, port, user="kim")["authorizedkeysfile"],
                [".ssh/authorized_keys .ssh/authorized_keys2"],
            )

    def test_a_roster_without_such_an_account_or_key_changes_nothing(self):
        for roster in ({"kim": ROSTER["kim"]}, {"user": ROSTER["user"]}):
            self.assertNotIn("Match", dropin(sshd_ports=[22], people=roster))

    def test_the_door_with_a_password_takes_either_from_the_same_accounts(self):
        config = self.config(
            dropin(sshd_ports=[22], sshd_door_port=2222, sshd_door_methods=["publickey", "password"])
        )
        door = self.effective(config, 2222)
        self.assertEqual(door["authenticationmethods"], ["publickey password"])
        self.assertEqual((door["passwordauthentication"], door["allowusers"]), (["yes"], ["user"]))
        self.assertEqual(door["kbdinteractiveauthentication"], ["no"])

    def test_with_the_door_every_reader_gives_sshd_the_port(self):
        """A bare sshd -T prints nothing beside a Match LocalPort block: the role stopped
        between the files and the socket on the first host with a door."""
        config = self.config(dropin(sshd_ports=[22], sshd_door_port=2222))
        self.assertNotEqual(self.sshd(config, "-T").returncode, 0, "why each reader gives -C")
        argv = render("{{ sshd_effective_argv }}", {**role_variables("sshd"), "sshd_ports": [22]})
        done = self.sshd(config, *argv[1:])
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("port 2222", done.stdout.splitlines())
        bare = re.compile(r"sshd['\"]?,? ['\"]?-T['\"]?(?!['\",]* *['\"]?-C)")
        for path in tracked("roles", "playbooks", "scripts"):
            for line in path.read_text(errors="replace").splitlines():
                if "argv" in line or re.match(r"\s*(t )?sshd -T", line):
                    self.assertIsNone(bare.search(line), f"{path}: {line.strip()}")

    def test_no_door_no_block_and_one_port(self):
        text = dropin(sshd_ports=[22], sshd_door_port=0)
        self.assertNotIn("Match LocalPort", text)
        config = self.config(text)
        self.assertEqual(self.sshd(config, "-t").returncode, 0)
        self.assertEqual(self.effective(config, 22)["port"], ["22"])


@controller_platform.ported("sshd")
class KeysTasks(unittest.TestCase):
    """tasks/door.yml on localhost, under --check (root owns the files on a host): door or
    not, the directory and one file per account are written, a key file of an account no
    longer let in goes, and a roster without an administrator's key takes it all away."""

    PLAY = textwrap.dedent("""\
        - hosts: localhost
          gather_facts: false
          tasks:
            - ansible.builtin.include_role:
                name: sshd
                tasks_from: door
        """)

    def run_door(self, keys_dir, port, check=True, roster=ROSTER, **env):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "play.yml").write_text(self.PLAY)
            argv = [str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,", "-c", "local",
                    str(Path(d) / "play.yml"), "-e", f"sshd_door_keys_dir={keys_dir}", "-e", f"sshd_door_port={port}",
                    "-e", '{"people": ' + json.dumps(roster) + "}"] + (["--check"] if check else [])  # fmt: skip
            return subprocess.run(argv, cwd=ROOT, env=unrecorded.env(ANSIBLE_STDOUT_CALLBACK="default", **env),
                                  capture_output=True, text=True, timeout=unrecorded.TIMEOUT)  # fmt: skip

    def test_declared_writes_off_removes_and_a_stale_account_goes(self):
        with tempfile.TemporaryDirectory() as d:
            keys = Path(d) / "door_keys"
            for port in (2222, 0):
                done = self.run_door(keys, port)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn("changed: [localhost] => (item=user)", done.stdout)
            keys.mkdir()
            (keys / "someone-gone").write_text(KEY + "\n")
            done = self.run_door(keys, 2222)
            self.assertIn(f"(item={keys}/someone-gone)", done.stdout)
            off = self.run_door(keys, 0, check=False, roster={"user": ROSTER["user"]})
            self.assertEqual(off.returncode, 0, off.stdout + off.stderr)
            self.assertFalse(keys.exists(), "no administrator's key: no file")

    def test_a_run_does_not_take_away_the_key_it_came_in_with(self):
        """2026-12-28: a new host was set up as its last-resort account with a key the roster
        did not have, and the run after the one that wrote these files could not sign in."""
        other = "ssh-rsa AAAAB3NzaC1yc2EAAAAother deployer@head"
        me = getpass.getuser()
        roster = {**ROSTER, me: {"uid": 1000, "roles": ["admin", "break_glass"]}}
        for name, has, door, taken in (
            ("its home's key is not the roster's", [other], False, True),
            ("nor is the one written before", [other], True, True),
            ("one of them is, the other may be the run's", [other, KEY], True, True),
            ("all of them are", [KEY.replace("admin@laptop", "under another name")], False, False),
            ("it has none: it came in with a password", [], False, False),
        ):
            with self.subTest(name), tempfile.TemporaryDirectory() as d:
                file = Path(d) / "door_keys" / me if door else Path(d) / ".ssh/authorized_keys"
                file.parent.mkdir()
                file.write_text("".join(key + "\n" for key in has))
                done = self.run_door(Path(d) / "door_keys", 0, roster=roster, HOME=d)
                self.assertEqual(
                    "the next connection would be refused" in " ".join(done.stdout.split()),
                    taken,
                    done.stdout,
                )
                self.assertEqual(done.returncode != 0, taken, done.stdout + done.stderr)

    def test_a_door_without_a_key_or_on_a_main_port_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            done = self.run_door(Path(d) / "k", 22)
            self.assertNotEqual(done.returncode, 0)
            self.assertIn("needs a port of its own", done.stdout)


if __name__ == "__main__":
    unittest.main()
