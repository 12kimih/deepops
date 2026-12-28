"""plugins/action/repo_package.py, run by Ansible on localhost under --check.

A package unknown to apt fails as apt does, unless a repository the same run adds is
pending (package_repos_unrefreshed): then the install is previewed as a change. A package
apt knows is apt's own result either way. With removals pending (host_baseline_unremoved)
a failed install is asked of apt again on dpkg's status without them: the host as the
run's removal leaves it."""

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
import host_guard  # noqa: E402
import unrecorded  # noqa: E402
from ansible_yaml import role_defaults  # noqa: E402

PLAYBOOK = Path(sys.executable).with_name("ansible-playbook")
spec = importlib.util.spec_from_file_location("repo_package", ROOT / "plugins" / "action" / "repo_package.py")
rp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rp)

PLAY = """
- hosts: localhost
  gather_facts: false
  tasks:
    - name: Unknown, nothing pending
      repo_package: {use: apt, name: deepops-no-such-package, state: present}
      register: unknown
      ignore_errors: true
    - ansible.builtin.set_fact:
        package_repos_unrefreshed: [example]
    - name: Unknown, a repository pending (the package manager found by itself)
      repo_package: {name: deepops-no-such-package, state: present}
      register: pending
    - name: Known and installed
      repo_package: {use: apt, name: dpkg, state: present}
      register: known
    - ansible.builtin.set_fact:
        package_repos_unrefreshed: []
        host_baseline_unremoved: [deepops-no-such-leftover]
    - name: Unknown, a removal pending
      repo_package: {use: apt, name: deepops-no-such-package, state: present}
      register: after_removal
      ignore_errors: true
    - name: Known, refusing what it would not bring
      repo_package: {use: apt, name: dpkg, state: present, refuse: ["linux-image-"], refuse_reason: kernels}
      register: refusing
    - name: A refusal needs its reason
      repo_package: {use: apt, name: dpkg, state: present, refuse: ["linux-image-"]}
      register: no_reason
      ignore_errors: true
    - ansible.builtin.assert:
        that:
          - unknown is failed
          - pending is changed and pending is not failed
          - "'from example' in pending.diff.prepared"
          - known is not changed and known is not failed
          - after_removal is failed
          - "'apt still refuses' in after_removal.msg"
          - refusing is not failed and refusing is not changed
          - no_reason is failed and 'refuse_reason' in no_reason.msg
          # What the installs named, for the host's record: not the one that failed.
          - >-
            ansible_facts.deepops_packages_named.names | dict2items | map(attribute='value') | flatten
            | unique | sort == ['deepops-no-such-package', 'dpkg']
          - ansible_facts.deepops_packages_named.names | length == 1
"""


@unittest.skipUnless(Path("/usr/bin/apt-get").exists(), "needs apt")
class RepoPackage(unittest.TestCase):
    def test_a_pending_repository_turns_the_failure_into_a_preview(self):
        with tempfile.TemporaryDirectory() as tmp:
            play = Path(tmp) / "play.yml"
            play.write_text(PLAY)
            done = subprocess.run(
                [str(PLAYBOOK), "-i", "localhost,", "-c", "local", "--check", str(play)],
                cwd=ROOT, capture_output=True, text=True, env=unrecorded.env(), timeout=unrecorded.TIMEOUT,
            )  # fmt: skip
            self.assertEqual(done.returncode, 0, done.stdout[-3000:] + done.stderr[-2000:])

    def test_package_files_are_one_transaction(self):
        """`files`: two packages that need each other at one version, previewed by apt
        together; a file that cannot be installed is refused with apt's reason."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for name, needs in (
                ("jp-base", ""),
                ("jp-caps", "Depends: jp-base (= 2)\n"),
                ("jp-broken", "Depends: deepops-no-such-package\n"),
            ):
                (base / name / "DEBIAN").mkdir(parents=True)
                (base / name / "DEBIAN/control").write_text(
                    f"Package: {name}\nVersion: 2\nArchitecture: all\nMaintainer: t <t@example.com>\n"
                    f"{needs}Description: test\n"
                )
                subprocess.run(["dpkg-deb", "-b", str(base / name), str(base / f"{name}.deb")],
                               check=True, capture_output=True, timeout=bounds.CHILD)  # fmt: skip
            (base / "play.yml").write_text(FILES.replace("BASE", tmp))
            done = subprocess.run(
                [str(PLAYBOOK), "-i", "localhost,", "-c", "local", "--check", str(base / "play.yml")],
                cwd=ROOT, capture_output=True, text=True, env=unrecorded.env(), timeout=unrecorded.TIMEOUT,
            )  # fmt: skip
            self.assertEqual(done.returncode, 0, done.stdout[-3000:] + done.stderr[-2000:])

    def test_the_transaction_never_removes_first(self):
        argv = rp.files_argv(["/a.deb", "/b.deb"], "DeepOps::Run")
        self.assertEqual(argv[-3:], ["install", "/a.deb", "/b.deb"])
        self.assertIn("DeepOps::Run=repo_package", argv)
        self.assertIn("-s", rp.files_argv(["/a.deb"], "DeepOps::Run", simulate=True))
        self.assertIn("DPkg::Lock::Timeout=45", rp.files_argv(["/a.deb"], "DeepOps::Run", wait="45"))
        self.assertIn("Dpkg::Options::=--force-confold", argv)
        self.assertEqual(rp.KEEP_CONFFILE, role_defaults("deepops_paths")["deepops_dpkg_conffile_option"])


FILES = """
- hosts: localhost
  gather_facts: false
  tasks:
    - repo_package: {use: apt, files: [BASE/jp-caps.deb, BASE/jp-base.deb]}
      register: both
    - repo_package: {use: apt, files: [BASE/jp-broken.deb]}
      register: broken
      ignore_errors: true
    - repo_package: {use: apt, files: [relative.deb]}
      register: relative
      ignore_errors: true
    - ansible.builtin.assert:
        that:
          - both is changed and both.repo_package_installs | sort == ['jp-base', 'jp-caps']
          - ansible_facts.deepops_packages_named.names.values() | flatten | sort == ['jp-base', 'jp-caps']
          - broken is failed and 'deepops-no-such-package' in broken.msg
          - relative is failed
"""

STATUS = """Package: keep
Status: install ok installed
Architecture: amd64

Package: old
Status: install ok installed
Architecture: i386

Package: old
Status: install ok installed
Architecture: amd64

Package: native
Status: install ok installed
Architecture: all

Package: other-arch
Status: install ok installed
Architecture: i386
"""


class Refuse(unittest.TestCase):
    def test_a_refused_package_is_named_with_the_reason(self):
        installs = [
            "libnvidia-gl-580-server",
            "linux-image-6.8.0-151-generic",
            "linux-modules-6.8.0-151-generic",
        ]
        self.assertEqual(rp.refused_in(installs, ["linux-image-"]), ["linux-image-6.8.0-151-generic"])
        self.assertEqual(rp.refused_in(["linux-image-x:amd64"], ["linux-image-x$"]), ["linux-image-x:amd64"])
        self.assertEqual(rp.refused_in(installs, []), [])
        failed = rp.refusal(["linux-image-6.8.0-151-generic"], "kernels change everywhere at once")
        self.assertTrue(failed["failed"])
        self.assertIn("linux-image-6.8.0-151-generic", failed["msg"])
        self.assertIn("kernels change everywhere at once", failed["msg"])


class Present(unittest.TestCase):
    """An install of what the host has already asks nothing of the package manager."""

    def test_only_a_plain_request_for_presence_is_read_at_once(self):
        self.assertEqual(
            rp.present_names({"name": ["sssd", "oddjob"], "state": "present"}), ["sssd", "oddjob"]
        )
        self.assertEqual(rp.present_names({"name": "a, b", "lock_timeout": 600}), ["a", "b"])
        for more in (
            {"name": "sssd", "state": "latest"},
            {"name": "sssd", "update_cache": True},
            {"name": "sssd", "state": "absent"},
            {"name": ["sssd", "@group"]},
            {"name": ["/tmp/x.rpm"]},
            {"name": ["kmod-*"]},
            {"name": ["pkg=1.2"]},
            {"name": ["pkg:i386"]},
            {"name": []},
            {"deb": "/tmp/x.deb"},
        ):
            self.assertEqual(rp.present_names(more), [], more)

    def test_every_name_must_be_an_installed_packages_own(self):
        self.assertTrue(rp.all_present("dnf", ["sssd", "munge"], "sssd user\n\nmunge dependency\n"))
        self.assertFalse(rp.all_present("dnf", ["sssd", "munge"], "sssd user\n"))
        self.assertFalse(rp.all_present("dnf", ["kernel-5.14.0"], "kernel user\n"))
        self.assertFalse(rp.all_present("dnf", ["sssd"], ""))
        self.assertTrue(rp.all_present("apt", ["munge"], "munge manual\n"))
        # apt's module marks what is there as another package's dependency: it runs.
        self.assertFalse(rp.all_present("apt", ["munge"], "munge manual\nmunge auto\n"))
        self.assertTrue(rp.all_present("apt", ["munge"], "munge manual\nmunge auto\n", automatic=True))
        self.assertFalse(rp.all_present("apt", ["munge"], "", automatic=True))

    def test_the_hosts_own_database_is_read(self):
        use, name = ("apt", "dpkg") if Path("/usr/bin/apt-get").exists() else ("dnf", "rpm")
        if use == "dnf" and not Path("/usr/bin/dnf").exists():
            self.skipTest("needs apt or dnf")
        for names, installed in (([name], True), ([name, "deepops-no-such-package"], False)):
            out = subprocess.run(
                ["/bin/sh", "-c", rp.present_command(use, names)],
                capture_output=True,
                text=True,
                timeout=bounds.CHILD,
            ).stdout
            self.assertEqual({line.split()[0] for line in out.splitlines() if line} >= set(names), installed)


class Own(unittest.TestCase):
    """A package a dnf task names is the host's own, not a dependency left behind."""

    def test_only_specs_of_installed_packages_are_asked(self):
        self.assertEqual(
            rp.dnf_specs(["mariadb-server", "@nvidia-driver:620-open", "/tmp/x.rpm", "https://h/x.rpm", "kmod-*", "kernel-devel-matched-5.14.0-611.55.1.el9_7.x86_64"]),
            ["mariadb-server", "kernel-devel-matched-5.14.0-611.55.1.el9_7.x86_64"],
        )  # fmt: skip
        self.assertEqual(rp.dnf_specs("a, b"), ["a", "b"])

    def test_dependencies_are_marked_and_the_user_s_and_unknown_are_not(self):
        # dnf4 ends each line itself (blank lines between), dnf5 does not.
        out = "mariadb-server dependency\n\npython3-PyMySQL user\n\nlibx weak-dependency\nrpm-only unknown\n"
        self.assertEqual(rp.dependencies_of(out), ["mariadb-server", "libx"])
        self.assertEqual(rp.dependencies_of(""), [])


class PreviewVerdict(unittest.TestCase):
    """A real run's stop before it installs, from the apt module's preview."""

    def test_a_failed_preview_stops_the_run(self):
        # It said nothing of what the install brings; installing then brought the refused.
        got = rp.preview_verdict(
            {"failed": True, "msg": "E: held broken packages"}, "apt", ["linux-image-"], "r", [], set()
        )
        self.assertTrue(got["failed"])
        self.assertIn("apt's preview", got["msg"])
        self.assertIn("nothing was installed: E: held broken packages", got["msg"])

    def test_refused_and_held_stop_and_a_clean_preview_goes_on(self):
        sim = {"stdout": "Inst linux-image-9 (9 archive)\nInst mariadb-server [1] (2 archive)\n"}
        self.assertEqual(rp.preview_verdict(sim, "apt", ["linux-image-"], "r", [], set())["repo_package_refused"],
                         ["linux-image-9"])  # fmt: skip
        self.assertEqual(rp.preview_verdict(sim, "apt", [], "", ["mariadb-*"], set())["repo_package_held"],
                         ["mariadb-server"])  # fmt: skip
        self.assertIsNone(rp.preview_verdict(sim, "apt", ["nvidia-"], "r", ["mariadb-*"], {"mariadb-server"}))

    def test_dnf_is_judged_by_its_modules_transaction(self):
        # ansible.builtin.dnf lists dnf's install set and remove set: an upgrade is the new
        # version installed and the old one removed (module_utils/dnf_transaction.py).
        dnf = {"results": [
            "Installed: kernel-core-5.14.0-611.el9.x86_64",
            "Installed: mariadb-server-3:10.11.11-1.el9.x86_64",
            "Removed: mariadb-server-3:10.11.10-1.el9.x86_64",
            "Installed /var/cache/deepops/x.rpm",
        ]}  # fmt: skip
        self.assertEqual(rp.installs_in("dnf", dnf), ["kernel-core", "mariadb-server"])
        self.assertEqual(rp.preview_verdict(dnf, "dnf", ["kernel-"], "r", [], set())["repo_package_refused"],
                         ["kernel-core"])  # fmt: skip
        self.assertEqual(rp.preview_verdict(dnf, "dnf", [], "", ["mariadb-*"], set())["repo_package_held"],
                         ["mariadb-server"])  # fmt: skip
        self.assertIsNone(rp.preview_verdict(dnf, "dnf", ["nvidia-"], "r", ["mariadb-*"], {"mariadb-server"}))
        failed = rp.preview_verdict({"failed": True, "msg": "No match"}, "dnf", [], "", ["x"], set())
        self.assertIn("dnf's preview", failed["msg"])

    def test_unchecked_files_bring_nothing_from_a_repository(self):
        # Package files dnf checks no signature of are installed without the module's
        # check, which would let a repository package in the same transaction through too.
        dnf = {"results": [
            "Installed: enroot-hardened-4.2.1-1.el8.x86_64",
            "Installed: enroot-hardened+caps-4.2.1-1.el8.x86_64",
            "Removed: enroot-4.2.1-1.el8.x86_64",
            "Installed: parallel-20260922-2.el9.noarch",
        ]}  # fmt: skip
        files = ["enroot-hardened", "enroot-hardened+caps"]
        self.assertEqual(rp.unchecked_others(rp.installs_in("dnf", dnf), files), ["parallel"])
        dnf["results"].pop()
        self.assertEqual(rp.unchecked_others(rp.installs_in("dnf", dnf), files), [])


class Downloads(unittest.TestCase):
    """What an install brings is downloaded first, in time (plugins/packages/bounded.sh)."""

    DNF = {"results": ["Installed: big-2:1-1.noarch", "Removed: big-0-1.noarch", "Installed /tmp/x.rpm"]}

    def install(self, *answers, use="dnf", previewed=None, looks=()):
        """What _install returns, and the (module, arguments) it ran, each given its answer of
        ANSWERS (the module's own is a change where none is left). LOOKS: what each new look at
        the install finds, the last for all after it, or what stops it ("failed" in it)."""
        action = object.__new__(rp.ActionModule)
        action._templar, ran, answers = mock.Mock(), [], list(answers)
        previewed = self.DNF if previewed is None else previewed
        looks = list(looks) or [previewed]
        action._execute_module = lambda module_name, module_args, task_vars: (
            ran.append((module_name.rpartition(".")[2], module_args))
            or (answers.pop(0) if answers else {"changed": True})
        )

        def look():
            found = looks.pop(0) if len(looks) > 1 else looks[0]
            return found, found if found.get("failed") else None

        with mock.patch.object(rp, "task_var", lambda templar, task_vars, name, default: default):
            done = action._install(use, {"name": ["big"]}, previewed, look, {})
        return done, ran

    def test_the_transaction_the_module_resolved_is_fetched_then_installed_from_the_cache(self):
        done, ran = self.install({"rc": 0})
        self.assertEqual(done, {"changed": True})
        (fetch, line), (use, args) = ran
        self.assertEqual((fetch, use, args), ("command", "dnf", {"name": ["big"], "cacheonly": True}))
        self.assertEqual(line["argv"][3:6], ["bounded", "3600", "--fetch"])
        self.assertEqual(line["argv"][-2:], ["install", "big-2:1-1.noarch"])

    def test_a_download_not_through_in_time_installs_nothing(self):
        done, ran = self.install({"rc": 124, "failed": True, "stderr": "bounded: not downloaded"})
        self.assertEqual(done, {"failed": True, "changed": False, "msg": "bounded: not downloaded"})
        self.assertEqual(len(ran), 1)

    def test_any_other_trouble_is_left_for_the_module_to_name(self):
        self.assertEqual(self.install({"rc": 1, "failed": True})[1][1], ("dnf", {"name": ["big"]}))

    NEWER = {"results": ["Installed: big-3:1-1.noarch"]}
    LACKS = {
        "failed": True,
        "changed": False,
        "msg": 'Some packages have invalid cache, but cannot be downloaded due to "--cacheonly" option',
    }

    def fetched(self, ran):
        """The packages each download of RAN asked for."""
        return [args["argv"][-1] for name, args in ran if name == "command"]

    def test_an_index_that_changed_after_the_preview_is_previewed_and_fetched_once_more(self):
        done, ran = self.install({"rc": 0}, self.LACKS, {"rc": 0}, looks=[self.NEWER])
        self.assertEqual(self.fetched(ran), ["big-2:1-1.noarch", "big-3:1-1.noarch"])
        self.assertEqual(ran[-1], ("dnf", {"name": ["big"], "cacheonly": True}))
        self.assertTrue(done["changed"])
        self.assertIn("index changed", done["msg"])

    def test_an_index_that_changes_each_time_ends_after_the_second(self):
        looks = [self.NEWER, self.shown("dnf", 4)]
        done, ran = self.install({"rc": 0}, self.LACKS, {"rc": 0}, self.LACKS, looks=looks)
        self.assertTrue(done["failed"])
        self.assertRegex(done["msg"], "index changed.*nothing was installed")
        self.assertEqual(len(ran), 4)

    def test_what_the_new_index_brings_is_judged_before_it_is_fetched(self):
        refused = {"failed": True, "msg": "the install would bring kernel"}
        for use, first in (("dnf", self.LACKS), ("apt", None)):
            answers = [a for a in ({"rc": 0}, first) if a]
            done, ran = self.install(*answers, use=use, previewed=self.shown(use, 1), looks=[refused])
            self.assertEqual(done, refused)
            self.assertEqual(len(self.fetched(ran)), 1)

    def test_a_cache_that_lacks_a_package_of_the_same_index_is_not_called_a_changed_one(self):
        done, _ = self.install({"rc": 0}, self.LACKS, {"rc": 0})
        self.assertTrue(done["changed"])
        self.assertNotIn("index changed", done["msg"])

    def shown(self, use, version):
        """USE's preview of an install that brings big at VERSION."""
        if use == "apt":
            return {"stdout": f"Inst big ({version} Ubuntu:24.04/noble [amd64])\n"}
        return {"results": [f"Installed: big-{version}-1.noarch"]}

    def test_apt_installs_only_what_it_still_says_after_the_download(self):
        one, two, three = (self.shown("apt", v) for v in (1, 2, 3))
        done, ran = self.install({"rc": 0}, use="apt", previewed=one)
        self.assertEqual((done, self.fetched(ran)), ({"changed": True}, ["big=1"]))
        done, ran = self.install({"rc": 0}, {"rc": 0}, use="apt", previewed=one, looks=[two])
        self.assertEqual((self.fetched(ran), ran[-1][0]), (["big=1", "big=2"], "apt"))
        self.assertIn("index changed", done["msg"])
        # A version the new lists no longer hold is one apt-get does not find: rc 100.
        done, ran = self.install({"rc": 100}, {"rc": 0}, use="apt", previewed=one, looks=[two])
        self.assertEqual((self.fetched(ran), done["changed"]), (["big=1", "big=2"], True))
        done, ran = self.install({"rc": 0}, {"rc": 0}, use="apt", previewed=one, looks=[two, three])
        self.assertEqual((done["failed"], [name for name, _ in ran]), (True, ["command", "command"]))
        self.assertIn("nothing was installed", done["msg"])

    def test_an_install_another_process_made_meanwhile_is_left_to_the_module(self):
        done, ran = self.install({"rc": 0}, use="apt", previewed=self.shown("apt", 1), looks=[{"stdout": ""}])
        self.assertEqual((len(self.fetched(ran)), ran[-1][0]), (1, "apt"))
        self.assertEqual(done, {"changed": True})

    def test_a_transaction_that_brings_nothing_is_the_modules_alone(self):
        action = {"results": ["Removed: big-0-1.noarch"]}
        self.assertEqual(rp.fetch_argv("dnf", {}, action, 600), [])
        self.assertEqual(rp.fetch_argv("apt", {}, {"stdout": "Remv big [1]\n"}, 600), [])

    def test_dnf_reads_the_repositories_the_task_names(self):
        args = {
            "enablerepo": "crb",
            "disablerepo": ["a", "b"],
            "disable_excludes": "all",
            "disable_gpg_check": True,
        }
        line = rp.fetch_argv("dnf", args, self.DNF, 600)
        for option in ("--enablerepo=crb", "--disablerepo=a,b", "--disableexcludes=all", "--nogpgcheck"):
            self.assertIn(option, line)

    def test_apt_fetches_each_package_at_the_version_simulated(self):
        out = (
            "Inst big [1-1] (1-2 Ubuntu:24.04/noble-updates [amd64])\n"
            "Inst libx:i386 (2:3.4 Ubuntu:24.04/noble [i386]) []\nConf big (1-2 Ubuntu:24.04/noble-updates [amd64])\n"
        )
        self.assertEqual(rp.apt_specs(out), ["big=1-2", "libx:i386=2:3.4"])


class Simulation(unittest.TestCase):
    def test_the_install_takes_the_tasks_arguments(self):
        self.assertEqual(
            rp.simulation_argv({"name": ["a", "b=1.0"], "install_recommends": False}),
            ["install", "--no-install-recommends", "a", "b=1.0"],
        )
        self.assertEqual(
            rp.simulation_argv({"name": "a, b", "default_release": "noble-backports"}),
            ["install", "-t", "noble-backports", "a", "b"],
        )

    def simulate(self, removals):
        """The command, run against STATUS with dpkg and apt-get standing in: apt-get
        prints its arguments and the status file it was given."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "status").write_text(STATUS)
            (base / "bin").mkdir()
            (base / "bin/dpkg").write_text("#!/bin/sh\necho amd64\n")
            (base / "bin/apt-get").write_text(
                '#!/bin/sh\necho "ARGS $*"\nfor a; do case "$a" in Dir::State::status=*) cat "${a#*=}";; esac; done\n'
            )
            for tool in ("dpkg", "apt-get"):
                (base / "bin" / tool).chmod(0o755)
            command = rp.simulation_command({"name": ["new"]}, removals, status=str(base / "status"))
            env = {**os.environ, "PATH": f"{base / 'bin'}:" + host_guard.path("/usr/bin:/bin")}
            out = subprocess.run(
                ["/bin/sh", "-c", command],
                env=env,
                capture_output=True,
                text=True,
                timeout=bounds.CHILD,
                check=True,
            ).stdout
        return out

    def test_the_removed_packages_are_gone_from_the_status_apt_reads(self):
        out = self.simulate(["old:i386", "native", "absent"])
        self.assertIn("ARGS -s -q -o Dir::State::status=", out)
        self.assertTrue(out.splitlines()[0].endswith(" install new"))
        packages = [line.split(" ", 1)[1] for line in out.splitlines() if line.startswith("Package: ")]
        # old:amd64 stays (only the i386 one goes); a bare name means the native arch or all.
        self.assertEqual(packages, ["keep", "old", "other-arch"])
        self.assertIn("Architecture: amd64", out.split("Package: old", 1)[1].split("\n\n", 1)[0])

    def test_apts_answer_is_the_preview(self):
        failed = {"failed": True, "msg": "held broken packages"}
        ok = rp.with_removals(
            failed, ["old:i386"], {"rc": 0, "stdout": "Remv old:i386 [1]\nInst new (2 archive)\n"}
        )
        self.assertTrue(ok["changed"])
        self.assertNotIn("failed", ok)
        self.assertEqual(ok["diff"]["prepared"], "would install new\n")
        self.assertEqual(ok["repo_package_installs"], ["new"])
        refused = rp.with_removals(failed, ["old"], {"rc": 100, "stdout": "", "stderr": "E: unmet"})
        self.assertTrue(refused["failed"])
        self.assertIn("E: unmet", refused["msg"])

    def test_a_refusal_names_apts_reason_not_the_connections_notice(self):
        # become with a password runs over a pty: apt's own output comes on stdout and
        # ssh's closing notice on stderr, which once hid the reason.
        stdout = (
            "Reading package lists...\nSome packages could not be installed.\n"
            "The following packages have unmet dependencies:\n"
            " libnvidia-gl-580-server : Depends: libnvidia-egl-wayland1\n"
            "E: Unable to correct problems, you have held broken packages.\n"
        )
        simulated = {"rc": 100, "stdout": stdout, "stderr": "Shared connection to host closed.\n"}
        refused = rp.with_removals({"failed": True, "msg": "m"}, ["old:i386"], simulated)
        self.assertIn("libnvidia-gl-580-server : Depends: libnvidia-egl-wayland1", refused["msg"])
        self.assertIn("E: Unable to correct problems", refused["msg"])
        self.assertNotIn("Shared connection", refused["msg"])
        self.assertEqual(refused["repo_package_simulation"]["rc"], 100)

    def test_an_install_names_packages_not_versions_files_or_groups(self):
        self.assertEqual(
            rp.named(["munge", "slurmd=24.05*", "libc6:i386", "munge"]), ["munge", "slurmd", "libc6"]
        )
        self.assertEqual(rp.named("a, b=1 ,c"), ["a", "b", "c"], "apt's comma-separated string")
        self.assertEqual(rp.named(["/var/cache/x/enroot.rpm", "https://e.invalid/a.deb", "x.deb", "*",
                                   "@Development Tools", "kernel-devel-*"]), [])  # fmt: skip
        self.assertEqual(rp.named(None), [])

    @unittest.skipUnless(shutil.which("rpm") and Path("/usr/bin/dnf").exists(), "needs an rpm host")
    def test_a_version_in_a_dnf_spec_is_no_part_of_the_name(self):
        # 2026-12-26: Docker's record named docker-ce-29.10.2, a package no host has, and
        # the installed one read as claimed by nobody.
        def rpm(*args):
            return subprocess.run(["rpm", "-q", "--qf", *args], capture_output=True, text=True).stdout

        bash = rpm("%{VERSION}-%{RELEASE}.%{ARCH}", "bash")
        specs = [f"bash-{bash}", f"bash-{bash.split('-')[0]}", "deepops-none-1.2"]
        plugin = rp.ActionModule.__new__(rp.ActionModule)
        plugin._low_level_execute_command = lambda command, sudoable: {
            "rc": (done := subprocess.run(["sh", "-c", command], capture_output=True, text=True)).returncode,
            "stdout": done.stdout,
        }
        self.assertEqual(
            plugin._without_versions(["rpm", *specs]), ["rpm", "bash", "deepops-none-1.2"], "each once"
        )

    def test_an_install_counts_for_the_roles_that_asked(self):
        class Role:
            def __init__(self, name, *parents):
                self.name, self._parents = name, list(parents)

            def get_name(self, include_role_fqcn=True):
                return self.name

        slurm, docker = Role("slurm"), Role("docker")
        venv = Role("python_venv", slurm, docker)  # a helper both depend on
        repos = Role("package_repos", venv)
        self.assertEqual(rp.owners(slurm, {"slurm"}, "x", ROOT), ["slurm"])
        self.assertEqual(rp.owners(repos, {"slurm", "docker"}, "x", ROOT), ["docker", "slurm"],
                         "the outermost roles, not the helpers between")  # fmt: skip
        nfs = Role("nfs_common", Role("nfs"))
        self.assertEqual(rp.owners(nfs, {"nfs_common", "nfs"}, "x", ROOT), ["nfs", "nfs_common"],
                         "a role the play applies itself counts too, though another depends on it")  # fmt: skip
        self.assertEqual(rp.owners(None, set(), str(ROOT / "playbooks/generic/software.yml"), ROOT),
                         ["playbooks/generic/software.yml"], "a play's own task: its file")  # fmt: skip
        self.assertEqual(rp.owners(None, set(), "/elsewhere/site.yml", ROOT), ["/elsewhere/site.yml"])

    def test_the_note_is_this_runs_alone(self):
        first = rp.noted(None, "1.1", ["slurm"], ["munge"])
        self.assertEqual(first, {"run": "1.1", "names": {"slurm": ["munge"]}})
        more = rp.noted(first, "1.1", ["slurm", "nfs"], ["hwloc"])
        self.assertEqual(more["names"], {"nfs": ["hwloc"], "slurm": ["hwloc", "munge"]})
        self.assertEqual(rp.noted(more, "2.2", ["sshd"], ["openssh-server"]),
                         {"run": "2.2", "names": {"sshd": ["openssh-server"]}},
                         "the fact cache's note of an earlier run is dropped")  # fmt: skip

    def test_installs_are_what_apt_would_install_or_upgrade(self):
        out = "Remv old [1]\nInst a (2 archive [amd64])\nInst b:i386 [1] (2 archive [i386])\nConf a (2)\n"
        self.assertEqual(rp.installs_of(out), ["a", "b:i386"])
        self.assertEqual(rp.installs_of(None), [])


class DnfTransaction(unittest.TestCase):
    """The dnf module's results, read one way (module_utils/dnf_transaction.py)."""

    def test_names_come_from_nevra(self):
        self.assertEqual(rp.dnf_transaction.nevra_name("python3-dnf-plugin-versionlock-4.3.0-24.el9.noarch"),
                         "python3-dnf-plugin-versionlock")  # fmt: skip
        self.assertEqual(
            rp.dnf_transaction.nevra_name("mariadb-server-3:10.11.10-1.el9.x86_64"), "mariadb-server"
        )
        self.assertEqual(rp.dnf_transaction.nevra_name("bare"), "bare")

    def test_a_held_package_counts_when_its_installed_version_goes(self):
        results = ["Installed: glibc-2.34-200.el9.x86_64", "Removed: glibc-2.34-100.el9.x86_64",
                   "Installed: glibc-devel-2.34-200.el9.x86_64", "Removed: slurm-24.11-1.el9.x86_64"]  # fmt: skip
        self.assertEqual(rp.dnf_transaction.held_changes(results, ["glibc*", "slurm*"]), ["glibc", "slurm"])
        self.assertEqual(rp.dnf_transaction.removals(None), [])


class HeldBack(unittest.TestCase):
    """An install that would upgrade or remove a package unattended upgrades hold back
    (os_updates_held_back) is refused, unless the task's role owns that stack."""

    SIMULATION = (
        "Inst libc6 [2.39-0ubuntu8.3] (2.39-0ubuntu8.4 Ubuntu:24.04/noble-updates [amd64])\n"
        "Inst libc6-dev (2.39-0ubuntu8.4 Ubuntu:24.04/noble-updates [amd64])\n"
        "Inst libnvidia-compute-570:amd64 [570.1-0ubuntu1] (570.2-0ubuntu1 x [amd64])\n"
        "Inst mariadb-server [1:10.11.8] (1:10.11.9 x [amd64])\n"
        "Remv slurm-wlm [23.11]\n"
        "Conf libc6 (2.39-0ubuntu8.4 Ubuntu:24.04/noble-updates [amd64])\n"
    )
    HELD = ["libc6*", "*nvidia*", "mariadb-*", "slurm*"]

    def test_upgrades_and_removals_of_held_packages_not_new_installs(self):
        self.assertEqual(rp.held_changes(self.SIMULATION, self.HELD),
                         ["libc6", "libnvidia-compute-570", "mariadb-server", "slurm-wlm"])  # fmt: skip
        self.assertEqual(rp.held_changes("Inst libc6-dev (2.39 x [amd64])\n", self.HELD), [])

    def test_a_role_owns_the_stacks_of_what_it_installs_by_name(self):
        owned = rp.held_owned(["nvidia-driver-570=570.2"], {"package:mariadb-plugin-x": ["slurm"]},
                              {"names": {"lmod": ["slurm-smd"]}}, ["slurm"])  # fmt: skip
        self.assertEqual(owned, {"nvidia-driver-570", "mariadb-plugin-x"})
        changed = rp.held_changes(self.SIMULATION, self.HELD)
        self.assertEqual(rp.held_unowned(changed, self.HELD, owned), ["libc6", "slurm-wlm"])
        self.assertEqual(rp.held_unowned(changed, self.HELD, set()), changed)

    def test_what_an_install_replaces_goes_alone_without_its_stack(self):
        changed = ["systemd", "systemd-timesyncd"]
        self.assertEqual(rp.held_unowned(changed, ["systemd*"], set(), ["systemd-timesyncd"]), ["systemd"])

    def test_the_refusal_names_the_packages_and_the_way_to_upgrade_them(self):
        said = rp.held_refusal(["libc6"])
        self.assertTrue(said["failed"])
        self.assertIn("libc6", said["msg"])
        self.assertIn("os_updates_held_back", said["msg"])
        self.assertIn("package-upgrade.yml", said["msg"])

    def test_the_list_is_the_roles_default_when_the_site_sets_none(self):
        held = [str(g) for g in rp.yaml.safe_load(rp.HELD_DEFAULTS.read_text())["os_updates_held_back"]]
        self.assertIn("libc6*", held)


if __name__ == "__main__":
    unittest.main()
