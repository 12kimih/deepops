#!/usr/bin/env python3
"""The tests of a filesystem that answers nothing (tests/lib/dead_mount.py), run for real.

Everywhere but in a virtual machine they are skipped: a process that waits there ends at no
signal, and a node with one is taken out of service. scripts/check.sh says how many it
skipped; this runs them, in a machine that can be thrown away, and fails where one of them
fails, is skipped all the same, or none is found, so that they are not green for never
running. CI runs it (.github/workflows/checks.yml).

Usage:
    guest_tests.py [SUITE..]     every suite that uses dead_mount, or those named
    guest_tests.py --list        their files

Exit status: 0 all passed; 1 one did not; 2 this is no virtual machine.
"""

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests" / "lib"), str(ROOT / "scripts" / "deepops")]
import cli  # noqa: E402
import dead_mount  # noqa: E402
from repo_files import tracked  # noqa: E402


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
    ap.add_argument("suite", nargs="*", help="a test file, relative to the repository")
    args = ap.parse_args(argv)
    chosen = args.suite or suites()
    if args.list:
        print("\n".join(chosen))
        return 0
    if not dead_mount.in_a_vm():
        print("guest_tests: only in a virtual machine that can be thrown away", file=sys.stderr)
        return 2
    if len(chosen) > 1:  # a process each: a module of one is not another's
        return max([subprocess.run([sys.executable, __file__, suite]).returncode for suite in chosen] or [1])
    ran, bad = outcome(chosen[0])
    print(f"{chosen[0]}: {len(ran)} on a filesystem that answers nothing, {len(bad)} not passed")
    for name, why in sorted(bad.items()):
        print(f"  {name}: {why}")
    return 1 if bad or not ran else 0


if __name__ == "__main__":
    sys.exit(main())
