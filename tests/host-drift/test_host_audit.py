"""plugins/module_utils/host_audit.py, the one audit core of the stale_files report and
of the daily drift check (cluster_tools.host_drift): each kind, on a scratch tree."""

import contextlib
import gzip
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import subprocess
import time
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import dead_mount  # noqa: E402
import in_tree  # noqa: E402

in_tree.register_module_utils()
ha = sys.modules["ansible.module_utils.host_audit"]


def dpkg_here(present):
    """Fake whether dpkg's database is on this host, and nothing else: every other
    directory is the host's own (faking every isdir made a host without /etc/apt fail)."""
    real = os.path.isdir
    return mock.patch.object(
        ha.os.path, "isdir", lambda p: present if p == ha.package_files.DPKG_INFO else real(p)
    )


class Audit(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        # Everyone may enter the test's tree, read from its top (a temporary directory and
        # what is above it are not everyone's).
        self.tmp.chmod(0o755)
        top = mock.patch.object(ha, "TOP", str(self.tmp))
        top.start()
        self.addCleanup(top.stop)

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

    def test_a_link_into_a_share_is_judged_without_asking_it(self):
        """A look at what the link led to waited for a file server that was gone, and the whole
        audit with it."""
        names = {"a.sh": "file", "deepops-b.sh": "file", "c.sh": "gone", "d": "sub/dir"}

        def audit(share, _):
            with tempfile.TemporaryDirectory() as conf:
                for name, target in names.items():
                    os.symlink(os.path.join(share, target), os.path.join(conf, name))
                found = ha.unowned_config([conf], set(), ())
                owned = ha.unowned_config([conf], {ha.package_files.canonical(share + "/file")}, ())
                return [[item[len(conf) + 1 :] for item in items] for items in (found, owned)]

        self.assertEqual(
            dead_mount.run(audit), [["a.sh", "c.sh", "d", "deepops-b.sh (deepops)"], ["c.sh", "d"]]
        )

    def test_a_walk_asks_no_share_either(self):
        def audit(share, _):
            with tempfile.TemporaryDirectory() as etc:
                os.mkdir(etc + "/x.d")
                for name, target in {"a.bak": "file", "x.d/b.old": "sub/dir", "x.d/c.conf": "file"}.items():
                    os.symlink(os.path.join(share, target), os.path.join(etc, name))
                Path(etc, "x.d/hand.conf").write_text("[Unit]\nX=1\n")
                found = ha.prompt_copies(etc), ha.unit_overrides(set(), etc)
                return [[item[len(etc) + 1 :] for item in items] for items in found]

        self.assertEqual(dead_mount.run(audit), [["a.bak", "x.d/b.old"], ["x.d/hand.conf"]])

    def test_a_walk_finds_what_os_walk_does(self):
        self.put("etc/a/b/file")
        self.put("etc/c")
        for name, target in {
            "to-dir": "a",
            "a/to-file": "../c",
            "a/to-gone": "gone",
            "a/b/loop": "loop",
        }.items():
            (self.tmp / "etc" / name).symlink_to(target)
        root = str(self.tmp / "etc")
        self.assertEqual(sorted((top, sorted(names)) for top, names in ha.walk(root)),
                         sorted((top, sorted(names)) for top, _, names in os.walk(root)))  # fmt: skip
        self.assertEqual(list(ha.walk(root + "/none")), [])

    def test_unit_overrides_leave_out_enable_links_and_snapd_units(self):
        root = self.tmp / "system"
        copy = self.put("system/docker.service", "[Service]\n")
        dropin = self.put("system/docker.service.d/options.conf", "[Service]\n")
        snap_service = self.put("system/snap.lxd.daemon.service", "[Service]\nX-Snappy=yes\n")
        snap_mount = self.put(
            "system/snap-core22-3177.mount", "[Mount]\nWhat=/var/lib/snapd/snaps/core22_3177.snap\n"
        )
        (root / "multi-user.target.wants").mkdir()
        (root / "multi-user.target.wants" / "docker.service").symlink_to(copy)
        self.put("system/multi-user.target.wants/stray.service")
        (root / "alias.service").symlink_to(copy)
        ours = self.put("system/nvidia-persistenced.service", "# roles/nvidia_driver: persistence on\n")
        snapd = {ha.package_files.canonical(ha.SNAPD)}
        self.assertEqual(ha.unit_overrides(snapd, str(root)), sorted([copy, dropin]) + [f"{ours} (deepops)"])
        self.assertEqual(ha.unit_overrides(snapd | {copy}, str(root)), [dropin, f"{ours} (deepops)"])
        # snapd gone: what it wrote is left behind.
        self.assertEqual(
            ha.unit_overrides({copy}, str(root)), [dropin, f"{ours} (deepops)", snap_mount, snap_service]
        )

    def test_an_empty_drop_in_a_package_s_script_makes_is_the_package_s(self):
        """mariadb-server's postinst writes a drop-in of one comment at every update: the
        alert on a new hand change told of it as a person's."""
        root = str(self.tmp / "system")
        made = self.put("system/db.service.d/migrated.conf", "# empty placeholder\n")
        hand = self.put("system/db.service.d/empty-by-hand.conf", "# nothing\n")
        info = self.tmp / "info"
        info.mkdir()
        (info / "db-server.postinst").write_text(f'echo "# empty placeholder" > {made}\n')
        with mock.patch.object(ha.package_files, "DPKG_INFO", str(info)):
            self.assertEqual(ha.unit_overrides(set(), root), [hand])
            Path(made).write_text("# empty placeholder\n[Service]\nLimitNOFILE=1\n")
            self.assertEqual(ha.unit_overrides(set(), root), [hand, made], "a line of its own")

    def test_snapd_udev_rules_are_its_own_while_it_is_installed(self):
        rules = self.tmp / "rules.d"
        self.put("rules.d/70-snap.firefox.rules", "# This file is automatically generated.\n# camera\n")
        hand = self.put("rules.d/70-snap.hand.rules", "# my camera rule\n")
        snapd = {ha.package_files.canonical(ha.SNAPD)}
        self.assertEqual(ha.unowned_config([str(rules)], snapd, ()), [hand])
        self.assertEqual(len(ha.unowned_config([str(rules)], set(), ())), 2)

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

    def test_a_copy_the_directory_server_keeps_is_its_own(self):
        """389 DS writes dse.ldif.bak at each change of its configuration: said to be a hand
        change on every directory server, for good."""
        self.put("etc/dirsrv/slapd-main/dse.ldif.bak")
        hand = [self.put("etc/dirsrv/slapd-main/certmap.conf.bak"), self.put("etc/dse.ldif.bak")]
        self.assertEqual(ha.prompt_copies(str(self.tmp / "etc")), sorted(hand))

    def test_what_a_packages_script_wrote_or_keeps_is_the_packages(self):
        conf, bak = str(self.tmp / "tmpfiles.d/x.conf"), str(self.tmp / "etc/.resolv.conf.resolved.bak")
        head = "# This file is generated by /var/lib/dpkg/info/screen.postinst upon package configuration\n"
        self.put("info/screen.postinst", f"override={conf}\n")
        self.put("info/resolved.postinst", f'mv "${{DPKG_ROOT}}/etc/resolv.conf" "${{DPKG_ROOT}}{bak}"\n')
        self.put("tmpfiles.d/x.conf", head)
        other = self.put("tmpfiles.d/y.conf", head)  # says so, and the script never names it
        plain = self.put("tmpfiles.d/z.conf", "d /run/z\n")
        self.put("etc/.resolv.conf.resolved.bak")
        hand = self.put("etc/hosts.bak")
        with mock.patch.object(ha.package_files, "DPKG_INFO", str(self.tmp / "info")):
            self.assertEqual(ha.unowned_config([str(self.tmp / "tmpfiles.d")], set(), ()), [other, plain])
            self.assertEqual(ha.prompt_copies(str(self.tmp / "etc")), [hand])
            (self.tmp / "info/screen.postinst").unlink()  # the package went
            self.assertIn(conf, ha.unowned_config([str(self.tmp / "tmpfiles.d")], set(), ()))

    def test_a_changed_file_shows_what_it_sets_never_a_secret(self):
        conf = self.put("etc/logind.conf", "# a comment\n[Login]\n\n#KillUserProcesses=no\nRemoveIPC=no\n")
        secret = self.put("etc/secret.conf", "password=x\n")
        os.chmod(secret, 0o600)
        self.assertEqual(ha.settings_lines([conf, secret]), {
            conf: ["[Login]", "RemoveIPC=no"], secret: ["(not readable by everyone: it may hold a secret: never shown)"]})  # fmt: skip

    def test_a_file_everyone_may_read_in_a_directory_not_everyone_may_enter_is_never_shown(self):
        """A web login's database, 0644 in a directory only its service
        enters, was shown whole, refresh tokens and all; and it was binary."""
        db = self.put("etc/web/login/login.db", "SQLite format 3\0refresh_token\n")
        os.chmod(self.tmp / "etc/web/login", 0o700)
        self.addCleanup(os.chmod, self.tmp / "etc/web/login", 0o755)
        self.assertEqual(
            ha.settings_lines([db]),
            {
                db: [
                    f"(in {self.tmp}/etc/web/login, which not everyone may enter: it may hold a secret: never shown)"
                ]
            },
        )
        os.chmod(self.tmp / "etc/web/login", 0o755)
        self.assertEqual(ha.settings_lines([db]), {db: ["(binary: never shown)"]})

    def test_a_copy_that_holds_nothing_the_host_needs_is_told_by_evidence(self):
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
        self.assertEqual(ha.superseded_copy(offer, {}, {grub}), f"a role writes {grub}")
        # The version a package replaced is read by nothing; a hand backup is a person's.
        for suffix in ("dpkg-old", "ucf-old", "update-old", "curtin.orig", "curtin.old"):
            old = self.put(f"etc/default/grub.{suffix}", "GRUB_TIMEOUT=5\n")
            self.assertEqual(ha.superseded_copy(old, {}), f"the version {grub} replaced")
        # While a package's script has moved the file away, the copy is the only one.
        self.assertIsNone(ha.superseded_copy(self.put("etc/adduser.conf.update-old"), {}))
        # dpkg reads these again: an unpacked package's new file waits as .dpkg-new.
        for suffix in ("dpkg-new", "dpkg-tmp", "dpkg-bak", "ucf-new"):
            working = self.put(f"etc/default/grub.{suffix}", "GRUB_TIMEOUT=0\n")
            self.assertIsNone(ha.superseded_copy(working, current, {grub}))
        bak = self.put("etc/default/grub.bak", "GRUB_TIMEOUT=5\n")
        self.assertIsNone(ha.superseded_copy(bak, current))
        # Nothing to compare with, or a link: never judged.
        self.assertIsNone(ha.superseded_copy(self.put("etc/gone.dpkg-dist"), current))
        os.symlink(live, self.tmp / "etc/ssh/link.bak")
        self.put("etc/ssh/link", "Port 22\n")
        self.assertIsNone(ha.superseded_copy(str(self.tmp / "etc/ssh/link.bak"), {}))
        self.assertIsNone(ha.superseded_copy(live, current))

    def test_rpm_s_copies_are_judged_as_dpkg_s(self):
        # rpm's offer beside a changed %config(noreplace) file (.rpmnew), and the host's
        # version it replaced (.rpmsave) or found before the package (.rpmorig); rpm
        # records each file's digest in the package's algorithm (sha256 on EL 9 and 10).
        conf = self.put("etc/ssh/sshd_config", "Port 22\n")
        offer = self.put("etc/ssh/sshd_config.rpmnew", "Port 2222\n")
        self.assertEqual(ha.PROMPT_COPY.fullmatch(offer).group("offer"), "rpmnew")
        self.assertIsNone(ha.superseded_copy(offer, {}))
        self.assertIsNone(ha.superseded_copy(offer, {conf: ha._digest(conf, "sha256")[::-1]}))
        for algorithm in ("sha256", "md5", "sha512"):
            current = {conf: ha._digest(conf, algorithm)}
            self.assertEqual(ha.superseded_copy(offer, current), f"{conf} is its package's current version")
        for suffix in ("rpmsave", "rpmorig"):
            old = self.put(f"etc/ssh/sshd_config.{suffix}", "Port 2200\n")
            self.assertEqual(ha.superseded_copy(old, {}), f"the version {conf} replaced")
        self.assertEqual(
            ha.prompt_copies(str(self.tmp / "etc")),
            sorted(str(self.tmp / f"etc/ssh/sshd_config.{s}") for s in ("rpmnew", "rpmorig", "rpmsave")),
        )

    def test_package_state_is_read_from_dpkg(self):
        verify = ["??5??????   /usr/bin/x", "??5?????? c /etc/bash.bashrc", "missing   c /etc/gone"]
        status = ["ii  bash", "rc  linux-image-6.8.0-1-generic", "rc  mariadb-server-10.6"]
        with mock.patch.object(
            ha, "run_lines", side_effect=lambda argv, **kw: verify if argv[0] == "dpkg" else status
        ):
            # What the packages of the host ship is not asked: on an Ubuntu host the file is as shipped.
            with dpkg_here(True), mock.patch.object(ha.package_files, "shipped_checksums", return_value={}):
                self.assertEqual(ha.changed_conffiles(), ["/etc/bash.bashrc"])
                self.assertEqual(
                    ha.removed_packages(), ["linux-image-6.8.0-1-generic", "mariadb-server-10.6"]
                )

    def test_a_file_a_removed_package_listed_is_judged_by_the_installed_one(self):
        """dpkg --verify holds a file to the old checksum of a package removed but not
        purged: every full read called it a new hand change."""
        taken = self.put("etc/fuse.conf", "as fuse3 ships it\n")
        edited = self.put("etc/default/x", "edited\n")
        verify = [f"??5?????? c {taken}", f"??5?????? c {edited}", "??5?????? c /etc/no-such-file"]
        shipped = {taken: ha._digest(taken, "md5"), edited: "0" * 32}
        with (
            mock.patch.object(ha, "run_lines", return_value=verify),
            mock.patch.object(ha.package_files, "shipped_checksums", return_value=shipped),
            dpkg_here(True),
        ):
            full = ha.changed_conffiles()
            self.assertEqual(full, sorted([edited, "/etc/no-such-file"]))
            self.assertEqual(ha.still_changed([taken, edited]), [edited], "both reads say the same")

    def test_an_edit_a_record_claims_is_no_changed_conffile_in_either_reader(self):
        # The stale_files report listed bash.bashrc and motd-news, which the
        # record claims as edit: items, while the drift check left them out; both read
        # unclaimed() now.
        verify = ["??5?????? c /etc/bash.bashrc", "??5?????? c /etc/gdm3/custom.conf"]
        with mock.patch.object(ha, "run_lines", return_value=verify):
            with dpkg_here(True):
                found = ha.audit([], set(), (), {"/etc/bash.bashrc"})
        self.assertEqual(found["changed_conffiles"], ["/etc/gdm3/custom.conf"])

    def test_a_query_that_does_not_answer_is_never_none_found(self):
        # A timeout read as [] reported "no changed conffiles" when dpkg had not answered.
        timeout = subprocess.TimeoutExpired(["dpkg"], 1)
        for raised in (timeout, FileNotFoundError(2, "No such file")):
            with (
                self.subTest(raised=raised),
                mock.patch.object(ha.package_files.subprocess, "run", side_effect=raised),
            ):
                with dpkg_here(True):
                    with self.assertRaisesRegex(OSError, "dpkg"):
                        ha.changed_conffiles()
        # One that answers it could not check: dpkg exits 2; rpm says error: whatever it
        # exits with (the number of packages that differ, or 0 with nothing read).
        done = subprocess.CompletedProcess
        for dpkg, answer in (
            (True, done([], 2, "", "dpkg: error: cannot access archive\n")),
            (False, done([], 0, "", "error: cannot open Packages database in /var/lib/rpm\n")),
            (False, done([], 1, "", "error: rpmdb: BDB0113 failed\n")),
        ):
            with (
                self.subTest(answer=answer),
                mock.patch.object(ha.package_files.subprocess, "run", return_value=answer),
                dpkg_here(dpkg),
            ):
                with self.assertRaisesRegex(OSError, "exited"):
                    ha.changed_conffiles()
                if not dpkg:
                    with self.assertRaisesRegex(OSError, "exited"):
                        ha.still_changed([__file__])  # a file that is there: rpm is asked
        # What it found, not a failure: dpkg exits 1 and rpm with the count that differ.
        for dpkg, answer in (
            (True, done([], 1, "??5?????? c /etc/a\n", "")),
            (False, done([], 3, "S.5....T.  c /etc/a\n", "")),
        ):
            with (
                mock.patch.object(ha.package_files.subprocess, "run", return_value=answer),
                dpkg_here(dpkg),
            ):
                self.assertEqual(ha.changed_conffiles(), ["/etc/a"])
        with dpkg_here(False):
            self.assertEqual(ha.removed_packages(), [], "no dpkg: nothing removed but not purged")

    def test_shared_software_no_record_claims_is_named(self):
        """An SDK somebody unpacked into the shared tree stood there for a year, unseen."""
        top = self.tmp / "sw"
        for path in (
            "sdk/25.9/bin/cc",
            "cuda/13.0/bin/nvcc",
            "modules/all/cuda/13.0.lua",
            "readme",
            ".repo/x.deb",
            ".snapshots/monday/sdk/25.9/bin/cc",
        ):
            self.put(f"sw/{path}")
        (top / "software").mkdir()  # a role's directory with nothing in it yet
        claimed = (f"{top}/cuda/13.0/", f"{top}/modules/all/", f"{top}/.repo/")
        self.assertEqual(ha.unclaimed_software(str(top), claimed), [f"{top}/readme", f"{top}/sdk"])
        self.assertEqual(ha.unclaimed_software(f"{top}/none", claimed), [])
        self.assertEqual(ha.unclaimed_software("", claimed), [], "a config from before the key")
        with mock.patch.object(ha, "placing", lambda: lambda path: {"network": True}):
            self.assertEqual(len(ha.unclaimed_software(str(top), claimed)), 2, "on a share, whoever looks")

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
        """A file gone leaves whether or not dpkg still holds its checksum: its package
        purged, it held none, and the file stayed listed until the next full read (a
        purged apache2's ports.conf)."""
        with tempfile.TemporaryDirectory() as tmp:
            edited, back, gone, purged, unknown = (
                f"{tmp}/{n}" for n in ("edited", "back", "gone", "purged", "unknown")
            )
            for path in (edited, back, unknown):
                Path(path).write_text("x\n")
            shipped = {edited: "0" * 32, back: ha._md5(back), gone: "0" * 32}
            with (
                dpkg_here(True),
                mock.patch.object(ha.package_files, "shipped_checksums", lambda: shipped),
            ):
                self.assertEqual(ha.still_changed([edited, back, gone, purged, unknown]), [edited, unknown])
                self.assertEqual(ha.still_changed([]), [])

    def test_rpm_is_asked_about_those_files_still_there(self):
        """rpm -Vf refuses a path that does not exist: a file gone since (its package
        removed) is no change, as on dpkg, and never asked about."""
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d)
        a, b, gone = str(d / "a"), str(d / "b"), str(d / "gone")
        for path in (a, b):
            Path(path).write_text("x")
        said = [f"S.5....T.  c {a}", f".......T.  c {b}", "S.5....T.    /usr/bin/other"]
        asked = []
        with (
            dpkg_here(False),
            mock.patch.object(ha, "run_lines", side_effect=lambda argv, **kw: asked.append(argv) or said),
        ):
            self.assertEqual(ha.still_changed([a, b, gone]), [a])
            self.assertEqual(asked, [["rpm", "-Vf", "--", a, b]])
            self.assertEqual(ha.still_changed([gone]), [])
            self.assertEqual(len(asked), 1, "nothing left to ask")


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
        """roles/host_drift's own list: deepops' marked runs (deepops_package_mark) and the apt
        module's command line pass; a person's, even one that types the module's options, is
        listed."""
        mark = yaml.safe_load((ROOT / "roles/deepops_paths/defaults/main.yml").read_text())[
            "deepops_package_mark"
        ]
        tools = [t.replace("{{ deepops_package_mark | regex_escape }}", re.escape(mark)) for t in
                 yaml.safe_load((ROOT / "roles/host_drift/defaults/main.yml").read_text())["host_drift_apt_tools"]]  # fmt: skip
        self.assertFalse([t for t in tools if "{{" in t])
        runs = {
            f"apt-get -o {mark}=host_baseline purge -y -q --allow-remove-essential libc6:i386": False,
            f"apt-get -q -y -o {mark}=deepops-upgrade -o DPkg::Lock::Timeout=600 dist-upgrade": False,
            "/usr/bin/apt-get -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold "
            "-o DPkg::Lock::Timeout=60 install quota=4.06": False,
            "/usr/bin/apt-get -q -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold "
            "-o DPkg::Lock::Timeout=60 --purge remove iperf3": False,
            # a role's own dpkg_options (web_gateway)
            "/usr/bin/apt-get -y -o Dpkg::Options::=--force-confnew -o DPkg::Lock::Timeout=60 install nginx=1.30.9-1~noble": False,
            "/usr/bin/unattended-upgrade": False,
            "/usr/bin/unattended-upgrades -v": False,
            # Ubuntu's installer (curtin), in every new host's history
            "apt-get --quiet --assume-yes --option=Dpkg::options::=--force-unsafe-io "
            "--option=Dpkg::Options::=--force-confold install linux-generic": False,
            "apt-get --quiet --assume-yes install htop": True,
            "apt install lua5.4": True,
            "apt-get -y -o Dpkg::Options::=--force-confdef install htop": True,
            f"apt-get install {mark.split(':')[0]}-tools": True,
        }
        with tempfile.TemporaryDirectory() as d:
            history = Path(d, "history.log")
            history.write_text("\n".join(f"Start-Date: 2026-12-01  {n:02}:00:00\nCommandline: {c}\nEnd-Date: x\n"
                                         for n, c in enumerate(runs)))  # fmt: skip
            found = [line.split(": ", 1)[1] for line in ha.hand_apt([str(history)], "2026-11-01", tools)]
        self.assertEqual(found, [c for c, hand in runs.items() if hand])


class DnfInsecure(unittest.TestCase):
    """dnf repositories it takes unsigned packages from: gpgcheck off in an enabled one,
    its own or dnf.conf's ("The default is False", dnf.conf(5)), in dnf.conf and in the
    .repo files of its reposdir."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        (self.root / "repos").mkdir()

    def conf(self, main):
        path = self.root / "dnf.conf"
        path.write_text(f"[main]\nreposdir={self.root / 'repos'}\n{main}")
        return str(path)

    def repo(self, name, text):
        (self.root / "repos" / name).write_text(text)
        return str(self.root / "repos" / name)

    def test_a_repository_with_gpgcheck_off_is_named(self):
        conf = self.conf("gpgcheck=1\n")
        local = self.repo("local.repo", "[local]\nbaseurl=file:///srv\ngpgcheck=0\n\n[ok]\nbaseurl=x\n")
        self.repo("off.repo", "[off]\nbaseurl=x\ngpgcheck=False\nenabled=0\n")
        self.repo("on.repo", "[on]\nbaseurl=x\ngpgcheck=yes\nenabled=True\n")
        self.assertEqual(ha.dnf_insecure(conf), [f"{local}: [local] gpgcheck off"])

    def test_signed_metadata_authenticates_unsigned_packages(self):
        conf = self.conf("gpgcheck=1\n")
        self.repo("meta.repo", "[meta]\nbaseurl=x\ngpgcheck=0\nrepo_gpgcheck=1\n")
        none = self.repo("none.repo", "[none]\nbaseurl=x\ngpgcheck=0\nrepo_gpgcheck=0\n")
        self.assertEqual(ha.dnf_insecure(conf), [f"{none}: [none] gpgcheck off"])

    def test_unset_follows_dnf_conf_whose_default_is_off(self):
        conf = self.conf("")
        unset = self.repo("unset.repo", "[unset]\nbaseurl=x\n")
        self.repo("on.repo", "[on]\nbaseurl=x\ngpgcheck=1\n")
        self.assertEqual(ha.dnf_insecure(conf), [f"{unset}: [unset] gpgcheck off"])

    def test_a_repository_in_dnf_conf_counts(self):
        conf = self.conf("gpgcheck=1\n\n[inline]\nbaseurl=x\ngpgcheck=0\n")
        self.assertEqual(ha.dnf_insecure(conf), [f"{conf}: [inline] gpgcheck off"])

    def test_no_dnf_finds_nothing(self):
        self.assertEqual(ha.dnf_insecure(str(self.root / "none.conf")), [])


class HandDnf(unittest.TestCase):
    """dnf runs a person typed, from its history: a command line (the dnf API leaves it
    empty), no deepops comment, no tool's pattern, in the window."""

    MARK = "DeepOps::Run"
    DAY = 1796000000  # 2026-11-30 in every time zone dnf hosts run in (UTC+-12)

    def test_a_typed_run_is_named_with_its_login(self):
        rows = [
            (self.DAY, 0, "install htop", ""),  # a person, as root's login
            (self.DAY, -1, "-y install tree", ""),  # outside a login session
            (self.DAY, 0, "", ""),  # the dnf API: Ansible's module, dnf-automatic
            (self.DAY, 0, "--comment=DeepOps::Run=enroot -y reinstall x.rpm", "DeepOps::Run=enroot"),
            (self.DAY, 0, "-y upgrade --exclude=kernel*", ""),  # a tool's, by its pattern
            (self.DAY - 40 * 86400, 0, "install old", ""),  # before the window
        ]
        found = ha.hand_dnf("unused", "2026-11-01", [r"--exclude=kernel"], self.MARK, history=rows)
        self.assertEqual(
            [f.split(" ", 2)[2] for f in found], ["(no login): dnf -y install tree", "root: dnf install htop"]
        )

    def test_a_comment_that_is_not_the_mark_is_a_persons(self):
        rows = [(self.DAY, 0, "--comment=fix install x", "fix")]
        self.assertEqual(len(ha.hand_dnf("unused", "2026-11-01", [], self.MARK, history=rows)), 1)

    def test_this_hosts_history_is_read_in_the_shape_read(self):
        """The database's own columns, as dnf 4 writes them (libdnf's swdb)."""
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "history.sqlite")
            with contextlib.closing(sqlite3.connect(db)) as c, c:  # commits, then closes
                c.execute("CREATE TABLE trans (id INTEGER PRIMARY KEY, dt_begin INTEGER, dt_end INTEGER,"
                          " rpmdb_version_begin TEXT, rpmdb_version_end TEXT, releasever TEXT, user_id INTEGER,"
                          " cmdline TEXT, state INTEGER, comment TEXT, persistence INTEGER)")  # fmt: skip
                c.execute("INSERT INTO trans (dt_begin, user_id, cmdline, comment) VALUES (?, 0, 'install htop', '')",
                          (int(time.time()),))  # fmt: skip
            found = ha.hand_dnf(db, "2000-01-01", [], self.MARK)
            self.assertEqual([f.split(": ", 1)[1] for f in found], ["dnf install htop"])
            self.assertEqual(ha.hand_dnf(os.path.join(d, "none"), "2000-01-01", [], self.MARK), [])


class Authselect(unittest.TestCase):
    """authselect's files edited outside it, and where sshd adopts logins into jobs the
    password-auth lines pam_slurm_adopt conflicts with."""

    def setUp(self):
        self.pam = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.pam)

    def test_each_file_the_check_names_is_an_item(self):
        lines = ["[error] [/etc/authselect/system-auth] has unexpected content!",
                 "Current configuration is not valid. It was probably modified outside authselect."]  # fmt: skip
        self.assertEqual(
            ha.authselect_drift(str(self.pam), adopts=False, check_lines=lines),
            ["authselect: [/etc/authselect/system-auth] has unexpected content!"],
        )
        self.assertEqual(
            ha.authselect_drift(str(self.pam), adopts=False, check_lines=["Current configuration is valid."]),
            [],
        )

    def test_the_lines_pam_slurm_adopt_conflicts_with_where_sshd_adopts(self):
        (self.pam / "sshd").write_text("account required pam_slurm_adopt.so\naccount include password-auth\n")
        (self.pam / "password-auth").write_text(
            "account     sufficient   pam_localuser.so\n-session    optional     pam_systemd.so\n"
        )
        stack = str(self.pam / "password-auth")
        self.assertEqual(
            ha.authselect_drift(str(self.pam), check_lines=[]),
            [f"{stack}: pam_systemd.so in session where sshd adopts logins into Slurm jobs",
             f"{stack}: pam_localuser.so in account where sshd adopts logins into Slurm jobs"],
        )  # fmt: skip
        (self.pam / "password-auth").write_text("# -session optional pam_systemd.so\n")
        self.assertEqual(ha.authselect_drift(str(self.pam), check_lines=[]), [])

    def test_no_authselect_finds_nothing(self):
        with mock.patch.object(ha.subprocess, "run", side_effect=FileNotFoundError("authselect")):
            self.assertEqual(ha.authselect_drift(str(self.pam), adopts=False), [])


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
