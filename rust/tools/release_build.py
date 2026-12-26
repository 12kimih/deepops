#!/usr/bin/env python3
"""The binary as it goes to a host, which can say what it is.

    release_build.py python            the name of the Python package's release at this commit
    release_build.py build OUT_DIR     builds the binary of this commit into OUT_DIR as
                                       cluster-tools-COMMIT; prints {"path", "sha256", "commit",
                                       "python"}

`cluster-tools --version` then says the commit it was built from and the release of the Python it
was judged against: the directory's name under /usr/local/lib/cluster-tools/releases on a host
that runs the same Python, as the name is the content's (roles/cluster_tools_lib,
files/release.py). A tree with changes is refused, since no commit names it, and so is a commit that
had no whole judgement of its own (rust/tools/check.sh whole). Run in a batch job;
the toolchain as rust/tools/check.sh finds it. Needs PyYAML (the checkout's .venv).
"""

import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
ROLE = ROOT / "roles/cluster_tools_lib"
sys.path.insert(0, str(ROOT / "scripts/deepops"))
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


def build(out_dir):
    if said_by("git", "status", "--porcelain", "--untracked-files=no", "--ignore-submodules"):
        sys.exit("release_build: the tree has changes, which no commit names")
    judged = subprocess.run(
        [sys.executable, "-B", str(ROOT / "rust/tools/judged.py"), "of"], stdout=subprocess.DEVNULL
    )
    if judged.returncode:
        sys.exit("release_build: nothing is built for a host from a commit nobody judged whole")
    commit, python = said_by("git", "rev-parse", "HEAD"), python_release()
    env = {**os.environ, "CLUSTER_TOOLS_COMMIT": commit, "CLUSTER_TOOLS_PYTHON": python}
    if not shutil.which("cargo"):
        own = Path(os.environ.get("DEEPOPS_RUST_TOOLCHAIN") or Path.home() / ".cache/rust-toolchain")
        env.update(
            RUSTUP_HOME=f"{own}/rustup", CARGO_HOME=f"{own}/cargo", PATH=f"{own}/cargo/bin:{env['PATH']}"
        )
    with tempfile.TemporaryDirectory(prefix="cluster-tools-") as target:
        env["CARGO_TARGET_DIR"] = target
        cargo = ["cargo", "build", "--release", "--locked", "--quiet", "--bin", "cluster-tools"]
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
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    print(json.dumps({"path": str(path), "sha256": digest, "commit": commit, "python": python}))


def main(argv):
    if argv == ["python"]:
        print(python_release())
    elif len(argv) == 2 and argv[0] == "build":
        build(argv[1])
    else:
        sys.exit(__doc__.split("\n\n")[1])


if __name__ == "__main__":
    main(sys.argv[1:])
