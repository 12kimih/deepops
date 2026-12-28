"""os-updates-metrics: its "pending since" clocks, the pending counts and the packages.

The alerts count days since a security fix was first seen pending. A run where apt could
not simulate the upgrade knows nothing about them; resetting the clock there restarted
the count after every transient apt failure. Each package keeps its own first sight: one
clock for the kind, kept while any was pending, never stopped where fixes come out every
few days.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from sandbox_path import sandbox_path  # noqa: E402

SCRIPT = Path(__file__).resolve().parents[2] / "roles/os_updates/files/os-updates-metrics"
# What the script runs besides the package tools each test fakes (dpkg, dpkg-query,
# apt-get, apt): never the host's, whose packages and pending reboot are not the test's.
TOOLS = (
    "sh",
    "awk",
    "cat",
    "chmod",
    "date",
    "grep",
    "mkdir",
    "mktemp",
    "mv",
    "python3",
    "rm",
    "sed",
    "sha256sum",
    "sort",
    "cut",
    "tail",
    "touch",
)
STUBS = {
    "dpkg": "exit 0\n",
    "dpkg-query": "exit 0\n",
    "apt-get": "exit 0\n",
    "apt": "exit 0\n",
    "apt-config": "exit 0\n",
}


def environment(bin_, state, run=None, flag=None, lists=None, **stubs):
    """The script's environment: the fake package tools (STUBS, overridden by STUBS) in
    BIN_ and TOOLS only on PATH, and every host path it reads or writes in the test's
    directories (a reboot flag and a distribution's lists stamp that do not exist unless
    FLAG and LISTS are given)."""
    bin_.mkdir(exist_ok=True)
    for name, body in {**STUBS, **stubs}.items():
        (bin_ / name).write_text("#!/bin/sh\n" + body)
        (bin_ / name).chmod(0o755)
    return {
        **os.environ,
        "PATH": sandbox_path(bin_, TOOLS),
        "OS_UPDATES_STATE": str(state),
        "OS_UPDATES_ROOT": str(state),  # whose packages the fingerprint is of: none here
        "OS_UPDATES_RUN": str(run or state),
        "OS_UPDATES_REBOOT_FLAG": str(flag or Path(state, "no-reboot-required")),
        "OS_UPDATES_LISTS_STAMP": str(lists or Path(state, "no-update-success-stamp")),
    }


class PendingSinceTests(unittest.TestCase):
    LIBFOO = "echo 'Inst libfoo (1 Ubuntu:24.04/noble-security [amd64])'\n"
    LIBBAR = "echo 'Inst libbar (1 Ubuntu:24.04/noble-security [amd64])'\n"

    def run_with(self, apt_script):
        env = environment(self.bin, self.state, **{"apt-get": apt_script})
        subprocess.run(["sh", str(SCRIPT), str(self.textfile)], env=env, check=True, capture_output=True)
        prom = (self.textfile / "os-updates.prom").read_text()
        return int(re.search(r"^os_updates_security_pending_since_seconds (\d+)$", prom, re.M)[1])

    def test_the_clock_survives_an_apt_failure_and_ends_when_nothing_is_pending(self):
        with tempfile.TemporaryDirectory() as d:
            self.bin, self.state, self.textfile = Path(d, "bin"), Path(d, "state"), Path(d, "textfile")
            first = self.run_with(self.LIBFOO)
            self.assertGreater(first, 0)
            self.assertEqual(self.run_with("exit 100\n"), first, "an apt failure keeps the clock")
            self.assertEqual(self.run_with(self.LIBFOO), first)
            self.assertEqual(self.run_with("exit 0\n"), 0, "nothing pending ends it")

    def test_the_clock_is_the_longest_pending_package_not_the_kind(self):
        """2026-12-17: unattended-upgrades installed each day's fixes the next morning,
        new ones came out meanwhile, and the one clock of the kind stayed at 12-08 on
        every host: the alert said fixes waited nine days that waited one."""
        with tempfile.TemporaryDirectory() as d:
            self.bin, self.state, self.textfile = Path(d, "bin"), Path(d, "state"), Path(d, "textfile")
            self.run_with(self.LIBFOO)
            for kept in filter(
                lambda p: p.stat().st_size, self.state.glob("*-pending*")
            ):  # libfoo: a week ago
                kept.write_text(kept.read_text().replace(kept.read_text().split()[-1], "1000"))
            self.assertEqual(self.run_with(self.LIBFOO + self.LIBBAR), 1000, "the oldest pending")
            self.assertGreater(self.run_with(self.LIBBAR), 1000, "libfoo installed: libbar's own sight")


class ListsTests(unittest.TestCase):
    """apt plans from the lists it last fetched, with success whatever their age: a host
    that cannot refresh them reads nothing pending and apt_ok 1. When they were last
    refreshed is exported, with the declared age past which they say nothing."""

    def measure(self, d, own=None, distribution=None, **env):
        bin_, state, textfile = Path(d, "bin"), Path(d, "state"), Path(d, "textfile")
        state.mkdir(exist_ok=True)
        stamp = Path(d, "update-success-stamp")
        for path, at in ((state / "lists-refreshed", own), (stamp, distribution)):
            if at is not None:
                path.touch()
                os.utime(path, (at, at))
        done = subprocess.run(
            ["sh", str(SCRIPT), str(textfile)],
            env={**environment(bin_, state, lists=stamp), **env},
            check=True,
            capture_output=True,
            text=True,
        )
        return (textfile / "os-updates.prom").read_text(), done.stderr

    def test_no_record_is_zero_while_apt_still_plans_with_success(self):
        with tempfile.TemporaryDirectory() as d:
            prom, _ = self.measure(d)
            self.assertIn("os_updates_lists_last_success_timestamp_seconds 0\n", prom)
            self.assertIn("os_updates_apt_ok 1\n", prom, "the simulation says nothing of the lists' age")
            self.assertIn('os_updates_pending_packages{kind="all"} 0\n', prom)

    def test_the_newer_of_the_roles_stamp_and_the_distributions_is_the_refresh(self):
        for own, distribution, want in ((1000, None, 1000), (None, 2000, 2000), (1000, 2000, 2000),
                                        (3000, 2000, 3000)):  # fmt: skip
            with self.subTest(own=own, distribution=distribution), tempfile.TemporaryDirectory() as d:
                prom, _ = self.measure(d, own, distribution)
                self.assertIn(f"os_updates_lists_last_success_timestamp_seconds {want}\n", prom)

    def test_apts_own_update_stamp_is_not_read(self):
        # Its daily script writes it whenever `apt-get update` exits 0, as it also does
        # when no source could be reached.
        self.assertNotIn("periodic/update-stamp", SCRIPT.read_text())

    def test_the_declared_age_is_exported_beside_it(self):
        with tempfile.TemporaryDirectory() as d:
            prom, _ = self.measure(d, own=1000, OS_UPDATES_LISTS_MAX_AGE="259200")
            self.assertIn("os_updates_lists_max_age_seconds 259200\n", prom)
            self.assertIn("# TYPE os_updates_lists_max_age_seconds gauge\n", prom)

    def test_without_a_declared_age_or_with_one_that_is_no_number_there_is_no_series(self):
        with tempfile.TemporaryDirectory() as d:
            prom, _ = self.measure(d, own=1000)
            self.assertNotIn("os_updates_lists_max_age_seconds", prom)
            prom, said = self.measure(d, own=1000, OS_UPDATES_LISTS_MAX_AGE="3 days")
            self.assertNotIn("os_updates_lists_max_age_seconds", prom)
            self.assertIn(
                "os_updates_lists_last_success_timestamp_seconds 1000\n", prom, "the rest still measured"
            )
            self.assertIn("OS_UPDATES_LISTS_MAX_AGE is not a number of seconds", said)


class UnattendedTests(unittest.TestCase):
    """2026-12-03: unattended-upgrades installed 14 of 29 security fixes on master and
    stopped; only the fleet drift alert showed it. The security fixes it should install
    itself (not held back: its own Package-Blacklist, from apt's configuration) are
    counted apart, with their own clock, so a run that leaves them is seen the next day."""

    # printf, not echo: echo's handling of a backslash is the shell's (dash's collapses
    # "\\" to one, bash's does not), so the pattern apt-config prints would differ by host.
    BLACKLIST = (
        "printf '%s\\n' 'Unattended-Upgrade::Package-Blacklist \"\";'\n"
        "printf '%s\\n' 'Unattended-Upgrade::Package-Blacklist:: \"^libc6.*$\";'\n"
        "printf '%s\\n' 'Unattended-Upgrade::Package-Blacklist:: \"^linux\\-.*$\";'\n"
    )
    PLAN = (
        "echo 'Inst libc6 [1] (2 Ubuntu:24.04/noble-security [amd64])'\n"
        "echo 'Inst linux-image-generic [1] (2 Ubuntu:24.04/noble-security [amd64])'\n"
        "echo 'Inst jq [1] (2 Ubuntu:24.04/noble-security [amd64])'\n"
        "echo 'Inst mesa [1] (2 Ubuntu:24.04/noble-updates [amd64])'\n"
    )

    def test_the_fixes_it_should_install_are_counted_with_their_clock(self):
        with tempfile.TemporaryDirectory() as d:
            bin_, state, textfile = Path(d, "bin"), Path(d, "state"), Path(d, "textfile")
            env = environment(bin_, state, **{"apt-get": self.PLAN, "apt-config": self.BLACKLIST})
            subprocess.run(["sh", str(SCRIPT), str(textfile)], env=env, check=True, capture_output=True)
            prom = (textfile / "os-updates.prom").read_text()
            self.assertIn('os_updates_pending_packages{kind="all"} 4', prom)
            self.assertIn('os_updates_pending_packages{kind="security"} 3', prom)
            self.assertIn('os_updates_pending_packages{kind="unattended"} 1', prom, "jq only")
            for clock in ("os_updates_unattended_pending_since_seconds", "os_updates_pending_since_seconds"):
                self.assertNotIn(f"{clock} 0\n", prom, clock)
            env = environment(bin_, state, **{"apt-get": "exit 0\n", "apt-config": self.BLACKLIST})
            subprocess.run(["sh", str(SCRIPT), str(textfile)], env=env, check=True, capture_output=True)
            prom = (textfile / "os-updates.prom").read_text()
            self.assertIn("os_updates_unattended_pending_since_seconds 0\n", prom, "nothing pending ends it")

    def test_what_a_role_s_own_repository_gives_it_is_waited_for_too(self):
        """nginx.org marks no release a security fix; the unattended upgrade takes each."""
        plan = self.PLAN + (
            "echo 'Inst nginx [1.30.8-1~noble] (1.30.9-1~noble nginx:stable [amd64])'\n"
            "echo 'Inst nginx-module-acme [1] (2 nginx:stable [amd64])'\n"
            "echo 'Inst linux-extra [1] (2 vendor:stable [amd64])'\n"
        )
        with tempfile.TemporaryDirectory() as d:
            given = Path(d, "given")
            given.mkdir()
            (given / "nginx").write_text("nginx\nnginx-module-*\n")
            (given / "vendor").write_text("linux-extra\n")
            env = environment(
                Path(d, "bin"), Path(d, "state"), **{"apt-get": plan, "apt-config": self.BLACKLIST}
            )
            env["OS_UPDATES_UNATTENDED_DIR"] = str(given)
            subprocess.run(["sh", str(SCRIPT), str(Path(d, "out"))], env=env, check=True, capture_output=True)
            prom = Path(d, "out", "os-updates.prom").read_text()
        self.assertIn('os_updates_pending_packages{kind="security"} 3', prom, "no origin says these are")
        self.assertIn(
            'os_updates_pending_packages{kind="unattended"} 3', prom, "jq and nginx's two, none held"
        )

    def test_what_only_moves_with_a_held_package_is_not_waited_for(self):
        """2026-12-23: dbus is held and depends on libdbus-1-3 at its exact version, so apt
        kept that back too, and the alert waited for what could not come."""
        held = "printf '%s\\n' 'Unattended-Upgrade::Package-Blacklist:: \"^dbus.*$\";'\n"
        plan = "".join(f"echo 'Inst {p} [1] (2 Ubuntu:24.04/noble-security [amd64])'\n"
                       for p in ("dbus", "libdbus-1-3", "libdbus-dev", "jq", "libexpat1"))  # fmt: skip
        installed = (
            "printf '%s\\n' 'ii |dbus|libc6 (>= 2.34), libdbus-1-3 (= 1), libexpat1 (>= 2.1), '"
            " 'ii |libdbus-dev|libdbus-1-3 (= 1), ' 'rc |old|jq (= 1), ' 'ii |jq|libjq1 (= 1), '\n"
        )
        with tempfile.TemporaryDirectory() as d:
            env = environment(
                Path(d, "bin"),
                Path(d, "state"),
                **{"apt-get": plan, "apt-config": held, "dpkg-query": installed},
            )
            subprocess.run(["sh", str(SCRIPT), str(Path(d, "out"))], env=env, check=True, capture_output=True)
            prom = Path(d, "out", "os-updates.prom").read_text()
        self.assertIn('os_updates_pending_packages{kind="security"} 5', prom)
        self.assertIn('os_updates_pending_packages{kind="unattended"} 2', prom, "jq and libexpat1")


def pending_packages(prom):
    return re.findall(r'^os_updates_pending_package_info\{package="(.*)"\} 1$', prom, re.M)


class PackageInfoTests(unittest.TestCase):
    def test_a_pending_package_is_named_as_its_installed_series_is(self):
        """The fleet comparison leaves out a package its host has yet to take, so the two
        series must share the name; a kernel not installed yet has apt's."""
        query = "printf 'ii |libc6:amd64|1\\nii |libc6:i386|1\\nii |jq|1\\nii |linux-image-generic|1\\n'\n"
        plan = "".join(f"echo 'Inst {p} (2 Ubuntu:24.04/noble-updates [amd64])'\n"
                       for p in ("libc6", "libc6:i386", "linux-image-6.8.0-2-generic", "linux-image-generic"))  # fmt: skip
        with tempfile.TemporaryDirectory() as d:
            out = Path(d, "out")

            def measure(apt_get):
                stubs = {"dpkg-query": query, "apt-get": apt_get}
                env = environment(Path(d, "bin"), Path(d, "state"), **stubs)
                subprocess.run(["sh", str(SCRIPT), str(out)], env=env, check=True, capture_output=True)
                return pending_packages((out / "os-updates.prom").read_text())

            self.assertEqual(
                measure(plan),
                ["libc6:amd64", "libc6:i386", "linux-image-6.8.0-2-generic", "linux-image-generic"],
            )
            self.assertEqual(measure("exit 0\n"), [])
            self.assertEqual(measure(plan + "exit 100\n"), [], "no plan, nothing known to be pending")

    def test_a_service_that_runs_a_replaced_library_is_named_with_its_clock(self):
        said = "printf 'NEEDRESTART-VER: 3.6\\nNEEDRESTART-SVC: ssh.service\\nNEEDRESTART-SVC: cron.service\\n'\n"
        with tempfile.TemporaryDirectory() as d:
            out = Path(d, "out")

            def measure(needrestart):
                env = environment(Path(d, "bin"), Path(d, "state"), needrestart=needrestart)
                subprocess.run(["sh", str(SCRIPT), str(out)], env=env, check=True, capture_output=True)
                text = (out / "os-updates.prom").read_text()
                return (
                    re.findall(r'^os_updates_service_outdated_info\{service="(.*)"\} 1$', text, re.M),
                    int(re.search(r"^os_updates_services_outdated_since_seconds (\d+)$", text, re.M)[1]),
                )

            named, since = measure(said)
            self.assertEqual(named, ["cron.service", "ssh.service"])
            self.assertGreater(since, 0)
            self.assertEqual(measure(said)[1], since)
            self.assertEqual(measure("exit 0\n"), ([], 0))

    def test_a_package_dpkg_left_halfway_is_named(self):
        audit = """cat <<'EOF'
The following packages are only half configured, probably due to problems
configuring them the first time.  The configuration should be retried using
dpkg --configure <package> or the configure menu option in dselect:
 zlib1g:amd64         compression library - runtime
 grub-common          GRand Unified Bootloader (common files)

EOF
"""
        with tempfile.TemporaryDirectory() as d:
            out = Path(d, "out")

            def named(dpkg):
                env = environment(Path(d, "bin"), Path(d, "state"), dpkg=dpkg)
                subprocess.run(["sh", str(SCRIPT), str(out)], env=env, check=True, capture_output=True)
                text = (out / "os-updates.prom").read_text()
                return re.findall(r'^os_updates_dpkg_problem_info\{package="(.*)"\} 1$', text, re.M)

            self.assertEqual(named(audit), ["grub-common", "zlib1g:amd64"])
            self.assertEqual(named("exit 0\n"), [])

    def test_every_installed_package_is_one_series_and_removed_ones_are_not(self):
        with tempfile.TemporaryDirectory() as d:
            bin_, state, textfile = Path(d, "bin"), Path(d, "state"), Path(d, "textfile")
            query = "printf 'ii |libc6:amd64|2.39-0ubuntu8.6|Ubuntu Developers <u@example.com>\\nrc |oldpkg|1.0\\nii |linux-image-generic|6.8.0-149.149|The \"Kernel\" Team\\n'\n"
            env = environment(bin_, state, **{"dpkg-query": query})
            subprocess.run(["sh", str(SCRIPT), str(textfile)], env=env, check=True, capture_output=True)
            lines = [
                line
                for line in (textfile / "os-updates.prom").read_text().splitlines()
                if line.startswith("os_updates_package_info")
            ]
            self.assertEqual(
                lines,
                [
                    'os_updates_package_info{package="libc6:amd64",version="2.39-0ubuntu8.6",source="repo",vendor="Ubuntu Developers"} 1',
                    'os_updates_package_info{package="linux-image-generic",version="6.8.0-149.149",source="repo",vendor="The \\"Kernel\\" Team"} 1',
                ],
            )

    def test_a_package_no_source_offers_is_local(self):
        # A .deb installed from a URL (enroot, a vendor tool): package-upgrade cannot level it,
        # only the role that installs it; apt list marks it [installed,local].
        with tempfile.TemporaryDirectory() as d:
            bin_, state, textfile = Path(d, "bin"), Path(d, "state"), Path(d, "textfile")
            query = "printf 'ii |enroot|4.2.0-1\\nii |libc6:amd64|2.39-0ubuntu8.6\\n'\n"
            listed = "printf 'Listing...\\nenroot/now 4.2.0-1 amd64 [installed,local]\\nlibc6/noble,now 2.39 amd64 [installed]\\n'\n"
            env = environment(bin_, state, **{"dpkg-query": query, "apt": listed})
            subprocess.run(["sh", str(SCRIPT), str(textfile)], env=env, check=True, capture_output=True)
            text = (textfile / "os-updates.prom").read_text()
            self.assertIn(
                'os_updates_package_info{package="enroot",version="4.2.0-1",source="local",vendor=""} 1', text
            )
            self.assertIn('package="libc6:amd64",version="2.39-0ubuntu8.6",source="repo"', text)


DNF = """case " $* " in
  *" needs-restarting --services "*)
    [ -z "${LOCKED:-}" ] || exit 200
    [ -z "${OUTDATED:-}" ] || { echo "$OUTDATED"; exit 1; } ;;
  *" needs-restarting "*)
    if [ -n "${LOCKED:-}" ]; then
      case " $* " in *" --setopt=exit_on_lock=True "*) exit 200 ;; *) echo "waits for the lock" >&2; exit 9 ;; esac
    fi
    [ -z "$REBOOT" ] || { echo "Reboot is required to fully utilize these updates."; exit 1; } ;;
  *" --installonly "*) echo "M|kernel-core" ;;
  *" --extras "*) echo "L|by-hand" ;;
  *" check-update "*)
    [ -z "$BROKEN" ] || { echo "Error: Failed to download metadata" >&2; exit 1; }
    case " $* " in
      *" --security --exclude=kernel*,glibc* "*) printf "\\nopenssl.x86_64  3.5-1  baseos\\n" ;;
      *" --exclude=kernel*,glibc* "*) printf "\\nopenssl.x86_64  3.5-1  baseos\\n${VENDOR:-}" ;;
      *" --security "*) printf "\\nopenssl.x86_64  3.5-1  baseos\\nkernel-core.x86_64  5.14-2  baseos\\n" ;;
      *) printf "\\nopenssl.x86_64  3.5-1  baseos\\nkernel-core.x86_64  5.14-2  baseos\\nvim.x86_64  9-1  appstream\\nObsoleting Packages\\nnew.noarch  2-1  epel\\n    old.noarch  1-1  @epel\\n" ;;
    esac
    exit 100 ;;
esac
"""
RPM = """printf 'P|openssl|3.2-1|Rocky Enterprise Software Foundation\\nP|kernel-core|5.14-1\\nP|kernel-core|5.14-0\\nP|gpg-pubkey|1-1\\nP|by-hand|1-1\\n'
"""


class DnfTests(unittest.TestCase):
    """The RHEL family: no apt-get on the host, dnf and rpm answer instead."""

    def measure(self, d, **setting):
        bin_, state, out = Path(d, "bin"), Path(d, "state"), Path(d, "textfile")
        env = environment(bin_, state, dnf=DNF, rpm=RPM)
        for name in STUBS:
            (bin_ / name).unlink()
        conf = Path(d, "automatic.conf")
        conf.write_text("[commands]\nupgrade_type = security\n[base]\nexcludepkgs = kernel*,glibc*\n")
        env |= {"OS_UPDATES_DNF_AUTOMATIC": str(conf), "REBOOT": "", "BROKEN": "", **setting}
        subprocess.run(["sh", str(SCRIPT), str(out)], env=env, check=True, capture_output=True)
        return (out / "os-updates.prom").read_text()

    def test_the_updates_are_counted_without_what_only_obsoletes(self):
        with tempfile.TemporaryDirectory() as d:
            text = self.measure(d)
            for kind, count in (("all", 3), ("security", 2), ("unattended", 1)):
                self.assertIn(f'os_updates_pending_packages{{kind="{kind}"}} {count}\n', text)
            self.assertEqual(pending_packages(text), ["openssl", "kernel-core", "vim"])
            self.assertIn("os_updates_apt_ok 1\n", text)
            self.assertNotIn("os_updates_lists_last_success_timestamp_seconds 0\n", text)
            self.assertNotIn("os_updates_dpkg_problem_info{", text, "a state rpm does not have")

    def test_what_a_role_s_own_repository_gives_the_unattended_upgrade_counts(self):
        with tempfile.TemporaryDirectory() as d:
            given = Path(d, "given")
            given.mkdir()
            (given / "tools").write_text("vim*\nkernel-core\n")
            text = self.measure(d, OS_UPDATES_UNATTENDED_DIR=str(given), VENDOR="vim.x86_64  9-1  tools\\n")
            self.assertIn('os_updates_pending_packages{kind="security"} 2\n', text)
            self.assertIn('os_updates_pending_packages{kind="unattended"} 2\n', text, "openssl and vim")

    def test_a_repository_that_does_not_answer_is_not_nothing_pending(self):
        with tempfile.TemporaryDirectory() as d:
            text = self.measure(d, BROKEN="1")
            self.assertIn("os_updates_apt_ok 0\n", text)
            self.assertIn("os_updates_lists_last_success_timestamp_seconds 0\n", text)

    def test_the_reboot_is_needs_restartings_answer(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIn("os_updates_reboot_required 0\n", self.measure(d))
            self.assertIn("os_updates_reboot_required 1\n", self.measure(d, REBOOT="1"))

    def test_the_last_answer_stands_while_another_dnf_holds_the_lock(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIn("os_updates_reboot_required 0\n", self.measure(d, LOCKED="1"), "none yet")
            self.measure(d, REBOOT="1")
            self.assertIn("os_updates_reboot_required 1\n", self.measure(d, LOCKED="1"))
            self.measure(d)
            self.assertIn("os_updates_reboot_required 0\n", self.measure(d, LOCKED="1"))

    def test_the_services_that_run_old_code_are_named_and_stand_while_dnf_is_locked(self):
        with tempfile.TemporaryDirectory() as d:
            named = 'os_updates_service_outdated_info{service="chronyd.service"} 1\n'
            self.assertIn("os_updates_services_outdated_since_seconds 0\n", self.measure(d))
            self.assertIn(named, self.measure(d, OUTDATED="chronyd.service"))
            locked = self.measure(d, LOCKED="1")
            self.assertIn(named, locked)
            self.assertNotIn("os_updates_services_outdated_since_seconds 0\n", locked)
            self.assertNotIn(named, self.measure(d))

    def test_packages_kept_in_several_versions_are_no_series(self):
        with tempfile.TemporaryDirectory() as d:
            found = [x for x in self.measure(d).splitlines() if x.startswith("os_updates_package_info{")]
            self.assertEqual(
                found,
                [
                    'os_updates_package_info{package="openssl",version="3.2-1",source="repo",vendor="Rocky Enterprise Software Foundation"} 1',
                    'os_updates_package_info{package="by-hand",version="1-1",source="local",vendor=""} 1',
                ],
            )


class SharedTreeTests(unittest.TestCase):
    """A package whose files lie on a shared filesystem (OpenHPC's /opt/ohpc/pub, mounted
    from the host that installs into it) is no host's own to report (2026-12-20)."""

    def test_a_package_wholly_on_a_shared_tree_is_no_series(self):
        with tempfile.TemporaryDirectory() as d:
            pub, admin = Path(d, "pub"), Path(d, "admin")
            (pub / "hwloc").mkdir(parents=True)
            (admin / "pmix").mkdir(parents=True)
            files = {
                "openssl": [f"{d}/usr/lib/libssl.so"],
                "hwloc-ohpc": [f"{pub}/hwloc", f"{pub}/hwloc/libhwloc.so"],
                "ohpc-filesystem": [f"{pub}", f"{admin}"],  # its own: directories only
                "pmix-ohpc": [f"{admin}/pmix", f"{admin}/pmix/libpmix.so", f"{pub}/modulefiles/pmix"],
            }
            listed = "".join(f"{name}|{path}\\n" for name, paths in files.items() for path in paths)
            versions = "".join(f"P|{name}|1-1\\n" for name in files)
            rpm = f"""case " $* " in *FILENAMES*) printf '{listed}' ;; *) printf '{versions}' ;; esac\n"""
            findmnt = f"printf '/ xfs\\n{pub} gpfs\\n/proc proc\\n'\n"
            bin_, state, out = Path(d, "bin"), Path(d, "state"), Path(d, "textfile")
            env = environment(bin_, state, dnf=DNF, rpm=rpm, findmnt=findmnt)
            for name in STUBS:
                (bin_ / name).unlink()
            conf = Path(d, "automatic.conf")
            conf.write_text("[commands]\nupgrade_type = security\n")
            env |= {"OS_UPDATES_DNF_AUTOMATIC": str(conf), "REBOOT": "", "BROKEN": ""}
            env["OS_UPDATES_SHARED_FSTYPES"] = "nfs|gpfs|fuse(blk|[.].+)?"
            subprocess.run(["sh", str(SCRIPT), str(out)], env=env, check=True, capture_output=True)
            text = (out / "os-updates.prom").read_text()
            found = sorted(
                x.split('"')[1] for x in text.splitlines() if x.startswith("os_updates_package_info{")
            )
            self.assertEqual(found, ["openssl", "pmix-ohpc"])
            del env["OS_UPDATES_SHARED_FSTYPES"]
            subprocess.run(["sh", str(SCRIPT), str(out)], env=env, check=True, capture_output=True)
            text = (out / "os-updates.prom").read_text()
            self.assertEqual(text.count("os_updates_package_info{"), 4, "without the list, every package")


class ComponentTests(unittest.TestCase):
    """The host's component record as series, so an alert names a package's component."""

    RECORD = {
        "components": {
            "enroot": {"state": "present", "version": "4.2.1-1"},
            "half": {"state": "installing", "version": "2"},
            'odd"name': {"state": "present", "version": ""},
        },
        "items": {
            "package:enroot": ["enroot"],
            "package:enroot+caps": ["enroot", "pyxis"],
            "unit:x": ["enroot"],
        },
    }

    def series(self, record_text=None, named=True, *args, facts=None, **stubs):
        with tempfile.TemporaryDirectory() as d:
            bin_, state, textfile = Path(d, "bin"), Path(d, "state"), Path(d, "textfile")
            env = environment(bin_, state, **stubs)
            record = Path(d, "deepops_components.fact")
            if record_text is not None:
                record.write_text(record_text)
            if named:
                env["OS_UPDATES_COMPONENT_RECORD"] = str(record)
            env["OS_UPDATES_FACTS"] = d
            for kind, said in (facts or {}).items():
                fact = Path(d, f"{kind}.fact")
                fact.write_text(f"#!/bin/sh\necho '{json.dumps(said)}'\n")
                fact.chmod(0o755)
            subprocess.run(
                ["sh", str(SCRIPT), *args, str(textfile)], env=env, check=True, capture_output=True
            )
            packages = textfile / "os-updates.prom"
            if packages.exists():
                self.assertNotIn(
                    "component", packages.read_text(), "the record's series have a file of their own"
                )
            text = (textfile / "os-updates-components.prom").read_text()
            return [
                line
                for line in text.splitlines()
                if any(kind in line for kind in ("_component_info{", "_source_info{", "_looked_info{"))
            ]

    def test_a_host_without_the_hardware_is_asked_for_no_version_of_its_images(self):
        """CPU nodes that boot the GPU nodes' image carry its container toolkit: behind the pin
        for good (2026-12-27). The packages stay the component's; a GPU host is asked as ever,
        and one that gets a GPU waits for the deploy again."""
        none = {"count": 0, "device_ids": []}
        record = {
            "components": {"toolkit": {"state": "present", "version": "1.20.2-1", "source": "image"}},
            "items": {"package:toolkit": ["toolkit"]},
        }
        looked = {"looked": {"toolkit": {"source": "aaaa", "kind": "gpus", "fact": none},
                             "exporter": {"source": "bbbb", "kind": "gpus", "fact": none}}}  # fmt: skip
        package = 'os_updates_package_component_info{package="toolkit",component="toolkit"} 1'
        at = 'os_updates_component_info{component="toolkit",version="1.20.2-1"} 1'
        self.assertEqual(
            self.series(json.dumps({**record, **looked}), facts={"gpus": none}),
            [
                'os_updates_component_info{component="toolkit",version=""} 1',
                'os_updates_component_looked_info{component="exporter",source="bbbb"} 1',
                'os_updates_component_looked_info{component="toolkit",source="aaaa"} 1',
                package,
            ],
        )
        for facts in ({"gpus": {"count": 1, "device_ids": ["0x20b2"]}}, {}):
            self.assertEqual(self.series(json.dumps({**record, **looked}), facts=facts), [at, package], facts)
        source = 'os_updates_component_source_info{component="toolkit",source="image"} 1'
        self.assertEqual(self.series(json.dumps(record), facts={"gpus": none}), [at, source, package])

    def test_present_components_and_each_packages_components(self):
        self.assertEqual(
            self.series(json.dumps(self.RECORD)),
            [
                'os_updates_component_info{component="enroot",version="4.2.1-1"} 1',
                'os_updates_component_info{component="odd\\"name",version=""} 1',
                'os_updates_package_component_info{package="enroot",component="enroot"} 1',
                'os_updates_package_component_info{package="enroot+caps",component="enroot"} 1',
                'os_updates_package_component_info{package="enroot+caps",component="pyxis"} 1',
            ],
        )

    def test_recorded_sources_follow_the_versions_one_group_each(self):
        record = json.loads(json.dumps(self.RECORD))
        record["components"]["enroot"]["source"] = "aaaa"
        record["components"]["half"]["source"] = "bbbb"  # installing: not current
        record["record_source"] = "rrrr"
        self.assertEqual(
            self.series(json.dumps(record))[2:4],
            [
                'os_updates_component_source_info{component="component_record",source="rrrr"} 1',
                'os_updates_component_source_info{component="enroot",source="aaaa"} 1',
            ],
        )

    def test_a_node_reads_its_own_digest_in_its_images_record(self):
        """An image's record holds {node: digest} where its nodes differ; a node's own name
        may carry the domain the inventory's lacks."""
        record = json.loads(json.dumps(self.RECORD))
        record["components"]["enroot"]["source"] = {"n1": "aaaa", "n2": "bbbb"}
        record["managed"] = {"facts": "ffff"}
        record["record_source"] = {"n2": "rrrr"}
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "record")
            path.write_text(json.dumps(record))

            def read(node):
                out = subprocess.run(["sh", str(SCRIPT), "--sources", str(path), node],
                                     check=True, capture_output=True, text=True)  # fmt: skip
                return out.stdout.splitlines()

            self.assertEqual(read("n1.cluster"), ["enroot aaaa", "facts ffff"])
            self.assertEqual(read("n2"), ["component_record rrrr", "enroot bbbb", "facts ffff"])
        uname = {"uname": 'case "$1" in -n) echo n2.cluster ;; *) exec /usr/bin/uname "$@" ;; esac\n'}
        self.assertIn(
            'os_updates_component_source_info{component="enroot",source="bbbb"} 1',
            self.series(json.dumps(record), True, **uname),
        )

    def test_the_record_alone_is_published_at_once_without_measuring(self):
        # what component_record runs after each write: no package tool is asked
        never = "echo asked >&2; exit 1\n"
        stubs = {"apt-get": never, "apt": never, "dpkg": never, "dpkg-query": never}
        self.assertEqual(
            self.series(json.dumps(self.RECORD), True, "--components", **stubs),
            self.series(json.dumps(self.RECORD)),
        )

    def test_no_record_or_a_broken_one_is_no_series_and_no_failure(self):
        self.assertEqual(self.series(None), [])
        self.assertEqual(self.series("{not json"), [])
        self.assertEqual(self.series(json.dumps(self.RECORD), named=False), [])


class BootRepublishTests(unittest.TestCase):
    def test_the_boot_republish_does_not_report_the_reboot_it_followed_as_pending(self):
        # Measured with a reboot pending, then republished after the reboot (the flag on
        # /run is gone): the kept copy said 1, which kept OsRebootPending firing.
        with tempfile.TemporaryDirectory() as d:
            bin_, state, run, textfile = (Path(d, n) for n in ("bin", "state", "run", "textfile"))
            run.mkdir()
            flag = run / "reboot-required"
            env = environment(bin_, state, run=run, flag=flag)

            def published(*args):
                subprocess.run(
                    ["sh", str(SCRIPT), *args, str(textfile)], env=env, check=True, capture_output=True
                )
                return dict(
                    line.split(" ", 1)
                    for line in (textfile / "os-updates.prom").read_text().splitlines()
                    if line.startswith("os_updates_reboot_required")
                )

            flag.touch()
            before = published()
            self.assertEqual(before["os_updates_reboot_required"], "1")
            flag.unlink()
            (run / "os-updates-reboot-required-since").unlink()  # /run is empty after a reboot
            (textfile / "os-updates-components.prom").unlink()  # the textfile tmpfs is empty too
            after = published("--publish")
            self.assertEqual(
                after, {"os_updates_reboot_required": "0", "os_updates_reboot_required_since_seconds": "0"}
            )
            self.assertTrue((textfile / "os-updates-components.prom").exists(), "both files go back")


class FingerprintTests(unittest.TestCase):
    """One fingerprint of the installed packages, the same function for a host's own root
    and an image's (--digest ROOT, roles/warewulf), taken afresh on every publish."""

    QUERY = "printf '%s\\n' 'ii |libfoo|1.0' 'ii |bash|5.2' 'rc |gone|1' 'ii |openssl|3.0'\n"

    def digest(self, d, query, root):
        bin_, state = Path(d, "bin"), Path(d, "state")
        env = environment(bin_, state, **{"dpkg-query": query})
        out = subprocess.run(["sh", str(SCRIPT), "--digest", str(root)], env=env, check=True,
                             capture_output=True, text=True).stdout.strip()  # fmt: skip
        return out

    def test_an_images_root_and_the_order_listed_make_no_difference(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d, "image")
            (root / "var/lib/dpkg").mkdir(parents=True)
            (root / "var/lib/dpkg/status").touch()
            first = self.digest(d, self.QUERY, root)
            self.assertRegex(first, r"^[0-9a-f]{16}$")
            shuffled = "printf '%s\\n' 'ii |openssl|3.0' 'ii |libfoo|1.0' 'ii |bash|5.2'\n"
            self.assertEqual(self.digest(d, shuffled, root), first, "a removed package is none")
            newer = "printf '%s\\n' 'ii |openssl|3.1' 'ii |libfoo|1.0' 'ii |bash|5.2'\n"
            self.assertNotEqual(self.digest(d, newer, root), first)

    def test_every_publish_takes_it_afresh_once(self):
        with tempfile.TemporaryDirectory() as d:
            bin_, state, textfile = Path(d, "bin"), Path(d, "state"), Path(d, "textfile")
            env = environment(bin_, state)
            # A node publishes the component record alone at the boot of its image, which
            # keeps no measurement: its fingerprint is all that says which build it runs.
            for args in (["--components"], [], ["--publish"], ["--publish"]):
                subprocess.run(
                    ["sh", str(SCRIPT), *args, str(textfile)], env=env, check=True, capture_output=True
                )
                lines = [x for f in textfile.glob("*.prom") for x in f.read_text().splitlines()
                         if "os_updates_packages_digest_info" in x]  # fmt: skip
                with self.subTest(args=args):
                    self.assertEqual(len(lines), 3, lines)
                    self.assertRegex(
                        lines[2], r'^os_updates_packages_digest_info\{digest="[0-9a-f]{16}"\} 1$'
                    )


if __name__ == "__main__":
    unittest.main()
