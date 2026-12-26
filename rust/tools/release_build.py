#!/usr/bin/env python3
"""The binary as it goes to a host, which can say what it is.

    release_build.py python            the name of the Python package's release at this commit
    release_build.py build OUT_DIR     builds the binary of this commit into OUT_DIR as
                                       cluster-tools-COMMIT, with what is said of it beside it
                                       (.json): {"path", "sha256", "commit", "python", "programs",
                                       "behind", "files"}; prints that without the files
    release_build.py deliver DIR       builds that binary and puts it where a deploy takes it from:
                                       DIR/RELEASE/cluster-tools and judged.json; then judges what is
                                       not judged as it is now, and does so again if that adds one.
                                       With --newest it ends once a later push asked for a delivery
    release_build.py pushed COMMIT     starts the job that does so for COMMIT, where the clone
                                       says where and how (below); scripts/push.sh

`cluster-tools --version` then says the commit it was built from and the release of the Python it
goes with: the directory's name under /usr/local/lib/cluster-tools/releases on a host that runs the
same Python, as the name is the content's (roles/cluster_tools_lib, files/release.py). A tree with
changes is refused, since no commit names it.

"programs" are those of the binary that are judged with all they can load as they are at this commit
(rust/tools/judged.py): a deploy gives a host the Rust of these alone. "behind" says of each other one
what put it there, which the deploy repeats: a commit that moved its Python, mostly, whose port is not
judged yet. It runs in Python until it is.

`pushed` does nothing unless the clone says where and how, once:
    git config deepops.rustBuilds DIR
    git config deepops.rustBuildJob "sbatch -c 16 -t 1:30:00 --wrap"   (or: sh -c)
The command is given one more argument, a line for a shell, which works in a clone of its own and
leaves the record in this one.

Judging and building are work for a batch job; the toolchain as rust/tools/check.sh finds it.
Needs PyYAML (the checkout's .venv).
"""

import contextlib
import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
ROLE = ROOT / "roles/cluster_tools_lib"
sys.path.insert(0, str(ROOT / "scripts/deepops"))
import judged  # noqa: E402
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


# The Rust, the Python it goes with, and what the judge takes from the tests.
CONTENT = ("rust", "roles/cluster_tools_lib", "plugins/module_utils", "plugins/filter", "tests/cluster-tools", "tests/lib")  # fmt: skip
NEWEST = "newest"  # in DIR: the commit the last push asked a delivery for
LOOK = 10  # seconds between two looks whether there is a later one
KEPT = 10  # builds in DIR: more releases than any host is behind


def build(out_dir):
    try:
        commit = judged.here()
    except ValueError as e:
        sys.exit(f"release_build: {e}")
    python, stand = python_release(), judged.programs()
    if not any(not why for why in stand.values()):
        sys.exit("release_build: no program is judged as it is at this commit: hosts run its Python")
    env = {**os.environ, "CLUSTER_TOOLS_COMMIT": commit, "CLUSTER_TOOLS_PYTHON": python}
    if not shutil.which("cargo"):
        own = Path(os.environ.get("DEEPOPS_RUST_TOOLCHAIN") or Path.home() / ".cache/rust-toolchain")
        env.update(
            RUSTUP_HOME=f"{own}/rustup", CARGO_HOME=f"{own}/cargo", PATH=f"{own}/cargo/bin:{env['PATH']}"
        )
    with tempfile.TemporaryDirectory(prefix="cluster-tools-") as target:
        env.setdefault("CARGO_TARGET_DIR", target)
        cargo = ["cargo", "build", "--release", "--locked", "--quiet", "--bin", "cluster-tools"]
        subprocess.run(cargo, cwd=ROOT / "rust", env=env, check=True)
        made = Path(env["CARGO_TARGET_DIR"], "release/cluster-tools")
        said = said_by(str(made), "--version").split()
        if said != ["commit", commit, "python", python]:
            sys.exit(f"release_build: the binary says {said} of itself")
        path = Path(out_dir, f"cluster-tools-{commit[:12]}")
        path.parent.mkdir(parents=True, exist_ok=True)
        beside = path.with_name(path.name + ".new")
        shutil.copyfile(made, beside)
        beside.chmod(0o755)
        beside.rename(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    has = said_by(str(path), "--list").split()
    said = {
        "path": str(path),
        "sha256": digest,
        "commit": commit,
        "python": python,
        "programs": [name for name in has if stand.get(name) == ""],
        "behind": {name: stand.get(name, "it has no cases") for name in has if stand.get(name) != ""},
    }
    # The Python each was judged with, file by file as a release has them: the shadow holds a host to it.
    now = judged.present()
    said["files"] = {
        name: {
            Path(one).name: hashlib.sha256((ROOT / one).read_bytes()).hexdigest() for one in now[name]["ids"]
        }
        for name in said["programs"]
    }
    # Whose cases with a filesystem that answers nothing were left out, and how many: not judged here.
    said["left_out"] = {name: n for name, n in judged.left_out().items() if name in said["programs"]}
    # What each was judged as: the days of its shadows count from the last time that moved.
    said["marks"] = {name: now[name]["mark"] for name in said["programs"]}
    Path(f"{path}.json").write_text(json.dumps(said, sort_keys=True) + "\n")
    return said


def delivered(directory):
    """{release: what judged.json says} of the builds in DIRECTORY, the newest last."""
    found = sorted(Path(directory).glob("*/judged.json"), key=lambda path: path.stat().st_mtime)
    return {path.parent.name: json.loads(path.read_text()) for path in found}


def content(revision):
    """All that a delivery comes from, as one word."""
    return hashlib.sha256(said_by("git", "ls-tree", "-r", revision, "--", *CONTENT).encode()).hexdigest()[:16]


def put(directory, good):
    """This commit's binary in DIRECTORY for the programs GOOD, those judged, unless one of the same
    content is there that has them all."""
    python, now = python_release(), content("HEAD")
    there = delivered(directory).get(python, {})
    if there.get("content") == now and not set(there["behind"]) & set(good):
        return there
    beside = Path(directory, f".{python}.{os.getpid()}")
    try:
        said = {**build(beside), "content": now}
        made = said.pop("path")
        Path(made).rename(beside / "cluster-tools")
        Path(f"{made}.json").unlink()
        (beside / "judged.json").write_text(json.dumps(said, indent=1, sort_keys=True) + "\n")
        place = Path(directory, python)
        if place.exists():
            place.rename(beside / "before")
        beside.rename(place)
        shutil.rmtree(place / "before", ignore_errors=True)
    finally:
        shutil.rmtree(beside, ignore_errors=True)
    for old in list(delivered(directory))[:-KEPT]:
        shutil.rmtree(Path(directory, old))
    return said


def overtaken(directory):
    """Whether a later push than this commit's has asked for a delivery into DIRECTORY."""
    try:
        return Path(directory, NEWEST).read_text().strip() != said_by("git", "rev-parse", "HEAD")
    except FileNotFoundError:
        return False


def judge(over):
    """The judgement of what is not judged; ended, and False, once OVER() is true."""
    argv = [str(ROOT / "rust/tools/check.sh"), "judge"]
    with subprocess.Popen(argv, stdout=sys.stderr, start_new_session=True) as run:
        try:
            while True:
                try:
                    run.wait(LOOK)
                    return True
                except subprocess.TimeoutExpired:
                    if over():
                        return False
        finally:  # whatever it started goes with it, however this ends
            with contextlib.suppress(ProcessLookupError):
                os.killpg(run.pid, signal.SIGKILL)


def deliver(directory, over=lambda: False):
    """This commit's binary in DIRECTORY: at once for what is judged already, which is most of it at a
    push, and once more where the judgement of the rest, a quarter of an hour, adds a program. None
    where OVER() became true: another delivery is wanted, and this one's CPUs with it."""

    def good():
        return [name for name, why in judged.programs().items() if not why]

    with tempfile.TemporaryDirectory(prefix="cluster-tools-") as target:
        os.environ.setdefault("CARGO_TARGET_DIR", target)  # one for the judgement and the builds
        if over():
            return None
        if first := good():
            put(directory, first)
        # What differs is not recorded, and so stays behind; the others go on.
        return put(directory, good()) if judge(over) else None


def pushed(commit):
    """Starts `deliver` for COMMIT as the clone's configuration says; what was started, or ""."""

    def configured(key):
        done = subprocess.run(
            ["git", "config", "--get", key], cwd=ROOT, capture_output=True, text=True, errors="replace"
        )
        return done.stdout.strip()

    directory, job = configured("deepops.rustBuilds"), configured("deepops.rustBuildJob")
    if not directory or not job:
        return ""
    if any(one.get("content") == content(commit) for one in delivered(directory).values()):
        return ""  # neither the Python nor the Rust changed, nor what judges them
    clone = said_by("git", "rev-parse", "--path-format=absolute", "--git-common-dir")
    # The clone's own environment, where it has one: a push's checkout goes after it, and may have one
    # that lies on this host's own disk, which the job's host does not see.
    own = Path(clone).with_name(".venv")
    environment = (
        own if (own / "bin/python").exists() else sys.prefix if sys.prefix != sys.base_prefix else ""
    )
    environment = environment and os.path.realpath(environment)
    python = os.path.join(environment, "bin/python") if environment else sys.executable
    refs = f"'{judged.REFS}*:{judged.REFS}*'"
    line = "; ".join(
        (
            "set -e",
            "d=$(mktemp -d)",
            "trap 'rm -rf \"$d\"' EXIT",
            f'git clone -q --shared --no-checkout {shlex.quote(clone)} "$d/tree"',
            'cd "$d/tree"',
            f"git checkout -q {shlex.quote(commit)}",
            f"git fetch -q origin {refs}",
            *([f"ln -s {shlex.quote(environment)} .venv"] if environment else []),
            "status=0",
            f"{shlex.quote(python)} -B rust/tools/release_build.py deliver {shlex.quote(directory)} --newest || status=$?",
            f"git push -q origin {refs} || :",  # the record stays, whatever came of the build
            "exit $status",
        )
    )
    argv = [*shlex.split(job), line]
    Path(directory).mkdir(parents=True, exist_ok=True)
    Path(directory, NEWEST).write_text(f"{commit}\n")
    subprocess.run(argv, check=True, stdout=sys.stderr)
    return f"{argv[0]}: the Rust of {commit[:12]} is judged and built into {directory}"


def main(argv):
    if argv == ["python"]:
        print(python_release())
    elif argv[:1] == ["deliver"] and argv[2:] == ["--newest"]:
        if not deliver(argv[1], lambda: overtaken(argv[1])):
            print("release_build: a later push has a delivery of its own; this one ends")
    elif len(argv) == 2 and argv[0] in ("build", "deliver"):
        said = {"build": build, "deliver": deliver}[argv[0]](argv[1])
        print(json.dumps({key: value for key, value in said.items() if key != "files"}))
    elif len(argv) == 2 and argv[0] == "pushed":
        said = pushed(argv[1])
        if said:
            print(said)
    else:
        sys.exit(__doc__.split("\n\n")[1])


if __name__ == "__main__":
    main(sys.argv[1:])
