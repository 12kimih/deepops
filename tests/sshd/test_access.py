"""roles/sshd's who and where: sshd_admins_only (every account but root, the
administrators' group and the last-resort accounts refused, told why first) and
sshd_match (Match blocks after the role's own). The drop-in as the role renders it, then
sshd itself (sshd -t, and sshd -T for a connection from a given user and address)."""

import getpass
import grp
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import bounds  # noqa: E402
import role_tasks  # noqa: E402
from ansible_yaml import render, role_variables  # noqa: E402
from repo_scan import tracked  # noqa: E402

SSHD = shutil.which("sshd") or "/usr/sbin/sshd"
ROSTER = {
    "deployer": {"uid": 1001, "roles": ["admin", "deployer"]},
    "vendor": {"uid": 1000, "roles": ["admin", "break_glass"]},
    "kim": {"uid": 1002, "roles": []},
}
TRUSTED = "192.0.2.10,192.0.2.11"
HEAD = {
    "sshd_ports": [22, 2222],
    "sshd_settings": {"PermitRootLogin": False, "ListenAddress": ["192.0.2.1:2222", "127.0.0.1:22"]},
    "sshd_admins_only": True,
    "sshd_match": [{"match": f"Address {TRUSTED}", "settings": {"PermitRootLogin": True}}],
    "deepops_admin_group": "wheel",
}


def variables(**site):
    facts = {"os_family": "RedHat"}
    return {
        **role_variables("sshd"),
        "ansible_managed": "test",
        "ansible_facts": facts,
        "people": ROSTER,
        "cluster_bot_access_logins": [],
        **site,
    }


def dropin(**site):
    return render((ROOT / "roles/sshd/templates/10-deepops.conf.j2").read_text(), variables(**site))


def value(name, **site):
    return render("{{ %s | to_json }}" % name, variables(**site))


class Penalties(unittest.TestCase):
    """From OpenSSH 9.8 sshd refuses an address whose failed logins add up; the cluster's
    own sources are exempt where the host's sshd knows the setting, and only there (an
    older one refuses the whole configuration for it)."""

    KNOWS = {"stdout_lines": ["port 22", "persourcepenalties crash:90 authfail:5 noauth:1"]}
    NETWORKS = ["192.0.2.10/24", "2001:db8::/32"]

    def lines(self, **site):
        text = dropin(cluster_networks=self.NETWORKS, **site)
        return [line for line in text.splitlines() if line.startswith("PerSourcePenalt")]

    def test_the_clusters_sources_are_exempt_where_sshd_knows_it(self):
        exempt = ["PerSourcePenaltyExemptList 127.0.0.0/8,::1,192.0.2.0/24,2001:db8::/32"]
        self.assertEqual(self.lines(sshd_before=self.KNOWS), exempt)
        self.assertEqual(self.lines(sshd_before={"stdout_lines": ["port 22"]}), [])
        self.assertEqual(self.lines(), [], "a preview before sshd is installed")

    def test_the_site_decides(self):
        self.assertEqual(self.lines(sshd_before=self.KNOWS, sshd_penalty_exempt_sources=[]), [])
        own = {"PerSourcePenaltyExemptList": "198.51.100.7"}
        self.assertEqual(
            self.lines(sshd_before=self.KNOWS, sshd_settings=own), ["PerSourcePenaltyExemptList 198.51.100.7"]
        )


class AddressesAtBoot(unittest.TestCase):
    """sshd skips a ListenAddress its host does not have yet: a site naming one has sshd
    wait for the network (2026-12-16: a rebooted server took logins on its loopback alone)."""

    def named(self, *addresses):
        settings = {"ListenAddress": list(addresses)} if addresses else {}
        return json.loads(value("sshd_named_addresses", sshd_settings=settings))

    def test_only_an_address_of_the_hosts_own_is_waited_for(self):
        self.assertEqual(self.named(), [])
        self.assertEqual(self.named("0.0.0.0", "0.0.0.0:22", "[::]:22", "::", "127.0.0.1:22", "[::1]:22"), [])
        self.assertEqual(
            self.named("127.0.0.1:22", "192.0.2.1:2222", "[2001:db8::1]:22"),
            ["192.0.2.1:2222", "[2001:db8::1]:22"],
        )

    def test_one_address_need_not_be_a_list(self):
        self.assertEqual(
            json.loads(value("sshd_named_addresses", sshd_settings={"ListenAddress": "192.0.2.1"})),
            ["192.0.2.1"],
        )


class Checks(unittest.TestCase):
    def test_admins_only_refuses_all_but_root_the_group_and_the_last_resort(self):
        text = dropin(**HEAD)
        self.assertIn(
            "Match Group *,!wheel User *,!root,!vendor\n\tBanner /etc/ssh/sshd-admins-only\n\tDenyUsers *\n"
            "\tPubkeyAuthentication no\n\tPasswordAuthentication no\n\tKbdInteractiveAuthentication no\n"
            "\tHostbasedAuthentication no\n\tGSSAPIAuthentication no\n",
            text,
        )
        self.assertIn('"file:/etc/ssh/sshd-admins-only"', value("sshd_items", sshd_package_files={}, **HEAD))

    def test_a_vendors_or_services_logins_are_let_in_by_name(self):
        text = dropin(**HEAD, sshd_admins_only_logins=["svc", "vendor"])
        self.assertIn("Match Group *,!wheel User *,!root,!vendor,!svc\n", text)

    def test_the_cluster_bot_is_let_in_by_the_list_of_its_way_in(self):
        """The bot was refused on its own controller, whose sshd lets administrators in
        alone, after compute nodes had refused it by a list of their own (2026-12-26)."""
        text = dropin(**HEAD, cluster_bot_access_logins=["cluster-bot"])
        self.assertIn("Match Group *,!wheel User *,!root,!vendor,!cluster-bot\n", text)

    def test_every_gate_that_names_who_may_log_in_knows_the_bot(self):
        """A role that lets only listed accounts log in reads the bot's from the one list."""
        gate = re.compile(r"^(?!\s*#).*(DenyUsers \*|pam_listfile\.so .*sense=allow|pam_access\.so)", re.M)
        files = [str(p.relative_to(ROOT)) for p in tracked("roles") if "molecule" not in p.parts]
        text = {p: (ROOT / p).read_text(errors="replace") for p in files}
        roles = {
            p.split("/")[1] for p in files if p.endswith((".yml", ".j2", ".conf")) and gate.search(text[p])
        }
        self.assertGreaterEqual(roles, {"sshd", "slurm"})
        for role in sorted(roles):
            with self.subTest(role=role):
                own = [text[p] for p in files if p.startswith(f"roles/{role}/")]
                self.assertTrue(any("cluster_bot_access_logins" in t for t in own))

    def test_off_writes_no_block(self):
        self.assertNotIn("DenyUsers", dropin())
        self.assertNotIn("sshd-admins-only", value("sshd_items", sshd_package_files={}))

    def test_a_block_is_criteria_and_settings_and_sets_no_reserved_keyword(self):
        self.assertEqual(value("sshd_match_invalid", **HEAD), "[]")
        bad = [{"match": "", "settings": {"X11Forwarding": True}}, {"match": "User x", "settings": {}},
               {"settings": {"X11Forwarding": True}}, "Address 192.0.2.1"]  # fmt: skip
        self.assertEqual(len(__import__("json").loads(value("sshd_match_invalid", sshd_match=bad))), 4)
        reserved = [{"match": "User x", "settings": {"include": "x", "Port": 2, "X11Forwarding": False}}]
        self.assertEqual(value("sshd_match_reserved", sshd_match=reserved), '["include", "port"]')

    def test_blocks_follow_the_roles_own_in_order(self):
        text = dropin(
            sshd_ports=[22], sshd_door_port=2222, **{k: v for k, v in HEAD.items() if k != "sshd_ports"}
        )
        self.assertLess(text.index("Match LocalPort 2222"), text.index(f"Match Address {TRUSTED}"))
        self.assertIn(f"Match Address {TRUSTED}\n\tPermitRootLogin yes\n", text)


class WhoRunsThePlaybooks(unittest.TestCase):
    """sshd_admins_only refuses a host where it would lock out a deployer or the login the
    run came in as: a site whose roster names no deployer (or has none) lost its way in."""

    TASKS = [
        "Read the login this run comes in as",
        "Read the deployers' groups here",
        "Refuse to lock out a deployer",
    ]

    def run_guard(self, deployers=(), **site):
        settings = {
            "sshd_admins_only": True,
            "people_deployers": list(deployers),
            "deepops_admin_group": "no-such-group",
            "sshd_door_users": [],
            "cluster_bot_access_logins": [],
            "sshd_admins_only_logins": [],
            **site,
        }
        let_in = role_variables("sshd")["_sshd_let_in"]
        return role_tasks.run("roles/sshd/tasks/main.yml", self.TASKS, {**settings, "_sshd_let_in": let_in})

    def test_the_runs_own_login_outside_the_group_is_refused(self):
        me = getpass.getuser()
        if me == "root":
            self.skipTest("root is let in")
        code, out = self.run_guard()
        self.assertNotEqual(code, 0, out)
        self.assertIn(f"{me}, who", out)
        group = grp.getgrgid(os.getgid()).gr_name
        self.assertEqual(self.run_guard(deepops_admin_group=group)[0], 0)
        self.assertEqual(self.run_guard(sshd_admins_only_logins=[me])[0], 0)

    def test_a_deployer_let_in_by_name_is_no_fault(self):
        me = getpass.getuser()
        self.assertEqual(self.run_guard(["daemon"], sshd_admins_only_logins=["daemon", me])[0], 0)
        code, out = self.run_guard(["daemon"], sshd_admins_only_logins=[me])
        self.assertNotEqual(code, 0, out)
        self.assertIn("daemon, who", out)


@unittest.skipUnless(os.access(SSHD, os.X_OK), "needs OpenSSH's sshd")
class Rendered(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.dir / "hostkey")],
                       check=True, timeout=bounds.CHILD)  # fmt: skip

    def config(self, text):
        (self.dir / "10-deepops.conf").write_text(text)
        (self.dir / "sshd_config").write_text(f"Include {self.dir}/10-deepops.conf\n")
        return str(self.dir / "sshd_config")

    def sshd(self, config, *args):
        return subprocess.run([SSHD, "-f", config, "-h", str(self.dir / "hostkey"), *args],
                              capture_output=True, text=True, timeout=bounds.CHILD)  # fmt: skip

    def effective(self, config, user, addr, port=22):
        done = self.sshd(config, "-T", "-C", f"user={user},host=h,addr={addr},laddr=127.0.0.1,lport={port}")
        self.assertEqual(done.returncode, 0, done.stderr)
        out = {}
        for line in done.stdout.splitlines():
            key, _, rest = line.partition(" ")
            out.setdefault(key, []).append(rest)
        return out

    def test_root_only_from_the_trusted_addresses_and_the_others_told_and_refused(self):
        config = self.config(dropin(**HEAD))
        self.assertEqual(self.sshd(config, "-t").returncode, 0, self.sshd(config, "-t").stderr)
        trusted = self.effective(config, "root", "192.0.2.11")
        self.assertEqual(trusted["permitrootlogin"], ["yes"])
        self.assertNotIn("denyusers", trusted)
        self.assertEqual(self.effective(config, "root", "192.0.2.12")["permitrootlogin"], ["no"])
        self.assertEqual(self.effective(config, "root", "192.0.2.12")["listenaddress"],
                         ["192.0.2.1:2222", "127.0.0.1:22"])  # fmt: skip
        nobody = self.effective(config, "nobody", "192.0.2.11")  # an account in no admin group
        self.assertEqual((nobody["denyusers"], nobody["banner"]), (["*"], ["/etc/ssh/sshd-admins-only"]))
        ways = ("pubkeyauthentication", "passwordauthentication", "kbdinteractiveauthentication")
        self.assertEqual([nobody[w] for w in ways], [["no"]] * 3, "nothing to authenticate with")
        self.assertEqual(nobody["permitrootlogin"], ["yes"], "the address block still applies")
        for exempt in ({"sshd_door_users": ["nobody"]}, {"sshd_admins_only_logins": ["nobody"]}):
            config = self.config(dropin(**{**HEAD, **exempt}))  # the last resort, or a vendor's, by name
            let_in = self.effective(config, "nobody", "192.0.2.12")
            self.assertEqual((let_in.get("denyusers"), let_in["banner"]), (None, ["none"]))
            self.assertEqual(let_in["pubkeyauthentication"], ["yes"])

    def test_the_door_keeps_its_own_settings_beside_a_sites_block(self):
        config = self.config(dropin(sshd_ports=[22], sshd_door_port=2222,
                                    sshd_match=[{"match": "Address 192.0.2.0/24",
                                                 "settings": {"PasswordAuthentication": True,
                                                              "KbdInteractiveAuthentication": True}}]))  # fmt: skip
        door = self.effective(config, "vendor", "192.0.2.5", port=2222)
        self.assertEqual((door["allowusers"], door["authenticationmethods"]), (["vendor"], ["publickey"]))
        self.assertEqual(
            (door["passwordauthentication"], door["kbdinteractiveauthentication"]), (["no"], ["no"])
        )
        main = self.effective(config, "vendor", "192.0.2.5")
        self.assertEqual(
            (main["passwordauthentication"], main["kbdinteractiveauthentication"]), (["yes"], ["yes"])
        )
        self.assertNotIn("allowusers", main)


if __name__ == "__main__":
    unittest.main()
