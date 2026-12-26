#!/usr/bin/env python3
"""The binary as it goes to a host, which can say what it is.

    release_build.py python            the name of the Python package's release at this commit
    release_build.py build OUT_DIR     builds the binary of this commit into OUT_DIR as
                                       cluster-tools-COMMIT; prints {"path", "sha256", "commit",
                                       "python"}
    release_build.py judged DIR        that binary with what the judge says of it, as a deploy
                                       takes it: DIR/RELEASE/cluster-tools and judged.json
    release_build.py pushed COMMIT     starts the job that does so for COMMIT, where the clone
                                       has a place and a way for it (below); scripts/push.sh

`cluster-tools --version` then says the commit it was built from and the release of the Python it
was judged against: the directory's name under /usr/local/lib/cluster-tools/releases on a host
that runs the same Python, as the name is the content's (roles/cluster_tools_lib,
files/release.py). A tree with changes is refused, since no commit names it.

`judged` runs the judge on each program and names in judged.json those without a difference: a
deploy gives a host the Rust of these alone (rust/SWITCH.md). A program is judged again only if
the Rust changed or a module of the Python it can load. A difference in what programs share (a
case of a module that is no program, or the probe) withholds every program that loads it.

`pushed` does nothing unless the clone says where and how, once:
    git config deepops.rustBuilds DIR
    git config deepops.rustBuildJob "sbatch --qos=short -c 32 -t 1:00:00 --wrap"   (or: sh -c)
The command is given one more argument, a line for a shell, which works in a clone of its own.

Building and judging are work for a batch job; the toolchain as rust/tools/check.sh finds it.
Needs PyYAML (the checkout's .venv).
"""

import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
ROLE = ROOT / "roles/cluster_tools_lib"
sys.path.insert(0, str(ROOT / "scripts/deepops"))
import tool_modules  # noqa: E402
from repo_files import tracked  # noqa: E402


def modules():
    """The modules and programs of a release, as tasks/release.yml gives them to release.py."""
    said = yaml.safe_load((ROLE / "vars/main.yml").read_text())

    def here(path):
        return str((ROLE / re.sub(r"^\{\{ role_path \}\}/", "", path)).resolve())

    shared = [here(path) for path in said["_cluster_tools_lib_shared_modules"]]
    own = [str(path) for path in tracked("roles/cluster_tools_lib/files/cluster_tools/*.py")]
    programs = tracked("roles/cluster_bot/files/cluster_bot/*.py")
    bot = [f"cluster_bot/{path.name}={path}" for path in programs]
    roster = [f"cluster_bot/{name}={ROOT / path}" for name, path in said["_cluster_tools_lib_roster"].items()]
    return own + shared + bot + roster


def python_release():
    spec = importlib.util.spec_from_file_location("release", ROLE / "files/release.py")
    release = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(release)
    return release.archive(modules())[1]


def said_by(*argv):
    done = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, errors="replace", check=True)
    return done.stdout.strip()


KEPT = 10  # builds in DIR: more releases than any host is behind


def build(out_dir, judge=None):
    """The binary of this commit in OUT_DIR, and what is said of it. JUDGE is called with it and
    its probe before they are gone."""
    if said_by("git", "status", "--porcelain", "--untracked-files=no", "--ignore-submodules"):
        sys.exit("release_build: the tree has changes, which no commit names")
    commit, python = said_by("git", "rev-parse", "HEAD"), python_release()
    env = {**os.environ, "CLUSTER_TOOLS_COMMIT": commit, "CLUSTER_TOOLS_PYTHON": python}
    if not shutil.which("cargo"):
        own = Path(os.environ.get("DEEPOPS_RUST_TOOLCHAIN") or Path.home() / ".cache/rust-toolchain")
        env.update(
            RUSTUP_HOME=f"{own}/rustup", CARGO_HOME=f"{own}/cargo", PATH=f"{own}/cargo/bin:{env['PATH']}"
        )
    with tempfile.TemporaryDirectory(prefix="cluster-tools-") as target:
        env["CARGO_TARGET_DIR"] = target
        cargo = ["cargo", "build", "--release", "--locked", "--quiet", "--bins"]
        subprocess.run(cargo, cwd=ROOT / "rust", env=env, check=True)
        made = Path(target, "release/cluster-tools")
        said = said_by(str(made), "--version").split()
        if said != ["commit", commit, "python", python]:
            sys.exit(f"release_build: the binary says {said} of itself")
        path = Path(out_dir, f"cluster-tools-{commit[:12]}")
        path.parent.mkdir(parents=True, exist_ok=True)
        beside = path.with_name(path.name + ".new")
        shutil.copyfile(made, beside)
        beside.chmod(0o755)
        beside.rename(path)
        said = judge(made) if judge else {}
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return {"path": str(path), "sha256": digest, "commit": commit, "python": python, **said}


def records(directory):
    """{release: what judged.json says} of the builds in DIRECTORY, the newest last."""
    found = sorted(Path(directory).glob("*/judged.json"), key=lambda path: path.stat().st_mtime)
    return {path.parent.name: json.loads(path.read_text()) for path in found}


def loaded(names):
    """{name: the digest of every module of the package it can load, and those modules}."""
    modules = tool_modules.package(ROOT)
    out = {}
    for name in names:
        closure = tool_modules.closure([name], modules) if name in modules else []
        content = json.dumps(tool_modules.content(closure, modules), sort_keys=True)
        out[name] = (hashlib.sha256(content.encode()).hexdigest()[:16], closure)
    return out


def equal(binary, *words):
    """Whether the judge finds no difference of BINARY in WORDS; what it says goes to stderr."""
    print(f"judging {' '.join(words)}", file=sys.stderr, flush=True)
    python = os.environ.get("JUDGE_PYTHON", "/usr/bin/python3")
    argv = [python, "-B", str(ROOT / "rust/judge/judge.py"), "--binary", str(binary), *words]
    return subprocess.run(argv, cwd=ROOT / "rust", stdout=sys.stderr).returncode == 0


def verdicts(binary, rust, before):
    """What the judge says of BINARY, by program: {"programs": [...], "differ": [...],
    "of": {name: digest}}. BEFORE: the records there are; RUST: the tree of the Rust."""
    has = said_by(str(binary), "--list").split()
    cases = {path.stem for path in tracked("rust/judge/cases/*.py")} - {"__init__"}
    of = loaded(sorted(cases))
    known = {
        (name, digest)
        for one in before.values()
        if one["rust"] == rust
        for name, digest in one["of"].items()
        if name not in one["differ"]
    }
    differ = [
        name
        for name, (digest, _) in of.items()
        if (name, digest) not in known and not equal(binary, "run", name)
    ]
    if not equal(binary, "probe"):
        differ.append("probe")
    shared = {name for name in differ if name not in has}
    good = [
        name
        for name in has
        if name in cases and name not in differ and "probe" not in shared and not shared & set(of[name][1])
    ]
    return {
        "rust": rust,
        "programs": good,
        "differ": differ,
        "of": {name: one[0] for name, one in of.items()},
    }


def judged(directory):
    """This commit's binary and its verdicts in DIRECTORY, unless they are there."""
    rust, python, before = said_by("git", "rev-parse", "HEAD:rust"), python_release(), records(directory)
    if before.get(python, {}).get("rust") == rust:
        return before[python]
    place = Path(directory, python)
    beside = Path(directory, f".{python}.{os.getpid()}")
    try:
        said = build(beside, lambda binary: verdicts(binary, rust, before))
        Path(said.pop("path")).rename(beside / "cluster-tools")
        (beside / "judged.json").write_text(json.dumps(said, indent=1, sort_keys=True) + "\n")
        if place.exists():
            place.rename(beside / "before")
        beside.rename(place)
        shutil.rmtree(place / "before", ignore_errors=True)
    finally:
        shutil.rmtree(beside, ignore_errors=True)
    for old in list(records(directory))[:-KEPT]:
        shutil.rmtree(Path(directory, old))
    return said


def pushed(commit):
    """Starts `judged` for COMMIT as the clone's configuration says; what was started, or ""."""

    def configured(key):
        done = subprocess.run(
            ["git", "config", "--get", key], cwd=ROOT, capture_output=True, text=True, errors="replace"
        )
        return done.stdout.strip()

    directory, job = configured("deepops.rustBuilds"), configured("deepops.rustBuildJob")
    if not directory or not job:
        return ""
    clone = said_by("git", "rev-parse", "--path-format=absolute", "--git-common-dir")
    # The environment itself, not this checkout's link to it: a push's checkout goes after it.
    inside = sys.prefix != sys.base_prefix
    python = os.path.join(os.path.realpath(sys.prefix), "bin/python") if inside else sys.executable
    line = (
        "set -e; d=$(mktemp -d); trap 'rm -rf \"$d\"' EXIT; "
        f'git clone -q --shared --no-checkout {shlex.quote(clone)} "$d/tree"; git -C "$d/tree" checkout -q {shlex.quote(commit)}; '
        f'{shlex.quote(python)} -B "$d/tree/rust/tools/release_build.py" judged {shlex.quote(directory)}'
    )
    argv = [*shlex.split(job), line]
    subprocess.run(argv, check=True, stdout=sys.stderr)
    return f"{argv[0]}: the Rust of {commit[:12]} is built and judged into {directory}"


def main(argv):
    if argv == ["python"]:
        print(python_release())
    elif len(argv) == 2 and argv[0] in ("build", "judged"):
        print(json.dumps({"build": build, "judged": judged}[argv[0]](argv[1])))
    elif len(argv) == 2 and argv[0] == "pushed":
        said = pushed(argv[1])
        if said:
            print(said)
    else:
        sys.exit(__doc__.split("\n\n")[1])


if __name__ == "__main__":
    main(sys.argv[1:])
