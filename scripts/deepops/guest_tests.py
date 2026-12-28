#!/usr/bin/env python3
"""The tests a host of people skips, run for real in a machine that can be thrown away.

Those of a filesystem that answers nothing (tests/lib/dead_mount.py), without an option.

Everywhere but in a virtual machine they are skipped: a process that waits there ends at no
signal, and a node with one is taken out of service. scripts/check.sh says how many it
skipped; this runs them, in a machine that can be thrown away, and fails where one of them
fails, is skipped all the same, or none is found, so that they are not green for never
running. CI runs it (.github/workflows/checks.yml).

With --skipping, every file of tests in which a test skips itself somewhere: for want of Docker, a
daemon, a tool, or on another system. It opts in to the containers (DEEPOPS_CONTAINER_TESTS) and
fails where a test fails, and where one is skipped for a reason a guest of this family can do
something about. A suite nobody ran let logins in that it says are refused, for eight days, and
every check was green (2026-12-28).

Usage:
    guest_tests.py [SUITE..]     every suite that uses dead_mount, or those named
    guest_tests.py --list        their files
    guest_tests.py --packages    what a guest of this family installs for --skipping, Docker too
    guest_tests.py --skipping [-j N] [SUITE..]     needs a user in Docker's group

Exit status: 0 all passed; 1 one did not; 2 this is no virtual machine.
"""

import concurrent.futures
import os
import re
import subprocess
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests" / "lib"), str(ROOT / "scripts" / "deepops")]
import cli  # noqa: E402
import dead_mount  # noqa: E402
from repo_files import tracked  # noqa: E402


# What the tests ask of a host, by family (/etc/os-release).
PACKAGES = {
    "debian": "apparmor bpftrace chrony dash docker.io fail2ban golang-go ldap-utils lua5.4 nftables openssh-server python3-ldap rpm"
    " cracklib-runtime rsyslog rsyslog-elasticsearch slapd slapd-contrib sssd sssd-tools strace tcsh xfsprogs zsh",
    "rhel": "bpftrace chrony dash docker-ce fail2ban golang lua nftables openldap-clients openldap-servers openssh-server"
    " rsyslog rsyslog-elasticsearch sssd sssd-tools strace tcsh xfsprogs zsh",
}  # fmt: skip
# Reasons to skip that no package mends: why they are left, by the family they are left on.
LEFT = {
    "": {
        r"is not (offered|yet ported)": "the role does not run on this system",
        r"root": "a test of root's own doing; this runs as a person",
        r"no cluster bot venv|KPS_CHART_DIR|not pulled here": "a file or an image a deployed host has",
        r"origin/main|history|not in this clone": "a guest is given a tree, not the repository's history",
        r"user slice|XDG_RUNTIME_DIR": "a login session's",
    },
    "debian": {r"rpm|selinux": "the other family's"},
    "rhel": {
        r"apt|dpkg|apparmor|AppArmor|Debian|netplan": "the other family's",
        r"slapd|dash's search|sshd and its package config": "a test of the Debian family's package",
    },
}
SUITE_SECONDS = 2700  # one that builds an image of each system


def family():
    said = Path("/etc/os-release").read_text()
    return "rhel" if re.search(r"^ID(_LIKE)?=.*\b(rhel|fedora)\b", said, re.M) else "debian"


def skipping():
    """The test files in which a test may be skipped, relative to the repository."""
    marks = re.compile(r"skipUnless|skipIf|skipTest|SkipTest|ported\(")
    return sorted(
        path.relative_to(ROOT).as_posix()
        for path in tracked("tests/*/test_*.py", "scripts/**/test_*.py")
        if marks.search(path.read_text())
    )


def unmet(reasons, here):
    """Of the REASONS tests gave for being skipped those a guest of family HERE could have met."""
    left = [re.compile(mark) for name in ("", here) for mark in LEFT[name]]
    return [reason for reason in reasons if not any(mark.search(reason) for mark in left)]


def run_one(path):
    """(PATH, its seconds, what is wrong with it: "" for nothing). No suite shares its input with
    another: Ansible refuses one that somebody made non-blocking."""
    began = time.monotonic()
    strict = [sys.executable, str(ROOT / "tests/lib/strict_unittest.py"), "-q", Path(path).stem]
    env = {**os.environ, "DEEPOPS_CONTAINER_TESTS": "1"}
    try:
        done = subprocess.run(strict, cwd=(ROOT / path).parent, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              errors="replace", timeout=SUITE_SECONDS)  # fmt: skip
    except subprocess.TimeoutExpired:
        return path, time.monotonic() - began, f"not done in {SUITE_SECONDS} s"
    said = re.search(r"^summary: skipped on this host: (.*)", done.stdout, re.M)
    reasons = re.findall(r"\d+ \((.*?)\)(?:; |$)", said[1]) if said else []
    wrong = [f"skipped: {reason}" for reason in unmet(reasons, family())]
    if done.returncode:
        wrong.insert(0, "failed\n" + "\n".join((done.stdout + done.stderr).splitlines()[-40:]))
    return path, time.monotonic() - began, "; ".join(wrong)


def skipped_elsewhere(chosen, jobs):
    began, bad = time.monotonic(), 0
    with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
        for done in concurrent.futures.as_completed([pool.submit(run_one, path) for path in chosen]):
            path, seconds, wrong = done.result()
            print(f"{seconds:5.0f} s  {path}: {wrong or 'ok'}", flush=True)
            bad += bool(wrong)
    print(f"{len(chosen)} suites on {family()} in {time.monotonic() - began:.0f} s, {bad} not passed")
    return 1 if bad or not chosen else 0


def suites():
    """The test files that use the dead mount, relative to the repository."""
    return sorted(
        path.relative_to(ROOT).as_posix()
        for path in tracked("tests/*/test_*.py", "scripts/**/test_*.py")
        if "import dead_mount" in path.read_text()
    )


class Dead(unittest.TextTestResult):
    """Which tests asked for the dead mount, and what became of them."""

    def startTest(self, test):  # noqa: N802
        self.asked, real = False, dead_mount.only_in_a_vm

        def only_in_a_vm():
            self.asked = True
            real()

        self._real, dead_mount.only_in_a_vm = real, only_in_a_vm
        super().startTest(test)

    def stopTest(self, test):  # noqa: N802
        dead_mount.only_in_a_vm = self._real
        if self.asked:
            self.ran.append(test.id())
        super().stopTest(test)

    ran = None


def outcome(path):
    """(tests of PATH that used the dead mount, those that failed or were skipped)."""
    tests = unittest.TestLoader().discover(str((ROOT / path).parent), pattern=Path(path).name)
    Dead.ran = []
    result = unittest.TextTestRunner(resultclass=Dead, verbosity=0).run(tests)
    bad = {}
    for word, found in (("failed", result.failures), ("failed", result.errors), ("skipped", result.skipped)):
        for test, why in found:
            name = getattr(test, "test_case", test).id()  # a subtest's own test
            bad.setdefault(name, f"{word}: {why.strip().splitlines()[-1]}")
    return Dead.ran, {name: why for name, why in bad.items() if name in Dead.ran}


def main(argv=None):
    ap = cli.parser(__doc__)
    ap.add_argument("--list", action="store_true", help="the files, and nothing is run")
    ap.add_argument("--packages", action="store_true", help="what a guest installs, and nothing is run")
    ap.add_argument("--skipping", action="store_true", help="every suite a host skips a test of")
    ap.add_argument("-j", type=int, default=4, metavar="N", help="so many suites at once (4)")
    ap.add_argument("suite", nargs="*", help="a test file, relative to the repository")
    args = ap.parse_args(argv)
    if args.packages:
        print(PACKAGES[family()])
        return 0
    chosen = args.suite or (skipping() if args.skipping else suites())
    if args.list:
        print("\n".join(chosen))
        return 0
    if not dead_mount.in_a_vm():
        print("guest_tests: only in a virtual machine that can be thrown away", file=sys.stderr)
        return 2
    if args.skipping:
        return skipped_elsewhere(chosen, args.j)
    if len(chosen) > 1:  # a process each: a module of one is not another's
        return max([subprocess.run([sys.executable, __file__, suite]).returncode for suite in chosen] or [1])
    ran, bad = outcome(chosen[0])
    print(f"{chosen[0]}: {len(ran)} on a filesystem that answers nothing, {len(bad)} not passed")
    for name, why in sorted(bad.items()):
        print(f"  {name}: {why}")
    return 1 if bad or not ran else 0


if __name__ == "__main__":
    sys.exit(main())
