#!/usr/bin/env python3
"""ansible-lint's work in parts: what each step of scripts/check.sh lints.

    lint_paths.py steps            every part, one a line: its name, then the arguments
                                   ansible-lint takes, separated by tabs
    lint_paths.py steps --changed  only the parts holding one of the changed files named
                                   on standard input (the commit hook, check.sh --fast)

One run over the whole tree starts a syntax check for every role and every playbook, one
after another on a few CPUs, and was the longest step by far (480 to 590 s, 2026-12-17).
In parts, every role and every playbook is a step of its own on a CPU of its own, and the
step cache (scripts/deepops/check_cache.py) runs again only the parts whose inputs
changed. The hook and the full check name a part alike, so a push does not lint again
what its commits' hooks passed.

Together the parts lint what one run lints, each file once: the tracked files (the index,
as every other linter here; a run by itself takes what it finds in the tree) less
.ansible-lint's exclude_paths, and each role as a role. A part names its files, which
ansible-lint then never leaves out, and excludes the trees the other parts hold
(ELSEWHERE), or a playbook would lint again every role and playbook it runs.
"""

import sys
from pathlib import Path

import pathspec
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402
import repo_files  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
# Trees whose files have parts of their own: what a part reaches there is not its own.
ELSEWHERE = ("roles/", "playbooks/")
# A directory is a role by any of these (ansiblelint.file_utils finds one the same way).
ROLE_DIRS = ("tasks", "handlers", "vars", "defaults", "meta")


def patterns(root=ROOT):
    """.ansible-lint's exclude_paths."""
    return (yaml.safe_load((root / ".ansible-lint").read_text()) or {}).get("exclude_paths") or []


def linted(paths, excludes):
    """PATHS (relative to the repository) less those under one of EXCLUDES, matched as
    ansible-lint matches them (gitignore's patterns)."""
    spec = pathspec.GitIgnoreSpec.from_lines(excludes)
    return [p for p in paths if not spec.match_file(p)]


def part(path):
    """The name of the part that lints PATH: its role, itself for a playbook, its top
    directory for anything else (the repository's own files together)."""
    parts = path.split("/")
    if parts[0] == "roles" and len(parts) > 2:
        return "/".join(parts[:2])
    if parts[0] == "playbooks" and path.endswith((".yml", ".yaml")):
        return path
    return parts[0] if len(parts) > 1 else "top files"


def parts(paths):
    """{name: the arguments ansible-lint lints that part with} for PATHS."""
    files = {}
    for path in sorted(paths):
        files.setdefault(part(path), []).append(path)
    out = {}
    for name, held in files.items():
        role = name.startswith("roles/") and any(
            p.startswith(f"{name}/{d}/") for p in held for d in ROLE_DIRS
        )
        out[name] = [*([name] if role else []), *held, "--exclude", *ELSEWHERE]
    return out


def main(argv):
    parser = cli.parser(__doc__)
    parser.add_argument("what", choices=["steps"])
    parser.add_argument("--changed", action="store_true")
    args = parser.parse_args(argv)
    tracked = [str(p.relative_to(ROOT)) for p in repo_files.tracked(root=ROOT)]
    steps = parts(linted(tracked, patterns()))
    if args.changed:
        touched = {part(p) for p in linted(sys.stdin.read().splitlines(), patterns())}
        steps = {name: arguments for name, arguments in steps.items() if name in touched}
    for name, arguments in steps.items():
        print("\t".join([name, *arguments]))


if __name__ == "__main__":
    main(sys.argv[1:])
