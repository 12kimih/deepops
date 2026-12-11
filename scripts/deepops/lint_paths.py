#!/usr/bin/env python3
"""The paths on standard input that ansible-lint lints, one per line: those none of
.ansible-lint's exclude_paths covers.

ansible-lint applies exclude_paths to what it finds itself, not to files it is given:
scripts/check.sh --fast names the files a change touches, so it drops the excluded ones
here first, and lints what the full check lints.

Usage: git diff --name-only ... | scripts/deepops/lint_paths.py
"""

import fnmatch
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


def excluded(path, patterns):
    """Whether PATH (relative to the repository) falls under one of PATTERNS: a pattern
    ending in / covers the tree it names, any other the path it matches."""
    return any(
        fnmatch.fnmatch(path, pattern + "*" if pattern.endswith("/") else pattern) for pattern in patterns
    )


def main(argv):
    cli.parser(__doc__).parse_args(argv)
    patterns = (yaml.safe_load((ROOT / ".ansible-lint").read_text()) or {}).get("exclude_paths") or []
    for line in sys.stdin.read().splitlines():
        if line and not excluded(line, patterns):
            print(line)


if __name__ == "__main__":
    main(sys.argv[1:])
