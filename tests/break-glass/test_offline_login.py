"""roles/break_glass files/break-glass-check: the static proof that a last-resort login
needs neither a network filesystem nor the directory server (a head node down takes
/home, the accounts' directory and the NFS-held keys with it). Each check is shown to
pass on a host set up for it and to fail on the way each one breaks."""

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import bounds  # noqa: E402
import in_tree  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CHECK = ROOT / "roles/break_glass/files/break-glass-check"
UTILS = ROOT / "plugins/module_utils"  # where its path_placement is, installed beside it on a host
sys.path.insert(0, str(UTILS))
loader = importlib.machinery.SourceFileLoader("break_glass_check", str(CHECK))
spec = importlib.util.spec_from_loader("break_glass_check", loader)
bg = importlib.util.module_from_spec(spec)
loader.exec_module(bg)
# What the roles pass (--network-fstypes): the one list's, as the filter writes it.
NETWORK = "|".join(in_tree.load("plugins/filter/mounts.py").fstype_patterns("network"))

MOUNTINFO = """\
22 1 8:4 / / rw,relatime shared:1 - ext4 /dev/sda4 rw
23 22 8:2 / /boot rw,relatime shared:2 - ext4 /dev/sda2 rw
90 22 0:50 / /home rw,relatime shared:40 - nfs4 head:/home rw,vers=4.2
91 22 0:51 / /sw rw,relatime shared:41 - nfs4 head:/sw rw,vers=4.2
"""
PASSWD_NFS = "root:x:0:0:root:/root:/bin/bash\nuser:x:1000:1000:user:/home/user:/bin/bash\n"
PASSWD_LOCAL = "root:x:0:0:root:/root:/bin/bash\nuser:x:1000:1000:user:/var/lib/break-glass/user:/bin/bash\n"
SHADOW = "user:$y$j9T$abc$def:20000:0:99999:7:::\n"
GROUP = "sudo:x:27:alice,user\nuser:x:1000:\n"
SUDOERS = "root\tALL=(ALL:ALL) ALL\n%admin ALL=(ALL) ALL\n%sudo\tALL=(ALL:ALL) ALL\n"
NSSWITCH = "passwd: files sss\ngroup: files sss\nshadow: files sss\nhosts: files dns\n"
SSHD = "pubkeyauthentication yes\nauthenticationmethods any\npasswordauthentication yes\nkbdinteractiveauthentication no\nauthorizedkeysfile .ssh/authorized_keys .ssh/authorized_keys2\n"
PAM = {
    "sshd": "@include common-auth\naccount required pam_nologin.so\n@include common-account\n@include common-session\n",
    "sudo": "session required pam_limits.so\n@include common-auth\n@include common-account\n",
    "common-auth": "auth [success=2 default=ignore] pam_unix.so nullok\nauth [success=1 default=ignore] pam_sss.so use_first_pass\nauth requisite pam_deny.so\n",
    "common-account": "account [success=1 new_authtok_reqd=done default=ignore] pam_unix.so\naccount [default=bad success=ok user_unknown=ignore] pam_sss.so\n",
    "common-session": "session optional pam_sss.so\nsession optional pam_systemd.so\n",
}


class Checks(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        for name, text in PAM.items():
            self.write(f"etc/pam.d/{name}", text)
        self.write("etc/update-motd.d/00-header", "#!/bin/sh\n")

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def check(self, passwd=PASSWD_LOCAL, shadow=SHADOW, nsswitch=NSSWITCH, sshd=SSHD, mountinfo=MOUNTINFO, group=GROUP,
              sudoers=SUDOERS):  # fmt: skip
        return bg.check(
            "user", passwd=passwd, shadow=shadow, group=group, sudoers=sudoers, nsswitch=nsswitch, mountinfo=mountinfo,
            network=bg.network_types(NETWORK), sshd=sshd,
            pamdir=str(self.root / "etc/pam.d"), motd_dir=str(self.root / "etc/update-motd.d"), root=str(self.root),
        )  # fmt: skip

    def failing(self, **kw):
        return sorted(name for name, c in self.check(**kw).items() if c["ok"] is not True)

    def test_a_local_account_with_a_local_home_needs_nothing_remote(self):
        self.assertEqual(self.failing(), [])

    def test_a_home_on_nfs_fails_the_home_and_the_keys_read_from_it(self):
        got = self.check(passwd=PASSWD_NFS)
        self.assertFalse(got["home"]["ok"])
        self.assertIn("/home/user on nfs4", got["home"]["detail"])
        self.assertFalse(got["keys"]["ok"], "the client offers keys first: sshd reads them from the home")

    def test_an_account_only_in_the_directory_fails(self):
        self.assertIn("local_account", self.failing(passwd="root:x:0:0:root:/root:/bin/bash\n"))

    def test_a_locked_or_unreadable_password(self):
        self.assertIn("local_password", self.failing(shadow="user:!:20000::::::\n"))
        self.assertIsNone(self.check(shadow=None)["local_password"]["ok"])
        keys_only = SSHD.replace("passwordauthentication yes", "passwordauthentication no")
        self.assertTrue(self.check(shadow=None, sshd=keys_only)["local_password"]["ok"])

    def test_sudo_by_a_local_group_and_password_and_each_way_it_fails(self):
        self.assertTrue(self.check()["sudo"]["ok"])
        self.assertIn(
            "sudo", self.failing(group="sudo:x:27:alice\n"), "a netgroup's rule needs the directory"
        )
        self.assertIn("sudo", self.failing(sudoers="root ALL=(ALL:ALL) ALL\n%sudo ALL=(ALL:ALL) /bin/ls\n"))
        self.assertIsNone(self.check(sudoers=None)["sudo"]["ok"])
        self.write("etc/pam.d/sudo", "auth required pam_sss.so\n")
        self.assertIn("sudo", self.failing())

    def test_the_directory_looked_up_first_fails(self):
        self.assertIn("nss_files", self.failing(nsswitch="passwd: sss files\ngroup: files\nshadow: files\n"))

    def test_keys_kept_on_nfs_or_fetched_by_a_command_fail(self):
        on_nfs = SSHD.replace(".ssh/authorized_keys .ssh/authorized_keys2", "/sw/keys/%u")
        self.assertIn("/sw/keys/user on nfs4", self.check(sshd=on_nfs)["keys"]["detail"])
        local_first = SSHD.replace(
            ".ssh/authorized_keys .ssh/authorized_keys2", "/etc/ssh/authorized_keys/%u"
        )
        self.assertTrue(self.check(sshd=local_first)["keys"]["ok"])
        command = SSHD + "authorizedkeyscommand /usr/bin/sss_ssh_authorizedkeys\n"
        self.assertIn("keys", self.failing(sshd=command))

    def test_a_directory_module_that_can_stop_the_login_fails(self):
        self.write("etc/pam.d/common-auth", "auth required pam_sss.so\nauth required pam_unix.so\n")
        self.assertIn("pam", self.failing())
        self.write("etc/pam.d/common-auth", PAM["common-auth"])
        self.write(
            "etc/pam.d/common-account",
            "account required pam_unix.so\naccount [default=bad success=ok] pam_sss.so\n",
        )
        self.assertIn("does not ignore a user it does not know", self.check()["pam"]["detail"])

    def test_the_rhel_familys_included_stacks_are_read(self):
        """sshd's stacks on the RHEL family include password-auth (authselect's sssd
        profile, its lines as written): pam_sss after pam_unix and ignoring an unknown
        user holds; the same include bringing a stopping one in fails."""
        self.write(
            "etc/pam.d/sshd",
            "#%PAM-1.0\nauth       substack     password-auth\naccount    required     pam_nologin.so\n"
            "account    include      password-auth\n-session   optional     pam_reauthorize.so prepare\n",
        )
        self.write(
            "etc/pam.d/password-auth",
            "auth        required                                     pam_env.so\n"
            "auth        [default=1 ignore=ignore success=ok]         pam_localuser.so\n"
            "auth        sufficient                                   pam_unix.so nullok\n"
            "auth        sufficient                                   pam_sss.so forward_pass\n"
            "auth        required                                     pam_deny.so\n"
            "account     required                                     pam_unix.so\n"
            "account     [default=bad success=ok user_unknown=ignore] pam_sss.so\n"
            "-session    optional                                     pam_systemd.so\n",
        )
        self.assertTrue(self.check()["pam"]["ok"], self.check()["pam"])
        self.write("etc/pam.d/password-auth", "auth required pam_sss.so\nauth sufficient pam_unix.so\n")
        self.assertIn("password-auth: auth required pam_sss.so", self.check()["pam"]["detail"])

    def test_a_motd_script_on_nfs_fails_and_is_never_stat_ed(self):
        os.symlink("/sw/motd/99-news", self.root / "etc/update-motd.d/99-news")
        got = self.check()["motd"]
        self.assertFalse(got["ok"])
        self.assertIn("/sw/motd/99-news on nfs4", got["detail"])

    def test_a_home_or_keys_behind_a_link_are_where_it_leads(self):
        # /home a link to a share: its own place is the root filesystem, the home is not.
        (self.root / "var/lib").mkdir(parents=True)
        os.symlink("../../sw/people", self.root / "var/lib/break-glass")
        got = self.check()
        self.assertEqual(sorted(n for n, c in got.items() if not c["ok"]), ["home", "keys"])
        self.assertIn("/var/lib/break-glass/user -> /sw/people/user on nfs4", got["home"]["detail"])

    def test_a_link_that_stays_on_the_host_is_no_fault(self):
        (self.root / "var/lib").mkdir(parents=True)
        os.symlink("/srv/break-glass", self.root / "var/lib/break-glass")
        self.assertEqual(self.failing(), [])
        os.symlink("break-glass", self.root / "var/lib/loop")
        os.symlink("loop", self.root / "var/lib/round")
        (self.root / "var/lib/break-glass").unlink()
        os.symlink("round", self.root / "var/lib/break-glass")  # a loop of links ends too
        self.check()

    def test_an_account_sshd_lets_in_by_nothing_it_has_is_not_proven(self):
        # Keys only, and no key: it was proven, and root's own keys went on that proof.
        keys_only = SSHD.replace("passwordauthentication yes", "passwordauthentication no")
        self.assertEqual(self.failing(sshd=keys_only), ["way_in"])
        self.assertIn(
            "sshd takes pubkey; the account has no key", self.check(sshd=keys_only)["way_in"]["detail"]
        )
        self.write("var/lib/break-glass/user/.ssh/authorized_keys", "# none yet\n")
        self.assertEqual(self.failing(sshd=keys_only), ["way_in"])
        self.write("var/lib/break-glass/user/.ssh/authorized_keys", "ssh-ed25519 AAAA admin@laptop\n")
        self.assertEqual(self.failing(sshd=keys_only), [])
        self.assertEqual(
            self.failing(shadow="user:!:20000:0:99999:7:::\n", sshd=keys_only),
            ["sudo"],
            "sudo asks the password, sshd does not",
        )
        both = keys_only.replace("methods any", "methods publickey,password")
        self.assertEqual(self.failing(sshd=both), ["way_in"], "each of a list is asked for")

    def test_a_list_of_sshds_that_leaves_the_account_out(self):
        for line, passes in (("allowusers alice", False), ("allowusers alice us*", True), ("denyusers user", False),
                             ("denyusers *", False), ("denyusers *,!user", True), ("allowgroups wheel", False),
                             ("allowgroups wheel sudo", True), ("denygroups sudo", False), ("allowusers user@10.0.0.1", False)):  # fmt: skip
            with self.subTest(line=line):
                got = self.check(sshd=SSHD + line.replace(",", " ") + "\n")["way_in"]
                self.assertEqual(got["ok"], passes, got["detail"])

    def test_an_sshd_that_refuses_its_configuration_proves_nothing(self):
        # No settings read as no password login and no keys: every check of them passed.
        self.assertIn("sshd", self.failing(sshd=""))

    def test_a_home_on_any_fuse_type_or_the_one_lists_types_fails(self):
        for kind in ("fuse.gcsfuse", "fuseblk", "gpfs", "autofs"):
            mountinfo = MOUNTINFO + f"92 22 0:52 / /var/lib/break-glass rw,relatime - {kind} src rw\n"
            got = self.check(mountinfo=mountinfo)["home"]
            self.assertFalse(got["ok"], kind)
            self.assertIn(f"on {kind}", got["detail"])

    def test_the_command_reports_json_and_its_exit(self):
        for name, text in (
            ("etc/passwd", PASSWD_NFS),
            ("etc/nsswitch.conf", NSSWITCH),
            ("proc/self/mountinfo", MOUNTINFO),
        ):
            self.write(name, text)
        sshd = self.write("sshd-T", SSHD)
        done = subprocess.run([sys.executable, str(CHECK), "--network-fstypes", NETWORK, "--root", str(self.root), "--sshd-config", str(sshd), "user"],
                              capture_output=True, text=True, timeout=bounds.CHILD,
                              env={**os.environ, "PYTHONPATH": str(UTILS)})  # fmt: skip
        self.assertEqual(done.returncode, 1, done.stderr)
        out = json.loads(done.stdout)
        self.assertFalse(out["ok"])
        self.assertFalse(out["logins"]["user"]["home"]["ok"])


LISTEN = "port 22\nport 2222\n"
DOOR = (
    "passwordauthentication no\nkbdinteractiveauthentication no\nauthenticationmethods publickey\n"
    "allowusers user\nauthorizedkeysfile /etc/ssh/door_keys/%u\n"
)
NFT = "table inet ingress_policy {\n\tset inbound_tcp {\n\t\telements = { 22, 2222, 8000-8010 }\n\t}\n}\n"
KEYS = "ssh-ed25519 AAAA admin@laptop\n"


class Door(unittest.TestCase):
    def door(self, **kw):
        args = {
            "listening": LISTEN,
            "door_sshd": DOOR,
            "keys_text": KEYS,
            "keys_problems": [],
            "nft": NFT,
            **kw,
        }
        return bg.check_door("user", 2222, **args)

    def failing(self, **kw):
        return sorted(name for name, c in self.door(**kw).items() if c["ok"] is not True)

    def test_a_door_as_built_passes(self):
        self.assertEqual(self.failing(), [])
        self.assertEqual(self.failing(nft=None), [], "a host without the ingress table filters nothing")

    def test_a_door_that_takes_a_password_too(self):
        both = DOOR.replace("passwordauthentication no", "passwordauthentication yes").replace(
            "methods publickey", "methods publickey password"
        )
        self.assertEqual(self.failing(door_sshd=both, methods="publickey password"), [])
        self.assertEqual(self.failing(door_sshd=both), ["door_auth"], "keys only was asked for")
        self.assertEqual(self.failing(methods="publickey password"), ["door_auth"])

    def test_each_way_a_door_fails(self):
        self.assertEqual(self.failing(listening="port 22\n"), ["door_listen"])
        self.assertEqual(
            self.failing(door_sshd=DOOR.replace("passwordauthentication no", "passwordauthentication yes")),
            ["door_auth"],
        )
        self.assertEqual(
            self.failing(door_sshd=DOOR.replace("allowusers user", "allowusers other")), ["door_auth"]
        )
        self.assertEqual(
            self.failing(
                door_sshd=DOOR.replace("authenticationmethods publickey", "authenticationmethods any")
            ),
            ["door_auth"],
        )
        self.assertEqual(self.failing(keys_text="# none\n"), ["door_keys"])
        self.assertEqual(self.failing(keys_problems=["/etc/ssh/door_keys/user is uid 1000's"]), ["door_keys"])
        self.assertEqual(self.failing(nft="elements = { 22 }"), ["door_open"])
        self.assertEqual(self.failing(nft=""), ["door_open"], "an unread ingress table is not open")

    def test_ports_in_an_nft_set(self):
        self.assertEqual(bg.ports_in_set(NFT), {22, 2222, *range(8000, 8011)})

    def test_root_only_walks_up_to_the_root(self):
        import stat as st
        from types import SimpleNamespace

        modes = {"/": 0o755, "/etc": 0o755, "/etc/ssh": 0o775, "/etc/ssh/k": 0o644}
        owners = {"/etc/ssh/k": 1000}

        def lstat(path):
            if path not in modes:
                raise FileNotFoundError(2, "No such file or directory")
            return SimpleNamespace(st_uid=owners.get(path, 0), st_mode=st.S_IFDIR | modes[path])

        got = bg.root_only("/etc/ssh/k", lstat=lstat)
        self.assertEqual(got, ["/etc/ssh/k is uid 1000's", "/etc/ssh is writable by group or others (0o775)"])
        owners.clear()
        modes["/etc/ssh"] = 0o755
        self.assertEqual(bg.root_only("/etc/ssh/k", lstat=lstat), [])


if __name__ == "__main__":
    unittest.main()
