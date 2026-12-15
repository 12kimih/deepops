#!/usr/bin/env python3
"""The unit tests a change can reach, for the commit hook's check (check.sh --fast).

    test_scope.py --base REV --changed FILE < NAMES
                                  one word a step name of NAMES, in their order: run
                                  (a unit test the change can reach, or any other step)
                                  or skip

FILE holds the change's paths, one a line (check.sh: against REV, the merge base with
origin/main, staged and untracked files included). A unit test ("unit tests (...)") is
reached by what it read the last time it ran traced on this host (the step cache's
record, scripts/deepops/check_cache.py reach): when it never ran traced here, when what
it read then is not what the tree holds now, or when it read a changed file, looked up
a path the change adds or removes, or listed a directory the change adds a name to or
takes one from. A test that scans the tree (every tracked file under roles/, say) read
each file it scanned, so a change to any of them reaches it; no test declares what it
reads, and no guess from its text decides. A change to what every test stands on
(FOUNDATION: how the tests run, their library, the Python environment) reaches them all.

The steps it skips read nothing the change touched: they read the same in the tree as in
REV and pass there. The full check at push runs every one.
Standard library only.
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_cache  # noqa: E402
import cli  # noqa: E402

# What every test runs on: a change here reaches every test.
FOUNDATION = re.compile(
    r"^(tests/lib/|scripts/check\.sh$|scripts/deepops/(check_cache|unrecorded|repo_files|yaml_load|cli)\.py$|"
    r"ansible\.cfg$|pyproject\.toml$|uv\.lock$|roles/requirements\.yml$)"
)
UNIT = "unit tests ("


def scope(names, changed, base, tree="."):
    """For each step of NAMES: whether it runs ("run") or not ("skip")."""
    changed = [c for c in changed if c]
    if any(FOUNDATION.match(c) for c in changed):
        return ["run"] * len(names)
    units = [i for i, name in enumerate(names) if name.startswith(UNIT)]
    reached = check_cache.reach([names[i] for i in units], changed, base, tree)
    words = ["run"] * len(names)
    for i, hit in zip(units, reached):
        words[i] = "run" if hit else "skip"
    return words


def main(argv):
    parser = cli.parser(__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--changed", type=Path, required=True)
    args = parser.parse_args(argv)
    names = sys.stdin.read().splitlines()
    changed = args.changed.read_text().splitlines()
    try:
        words = scope(names, changed, args.base)
    except (OSError, ValueError, check_cache.subprocess.CalledProcessError) as e:
        print(f"test_scope.py: every test runs: {e}", file=sys.stderr)  # never a missed one
        words = ["run"] * len(names)
    print("\n".join(words))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
