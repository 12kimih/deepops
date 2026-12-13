#!/usr/bin/env python3
"""The unit test files a change can reach, for the commit hook's check (check.sh --fast).

    test_scope.py [--root DIR] < CHANGED    the test files to run, one a line, or ALL

CHANGED is the change's files, one a line (check.sh: against the merge base with
origin/main, staged ones included). A test file is reached when it is changed itself,
lives in a suite (tests/<suite>/) a changed file is in, or names a changed file: its
path, its file name, a Python module's name, a role's name for one of the role's
Ansible files (tasks, defaults, vars, meta, handlers, templates), or a quoted path
pattern the file matches (a test of every role's defaults reads "roles/*/defaults/main.yml").
scripts/validation's tests are reached the same way. A change to what every test stands on (FOUNDATION) reaches them all, and
so does a change that cannot be read (ALL). Hook runs took 30 to 40 minutes beside one
another with every quick suite in each (690 steps); the full check at push runs every
suite, so a test this misses still runs before anything is pushed.
Standard library only.
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402
from repo_files import tracked  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
# What every test runs on: a change here reaches every test.
FOUNDATION = re.compile(
    r"^(tests/lib/|scripts/check\.sh$|scripts/deepops/(unrecorded|repo_files|yaml_load|cli)\.py$|"
    r"ansible\.cfg$|pyproject\.toml$|uv\.lock$|roles/requirements\.yml$)"
)
ROLE_PARTS = {"tasks", "defaults", "vars", "meta", "handlers", "templates"}
# Names too common to say a test reads that file.
COMMON = {"main", "__init__", "defaults", "tasks", "vars", "meta", "handlers", "templates", "files", "README"}


def keys(path):
    """The words a test that reads PATH holds: the path, its file name, a module's or a
    role's name."""
    p = Path(path)
    found = {path}
    if p.stem not in COMMON:  # main.yml, defaults/main.yml: in every role
        found.add(p.name)
        if p.suffix == ".py":
            found.add(p.stem)
    parts = p.parts
    # A role's own Ansible files: a test of the role names it. A file it ships
    # (files/, library/) is named by its own name: cluster_tools_lib holds a hundred.
    if len(parts) > 3 and parts[0] == "roles" and parts[2] in ROLE_PARTS:
        found.add(f"roles/{parts[1]}")
        found.add(parts[1])
    return {k for k in found if len(k) > 2 and k not in COMMON}


# A quoted path pattern in a test: "roles/*/defaults/main.yml", 'tests/**/*.py'.
PATTERN = re.compile(r"""["']([\w.-]+/[\w./*?-]*[*?][\w./*?-]*)["']""")


def glob_regex(pattern):
    """PATTERN's quoted glob as a regex over a whole path: * and ? stay in one directory,
    **/ spans any number of them (glob's own rules)."""
    out = []
    for part in re.split(r"(\*\*/|\*|\?)", pattern):
        out.append({"**/": "(?:.*/)?", "*": "[^/]*", "?": "[^/]"}.get(part, re.escape(part)))
    return re.compile("".join(out) + r"\Z")


def scope(changed, root=ROOT):
    """The test files CHANGED reaches (sorted relative paths), or None for all of them."""
    changed = [c for c in changed if c]
    if any(FOUNDATION.match(c) for c in changed):
        return None
    tests = [
        t.relative_to(root).as_posix()
        for t in tracked("tests/*/test_*.py", "scripts/validation/tests/test_*.py", root=root)
    ]
    suites = {suite(c) for c in changed if suite(c)}
    words = set().union(*(keys(c) for c in changed)) if changed else set()
    pattern = (
        re.compile("|".join(rf"(?<![\w-]){re.escape(w)}(?![\w-])" for w in sorted(words))) if words else None
    )
    found = []
    for test in tests:
        text = (root / test).read_text(errors="replace")
        if test in changed or suite(test) in suites:
            found.append(test)
        elif pattern and pattern.search(text):
            found.append(test)
        elif any(glob_regex(g).match(c) for g in set(PATTERN.findall(text)) for c in changed):
            found.append(test)
    return found


def suite(path):
    """The suite a path is in: tests/<suite>/... or scripts/validation/tests/..., else ''."""
    if path.startswith("scripts/validation/tests/"):
        return "scripts/validation/tests"
    return path.split("/")[1] if path.startswith("tests/") and path.count("/") >= 2 else ""


def main(argv):
    parser = cli.parser(__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    found = scope(sys.stdin.read().splitlines(), args.root)
    print("ALL" if found is None else "\n".join(found))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
