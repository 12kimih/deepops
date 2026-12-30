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

No test asks another host, or reads what this one's deploy wrote for the cluster's own tools
and its Slurm (SITE): a test of the Slack bot read the Prometheus address there and asked the live one at
every check on a cluster host (2026-12-26). A file under SITE is not there to a test, as on
a host of no cluster. A connection beyond loopback and a lookup of a name that is not
localhost are refused as they are made and fail the run, each named with the test file's
line (sys.addaudithook). What a test starts as a process of its own is not seen here.

Every test runs in one time zone, ZONE, whatever the host's: a message shows local time,
and a test written on a host in Korea passed there and failed on the hub the day its
deploy moved it to UTC (2026-12-13), and on CI's UTC runners. A zone with an offset also
fails a test whose code mixes UTC and local time, which UTC itself would hide. A test of
zone handling sets its own.

And by one umask, UMASK: Ubuntu's 002 for a person's own files made a role's `mode: "0644"` a change,
and three suites failed there alone (2026-12-28).
"""

import collections
import gc
import ipaddress
import os
import socket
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
SITE = ("/etc/cluster-tools/", "/etc/slurm/", "/run/slurm/")
reached = []  # (what, where in a test) for each thing refused


def _of_this_host(host):
    """Whether HOST, as a socket call takes it, is this host by its loopback."""
    host = host.decode() if isinstance(host, bytes) else host
    if host in (None, "", "localhost"):
        return True
    try:
        address = ipaddress.ip_address(host.partition("%")[0])
    except ValueError:
        return False
    return (getattr(address, "ipv4_mapped", None) or address).is_loopback


def _is_address(host):
    try:
        ipaddress.ip_address(host.decode() if isinstance(host, bytes) else host)
    except ValueError:
        return False
    return True


def _refuse(what, error):
    frame, where = sys._getframe(2), "no test's line"
    while frame:
        if "/tests/" in frame.f_code.co_filename and not frame.f_code.co_filename.startswith(__file__):
            where = f"{frame.f_code.co_filename}:{frame.f_lineno}"
            break
        frame = frame.f_back
    if (what, where) not in reached:
        reached.append((what, where))
    raise error


def _audit(event, args):
    if event == "open":
        path = args[0]
        if isinstance(path, (str, bytes)) and os.fsdecode(path).startswith(SITE):
            raise FileNotFoundError(2, "no file of the site's to a test", path)
    elif event in ("socket.connect", "socket.sendto"):
        address = args[1]
        if (
            isinstance(address, tuple)
            and isinstance(address[0], (str, bytes))
            and not _of_this_host(address[0])
        ):
            _refuse(
                f"it reached {address[0]} port {address[1]}", ConnectionRefusedError(111, "refused to a test")
            )
    elif event == "socket.getaddrinfo" and not _of_this_host(args[0]) and not _is_address(args[0]):
        _refuse(f"it looked up {args[0]}", socket.gaierror(socket.EAI_NONAME, "refused to a test"))


UMASK = 0o022
os.umask(UMASK)
sys.addaudithook(_audit)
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
if reached:
    print("\na test reached beyond this host: give it a stand-in:", file=sys.stderr)
    for what, where in reached:
        print(f"  {what} ({where})", file=sys.stderr)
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
