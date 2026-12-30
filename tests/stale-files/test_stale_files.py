"""roles/stale_files/library/stale_files.py: each kind of evidence, on a scratch tree."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402
from ansible_yaml import render, role_defaults  # noqa: E402
from repo_scan import tracked  # noqa: E402

mod = in_tree.load("roles/stale_files/library/stale_files.py")
pf = sys.modules["ansible.module_utils.package_files"]
ha = sys.modules["ansible.module_utils.host_audit"]


class Evidence(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        # Everyone may enter the test's tree, read from its top (host_audit.hidden).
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

    def test_a_perl_packlist_takes_its_files_and_a_perllocal_only_it_wrote(self):
        pm = self.put("perl/5.38.2/Slurm.pm")
        pack = self.put("perl/5.38.2/auto/Slurm/.packlist", pm + "\n")
        pod = self.put("perl/5.38.2/perllocal.pod", "=head2 Thu: C<Module> L<Slurm|Slurm>\n")
        found = mod.match_rule(
            {"type": "packlist", "globs": [str(self.tmp / "perl/*/auto/Slurm*/.packlist")]}
        )
        self.assertEqual(sorted(found), sorted([pm, pack, pod]))
        self.put(
            "perl/5.38.2/perllocal.pod", "=head2 C<Module> L<Slurm|Slurm>\n=head2 C<Module> L<Other|Other>\n"
        )
        found = mod.match_rule(
            {"type": "packlist", "globs": [str(self.tmp / "perl/*/auto/Slurm*/.packlist")]}
        )
        self.assertNotIn(pod, found)

    def test_a_libtool_archive_goes_only_once_its_library_is_gone(self):
        la = self.put("lib/libpmi.la", "dlname='libpmi.so.0'\nold_library='libpmi.a'\n")
        a = self.put("lib/libpmi.a")
        rule = {"type": "libtool", "globs": [str(self.tmp / "lib/*.la")]}
        self.assertEqual(mod.match_rule(rule), sorted([la, a]))
        self.put("lib/libpmi.so.0")
        self.assertEqual(mod.match_rule(rule), [])

    def test_a_program_linked_to_a_library_is_told_by_its_dynamic_section(self):
        shell = shutil.which("sh")  # an ELF everyone has (coreutils-single's true is a script); it needs libc
        os.makedirs(self.tmp / "bin")
        shutil.copy(shell, self.tmp / "bin" / "prog")
        self.put("bin/script", "#!/bin/sh\nlibc.so.6\n")
        self.assertEqual(
            mod.match_rule({"type": "links", "dirs": [str(self.tmp / "bin")], "needed": r"^libc\.so"}),
            [str(self.tmp / "bin" / "prog")],
        )
        self.assertEqual(
            mod.match_rule({"type": "links", "dirs": [str(self.tmp / "bin")], "needed": "^libslurm"}), []
        )

    def test_a_script_needs_its_name_and_what_it_says(self):
        qsub = self.put("bin/qsub", "#!/usr/bin/perl\nuse Slurm;\n", 0o755)
        self.put("bin/mpiexec", '#!/bin/sh\nexec orterun "$@"\n', 0o755)
        self.put("bin/sq", "#!/usr/bin/python3\nslurm\n", 0o755)
        rule = {
            "type": "scripts",
            "dirs": [str(self.tmp / "bin")],
            "names": ["qsub", "mpiexec"],
            "contains": "(?i)slurm",
        }
        self.assertEqual(mod.match_rule(rule), [qsub])

    def test_a_runtime_whose_interpreter_is_gone_takes_its_scripts_and_records(self):
        tree = self.tmp / "lib/python3.10"
        record_dir = tree / "dist-packages/charset_normalizer-3.4.2.dist-info"
        normalizer = self.put("bin/normalizer", "#!/usr/bin/python3\n", 0o755)
        self.put(str(record_dir.relative_to(self.tmp) / "RECORD"), "../../../bin/normalizer,sha256=x,1\n")
        rails = self.put("bin/rails", "#!/usr/bin/env python3.10\n", 0o755)
        self.put("bin/other", "#!/usr/bin/env python3\n", 0o755)
        rule = {
            "type": "runtime",
            "glob": str(self.tmp / "lib/python3.*"),
            "version": r"python(\d+\.\d+)$",
            "interpreter": str(self.tmp / "no/python{0}"),
            "dirs": [str(self.tmp / "bin")],
        }
        self.assertEqual(mod.match_rule(rule), sorted([str(tree), normalizer, rails]))
        rule["interpreter"] = shutil.which("sh") + "{0}"[:0]  # an interpreter that exists
        self.assertEqual(mod.match_rule(rule), [])

    def test_a_script_reinstalled_under_the_new_python_stays(self):
        live = self.tmp / "py3.12"
        live.write_text("")  # the new interpreter exists
        for version in ("3.10", "3.12"):
            record = f"lib/python{version}/dist-packages/tool-1.dist-info/RECORD"
            self.put(record, "../../../bin/tool,sha256=x,1\n")
        tool = self.put("bin/tool", "#!/usr/bin/python3\n", 0o755)
        rule = {
            "type": "runtime",
            "glob": str(self.tmp / "lib/python3.*"),
            "version": r"python(\d+\.\d+)$",
            "interpreter": str(self.tmp / "py{0}"),
        }
        self.assertEqual(mod.match_rule(rule), [str(self.tmp / "lib/python3.10")])
        self.assertTrue(Path(tool).exists())

    def test_nothing_a_package_owns_is_counted(self):
        owned = {"/usr/lib/x/libfoo.so"}
        self.assertTrue(mod.owned_below("/usr/lib/x", owned))
        self.assertFalse(mod.owned_below("/usr/lib/y", owned))

    def test_what_deepops_records_installing_is_never_removed(self):
        # The ignore list once only left the report: a rule matching a file deepops
        # recorded installing (roles/component_record) removed it all the same.
        mine = self.put("bin/tool", "#!/bin/sh\nslurm\n", 0o755)
        gone = self.put("bin/old", "#!/bin/sh\nslurm\n", 0o755)
        held = self.put("tree/sub/kept")
        rules = [
            {
                "name": "s",
                "type": "scripts",
                "dirs": [str(self.tmp / "bin")],
                "names": ["tool", "old"],
                "contains": "slurm",
            },
            {"name": "t", "type": "glob", "globs": [str(self.tmp / "tre*")]},
        ]
        stale, kept, _ = mod.plan(rules, set(), [mine, held])
        self.assertEqual(stale, {"s": [gone]})
        self.assertEqual(sorted(kept), sorted([mine, str(self.tmp / "tree")]))

    def test_a_site_rule_refuses_what_a_package_or_a_role_holds_and_removes_nothing(self):
        """The site's rules carry owned: refuse (roles/stale_files defaults): a hand copy
        it declares for removal that a package owns or a role's record claims is a
        mistake in the declaration; the whole plan stops before any removal."""
        copy = self.put("etc/slurm.conf.bak")
        owned = self.put("etc/shipped.conf.bak")
        claimed = self.put("etc/role.conf.bak")
        rule = {
            "name": "hand copies",
            "type": "files",
            "dirs": [str(self.tmp / "etc")],
            "pattern": r".+\.bak",
        }
        site = {**rule, "owned": "refuse"}
        stale, kept, _ = mod.plan([rule], {owned}, [claimed])
        self.assertEqual((stale, sorted(kept)), ({"hand copies": [copy]}, sorted([owned, claimed])))
        for holds, ignore in (({owned}, []), (set(), [claimed])):
            with (
                self.subTest(holds=holds, ignore=ignore),
                self.assertRaisesRegex(mod.RuleError, "nothing was removed"),
            ):
                mod.plan([site], holds, ignore)
        self.assertEqual(mod.plan([site], set(), [])[0], {"hand copies": sorted([copy, owned, claimed])})

    def test_the_sites_rules_refuse_and_the_hosts_keep(self):
        v = {**role_defaults("stale_files"), "host_audit_config_dirs": [],
             "stale_files_site_rules": [{"name": "a", "type": "glob", "globs": ["/x"]}],
             "stale_files_site_rules_here": [{"name": "b", "type": "glob", "globs": ["/y"]}]}  # fmt: skip
        rules = render(v["stale_files_default_rules"], v)
        self.assertEqual(
            [r.get("owned", "keep") for r in rules if r["name"] in ("a", "b")], ["refuse", "refuse"]
        )
        self.assertEqual({r.get("owned", "keep") for r in rules if r["name"] not in ("a", "b")}, {"keep"})

    def test_a_copy_is_shown_against_the_file_it_shadows_never_a_secret(self):
        self.put("etc/app.conf", "a=1\n")
        dated = self.put("etc/app.conf.2025-01-31", "a=0\n")
        backup = self.put("etc/app.conf.123.2025-01-31@10:00:00~", "a=1\n")
        self.put("etc/db.conf", "pw=1\n", 0o640)
        secret = self.put("etc/db.conf.bak", "pw=0\n")
        alone = self.put("etc/gone.conf.orig", "x\n")
        skipped = self.put("etc/skip.conf.bak", "y\n")
        self.put("etc/skip.conf", "z\n")
        out = mod.copy_diffs([dated, backup, secret, alone, skipped], skip=["*/skip.conf"])
        beside = str(self.tmp / "etc/app.conf")
        self.assertEqual(out[dated]["shadows"], beside)
        self.assertIn("-a=1\n+a=0", out[dated]["diff"])
        self.assertEqual(out[backup], {"shadows": beside, "diff": ""}, "an equal copy: an empty diff")
        self.assertIn("secret", out[secret]["skipped"])
        self.assertNotIn("diff", out[secret])
        self.assertEqual(out[alone]["shadows"], None)
        self.assertIn("stale_files_diff_skip", out[skipped]["skipped"])
        long = self.put("etc/long.conf", "".join(f"{n}\n" for n in range(500)))
        cut = mod.copy_diffs([self.put("etc/long.conf.bak", "")], limit=10)[long + ".bak"]["diff"]
        self.assertEqual(len(cut.splitlines()), 11)
        self.assertTrue(cut.endswith("more lines)"))

    def test_removal_prunes_only_below_its_bound(self):
        # Unbounded, it walked up and removed every directory it emptied, the scratch
        # directory itself here, /usr/local/src on a host.
        path = self.put("a/b/c/file")
        mod.remove(path)
        self.assertTrue((self.tmp / "a/b/c").is_dir())
        mod.remove(self.put("perl/5.38.2/auto/Slurm/Slurm.so"), (str(self.tmp / "perl/5.38.2"),))
        self.assertFalse((self.tmp / "perl/5.38.2/auto").exists())
        self.assertTrue((self.tmp / "perl/5.38.2").is_dir())

    def test_a_hand_made_service_stops_before_its_file_goes_its_timer_first(self):
        # A unit file alone was removed: the program ran on and its enable link stayed.
        with mock.patch.object(mod, "UNIT_DIRS", (str(self.tmp),)):
            paths = [
                self.put("report.service"),
                self.put("report.timer"),
                self.put("worker@.service"),
                self.put("sshd.service.d/hand.conf"),
                self.put("notes.txt"),
            ]
            alias = self.tmp / "alias.service"
            alias.symlink_to(paths[0])
            names = mod.units([*paths, str(alias)])
        self.assertEqual(names, ["report.timer", "report.service", "worker@.service"])
        ran = []

        def systemctl(module, argv):
            ran.append(" ".join(argv[1:]))
            return 0, "", ""

        with mock.patch.object(mod.deepops_command, "run", systemctl):
            mod.retire_units(None, names, running=True)
            self.assertEqual(
                ran,
                [
                    "stop report.timer",
                    "disable report.timer",
                    "stop report.service",
                    "disable report.service",
                    "stop worker@*.service",
                    "disable worker@.service",
                ],
            )
            ran.clear()
            mod.retire_units(None, ["report.service"], running=False)  # an image's chroot
            self.assertEqual(ran, ["disable report.service"])

    def test_a_unit_put_by_hand_among_the_packages_stops_before_it_goes(self):
        """A hand install of 2024 had put its unit in /usr/lib/systemd/system."""
        for d in ("/etc/systemd/system", "/usr/local/lib/systemd/system", "/usr/lib/systemd/system"):
            self.assertEqual(mod.units([f"{d}/hand.service"]), ["hand.service"], d)
        self.assertEqual(mod.units(["/usr/share/doc/hand.service"]), [])

    def test_a_service_that_will_not_stop_keeps_its_file(self):
        class Stop(Exception):
            pass

        module = mock.Mock()
        module.fail_json.side_effect = Stop
        with mock.patch.object(mod.deepops_command, "run", lambda m, argv: (1, "", "refused\n")):
            with self.assertRaises(Stop):
                mod.retire_units(module, ["report.service"], running=True)
        self.assertIn("nothing was removed", module.fail_json.call_args.kwargs["msg"])

    def test_every_host_rule_list_is_written_once(self):
        # The Slurm hosts' report assembled the host rules itself and left the site's out,
        # so a site rule (a hand-installed tree) never showed in a report there.
        spelled = [
            str(p.relative_to(ROOT))
            for p in tracked("roles/*/tasks/*.yml", "roles/*/defaults/*.yml")
            if "stale_files_host_rules +" in p.read_text() or "+ stale_files_site_rules" in p.read_text()
        ]
        self.assertEqual(spelled, ["roles/stale_files/defaults/main.yml"])

    def test_a_script_rule_without_names_is_refused(self):
        with self.assertRaises(ValueError):
            mod.match_rule({"type": "scripts", "dirs": [str(self.tmp)], "names": [], "contains": "x"})

    def test_a_named_file_needs_its_name_and_what_it_says(self):
        hit = self.put(
            "apt/zzzz-temp-installer-unattended-upgrade", "# for the run to avoid failing on battery\n"
        )
        self.put("apt/zzzz-temp-installer-unattended-upgrade.mine", "avoid failing on battery\n")
        self.put("apt/other/zzzz-temp-installer-unattended-upgrade", "a site's own file\n")
        rule = {
            "type": "files",
            "dirs": [str(self.tmp / "apt")],
            "pattern": "zzzz-temp-installer-unattended-upgrade",
            "contains": "avoid failing on battery",
        }
        self.assertEqual(mod.match_rule(rule), [hit])

    def test_an_enable_link_goes_only_when_systemd_finds_no_unit_by_its_name(self):
        wants = self.tmp / "system" / "multi-user.target.wants"
        wants.mkdir(parents=True)
        unit = self.put("system/present.service", "[Unit]\n")
        (wants / "present.service").symlink_to(unit)
        (wants / "gone.service").symlink_to(self.tmp / "lib" / "gone.service")
        # A link to nothing whose unit is found elsewhere by its name (a moved unit file).
        (wants / "moved.service").symlink_to(self.tmp / "lib" / "moved.service")
        states = {"gone.service": "not-found", "moved.service": "loaded"}
        rule = {"type": "unit_links", "dirs": [str(self.tmp / "system")]}
        found = mod.match_rule(rule, unit_state=lambda name: states.get(name, ""))
        self.assertEqual(found, [str(wants / "gone.service")])
        self.assertEqual(mod.match_rule(rule), [], "systemctl cannot say: nothing")

    def test_the_installers_trust_in_its_medium_goes_only_as_it_wrote_it(self):
        [rule] = [r for r in yaml.safe_load((ROOT / "roles/stale_files/defaults/main.yml").read_text())["stale_files_host_rules"]
                  if r.get("pattern") == "00trustcdrom"]  # fmt: skip
        rule = {**rule, "dirs": [str(self.tmp / "apt")]}
        for text, goes in (('APT::Authentication::TrustCDROM "true";\n', True),
                           ('APT::Authentication::TrustCDROM "true";\nAcquire::http::Proxy "http://p";\n', False),
                           ('# the rack\'s install medium\nAPT::Authentication::TrustCDROM "true";\n', False)):  # fmt: skip
            path = self.put("apt/00trustcdrom", text)
            self.assertEqual(mod.match_rule(rule), [path] if goes else [], text)

    def test_the_installers_and_fwupds_leftovers_go_only_as_they_wrote_them(self):
        rules = {
            r["pattern"]: r for r in role_defaults("stale_files")["stale_files_host_rules"] if "pattern" in r
        }
        line = 'Aptitude::Get-Root-Command "sudo:/usr/bin/sudo";\n'
        for text, goes in ((line, True), (line + 'APT::Get::Assume-Yes "true";\n', False)):
            path = self.put("apt/00aptitude", text)
            found = mod.match_rule({**rules["00aptitude"], "dirs": [str(self.tmp / "apt")]})
            self.assertEqual(found, [path] if goes else [], text)
        old = self.put("fwupd/uefi_capsule.conf.old")
        self.put("fwupd/fwupd.conf")
        [rule] = [r for r in rules.values() if r["dirs"] == ["/etc/fwupd"]]
        self.assertEqual(mod.match_rule({**rule, "dirs": [str(self.tmp / "fwupd")]}), [old])

    def test_only_dnf_automatics_kept_copy_goes_of_the_dnf_copies(self):
        [rule] = [
            r for r in role_defaults("stale_files")["stale_files_host_rules"] if r.get("dirs") == ["/etc/dnf"]
        ]
        kept = self.put("dnf/automatic.conf.rpmsave")
        self.put("dnf/dnf.conf.rpmsave")
        self.put("dnf/automatic.conf.rpmnew")
        self.assertEqual(mod.match_rule({**rule, "dirs": [str(self.tmp / "dnf")]}), [kept])

    def test_ansible_backup_copies_are_told_by_their_name(self):
        name = next(
            r["pattern"]
            for r in __import__("yaml").safe_load((ROOT / "roles/stale_files/defaults/main.yml").read_text())[
                "stale_files_host_rules"
            ]
            if r["type"] == "files" and "@" in r["pattern"]
        )
        copy = self.put("etc/default/grub.3831733.2026-09-04@19:35:39~")
        self.put("etc/default/grub")
        self.put("etc/default/grub~")  # an editor's, not Ansible's
        self.put("etc/default/grub.ucf-dist")
        rule = {"type": "files", "dirs": [str(self.tmp / "etc")], "pattern": name}
        self.assertEqual(mod.match_rule(rule), [copy])

    def test_prompt_copies_go_only_when_they_hold_nothing_the_host_needs(self):
        self.put("etc/chrony/chrony.conf", "pool a\n")
        same = self.put("etc/chrony/chrony.conf.ucf-old", "pool a\n")
        grub = self.put("etc/default/grub", "GRUB_TIMEOUT=0\n")
        offer = self.put("etc/default/grub.ucf-dist", "GRUB_TIMEOUT=10\n")
        self.put("etc/sudoers", "root ALL=(ALL) ALL\n")
        old = self.put("etc/sudoers.dpkg-old", "someone ALL=(ALL) ALL\n")
        self.put("etc/sudoers.bak", "someone ALL=(ALL) ALL\n")
        rule = {"type": "prompt_copies", "dirs": [str(self.tmp / "etc")]}
        with mock.patch.object(mod, "shipped_checksums", return_value={}):
            self.assertEqual(mod.match_rule(rule), sorted([same, old]))
            self.assertEqual(mod.match_rule(rule, {grub}), sorted([same, old, offer]), "a role writes it")
        import hashlib

        md5 = hashlib.md5(Path(grub).read_bytes(), usedforsecurity=False).hexdigest()
        with mock.patch.object(mod, "shipped_checksums", return_value={grub: md5}):
            self.assertEqual(mod.match_rule(rule), sorted([same, old, offer]))

    def test_shipped_checksums_read_dpkg_and_ucf(self):
        out = " /etc/a.conf 0123\n /etc/gone.conf 4567 obsolete\n\n /etc/b.conf 89ab\n"
        hashfile = self.put("ucf/hashfile", "cdef  /etc/default/grub\n")
        run = mock.Mock(return_value=mock.Mock(stdout=out))
        (self.tmp / "dpkg/info").mkdir(parents=True)
        with (
            mock.patch.object(pf, "UCF_HASHFILE", hashfile),
            mock.patch.object(pf, "DPKG_INFO", str(self.tmp / "dpkg/info")),
        ):
            self.assertEqual(
                pf.shipped_checksums(run),
                {"/etc/a.conf": "0123", "/etc/b.conf": "89ab", "/etc/default/grub": "cdef"},
            )

    def test_shipped_checksums_read_rpm_s_config_files_where_dpkg_is_not(self):
        sha = "ab" * 32
        out = (
            f"cn {sha} /etc/ssh/sshd_config\n"  # %config(noreplace)
            f"c {sha} /etc/with space.conf\n"
            f" {sha} /usr/bin/ssh\n"  # no flags: not a configuration file
            "c  /etc/ssh\n"  # a directory: no digest
            "cmng  /etc/crypto-policies/back-ends/gnutls.config\n"  # a ghost
        )
        run = mock.Mock(return_value=mock.Mock(stdout=out))
        with mock.patch.object(pf, "DPKG_INFO", str(self.tmp / "no/dpkg")):
            self.assertEqual(
                pf.shipped_checksums(run), {"/etc/ssh/sshd_config": sha, "/etc/with space.conf": sha}
            )
        self.assertEqual(run.call_args.args[0][:2], ["rpm", "-qa"])

    def test_the_rhel_family_s_trees_are_read_by_their_own_names(self):
        # Rocky Linux 9: pip's compiled modules under lib64, perl's trees by major.minor,
        # its interpreter by the whole version (perl5.32.1).
        rules = {r["name"]: r for r in role_defaults("stale_files")["stale_files_host_rules"]}
        perl = rules["perl modules of a release no longer installed (perl5)"]
        self.put("share/perl5/5.32/Foo.pm")
        self.put("share/perl5/5.40/Foo.pm")
        self.put("bin/perl5.40.2", "ELF", 0o755)
        rule = {
            **perl,
            "glob": str(self.tmp / "share/perl5/*"),
            "interpreter": [str(self.tmp / "bin") + "/" + os.path.basename(p) for p in perl["interpreter"]],
        }
        self.assertEqual(mod.match_rule(rule), [str(self.tmp / "share/perl5/5.32")])
        python = rules["python of a release no longer installed (lib64)"]
        self.put("lib64/python3.9/site-packages/x.so")
        self.put("lib64/python3.12/site-packages/x.so")
        self.put("bin/python3.12", "ELF", 0o755)
        tool = self.put("bin/tool", f"#!{self.tmp}/bin/python3.9\n", 0o755)
        rule = {
            **python,
            "glob": str(self.tmp / "lib64/python3.*"),
            "interpreter": [str(self.tmp / "bin") + "/" + os.path.basename(p) for p in python["interpreter"]],
            "dirs": [str(self.tmp / "bin")],
        }
        self.assertEqual(mod.match_rule(rule), sorted([str(self.tmp / "lib64/python3.9"), tool]))

    def dpkg(self, registry):
        """A Debian host's databases: dpkg's (one package, one file) and ucf's REGISTRY,
        whichever packaging the host running the test has (ucf is read on Debian only)."""
        self.put("dpkg/info/pkg.list", "/usr/bin/pkg\n")
        patches = [mock.patch.object(pf, "DPKG_INFO", str(self.tmp / "dpkg/info")),
                   mock.patch.object(pf, "UCF_REGISTRY", str(registry))]  # fmt: skip
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_ucf_kept_configuration_counts_as_owned(self):
        self.dpkg(self.put("ucf/registry", "openssh-server \t /etc/ssh/sshd_config\n"))
        self.assertIn("/etc/ssh/sshd_config", mod.owned_paths())

    def test_a_name_that_is_not_utf8_is_owned_as_the_os_spells_it(self):
        # A package's file named in Latin-1: read with errors="replace" it would not equal
        # the name os.walk yields, count as unowned and be removed by a matching rule.
        name = os.fsencode(str(self.tmp)) + b"/caf\xe9.conf"
        open(name, "wb").close()
        (self.tmp / "ucf").mkdir()
        registry = self.tmp / "ucf" / "registry"
        registry.write_bytes(b"pkg \t " + name + b"\n")
        self.dpkg(registry)
        owned = mod.owned_paths()
        walked = [p for p in mod.files_in([str(self.tmp)]) if p.endswith(".conf")]
        self.assertEqual(walked, [os.fsdecode(name)])
        self.assertTrue(mod.owned_below(walked[0], owned))

        # A library path in Latin-1 that exists keeps its ld.so.conf.d file.
        lib = os.fsencode(str(self.tmp)) + b"/lib\xe9"
        os.mkdir(lib)
        (self.tmp / "ld").mkdir()
        (self.tmp / "ld" / "x.conf").write_bytes(lib + b"\n")
        self.assertEqual(mod.match_rule({"type": "ld_conf", "dirs": [str(self.tmp / "ld")]}), [])

    def test_what_a_staged_install_lists_counts_as_owned(self):
        manifests = self.tmp / "source-builds"
        self.put(
            "source-builds/lmod.json",
            '{"files": ["/usr/local/share/zsh/site-functions/ml"], "dirs": ["/opt/lmod"]}',
        )
        self.put("source-builds/lmod.json.tmp", '{"files": ["/elsewhere"]}')
        owned = mod.staged_paths(str(manifests))
        self.assertEqual(owned, {"/usr/local/share/zsh/site-functions/ml", "/opt/lmod"})
        # 2026-12-30: the record beside a program built from source read as a change by hand.
        program = self.put("sbin/built")
        record = self.put("sbin/built.built-from")
        self.put("sbin/other.built-from")
        self.put("source-builds/built.json", json.dumps({"files": [str(program)], "dirs": []}))
        self.assertEqual(mod.staged_paths(str(manifests)) - owned, {str(program), str(record)})
        self.assertEqual(mod.staged_paths(str(self.tmp / "absent")), set())
        self.assertEqual(mod.staged_paths(None), set())

    def test_kernel_trees_never_take_the_running_kernel(self):
        running = mod.os.uname().release
        old = self.put("modules/5.15.0-1-generic/modules.dep")
        self.put(f"modules/{running}/modules.dep")
        rule = {"type": "kernel_trees", "dirs": [str(self.tmp / "modules")]}
        self.assertEqual(mod.match_rule(rule), [str(Path(old).parent)])

    def test_a_kernel_there_to_boot_keeps_its_modules(self):
        # Built by hand and waiting for the reboot: it came up with no module to load.
        self.put("modules/6.9.0-mine/modules.dep")
        self.put("modules/6.8.0-own/vmlinuz")
        gone = self.put("modules/6.7.0-gone/modules.dep")
        self.put("boot/vmlinuz-6.9.0-mine")
        rule = {"type": "kernel_trees", "dirs": [str(self.tmp / "modules")], "boot": str(self.tmp / "boot")}
        self.assertEqual(mod.match_rule(rule), [str(Path(gone).parent)])

    def test_a_library_path_on_a_filesystem_not_mounted_now_stays(self):
        self.put("ld/apps.conf", f"{self.tmp}/apps/lib\n")
        gone = self.put("ld/old.conf", f"{self.tmp}/old/lib\n")
        fstab = self.put("fstab", f"# {self.tmp}/old\nserver:/apps {self.tmp}/apps nfs defaults 0 0\n")
        rule = {"type": "ld_conf", "dirs": [str(self.tmp / "ld")], "fstab": fstab}
        self.assertEqual(mod.match_rule(rule), [gone])

    def test_a_library_path_goes_once_every_directory_is_gone(self):
        lib = self.tmp / "cuda-12.4" / "lib64"
        lib.mkdir(parents=True)
        gone = self.put("ld/cuda-11-8.conf", f"{self.tmp}/cuda-11.8/lib64\n# a comment\n")
        self.put("ld/cuda-12-4.conf", f"{self.tmp}/cuda-11.8/lib64\n{lib}\n")
        self.put("ld/empty.conf", "# nothing listed\n")
        self.put("ld/README", f"{self.tmp}/nowhere\n")
        rule = {"type": "ld_conf", "dirs": [str(self.tmp / "ld")]}
        self.assertEqual(mod.match_rule(rule), [gone])

    def test_a_source_built_interpreter_keeps_its_tree(self):
        # `make altinstall` puts python3.13 in /usr/local/bin and its standard library in
        # /usr/local/lib/python3.13; read against /usr/bin alone the library was dead.
        self.put("local/lib/python3.13/os.py")
        self.put("local/lib/python3.10/dist-packages/x.py")
        self.put("local/bin/python3.13", "ELF", 0o755)
        pip = self.put("local/bin/pip3.13", "#!/usr/local/bin/python3.13\n", 0o755)
        old = self.put("local/bin/tool", f"#!{self.tmp}/local/bin/python3.10\n", 0o755)
        [rule] = [
            r
            for r in role_defaults("stale_files")["stale_files_host_rules"]
            if r.get("glob") == "/usr/local/lib/python3.*"
        ]
        rule = {
            **rule,
            "glob": str(self.tmp / "local/lib/python3.*"),
            "interpreter": [str(self.tmp) + p.replace("/usr", "", 1) for p in rule["interpreter"]],
            "dirs": [str(self.tmp / "local/bin")],
        }
        found = mod.match_rule(rule)
        self.assertEqual(found, sorted([str(self.tmp / "local/lib/python3.10"), old]))
        self.assertNotIn(pip, found)
        for r in role_defaults("stale_files")["stale_files_host_rules"]:
            if r["type"] == "runtime":
                self.assertTrue(any(p.startswith("/usr/local/bin/") for p in r["interpreter"]), r["name"])
        with self.assertRaisesRegex(ValueError, "empty interpreter"):
            mod.match_rule({**rule, "interpreter": []})

    def test_a_package_database_that_does_not_answer_owns_nothing_never(self):
        # rpm with a damaged database exits 1 (or 0) with nothing on standard output: read
        # as "nothing is owned", every kernel's module tree but the running one went.
        cases = {
            "exit 1": subprocess.CompletedProcess([], 1, "", "error: cannot open Packages database\n"),
            "exit 0, error": subprocess.CompletedProcess([], 0, "", "error: rpmdb: BDB0113 failed\n"),
            "exit 0, nothing": subprocess.CompletedProcess([], 0, "", ""),
        }
        for case, done in cases.items():
            with (
                self.subTest(case),
                mock.patch.object(pf.os.path, "isdir", return_value=False),
                mock.patch.object(pf.subprocess, "run", return_value=done),
            ):
                with self.assertRaisesRegex(pf.Unread, "rpm"):
                    pf.owned_paths()
        answered = subprocess.CompletedProcess([], 0, "/usr/bin/x\n(contains no files)\n", "")
        with (
            mock.patch.object(pf.os.path, "isdir", return_value=False),
            mock.patch.object(pf.subprocess, "run", return_value=answered),
        ):
            self.assertEqual(pf.owned_paths(), {"/usr/bin/x"})
        with (
            mock.patch.object(pf.os.path, "isdir", return_value=False),
            mock.patch.object(pf.subprocess, "run", side_effect=FileNotFoundError(2, "No such file")),
        ):
            self.assertEqual(pf.owned_paths(), set(), "neither dpkg nor rpm: nothing is owned")
        # dpkg's: a database whose lists are gone owns nothing either.
        info = self.tmp / "info"
        info.mkdir()
        real_isdir = os.path.isdir
        with (
            mock.patch.object(
                pf.os.path, "isdir", lambda p: True if p == "/var/lib/dpkg/info" else real_isdir(p)
            ),
            mock.patch.object(pf.os, "listdir", lambda p: []),
        ):
            with self.assertRaisesRegex(pf.Unread, "dpkg"):
                pf.owned_paths()

    def test_merged_usr_names_one_path(self):
        """dpkg lists a newer kernel under /usr/lib/modules; its tree under /lib is owned."""
        with mock.patch.object(pf, "MERGED", ("/lib", "/bin")):
            owned = {mod.canonical("/usr/lib/modules/6.14.0-1-generic/kernel/x.ko")}
            self.assertTrue(mod.owned_below("/lib/modules/6.14.0-1-generic", owned))
            self.assertTrue(mod.owned_below("/usr/lib/modules/6.14.0-1-generic", owned))
            self.assertEqual(mod.canonical("/libexec/x"), "/libexec/x")
            self.assertFalse(mod.owned_below("/lib/modules/5.15.0-1-generic", owned))


class LinkerCache(unittest.TestCase):
    """A removal that takes a shared library or a linker path file asks for ldconfig."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)

    def put(self, rel):
        path = self.tmp / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
        return str(path)

    def test_a_library_or_a_tree_holding_one(self):
        self.assertTrue(mod.linker_touched([self.put("lib/libmecab.so.2.0.0")]))
        self.assertTrue(mod.linker_touched([self.put("lib/libav.so")]))
        self.put("tree/sub/libfoo.so.1")
        self.assertTrue(mod.linker_touched([str(self.tmp / "tree")]))
        self.assertTrue(mod.linker_touched(["/etc/ld.so.conf.d/cuda-12-4.conf"]))

    def test_no_library_no_ldconfig(self):
        self.put("docs/README")
        self.assertFalse(
            mod.linker_touched(
                [
                    self.put("lib/libmecab.a"),
                    self.put("lib/libmecab.la"),
                    self.put("share/man/man1/ffmpeg.1"),
                    str(self.tmp / "docs"),
                ]
            )
        )
        self.assertFalse(mod.linker_touched([self.put("lib/python3.12/site.so.py")]))


class ObsoleteConffiles(unittest.TestCase):
    """Conffiles a package's later version no longer ships: the ones as shipped go."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)

    def put(self, name, text):
        path = self.tmp / name
        path.write_text(text)
        return str(path)

    def plan(self, marked, lists, ucf=()):
        md5 = {p: (pkg, hashlib.md5(shipped.encode()).hexdigest()) for p, (pkg, shipped) in marked.items()}
        rule = {"name": "obsolete", "type": "obsolete_conffiles", "packages": ["fail2ban"]}
        with mock.patch.object(pf, "obsolete_conffiles", return_value=md5), \
                mock.patch.object(pf, "listed_by", return_value=lists), \
                mock.patch.object(pf, "ucf_paths", return_value=set(ucf)):  # fmt: skip
            owned = {p for paths in lists.values() for p in paths} | set(marked)
            return mod.plan([rule], owned, [])[0].get("obsolete", [])

    def test_as_shipped_goes_changed_or_held_stays(self):
        same = self.put("defaults-debian.conf", "a")
        changed = self.put("paths-arch.conf", "local edit")
        other = self.put("moved.conf", "b")
        kept = self.put("ucf.conf", "c")
        marked = {same: ("fail2ban", "a"), changed: ("fail2ban", "a"), other: ("fail2ban", "b"),
                  kept: ("fail2ban", "c"), str(self.tmp / "gone.conf"): ("fail2ban", "d")}  # fmt: skip
        lists = {same: {"fail2ban"}, changed: {"fail2ban"}, other: {"fail2ban", "fail2ban-extra"},
                 kept: {"fail2ban"}}  # fmt: skip
        self.assertEqual(self.plan(marked, lists, ucf=[kept]), [same])

    def test_the_rule_names_its_packages(self):
        with self.assertRaises(mod.RuleError):
            mod.plan([{"name": "x", "type": "obsolete_conffiles", "packages": []}], set(), [])


if __name__ == "__main__":
    unittest.main()
