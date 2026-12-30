#!/usr/bin/env python3
"""Which programs are judged, each by itself: its Python, its Rust and its cases as they are now.

    judged.py open                the files of judge/cases whose mark no record has, a line each
    judged.py begin [NAME...]     the first line of a run: the commit it is about to judge; refuses a
                                  tree with changes, and one of them with fewer breaks than its cases
                                  had before in this history
    judged.py record DIRECTORY    records that commit: the marks of what differed nowhere. DIRECTORY
                                  has the run: told (its output) and cases.json (judge.py --told)
    judged.py ready [REVISION]    says which programs are behind by what differs from REVISION
                                  (origin/main), and warns of one the site runs in Rust: the next
                                  deploy puts it back on the Python. It refuses nothing
    judged.py programs            each program of judge/cases: judged, or what put it behind

The mark of a file of cases stands for three things: every module of cluster_tools its programs can
load, with their content; the crates its package stands on, with what of Cargo.lock the hosts' binary is
built from, and the toolchain; and the cases. A change of any of them puts it behind, and nothing else does: main's Python moves without
asking the Rust, and what it moved runs in Python on every host until its port is judged. A program is
judged when its own mark is in a record, and that of each module it can load that has cases and whose
Rust it stands on: sq loads the energy ledger's Python and nothing of its Rust.

A break that is right to go is said beside the others, in the program's file of judge/cases, as
FEWER = (MOST, NOW, "why"): the most there ever were, and how many are left.

A case with a filesystem that answers nothing runs in a virtual machine alone (judge.py --dead): a record
says how many a run left out of each file, and so does judged.json. They were not judged there.

A record is a blob under refs/rust-judged/COMMIT of this repository, so it goes nowhere with a push and
is gone with the clone. Run by the checkout's own Python (tomllib, PyYAML).
"""

import ast
import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import tomllib
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(Path(__file__).resolve().parent), str(ROOT / "scripts/deepops")]
import port_map  # noqa: E402
import tool_modules  # noqa: E402

REFS = "refs/rust-judged/"
BEGIN = "judging "
# What every crate is built with.
BINARY = "cluster-tools"
BUILD = ("rust/Cargo.toml", "rust/Cargo.lock", "rust/rust-toolchain.toml")
FUNCTIONS = re.compile(r"^summary: (\d+) functions, (\d+) of (\d+) calls answered, (\d+) differ$", re.M)
PARTED = re.compile(r"^DIFFERS \w+: (\d+) of \d+, of ([\w? ]+)$", re.M)


def git(*words, given=None):
    done = subprocess.run(["git", *words], cwd=ROOT, input=given, capture_output=True, text=True, errors="replace", check=True)  # fmt: skip
    return done.stdout.strip()


# --- what stands now


def crates_in(modules, plan):
    """The crates that the packages of MODULES are written in."""
    packages = [entry for entry in plan["packages"].values() if set(entry["modules"]) & modules]
    return {crate for entry in packages for crate in entry["crates"].split(", ")}


def built():
    """What the hosts' binary is built from beside its crates, as one word: of Cargo.lock the packages it
    reaches, of Cargo.toml all but the dependencies it does not. A crate of another binary moves none."""
    lock = tomllib.loads((ROOT / "rust/Cargo.lock").read_text()).get("package", [])
    named = {}
    for one in lock:
        named.setdefault(one["name"], []).append(one)
    leads = {
        f"{one['name']} {one['version']}": [
            f"{name} {found['version']}"
            for name, _, version in (used.partition(" ") for used in one.get("dependencies", []))
            for found in named.get(name, [])
            if version.split(" ")[0] in ("", found["version"])
        ]
        for one in lock
    }
    reached = port_map.reached([name for name in leads if name.startswith(f"{BINARY} ")], leads)
    manifest = tomllib.loads((ROOT / "rust/Cargo.toml").read_text())
    names = {name.split(" ")[0] for name in reached}
    asked = manifest.get("workspace", {}).get("dependencies", {})
    for name in set(asked) - names:
        # A dependency under another name than its package's says which it is.
        if not isinstance(asked[name], dict) or asked[name].get("package") not in names:
            del asked[name]
    whole = [one for one in lock if f"{one['name']} {one['version']}" in reached]
    return hashlib.sha256(json.dumps([manifest, whole], sort_keys=True).encode()).hexdigest()


@cache
def present():
    """{file of cases: {"mark", "ids": {path of its Python: blob}, "rust": [paths], "modules": [names]}}
    of the commit checked out here."""
    plan, modules = tomllib.loads(port_map.MAP.read_text()), tool_modules.package(ROOT)
    ids = {}
    for tree, inside in (("HEAD", ""), ("HEAD:rust/crates", "rust/crates/")):
        for line in git("ls-tree", *([] if inside else ["-r"]), tree).splitlines():
            about, name = line.split("\t")
            ids[inside + name] = about.split()[2]
    loads_of = {name: tool_modules.loads(path.read_text(), modules) for name, path in modules.items()}
    out, ids["rust/Cargo.toml"], ids["rust/Cargo.lock"] = {}, built(), ""  # the first word is of both
    for case, judges in port_map.judged_by(modules).items():
        loads = sorted(port_map.reached({"__init__", *(judges & set(modules))}, loads_of))
        python = sorted(str(modules[name].relative_to(ROOT)) for name in loads)
        crates = port_map.reached(crates_in(judges, plan), port_map.stands_on()) | {BINARY}
        rust = sorted([*(f"rust/crates/{name}" for name in crates), *BUILD, f"rust/judge/cases/{case}.py"])
        said = json.dumps([(path, ids.get(path)) for path in (*python, *rust)])
        out[case] = {
            "mark": hashlib.sha256(said.encode()).hexdigest()[:16],
            "ids": {path: ids.get(path) for path in python},
            "rust": rust,
            "modules": loads,
            "own": sorted(f"rust/crates/{name}" for name in crates_in({case}, plan)),
        }
    return out


# --- what was judged


def records():
    """{commit: its record}, the oldest first."""
    names = git("for-each-ref", "--format=%(refname)", REFS).split()
    found = {name[len(REFS) :]: json.loads(git("cat-file", "blob", name)) for name in names}
    return dict(sorted(found.items(), key=lambda one: one[1].get("when", "")))


def verdicts():
    """{file of cases: the commit it was judged at as it is now, or None}."""
    marks = {}
    for commit, record in records().items():
        for case, mark in record.get("marks", {}).items():
            marks[case, mark] = commit
    return {case: marks.get((case, now["mark"])) for case, now in present().items()}


def left_out():
    """{file of cases judged as it is now: how many of its cases that judgement left out}."""
    known = records()
    found = {
        name: known[commit].get("left", {}).get(name, 0) for name, commit in verdicts().items() if commit
    }
    return {name: number for name, number in found.items() if number}


def moved(case):
    """What put CASE behind, in words."""
    now = present()[case]
    last = next((one for one in reversed(list(records().values())) if case in one.get("marks", {})), None)
    if not last:
        return "it was never judged"
    changed = [path for path, blob in now["ids"].items() if last["files"].get(path) != blob]
    if not changed:
        return "its Rust or its cases changed since it was judged"
    names = ", ".join(sorted(Path(path).stem for path in changed))
    commit = git("log", "-1", "--format=%h (%s)", "HEAD", "--", *changed)
    return f"its Python moved with {commit}: {names}"


def programs():
    """{file of cases: "" where it is judged with all it can load, else what put it behind}."""
    known, all_now, out = verdicts(), present(), {}
    for case, now in all_now.items():
        needs = [
            name for name in now["modules"] if name in known and set(all_now[name]["own"]) <= set(now["rust"])
        ]
        behind = [name for name in (case, *needs) if not known[name]]
        if not behind:
            out[case] = ""
        elif behind[0] == case:
            out[case] = moved(case)
        else:
            out[case] = f"{behind[0]}, which it uses: {moved(behind[0])}"
    return out


# --- a run


def count(text):
    """(how many breaks a file of cases has, FEWER's two numbers or None)."""
    said = {}
    for node in ast.parse(text).body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            said[node.targets[0].id] = node.value
    fewer = ast.literal_eval(said["FEWER"])[:2] if "FEWER" in said else None
    return len(said["BREAKS"].elts), fewer


def contents(blobs):
    """{blob: its text} of BLOBS, all read by one git."""
    blobs, texts, at = sorted(blobs), {}, 0
    given = "".join(f"{blob}\n" for blob in blobs).encode()
    said = subprocess.run(["git", "cat-file", "--batch"], cwd=ROOT, input=given, capture_output=True, check=True)  # fmt: skip
    for blob in blobs:  # "ID blob SIZE", the text, a line's end
        start = said.stdout.index(b"\n", at) + 1
        size = int(said.stdout[at:start].split()[2])
        texts[blob] = said.stdout[start : start + size].decode(errors="replace")
        at = start + size + 1
    return texts


def lost(names):
    """What is said of each of NAMES whose cases have fewer breaks than any version of them before, on
    every way that led here: what a merge leaves out is no change of a commit's, and nobody sees it."""
    cases, found = "rust/judge/cases", []
    ways = git("log", "--full-history", "-m", "--raw", "--no-renames", "--no-abbrev", "--format=", "HEAD", "--", cases)  # fmt: skip
    blobs = {}
    for line in ways.splitlines():
        ids, _, path = line.partition("\t")
        blobs.setdefault(path, set()).update(word for word in ids.split()[2:4] if set(word) != {"0"})
    texts = contents({blob for name in names for blob in blobs.get(f"{cases}/{name}.py", ())})
    for name in names:
        path = f"{cases}/{name}.py"
        most = 0
        for blob in blobs.get(path, ()):
            with contextlib.suppress(SyntaxError):  # one of a merge half done has no breaks to count
                most = max(most, count(texts[blob])[0])
        now, fewer = count((ROOT / path).read_text())
        if now < most and fewer != (most, now):
            found.append(
                f"{name}: it had {most} breaks, {now} are left; bring them back, or say why in FEWER"
            )
    return found


def here():
    """The commit the tree is, or ValueError where it is none."""
    if git("status", "--porcelain", "--untracked-files=no", "--ignore-submodules"):
        raise ValueError("the tree has changes, which no commit names")
    return git("rev-parse", "HEAD")


def begin(names):
    gone = lost(names or sorted(present()))
    if gone:
        raise ValueError("; ".join(gone))
    return f"{BEGIN}{here()}: {' '.join(names) or 'all'}"


def record(directory):
    """Keeps what the run in DIRECTORY proved: (the record, the files of cases that differ). A shared
    function that differs is a difference of every program that loads the module it is in."""
    commit, told = here(), Path(directory, "told").read_text()
    if not told.startswith(f"{BEGIN}{commit}: "):
        raise ValueError(f"the run did not judge {commit[:12]}, which the tree is now")
    functions = FUNCTIONS.findall(told)
    parted = [(int(count), set(names.split())) for count, names in PARTED.findall(told)]
    if (
        not functions
        or any(answered != asked for _, answered, asked, _ in functions)
        or sum(int(wrong) for *_, wrong in functions) != sum(count for count, _ in parted)
        or any("?" in names for _, names in parted)
    ):
        raise ValueError("the functions all programs share were not judged")
    parted = set().union(*(names for _, names in parted))
    cases = json.loads(Path(directory, "cases.json").read_text())
    before, now = records().get(commit, {}), present()
    equal = sorted(
        name
        for name, (count, differ, *_) in cases.items()
        if count and not differ and not parted & set(now[name]["modules"])
    )
    if not equal:
        raise ValueError("no program was judged equal")
    before = before if "marks" in before else {"marks": {}, "cases": {}}
    said = {
        "commit": commit,
        "when": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "marks": {**before["marks"], **{name: now[name]["mark"] for name in equal}},
        "cases": {**before["cases"], **{name: cases[name][0] for name in equal}},
        # Cases no run on a node has: with a filesystem that answers nothing (judge.py --dead).
        "left": {**before.get("left", {}), **{name: sum(cases[name][3:]) for name in equal}},
        "files": {path: blob for one in now.values() for path, blob in one["ids"].items()},
        "functions": int(functions[0][0]),
        "calls": sum(int(answered) for _, answered, *_ in functions),
    }
    git("update-ref", REFS + commit, git("hash-object", "-w", "--stdin", given=json.dumps(said)))
    return said, sorted(set(cases) - set(equal))


def switched_on():
    """The programs the site's configuration names to run in Rust (cluster_tools_lib_rust_programs),
    by its text: a file of it may hold secrets, which need a password to load."""
    site, found = Path(os.environ.get("DEEPOPS_CONFIG_DIR") or ROOT / "config"), set()
    for path in sorted([*site.glob("group_vars/**/*.y*ml"), *site.glob("host_vars/**/*.y*ml")]):
        text = path.read_text(errors="replace")
        for listed in re.findall(r"^cluster_tools_lib_rust_programs:[ ]*(\[[^\]]*\]|(?:\s*(?:-[^\n]*|#[^\n]*))*)", text, re.M):  # fmt: skip
            found |= set(re.findall(r"[a-z_][a-z0-9_]*", re.sub(r"#[^\n]*", "", listed)))
    return found


def ready(revision):
    """(the programs that what differs from REVISION puts behind, those behind that the site runs in
    Rust), each {program: why}. Nobody is refused for one: it runs in Python until it is judged."""
    base = git("merge-base", "HEAD", revision)
    changed = git("diff", "--name-only", base, "HEAD").splitlines()
    touched = [
        case
        for case, now in present().items()
        if any(path in now["ids"] or path == own or path.startswith(own + "/") for path in changed for own in now["rust"])
    ]  # fmt: skip
    live = switched_on()
    if not touched and not live:
        return {}, {}
    behind = {case: why for case, why in programs().items() if why}
    return (
        {case: behind[case] for case in touched if case in behind},
        {case: why for case, why in behind.items() if case in live},
    )


def main(argv):
    action, *rest = argv or [""]
    counts = {"open": (0,), "begin": range(1000), "record": (1,), "ready": (0, 1), "programs": (0,)}
    if len(rest) not in counts.get(action, ()):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    try:
        if action == "open":
            for case, commit in sorted(verdicts().items()):
                if not commit:
                    print(case)
        elif action == "begin":
            print(begin(rest))
        elif action == "programs":
            left = left_out()
            for case, why in sorted(programs().items()):
                but = f", but for {left[case]} cases with a dead filesystem" if case in left else ""
                print(f"{case}: {why or 'judged' + but}")
        elif action == "record":
            said, differ = record(rest[0])
            print(f"summary: {len(said['marks'])} files of cases judged at {said['commit'][:12]}")
            if differ:
                raise ValueError(f"these differ and are not recorded: {' '.join(differ)}")
        elif not any("marks" in one for one in records().values()):
            print("summary: this clone has no record of a judgement, so none is asked for")
        else:
            behind, live = ready(rest[0] if rest else "origin/main")
            for case, why in live.items():
                print(f"warning: {case} IS SWITCHED ON AND BEHIND: the next deploy puts it back on the Python until it is judged; {why}")  # fmt: skip
            if behind:
                print(f"summary: {len(behind)} programs run in Python until they are judged (rust/tools/check.sh judge): {' '.join(behind)}")  # fmt: skip
            else:
                print("summary: nothing this changes puts a program behind")
    except ValueError as e:
        print(f"judged: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
