"""python -m unittest that also fails on a ResourceWarning: the check runs every suite
through it (scripts/check.sh).

unittest prints a ResourceWarning (a file, socket or child process a test or the code
under test left open) but passes, and the check shows a passing suite's output to no
one: 24 of them sat in the validation tests (2026-11). This runs unittest as
`python -m unittest` would, with the same arguments, and exits non-zero when any was
raised, naming each, and when no test ran at all.

What it skipped it says in one summary line, which the check repeats at its end: a suite
whose container tests a host without Docker skips is "ok" there, and a route changed on
such a host was broken on main until the next check ran them (2026-12-13).

It also fails when a test module, or the code it loads, leaves on sys.path plugins/filter
or a package's own directory (one holding __init__.py), however the path was spelled:
there the filter files (people.py, accounts.py) and the package's modules (cluster_tools'
rich.py) shadow other modules of those names for everything imported after
(tests/python-rules/test_filter_path, whose text rule missed a path built in a loop).
sys.path is looked at after each test module is loaded and after the run.

Every test runs in one time zone, ZONE, whatever the host's: a message shows local time,
and a test written on a host in Korea passed there and failed on the hub the day its
deploy moved it to UTC (2026-12-13), and on CI's UTC runners. A zone with an offset also
fails a test whose code mixes UTC and local time, which UTC itself would hide. A test of
zone handling sets its own.
"""

import collections
import gc
import os
import sys
import time
import unittest
import warnings
from pathlib import Path

import host_guard

FILTERS = (Path(__file__).resolve().parents[2] / "plugins" / "filter").resolve()
on_path = []  # (after what, the sys.path entry) for each shadowing entry found


def _check_path(after):
    for entry in sys.path:
        try:
            here = Path(entry or os.getcwd()).resolve()
            shadows = here == FILTERS or (here / "__init__.py").is_file()
        except (OSError, RuntimeError):
            continue
        if shadows and (after, entry) not in on_path:
            on_path.append((after, entry))


class Loader(unittest.TestLoader):
    """unittest's loader, looking at sys.path once each test module is imported."""

    def loadTestsFromModule(self, module, *args, **kwargs):
        _check_path(f"loading {module.__name__}")
        return super().loadTestsFromModule(module, *args, **kwargs)

    def loadTestsFromName(self, name, module=None):
        tests = super().loadTestsFromName(name, module)
        _check_path(f"loading {name}")
        return tests


ZONE = "Asia/Seoul"
os.environ.update(host_guard.environment())  # no test acts on this host, run by check.sh or alone
os.environ["TZ"] = ZONE  # and none depends on its time zone (above)
time.tzset()
seen = []
_show = warnings.showwarning


def _record(message, category, filename, lineno, file=None, line=None):
    if issubclass(category, ResourceWarning):
        seen.append(f"{filename}:{lineno}: {message}")
    _show(message, category, filename, lineno, file, line)


warnings.showwarning = _record
sys.path[0] = os.getcwd()  # as `python -m unittest` has it, not this file's directory
program = unittest.main(
    module=None, argv=["python -m unittest", *sys.argv[1:]], exit=False, testLoader=Loader()
)
gc.collect()  # what nothing references any longer warns now, not after the check
_check_path("the run")
if on_path:
    print("\nplugins/filter or a package's own directory was put on sys.path: load a filter", file=sys.stderr)
    print(
        'with tests/lib/in_tree.load("plugins/filter/<name>.py"), a package from its parent', file=sys.stderr
    )
    for after, entry in on_path:
        print(f"  {entry!r}, after {after}", file=sys.stderr)
    sys.exit(1)
if seen:
    print(f"\n{len(seen)} ResourceWarning(s): close what is opened (with, or .close()):", file=sys.stderr)
    for where in seen:
        print(f"  {where}", file=sys.stderr)
    sys.exit(1)
if not program.result.testsRun:
    # unittest's own exit status for it (5, Python 3.12+); exit=False hands back a result
    # whose wasSuccessful() is true, so a selector that names nothing passed the check.
    print("no tests ran: the module or name given holds none", file=sys.stderr)
    sys.exit(5)
skipped = collections.Counter(reason for _, reason in program.result.skipped)
if skipped:
    reasons = "; ".join(f"{count} ({reason})" for reason, count in skipped.items())
    print(f"summary: skipped on this host: {reasons}")
sys.exit(0 if program.result.wasSuccessful() else 1)
