#!/usr/bin/env python3
"""The order scripts/check.sh starts its steps in: longest first.

    check_times.py order TIMES    step names on stdin, one a line; their indexes on
                                  stdout, longest last time first, unknown ones first
    check_times.py record TIMES   "SECONDS<TAB>NAME" lines on stdin: this run's times,
                                  kept over TIMES' others
    check_times.py limits TIMES   step names on stdin; the seconds each may take (limit())
    check_times.py units TIMES    test files (tests/<suite>/test_x.py) on stdin, one a
                                  line; on stdout the steps they are, "FILE<TAB>UNIT" a
                                  line: UNIT a method (Class.test_name) for a file run
                                  as its methods, empty for one run whole

A run takes as long as its last step to end. In the order the steps are declared, a
nine-minute step listed late ran past all the others (794s for 540s of work per CPU,
2026-11-26); started first, it runs beside them. TIMES (one "SECONDS<TAB>NAME" a line;
check.sh keeps it in the clone's shared git directory, for all its worktrees) is a
cache: missing or unreadable, every step is unknown and the order is the declared
one. A step never met before is assumed long, so a new slow step cannot end the run
late.

A test file is one step until it is slow: then each of its methods is one, so the run
is not as long as that file alone (2026-11-28: one file of playbook runs took 261s of a
407s run). Slow is read from the last run, whole or split, so a file split once stays
split while its methods together stay slow, and a test file needs no marker for it. A
suite marked slow (a .slow file) always runs as its methods. A file whose methods cannot
be read (scripts/deepops/test_units.py) runs whole. All files are answered in one call:
one call a file took most of a minute before the first step began on a loaded host.
Python 3.9 or newer, standard library only.
"""

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402
import test_units  # noqa: E402

UNKNOWN = float("inf")
# A test file whose last run took this long runs as its methods, side by side.
SPLIT_SECONDS = 60
# How long a step may take: LIMIT_TIMES its last time, within these bounds; one never
# measured gets the most. The longest, all of ansible-lint, takes six minutes on a loaded
# host; a step waiting on something that never comes held its check slot for half an hour.
LIMIT_TIMES, LIMIT_LEAST, LIMIT_MOST = 5, 300, 1200


def load(path):
    times = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                secs, _, name = line.rstrip("\n").partition("\t")
                if name and secs.isdigit():
                    times[name] = int(secs)
    except OSError:
        pass
    return times


def order(names, times):
    """Indexes of NAMES, longest known time first, unknown first of all, ties declared."""
    return sorted(range(len(names)), key=lambda i: (-times.get(names[i], UNKNOWN), i))


def limit(name, times):
    """The seconds the step NAME may take before check.sh ends it."""
    return int(min(LIMIT_MOST, max(LIMIT_LEAST, LIMIT_TIMES * times.get(name, UNKNOWN))))


def slow(name, times):
    """Whether the test file step NAME ("unit tests (suite/module)") took SPLIT_SECONDS
    or more in its last run: whole, or as its methods together."""
    split = name[:-1] + "."
    total = times.get(name, 0) + sum(t for n, t in times.items() if n.startswith(split))
    return total >= SPLIT_SECONDS


def units(files, times):
    """(file, unit) of each step the test FILES are: unit "" for a file run whole."""
    out = []
    for file in filter(None, files):
        path = Path(file)
        name = f"unit tests ({path.parent.as_posix()}/{path.stem})"
        methods = []
        if (path.parent / ".slow").exists() or slow(name, times):
            methods = test_units.units(path.read_text(encoding="utf-8"))
        out += [(file, m) for m in methods] if len(methods) > 1 else [(file, "")]
    return out


def record(path, new):
    """TIMES with NEW ({name: seconds}) over it, written whole (a reader never sees half)."""
    times = {**load(path), **new}
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".check-times.")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.writelines(f"{secs}\t{name}\n" for name, secs in sorted(times.items()))
    os.replace(tmp, path)


def main(argv):
    parser = cli.parser(__doc__)
    parser.add_argument("action", choices=("order", "record", "limits", "units"))
    parser.add_argument("times", metavar="TIMES")
    args = parser.parse_args(argv)
    path = args.times
    lines = sys.stdin.read().splitlines()
    if args.action == "units":
        print("".join(f"{file}\t{unit}\n" for file, unit in units(lines, load(path))), end="")
        return 0
    if args.action == "order":
        print("\n".join(str(i) for i in order(lines, load(path))))
    elif args.action == "limits":
        times = load(path)
        print("\n".join(str(limit(name, times)) for name in lines))
    else:
        new = {}
        for line in lines:
            secs, _, name = line.partition("\t")
            if name and secs.isdigit():
                new[name] = int(secs)
        record(path, new)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
