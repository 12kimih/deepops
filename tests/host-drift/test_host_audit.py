"""plugins/module_utils/host_audit.py, the one audit core of the stale_files report and
of the daily drift check (cluster_tools.host_drift): each kind, on a scratch tree."""

import gzip
import os
import re
import shutil
import sys
import tempfile
import subprocess
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402

in_tree.register_module_utils()
ha = sys.modules["ansible.module_utils.host_audit"]


class Audit(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)

    def put(self, rel, text="", mode=0o644):
        path = self.tmp / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(mode)
        return str(path)

    def test_unowned_config_is_listed_and_deepops_files_are_marked(self):
        conf = self.tmp / "profile.d"
        hand = self.put("profile.d/ssh-key.sh", "ssh-keygen\n")
        named = self.put("profile.d/deepops-env.sh", "export X=1\n")
        role = self.put("profile.d/zz-unit.sh", "# roles/nvidia_driver: persistence mode on\n")
        ours = self.put("profile.d/z10-cluster-tools.sh", "# Ansible managed\n")
        owned = self.put("profile.d/bash_completion.sh")
        recorded = self.put("profile.d/recorded.sh")
        self.put("profile.d/claimed/inside.sh")  # a directory: never listed itself
        found = ha.unowned_config([str(conf), str(self.tmp / "missing")], {owned}, ())
        self.assertEqual(
            found, [f"{named} (deepops)", recorded, hand, f"{ours} (deepops)", f"{role} (deepops)"]
        )
        # What a component record claims reaches it as owned (files) or claimed (trees).
        self.assertEqual(
            ha.unowned_config([str(conf)], {owned, recorded}, ()),
            [f"{named} (deepops)", hand, f"{ours} (deepops)", f"{role} (deepops)"],
        )

    def test_a_link_to_a_package_s_file_is_its_maintainer_script_s(self):
        target = self.put("share/landscape/sysinfo.wrapper", "#!/bin/sh\n")
        motd = self.tmp / "motd"
        motd.mkdir()
        (motd / "50-landscape-sysinfo").symlink_to(target)
        (motd / "60-hand").symlink_to(self.put("home/script.sh"))
        found = ha.unowned_config([str(motd)], {ha.package_files.canonical(target)}, ())
        self.assertEqual(found, [str(motd / "60-hand")])

    def test_unit_overrides_leave_out_enable_links_and_snapd_units(self):
        root = self.tmp / "system"
        copy = self.put("system/docker.service", "[Service]\n")
        dropin = self.put("system/docker.service.d/options.conf", "[Service]\n")
        self.put("system/snap-core22.mount", "[Unit]\nX-Snappy=yes\n")
        (root / "multi-user.target.wants").mkdir()
        (root / "multi-user.target.wants" / "docker.service").symlink_to(copy)
        self.put("system/multi-user.target.wants/stray.service")
        (root / "alias.service").symlink_to(copy)
        ours = self.put("system/nvidia-persistenced.service", "# roles/nvidia_driver: persistence on\n")
        self.assertEqual(ha.unit_overrides(set(), str(root)), sorted([copy, dropin]) + [f"{ours} (deepops)"])
        self.assertEqual(ha.unit_overrides({copy}, str(root)), [dropin, f"{ours} (deepops)"])

    def test_prompt_copies_are_listed_and_package_working_copies_are_not(self):
        root = self.tmp / "etc"
        found = [
            self.put("etc/ssh/sshd_config.ucf-dist"),
            self.put("etc/sudoers.dpkg-old"),
            self.put("etc/fstab.bak"),
        ]
        self.put("etc/ssh/sshd_config")
        with mock.patch.object(ha, "PROMPT_COPY_SKIP", (str(root / "xml") + "/",)):
            self.put("etc/xml/catalog.old")
            self.assertEqual(ha.prompt_copies(str(root)), sorted(found))

    def test_a_copy_that_holds_nothing_the_host_lacks_is_told_by_evidence(self):
        live = self.put("etc/ssh/sshd_config", "Port 22\n")
        same = self.put("etc/ssh/sshd_config.ucf-dist", "Port 22\n")
        self.assertEqual(ha.superseded_copy(same, {}), f"equals {live}")
        # A package's offer beside the package's current version is an older offer.
        grub = self.put("etc/default/grub", "GRUB_TIMEOUT=0\n")
        offer = self.put("etc/default/grub.ucf-dist", "GRUB_TIMEOUT=10\n")
        self.assertIsNone(ha.superseded_copy(offer, {}))
        self.assertIsNone(ha.superseded_copy(offer, {grub: "0" * 32}))
        current = {grub: ha._md5(grub)}
        self.assertEqual(ha.superseded_copy(offer, current), f"{grub} is its package's current version")
        # The hand version a .dpkg-old keeps, and a hand backup, are a person's to read.
        old = self.put("etc/default/grub.dpkg-old", "GRUB_TIMEOUT=5\n")
        bak = self.put("etc/default/grub.bak", "GRUB_TIMEOUT=5\n")
        self.assertIsNone(ha.superseded_copy(old, current))
        self.assertIsNone(ha.superseded_copy(bak, current))
        # Nothing to compare with, or a link: never judged.
        self.assertIsNone(ha.superseded_copy(self.put("etc/gone.dpkg-dist"), current))
        os.symlink(live, self.tmp / "etc/ssh/link.bak")
        self.put("etc/ssh/link", "Port 22\n")
        self.assertIsNone(ha.superseded_copy(str(self.tmp / "etc/ssh/link.bak"), {}))
        self.assertIsNone(ha.superseded_copy(live, current))

    def test_package_state_is_read_from_dpkg(self):
        verify = ["??5??????   /usr/bin/x", "??5?????? c /etc/bash.bashrc", "missing   c /etc/gone"]
        status = ["ii  bash", "rc  linux-image-6.8.0-1-generic", "rc  mariadb-server-10.6"]
        with mock.patch.object(
            ha, "run_lines", side_effect=lambda argv: verify if argv[0] == "dpkg" else status
        ):
            with mock.patch.object(ha.os.path, "isdir", return_value=True):
                self.assertEqual(ha.changed_conffiles(), ["/etc/bash.bashrc"])
            self.assertEqual(ha.removed_packages(), ["linux-image-6.8.0-1-generic", "mariadb-server-10.6"])

    def test_a_query_that_does_not_answer_is_never_none_found(self):
        # A timeout read as [] reported "no changed conffiles" when dpkg had not answered.
        timeout = subprocess.TimeoutExpired(["dpkg"], 1)
        for raised in (timeout, FileNotFoundError(2, "No such file")):
            with self.subTest(raised=raised), mock.patch.object(ha.subprocess, "run", side_effect=raised):
                with mock.patch.object(ha.os.path, "isdir", return_value=True):
                    with self.assertRaisesRegex(OSError, "dpkg"):
                        ha.changed_conffiles()
        with mock.patch.object(ha.os.path, "isdir", return_value=False):
            self.assertEqual(ha.removed_packages(), [], "no dpkg: nothing removed but not purged")

    def test_orphan_module_trees_keep_installed_and_running_kernels(self):
        root = self.tmp / "modules"
        running = ha.os.uname().release
        for version in ("5.15.0-1-generic", "6.8.0-2-generic", running):
            self.put(f"modules/{version}/modules.dep")
        for listed in ("/lib/modules", "/usr/lib/modules"):  # either name dpkg may use
            owned = {ha.package_files.canonical(f"{listed}/6.8.0-2-generic/kernel/x.ko")}
            self.assertEqual(ha.orphan_modules(owned, str(root)), [str(root / "5.15.0-1-generic")])


SAVED_SESSION = """Module: null
[default=1]\t\t\tpam_permit.so
Module: unix
required\tpam_unix.so
Module: systemd
optional\tpam_systemd.so
"""
COMMON_SESSION = """# here are the per-package modules (the "Primary" block)
session\t[default=1]\t\t\tpam_permit.so
session\trequisite\t\t\tpam_deny.so
session\trequired\t\t\tpam_permit.so
# and here are more per-package modules (the "Additional" block)
session\trequired\tpam_unix.so
{systemd}
# end of pam-auth-update config
"""


class StillChanged(unittest.TestCase):
    """The kept list of changed conffiles, each file read again (cluster_tools.host_drift)."""

    def test_a_file_put_back_or_gone_leaves_and_an_edit_stays(self):
        with tempfile.TemporaryDirectory() as tmp:
            edited, back, gone, unknown = (f"{tmp}/{n}" for n in ("edited", "back", "gone", "unknown"))
            for path in (edited, back, unknown):
                Path(path).write_text("x\n")
            shipped = {edited: "0" * 32, back: ha._md5(back), gone: "0" * 32}
            with (
                mock.patch.object(ha.os.path, "isdir", lambda p: True),
                mock.patch.object(ha.package_files, "shipped_checksums", lambda: shipped),
            ):
                self.assertEqual(ha.still_changed([edited, back, gone, unknown]), [edited, unknown])
                self.assertEqual(ha.still_changed([]), [])

    def test_rpm_is_asked_about_those_files(self):
        said = ["S.5....T.  c /etc/a", ".......T.  c /etc/b", "S.5....T.    /usr/bin/other"]
        with (
            mock.patch.object(ha.os.path, "isdir", lambda p: False),
            mock.patch.object(
                ha,
                "run_lines",
                side_effect=lambda argv: self.assertEqual(argv[:3], ["rpm", "-Vf", "--"]) or said,
            ),
        ):
            self.assertEqual(ha.still_changed(["/etc/a", "/etc/b"]), ["/etc/a"])


class Pam(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / "pam.d").mkdir()
        (self.tmp / "state").mkdir()
        (self.tmp / "state" / "session").write_text(SAVED_SESSION)

    def drift(self, systemd_line, recorded=None, sshd=""):
        (self.tmp / "pam.d" / "common-session").write_text(COMMON_SESSION.format(systemd=systemd_line))
        (self.tmp / "pam.d" / "sshd").write_text(sshd)
        return ha.pam_drift(str(self.tmp / "pam.d"), str(self.tmp / "state"), recorded=recorded)

    def test_a_stack_as_pam_auth_update_wrote_it_is_no_drift(self):
        self.assertEqual(self.drift("session\toptional\tpam_systemd.so", {"unix", "systemd"}), [])

    def test_a_line_commented_by_hand_is_drift(self):
        """The 2026-12-02 incident's first half: off in the file, on in pam-auth-update's
        state and record, so its next run (anyone's) puts it back."""
        found = self.drift("# session\toptional\tpam_systemd.so  # ANSIBLE MANAGED", {"unix", "systemd"})
        self.assertEqual(found, [f"{self.tmp}/pam.d/common-session: systemd line not active: pam_systemd.so"])

    def test_a_record_that_differs_from_what_was_written_is_drift(self):
        found = self.drift("session\toptional\tpam_systemd.so", {"unix", "sss"})
        self.assertEqual(found, ["pam-auth-update records sss, which its files lack",
                                 "pam-auth-update wrote systemd, which it no longer records"])  # fmt: skip

    def test_pam_systemd_where_sshd_adopts_logins_is_drift(self):
        """The incident's second half: on every compute node, a user manager per login."""
        adopt = "-account required /usr/lib/x86_64-linux-gnu/security/pam_slurm_adopt.so\n"
        found = self.drift("session\toptional\tpam_systemd.so", {"unix", "systemd"}, sshd=adopt)
        self.assertEqual(found, [f"{self.tmp}/pam.d/common-session: pam_systemd on where sshd adopts logins into Slurm jobs",
                                 "pam-auth-update records systemd where sshd adopts logins into Slurm jobs"])  # fmt: skip
        self.assertEqual(
            self.drift("session\toptional\tpam_systemd.so", {"unix", "systemd"}, sshd="#" + adopt), []
        )

    def test_debconf_shows_the_record(self):
        shown = "  libpam-runtime/override: false\n* libpam-runtime/profiles: unix, sss, systemd\n"
        self.assertEqual(ha.pam_recorded(shown), {"unix", "sss", "systemd"})
        self.assertIsNone(ha.pam_recorded("  libpam-runtime/override: false\n"))


HISTORY = """
Start-Date: 2026-11-20  01:23:45
Commandline: apt install lua5.4
Requested-By: user1 (1001)
Install: lua5.4:amd64 (5.4.6-3build2)
End-Date: 2026-11-20  01:23:50

Start-Date: 2026-11-21  06:10:00
Commandline: /usr/bin/unattended-upgrade
Upgrade: openssl:amd64 (3.0.13-0ubuntu3.5, 3.0.13-0ubuntu3.6)
End-Date: 2026-11-21  06:10:30

Start-Date: 2026-11-22  10:00:00
Commandline: /usr/bin/apt-get -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold install quota=4.06
Requested-By: user1 (1001)
Install: quota:amd64 (4.06-1build6)
End-Date: 2026-11-22  10:00:09
"""


class HandApt(unittest.TestCase):
    TOOLS = [r"/unattended-upgrade\b", r"Dpkg::Options::=--force-confdef"]

    def test_a_person_s_apt_run_is_listed_and_the_tools_are_not(self):
        with tempfile.TemporaryDirectory() as d:
            plain, old = Path(d, "history.log"), Path(d, "history.log.1.gz")
            plain.write_text(HISTORY)
            with gzip.open(old, "wt") as f:
                f.write("Start-Date: 2026-10-01  09:00:00\nCommandline: apt install iftop\nEnd-Date: x\n")
            found = ha.hand_apt([str(plain), str(old), os.path.join(d, "missing")], "2026-09-01", self.TOOLS)
            self.assertEqual(found, ["2026-10-01 09:00:00 root: apt install iftop",
                                     "2026-11-20 01:23:45 user1: apt install lua5.4"])  # fmt: skip
            self.assertEqual(ha.hand_apt([str(plain)], "2026-11-21", self.TOOLS), [], "older than the window")

    def test_the_role_s_tools_know_deepops_runs_and_ansible_s_apt_module_exactly(self):
        """roles/host_drift's own list: deepops' marked runs (deepops_apt_mark) and the apt
        module's command line pass; a person's, even one that types the module's options, is
        listed."""
        mark = yaml.safe_load((ROOT / "roles/deepops_paths/defaults/main.yml").read_text())[
            "deepops_apt_mark"
        ]
        tools = [t.replace("{{ deepops_apt_mark | regex_escape }}", re.escape(mark)) for t in
                 yaml.safe_load((ROOT / "roles/host_drift/defaults/main.yml").read_text())["host_drift_apt_tools"]]  # fmt: skip
        self.assertFalse([t for t in tools if "{{" in t])
        runs = {
            f"apt-get -o {mark}=host_baseline purge -y -q --allow-remove-essential libc6:i386": False,
            f"apt-get -q -y -o {mark}=deepops-upgrade -o DPkg::Lock::Timeout=600 dist-upgrade": False,
            "/usr/bin/apt-get -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold "
            "-o DPkg::Lock::Timeout=60 install quota=4.06": False,
            "/usr/bin/apt-get -q -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold "
            "-o DPkg::Lock::Timeout=60 --purge remove iperf3": False,
            "/usr/bin/unattended-upgrade": False,
            "apt install lua5.4": True,
            "apt-get -y -o Dpkg::Options::=--force-confdef install htop": True,
            f"apt-get install {mark.split(':')[0]}-tools": True,
        }
        with tempfile.TemporaryDirectory() as d:
            history = Path(d, "history.log")
            history.write_text("\n".join(f"Start-Date: 2026-12-01  0{n}:00:00\nCommandline: {c}\nEnd-Date: x\n"
                                         for n, c in enumerate(runs)))  # fmt: skip
            found = [line.split(": ", 1)[1] for line in ha.hand_apt([str(history)], "2026-11-01", tools)]
        self.assertEqual(found, [c for c, hand in runs.items() if hand])


class AptInsecure(unittest.TestCase):
    """apt settings that make it take what it cannot authenticate (apt-secure(8)): an
    apt.conf option apt reads as true, named by the file that sets it, and a source's own
    trusted / allow-* option, one-line and deb822."""

    def setUp(self):
        self.apt = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.apt)
        for d in ("apt.conf.d", "sources.list.d"):
            (self.apt / d).mkdir()

    def put(self, rel, text):
        (self.apt / rel).write_text(text)
        return str(self.apt / rel)

    def test_an_option_apt_reads_true_is_named_by_the_file_that_sets_it(self):
        unauth = self.put("apt.conf.d/99unauth", 'APT::Get::AllowUnauthenticated "true";\n')
        cdrom = self.put("apt.conf.d/00cdrom", 'APT { Authentication { TrustCDROM "yes"; }; };\n')
        self.put("apt.conf.d/50other", 'APT::Periodic::Update-Package-Lists "1";\n')
        # apt-config shell's answer (V<n> per ha.APT_INSECURE_OPTIONS, OPTION/b): 0 and 4 true.
        lines = ["V0='true'", "V1='false'", "V4='true'"]
        self.assertEqual(
            ha.apt_insecure(str(self.apt), lines),
            [f"{cdrom}: APT::Authentication::TrustCDROM", f"{unauth}: APT::Get::AllowUnauthenticated"],
        )

    def test_an_option_set_elsewhere_still_counts(self):
        self.assertEqual(
            ha.apt_insecure(str(self.apt), ["V1='true'"]), ["apt.conf: Acquire::AllowInsecureRepositories"]
        )

    def test_a_sources_own_options_one_line_and_deb822(self):
        one = self.put("sources.list.d/local.list",
                       "deb [trusted=yes arch=amd64] file:/srv/repo ./\n# deb [trusted=yes] http://x y\n"
                       "deb [signed-by=/k.gpg] http://ok.example/ noble main\n")  # fmt: skip
        stanza = self.put("sources.list.d/cd.sources",
                          "Types: deb\nURIs: cdrom:[x]/\nSuites: noble\nAllow-Insecure: yes\n\n"
                          "Types: deb\nURIs: http://ok.example/\nSuites: noble\nTrusted: no\n")  # fmt: skip
        self.put("sources.list", "")
        self.assertEqual(ha.apt_insecure(str(self.apt), []), [f"{stanza}: allow-insecure", f"{one}: trusted"])

    def test_nothing_set_and_no_apt_find_nothing(self):
        self.put("sources.list.d/ubuntu.sources", "Types: deb\nURIs: http://archive.ubuntu.com/ubuntu/\nSuites: noble\n"
                 "Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n")  # fmt: skip
        self.assertEqual(ha.apt_insecure(str(self.apt), ["V0='false'"]), [])
        self.assertEqual(ha.apt_insecure(str(self.apt / "none")), [])

    def test_this_hosts_apt_config_answers_in_the_shape_read(self):
        if not shutil.which("apt-config"):
            self.skipTest("no apt here")
        argv = ["apt-config", "-o", "APT::Get::AllowUnauthenticated=on", "shell", "V0",
                "APT::Get::AllowUnauthenticated/b"]  # fmt: skip
        self.assertEqual(ha.run_lines(argv), ["V0='true'"])


if __name__ == "__main__":
    unittest.main()
