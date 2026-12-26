#!/usr/bin/env python3
"""A scratch worktree of this clone, ready for the checks, and the Python environments
the worktrees share.

    worktree.py add PATH [BRANCH] [--from REF] [--lock REASON]
                                                 a worktree at REF (default: origin/main,
                                                 fetched) on a new BRANCH (default: PATH's
                                                 name), with what no commit holds; locked
                                                 with REASON (git worktree lock) when it is
                                                 on a disk other hosts of the clone lack
    worktree.py env [PATH] [--quiet]             point PATH's .venv (default: here) at
                                                 the environment of its uv.lock
    worktree.py remove PATH                      the worktree and its branch once main holds
                                                 its commits and nothing in it is unsaved;
                                                 what others borrow from it is copied first
    worktree.py envs                             the environments and who uses each
    worktree.py prune                            remove the environments nobody uses

A PATH that is a bare name (no slash) is the worktree of that name beside the clone, in
<clone>.worktrees/NAME (or DEEPOPS_WORKTREES/NAME), as its environments are in
<clone>.venvs: a clone's worktrees in one place named for it, never inside its tree
(where the linters and `git grep` would walk them), each named for its topic.

What the checks read but no commit holds is linked from the checkout it is run from
(else the clone's own): the site config, the Galaxy roles and collections. REF is read
there too: HEAD is that checkout's, not the clone's (scripts/push.sh checks HEAD; read in
the clone's own checkout it was another commit, an old one, and a worktree's pushes
failed on what the clone's checkout lacked, 2026-12-14). The Kubespray submodule is
checked out.

Every worktree used to carry its own .venv: about 12,800 files each, so ten worktrees
were a hundred thousand files of one and the same environment (2026-12-06, a per-person
file limit on the disk). A worktree's .venv is now a link to an environment named for
the hash of its uv.lock (and .python-version), kept beside the clone
(<clone>.venvs/<hash>, or DEEPOPS_WORKTREE_ENVS): worktrees at the same lock share one,
and a branch that changes the lock gets its own at its next check (scripts/check.sh and
the commit hooks run `env --quiet` first), never a change under the others. Removing one
takes its compiled Python too where Python keeps it apart (PYTHONPYCACHEPREFIX mirrors
every path it ran from: 86,000 files of removed worktrees, 2026-12-09). A checkout
whose .venv is a directory of its own (scripts/setup.sh's) is left as it is. Standard
library only: it runs before uv has made any environment.
"""

import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import cli

LINKS = ("config", "collections", "roles/galaxy")
KEY = re.compile(r"[0-9a-f]{16}")
# What names an environment: the lock, and the interpreter the project asks for.
KEYED_BY = ("uv.lock", ".python-version")


def git(cwd, *args, check=True):
    done = subprocess.run(
        ["git", "-C", os.fspath(cwd), *args],
        check=check,
        capture_output=True,
        text=True,
        errors="surrogateescape",
    )
    return done.stdout.strip()


def clones_config(config, root):
    """Whether CONFIG is the clone's own config checkout, reached from ROOT, a linked
    worktree of it (LINKS): what a deploy reads, which a worktree's tools read and never
    write."""
    linked = (Path(root) / ".git").is_file()
    return linked and Path(config).resolve() == (clone_root(root) / "config").resolve()


def clone_root(path):
    """The clone's own checkout: the directory its shared git directory is in."""
    common = git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return Path(common).parent


def worktrees_root(clone):
    given = os.environ.get("DEEPOPS_WORKTREES")
    return Path(given) if given else clone.with_name(clone.name + ".worktrees")


def place(given):
    """The worktree GIVEN names: a bare name, the clone's worktree of that name (run from
    the clone or one of its worktrees); else the path as given."""
    if os.sep in given or given in (".", ".."):
        return Path(given).absolute()
    return worktrees_root(clone_root(Path.cwd())) / given


def envs_root(clone):
    given = os.environ.get("DEEPOPS_WORKTREE_ENVS")
    return Path(given) if given else clone.with_name(clone.name + ".venvs")


def key(tree):
    """The name of TREE's environment, or None for a tree without a lock."""
    lock = tree / "uv.lock"
    if not lock.is_file():
        return None
    digest = hashlib.sha256()
    for name in KEYED_BY:
        part = tree / name
        digest.update(name.encode() + b"\0" + (part.read_bytes() if part.is_file() else b"") + b"\0")
    return digest.hexdigest()[:16]


def worktrees(clone):
    """Every checkout of the clone that is there, the clone's own first."""
    out, found = git(clone, "worktree", "list", "--porcelain"), []
    for line in out.splitlines():
        if line.startswith("worktree "):
            path = Path(line[len("worktree ") :])
            if path.is_dir():
                found.append(path)
    return found


def managed(tree, root):
    """The environment TREE's .venv links to when it is one of ROOT's, else None."""
    link = tree / ".venv"
    if not link.is_symlink():
        return None
    target = Path(os.readlink(link))
    if target.parent == root and KEY.fullmatch(target.name):
        return target
    return None


def point(tree, quiet=False):
    """TREE's .venv at the environment of its lock, made or brought up to it by uv.
    Returns the environment, or None where .venv is not this tool's to move."""
    tree = tree.resolve()
    root = envs_root(clone_root(tree))
    link, name = tree / ".venv", key(tree)
    if name is None:
        raise SystemExit(f"{tree} has no uv.lock: not a checkout this tool gives an environment")
    if link.exists() and not link.is_symlink():
        if not quiet:
            print(f"{link} is a directory of its own; left as it is")
        return None
    if link.is_symlink() and managed(tree, root) is None and link.exists():
        if not quiet:
            print(f"{link} links to {os.readlink(link)}, not one of {root}; left as it is")
        return None
    env = root / name
    if managed(tree, root) == env and (env / "pyvenv.cfg").is_file():
        return env
    root.mkdir(parents=True, exist_ok=True)
    # uv makes or completes it and holds its own lock meanwhile; one that is in step is
    # a moment's work.
    subprocess.run(
        ["uv", "sync", "--locked", "--quiet"],
        cwd=tree,
        check=True,
        env={**os.environ, "UV_PROJECT_ENVIRONMENT": os.fspath(env)},
    )
    fresh = tree / f".venv.new.{os.getpid()}"
    fresh.unlink(missing_ok=True)
    fresh.symlink_to(env)
    os.replace(fresh, link)
    if not quiet:
        print(f"{link} -> {env}")
    return env


def here_already(clone, path):
    """git's options that have PATH's submodules cloned from the clone's own copies, where
    those hold the commit PATH asks for: from their origins every new worktree fetched all
    of Kubespray over the network."""
    common = Path(git(clone, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    out = []
    for line in git(
        path, "config", "-f", ".gitmodules", "--get-regexp", r"^submodule\..*\.path$"
    ).splitlines():
        key, _, where = line.partition(" ")
        name = key[len("submodule.") : -len(".path")]
        commit = git(path, "rev-parse", f"HEAD:{where}", check=False)
        copy = common / "modules" / name
        held = subprocess.run(
            ["git", "--git-dir", os.fspath(copy), "cat-file", "-e", f"{commit}^{{commit}}"],
            capture_output=True, check=False,
        )  # fmt: skip
        if commit and held.returncode == 0:
            out += ["-c", f"submodule.{name}.url={copy}"]
    return out


def add(args):
    here = Path.cwd()
    clone = clone_root(here)
    path = place(args.path)
    branch = args.branch or path.name
    if path.exists():
        raise SystemExit(f"{path} is already there")
    ref = args.ref
    if ref is None:
        git(clone, "fetch", "--quiet", "origin", "main")
        ref = "origin/main"
    # A name means what it means here (HEAD, a branch checked out here), as a commit.
    commit = git(here, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = ["--lock", "--reason", args.lock] if args.lock else []
    git(clone, "worktree", "add", "--quiet", *lock, "-b", branch, os.fspath(path), commit)
    for name in LINKS:
        source = here / name if (here / name).exists() else clone / name
        if source.exists() and not (path / name).exists():
            (path / name).parent.mkdir(parents=True, exist_ok=True)
            (path / name).symlink_to(source.resolve() if source.is_symlink() else source)
    if (path / ".gitmodules").is_file():
        # A clone may point its submodules at its own copies (submodule.<name>.url, a
        # path: offline and quick), which git clones over the file transport, refused
        # for submodules by default since 2.38 (CVE-2022-39253): the copies are this
        # clone's own, so it is allowed here (2026-12-14: push.sh's check tree failed).
        git(path, "-c", "protocol.file.allow=always", *here_already(clone, path),
            "submodule", "update", "--init", "--quiet")  # fmt: skip
    point(path)
    print(path)


def env(args):
    point(Path(args.path), quiet=args.quiet)


def dissociate(clone, path):
    """Give every repository of the clone that borrows objects from PATH (an alternates
    line into PATH or its git directory, as a submodule cloned with --reference has) its
    own copy of them and drop the line, as git clone --dissociate does: removing PATH
    would take their history (2026-12-13: two worktrees' Kubespray borrowed from a third,
    removed, and every git command in them failed)."""
    common = Path(git(clone, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    admin = Path(git(path, "rev-parse", "--path-format=absolute", "--git-dir"))
    going = (path.resolve(), admin.resolve())
    for alternates in sorted(common.glob("**/objects/info/alternates")):
        if any(alternates.resolve().is_relative_to(g) for g in going):
            continue  # its own: it goes with PATH
        lines = alternates.read_text().splitlines()
        kept = [line for line in lines if not any(Path(line).resolve().is_relative_to(g) for g in going)]
        if kept == lines:
            continue
        store = alternates.parents[2]
        # -a without -l packs what the alternates hold too.
        subprocess.run(["git", "--git-dir", os.fspath(store), "repack", "-a", "-d", "-q"], check=True)
        if kept:
            alternates.write_text("".join(f"{line}\n" for line in kept))
        else:
            alternates.unlink()
        print(f"{store}: its own copy of what it borrowed from {path}")


def remove(args):
    """PATH and its branch, once origin/main (fetched) holds its commits or their changes
    and it has no change, staged, unstaged or untracked, that no commit holds; its compiled
    Python under PYTHONPYCACHEPREFIX goes with it."""
    path = place(args.path)
    clone = clone_root(path)
    if path == clone:
        raise SystemExit(f"{path} is the clone's own checkout")
    left = git(path, "status", "--porcelain", "--untracked-files=normal")
    if left:
        raise SystemExit(f"{path} has changes no commit holds:\n{left}")
    git(clone, "fetch", "--quiet", "origin", "main")
    head = git(path, "rev-parse", "HEAD")
    # Each commit there or its change (git-cherry(1)): one cherry-picked onto another
    # tree's push lands as another commit with the same patch.
    missing = [
        line[2:14] for line in git(clone, "cherry", "origin/main", head).splitlines() if line.startswith("+")
    ]
    if missing:
        raise SystemExit(f"{path}: origin/main does not hold {', '.join(missing)}; push it first")
    branch = git(path, "symbolic-ref", "--quiet", "--short", "HEAD", check=False)
    dissociate(clone, path)
    # --force: a worktree with an initialized submodule is refused without it, and the
    # checks above already proved nothing in it is lost.
    git(clone, "worktree", "remove", "--force", os.fspath(path))
    if branch:
        git(clone, "branch", "-D", branch)
    prefix = os.environ.get("PYTHONPYCACHEPREFIX")
    if prefix:
        shutil.rmtree(Path(prefix) / path.relative_to(path.anchor), ignore_errors=True)
    print(f"removed {path}" + (f" and {branch}" if branch else ""))


def users(clone, root):
    """{environment: [the checkouts whose .venv links to it]} for every one in ROOT."""
    found = (
        {p: [] for p in sorted(root.iterdir()) if p.is_dir() and KEY.fullmatch(p.name)}
        if root.is_dir()
        else {}
    )
    for tree in worktrees(clone):
        target = managed(tree, root)
        if target in found:
            found[target].append(tree)
    return found


def in_use(env):
    """Whether a process of this person runs from ENV (its interpreter or a tool of it)."""
    prefix = os.fspath(env) + os.sep
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            if os.readlink(proc / "exe").startswith(prefix):
                return True
            argv = (proc / "cmdline").read_bytes().split(b"\0")
            if any(os.fsdecode(a).startswith(prefix) for a in argv[:2]):
                return True
        except OSError:
            continue
    return False


def envs(_args):
    clone = clone_root(Path.cwd())
    root = envs_root(clone)
    listed = users(clone, root)
    for path, trees in listed.items():
        print(f"{path}: {', '.join(map(str, trees)) if trees else 'unused'}")
    if not listed:
        print(f"no environments in {root}")


def prune(_args):
    clone = clone_root(Path.cwd())
    root = envs_root(clone)
    # A worktree whose lock changed wants the environment of the new one at its next
    # check, though its link has not moved yet; a checkout with a .venv of its own, or
    # linked elsewhere, wants none of these.
    shared = [t for t in worktrees(clone) if managed(t, root) or not (t / ".venv").exists()]
    wanted = {root / name for name in map(key, shared) if name}
    for path, trees in users(clone, root).items():
        if trees or path in wanted:
            continue
        if in_use(path):
            print(f"kept {path}: a process runs from it")
            continue
        shutil.rmtree(path)
        print(f"removed {path}")


def main(argv=None):
    parser = cli.parser(__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("add", help="a new worktree with its links and environment")
    one.add_argument("path", help="a path, or a bare name: <clone>.worktrees/NAME")
    one.add_argument("branch", nargs="?")
    one.add_argument("--from", dest="ref", help="the commit to start at (default: origin/main, fetched)")
    one.add_argument(
        "--lock", metavar="REASON", help="lock it (git worktree lock): prune keeps it where it cannot see it"
    )
    one.set_defaults(run=add)
    one = commands.add_parser("env", help="point a checkout's .venv at the environment of its lock")
    one.add_argument("path", nargs="?", default=".")
    one.add_argument("--quiet", action="store_true")
    one.set_defaults(run=env)
    one = commands.add_parser("remove", help="a worktree main holds, its branch and its compiled Python")
    one.add_argument("path", help="a path, or a bare name: <clone>.worktrees/NAME")
    one.set_defaults(run=remove)
    commands.add_parser("envs", help="the environments and who uses each").set_defaults(run=envs)
    commands.add_parser("prune", help="remove the environments nobody uses").set_defaults(run=prune)
    args = parser.parse_args(argv)
    try:
        args.run(args)
    except subprocess.CalledProcessError as e:
        sys.stderr.write((e.stderr or "") if isinstance(e.stderr, str) else "")
        raise SystemExit(f"{' '.join(map(str, e.cmd))} failed ({e.returncode})") from e


if __name__ == "__main__":
    main()
