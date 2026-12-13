"""roles/fail2ban: bans in nftables on every platform, stopped without PCRE.

The role's drop-in sets banaction nftables over whatever the distribution's jail.d set
(EPEL's fail2ban-firewalld bans through firewalld's rich rules, one per port of the jail;
EPEL's jail.conf keeps iptables, which fail2ban-server does not install), and its
action.d/nftables.local takes fail2ban 1.1.1's two lines that find a set's rule and an
empty table at a jail's stop with sed -E and grep -E: the packages' grep -P is refused
execmem by SELinux (gh-4137). Read from the installed fail2ban itself (fail2ban-client
--dp on a copy of the packaged configuration); skipped where it is not installed.

LISTING is written in the form of `nft -a list chain inet f2b-table f2b-chain` for the
rules action.d/nftables.conf adds (one per address family, each "# handle N" last), not
captured from nft: the stop must find the rule's handle in it, as the package's grep did."""

import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
from ansible_yaml import render, role_variables  # noqa: E402

ROLE = ROOT / "roles/fail2ban"
LOCAL = ROLE / "files/nftables.local"
PACKAGED = Path("/etc/fail2ban")
CLIENT = shutil.which("fail2ban-client")
# EPEL's fail2ban-firewalld, as fail2ban.spec writes it (a host where it was installed by hand).
FIREWALLD_DEFAULTS = """\
[DEFAULT]
banaction = firewallcmd-rich-rules
banaction_allports = firewallcmd-rich-rules
"""
LISTING = """\
table inet f2b-table {
	chain f2b-chain { # handle 1
		type filter hook input priority filter - 1; policy accept;
		meta l4proto { tcp } ip saddr @addr-set-sshd reject # handle 3
		meta l4proto { tcp } ip6 saddr @addr6-set-sshd reject # handle 5
	}
}
"""


def option(name):
    """An option of files/nftables.local's [Definition], its continuation lines joined."""
    text = LOCAL.read_text()
    found = re.search(rf"^{re.escape(name)} = (.*(?:\n[ \t]+.*)*)", text, re.MULTILINE)
    return found.group(1) if found else None


class LocalFile(unittest.TestCase):
    def test_no_pcre_grep(self):
        definition = LOCAL.read_text().split("[Definition]", 1)[1]
        self.assertNotRegex(definition, r"grep\s+-\w*P")

    def test_the_stop_finds_each_sets_rule(self):
        command = option("_nft_get_handle_id")
        for addr_set, handle in (("addr-set-sshd", "handle 3"), ("addr6-set-sshd", "handle 5")):
            # fail2ban runs the action's lines in a shell, the tag replaced.
            done = subprocess.run(["sh", "-c", command.replace("<addr_set>", addr_set)], input=LISTING,
                                  capture_output=True, text=True, check=True, timeout=bounds.CHILD)  # fmt: skip
            self.assertEqual(done.stdout.strip(), handle)

    def test_the_stop_keeps_a_table_with_sets(self):
        test = option("_nft_shutdown_table").split(";", 1)[0].split("|", 1)[1]
        with_set = LISTING.replace("\tchain", "\tset addr-set-sshd {\n\t\ttype ipv4_addr\n\t}\n\tchain", 1)
        for listing, has_set in ((LISTING, False), (with_set, True)):
            done = subprocess.run(["sh", "-c", test], input=listing, capture_output=True, text=True,
                                  timeout=bounds.CHILD)  # fmt: skip
            self.assertEqual(done.returncode == 0, has_set)


def drop_in():
    variables = {
        **role_variables("fail2ban"),
        "ansible_managed": "test",
        "fail2ban_ignoreip": ["198.51.100.0/24"],
        "fail2ban_settings": {"bantime": -1, "findtime": "3d", "maxretry": 5},
        "fail2ban_web_log": "",
    }
    return render((ROLE / "templates/deepops.local.j2").read_text(), variables)


@unittest.skipUnless(
    CLIENT and (PACKAGED / "action.d/nftables.conf").is_file(), "fail2ban is not installed here"
)
class Installed(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.conf = self.dir / "fail2ban"
        shutil.copytree(PACKAGED, self.conf, ignore=shutil.ignore_patterns("*.local"))
        (self.conf / "jail.d/00-firewalld.conf").write_text(FIREWALLD_DEFAULTS)
        (self.conf / "jail.d/deepops.local").write_text(drop_in())
        shutil.copy(LOCAL, self.conf / "action.d/nftables.local")

    def dump(self):
        return subprocess.run([CLIENT, "-c", str(self.conf), "--dp"], capture_output=True, text=True, check=True,
                              timeout=bounds.CHILD).stdout  # fmt: skip

    def test_sshd_bans_from_the_whole_host_in_nftables(self):
        dump = self.dump()
        self.assertIn("['set', 'sshd', 'addaction', 'nftables']", dump)
        self.assertIn("['type', 'custom']", dump, "no match: every protocol, not TCP alone")
        self.assertNotIn("firewallcmd", dump)

    def test_the_packages_pcre_grep_is_replaced(self):
        packaged = (PACKAGED / "action.d/nftables.conf").read_text()
        dump = self.dump()
        self.assertNotRegex(dump, r"grep\s+-\w*P")
        if re.search(r"grep\s+-\w*P", packaged):
            self.assertIn("sed -nE", dump)


if __name__ == "__main__":
    unittest.main()
