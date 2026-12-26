#!/usr/bin/env python3
"""Which commits had the whole judgement (rust/tools/check.sh whole), and what a push may go by.

    judged.py key [REVISION]      the content the judgement hangs on, as one word
    judged.py of [REVISION]       the record of the commit itself, or 1 and why there is none
    judged.py same [REVISION]     the record of any commit with the same content, or 1
    judged.py begin               the first line of a whole run: the commit it is about to judge
    judged.py record FILE         records that commit, with what the run in FILE said; refused
                                  where the tree is not that commit any more, or has changes, or
                                  the run has a difference

One difference refuses the whole commit, not the program that differs alone: which others share
the module at fault would be judged by hand, and sometimes wrongly (rust/PORTING.md).

A record is a blob under refs/rust-judged/COMMIT of this repository, so it goes nowhere with
a push and is gone with the clone. A binary for a host is built only from a commit with a
record of its own (rust/tools/release_build.py). Python 3.9 or newer, standard library only.
"""

import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REFS = "refs/rust-judged/"
# The Rust, the Python it is judged against, and what the judge takes from the tests.
CONTENT = ("rust", "roles/cluster_tools_lib", "plugins/module_utils", "plugins/filter", "tests/cluster-tools", "tests/lib")  # fmt: skip
BEGIN = "judging the whole of "
CASES = re.compile(r"^summary: (\d+) cases, (\d+) differ, (\d+) of them compared nothing$", re.M)
FUNCTIONS = re.compile(r"^summary: (\d+) functions, (\d+) of (\d+) calls answered, (\d+) differ$", re.M)


def git(*words, given=None):
    done = subprocess.run(["git", *words], cwd=ROOT, input=given, capture_output=True, text=True, errors="replace", check=True)  # fmt: skip
    return done.stdout.strip()


def key(revision):
    return hashlib.sha256(git("ls-tree", "-r", revision, "--", *CONTENT).encode()).hexdigest()[:16]


def records():
    """{commit: its record}."""
    names = git("for-each-ref", "--format=%(refname)", REFS).split()
    return {name[len(REFS) :]: json.loads(git("cat-file", "blob", name)) for name in names}


def read(text):
    """What a whole run said, or ValueError with why it is no judgement."""
    cases, functions = CASES.findall(text), FUNCTIONS.findall(text)
    if len(cases) != 1 or not functions:
        raise ValueError("the run did not come to its end")
    (count, differ, empty), answered = (
        map(int, cases[0]),
        all(asked == told for _, told, asked, _ in functions),
    )
    if differ or empty or not count or not answered or any(int(wrong) for *_, wrong in functions):
        raise ValueError("the run has differences")
    return {
        "cases": count,
        "functions": int(functions[0][0]),
        "calls": sum(int(told) for _, told, *_ in functions),
    }


def here():
    """The commit the tree is, or ValueError where it is none."""
    if git("status", "--porcelain", "--untracked-files=no", "--ignore-submodules"):
        raise ValueError("the tree has changes, which no commit names")
    return git("rev-parse", "HEAD")


def record(text):
    commit = here()
    if text.split("\n")[0] != BEGIN + commit:
        raise ValueError(f"the run did not judge {commit[:12]}, which the tree is now")
    when = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    said = {"commit": commit, "content": key("HEAD"), "when": when, **read(text)}
    git("update-ref", REFS + commit, git("hash-object", "-w", "--stdin", given=json.dumps(said)))
    return said


def main(argv):
    action, *rest = argv or [""]
    counts = {"begin": (0,), "record": (1,), "key": (0, 1), "of": (0, 1), "same": (0, 1)}
    if len(rest) not in counts.get(action, ()):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    if action in ("begin", "record"):
        try:
            print(BEGIN + here() if action == "begin" else json.dumps(record(Path(rest[0]).read_text())))
        except ValueError as e:
            print(f"judged: {e}", file=sys.stderr)
            return 1
        return 0
    revision = rest[0] if rest else "HEAD"
    if action == "key":
        print(key(revision))
        return 0
    commit, content = git("rev-parse", f"{revision}^{{commit}}"), key(revision)
    found = records()
    if action == "of":
        said = found.get(commit)
    else:
        said = next((record for record in found.values() if record["content"] == content), None)
    if not said:
        why = f"no whole judgement of {commit[:12]}: rust/tools/check.sh whole, in a batch job"
        print(f"judged: {why}", file=sys.stderr)
        return 1
    print(json.dumps(said))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
