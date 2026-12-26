#!/usr/bin/env python3
"""Which commits had the whole judgement (rust/tools/check.sh whole), and what a push may go by.

    judged.py key [REVISION]      the content the judgement hangs on, as one word
    judged.py of [REVISION]       the record of the commit itself, or 1 and why there is none
    judged.py same [REVISION]     the record of any commit with the same content, or 1
    judged.py breaks              refuses a program with fewer breaks than the last whole judgement
                                  had: a merge that loses some loses tests, and says nothing
    judged.py begin               the first line of a whole run: the commit it is about to judge
    judged.py record FILE         records that commit, with what the run in FILE said; refused
                                  where the tree is not that commit any more, or has changes, or
                                  the run has a difference

A break that is right to go is said beside the others, in the program's file of judge/cases, as
FEWER = (BEFORE, NOW, "why"); it holds for that one step.

One difference refuses the whole commit, not the program that differs alone: which others share
the module at fault would be judged by hand, and sometimes wrongly (rust/PORTING.md).

A record is a blob under refs/rust-judged/COMMIT of this repository, so it goes nowhere with
a push and is gone with the clone. A binary for a host is built only from a commit with a
record of its own (rust/tools/release_build.py). Python 3.9 or newer, standard library only.
"""

import ast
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
    # The pages beside the Rust say what it is, and are no part of it.
    files = [line for line in git("ls-tree", "-r", revision, "--", *CONTENT).splitlines()
             if not re.search(r"\trust/[^/]+\.md$", line)]  # fmt: skip
    return hashlib.sha256("\n".join(files).encode()).hexdigest()[:16]


def records():
    """{commit: its record}."""
    names = git("for-each-ref", "--format=%(refname)", REFS).split()
    return {name[len(REFS) :]: json.loads(git("cat-file", "blob", name)) for name in names}


def breaks(revision):
    """{program: (how many breaks its cases have at REVISION, the step down it allows or None)}."""
    names = git("ls-tree", "--name-only", revision, "rust/judge/cases/").splitlines()
    out = {}
    for name in sorted(name for name in names if re.search(r"/[a-z]\w*\.py$", name)):
        said = {}
        for node in ast.parse(git("cat-file", "blob", f"{revision}:{name}")).body:
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                said[node.targets[0].id] = node.value
        fewer = ast.literal_eval(said["FEWER"])[:2] if "FEWER" in said else None
        out[Path(name).stem] = (len(said["BREAKS"].elts), fewer)
    return out


def last(revision):
    """The record of the newest commit judged whole that REVISION comes from; the newest there is
    where it comes from none (a branch that was rebased); None in a clone without any."""
    found = records()
    before = git("rev-list", revision).split()
    return next((found[one] for one in before if one in found), None) or max(
        found.values(), key=lambda record: record["when"], default=None
    )


def lost(before, now):
    """What is said of each program that has fewer breaks in NOW (breaks()) than in BEFORE
    ({program: how many})."""
    found = []
    for name, count in sorted(before.items()):
        left, fewer = now.get(name, (0, None))
        if left < count and fewer != (count, left):
            found.append(f"{name}: {count} breaks before, {left} now")
    return found


def compared(revision):
    """(why the breaks are refused or [], what they were compared with)."""
    record, now = last(revision), breaks(revision)
    if not record:
        return [], f"{sum(count for count, _ in now.values())} breaks; no whole judgement in this clone to compare them with"  # fmt: skip
    # The records before this rule have no numbers, but their commits do.
    before = record.get("breaks") or {name: one[0] for name, one in breaks(record["commit"]).items()}
    said = f"{sum(count for count, _ in now.values())} breaks, {sum(before.values())} in the whole judgement of {record['commit'][:12]}"  # fmt: skip
    return lost(before, now), said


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
    said["breaks"] = {name: count for name, (count, _) in breaks("HEAD").items()}
    git("update-ref", REFS + commit, git("hash-object", "-w", "--stdin", given=json.dumps(said)))
    return said


def main(argv):
    action, *rest = argv or [""]
    counts = {"begin": (0,), "breaks": (0,), "record": (1,), "key": (0, 1), "of": (0, 1), "same": (0, 1)}
    if len(rest) not in counts.get(action, ()):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    if action == "breaks":
        found, said = compared("HEAD")
        print(f"summary: {said}")
        for line in found:
            print(f"judged: {line}: bring them back, or say why in FEWER (rust/judge/cases)", file=sys.stderr)
        return 1 if found else 0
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
