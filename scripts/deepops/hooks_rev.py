#!/usr/bin/env python3
"""Fail when the deepops hooks a repository runs are older than deepops main's.

A repository of a site (its config, its docs) runs deepops' hooks (the sensitive guard,
the commit message standard, the docs site toolkit) at the rev its .pre-commit-config.yaml
pins, the one pin of deepops it has. What matters is the code they run, not the rev:
deepops main moves many times a day, mostly in files no hook runs. So this fails only when
a file the pinned hooks run (each hook's entry script in deepops' .pre-commit-hooks.yaml,
what it imports from deepops, and that file itself) differs between the pin and deepops
main, or when the pin is not on main at all; it names the update:

    uv run pre-commit autoupdate --bleeding-edge --repo <the pinned deepops URL>

deepops is the repository whose hooks the config lists this one of (deepops-hooks-current),
so a fork pins its own. The hook runs in the repository that pins it (the working
directory); CI runs it at the manual stage. A run that cannot reach deepops' main fails.

Usage: hooks_rev.py [--deepops DIR]   (a deepops clone instead of cloning; for tests)
Standard library only.
"""

import ast
import re
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402

CONFIG = Path(".pre-commit-config.yaml")
HOOKS = ".pre-commit-hooks.yaml"
HOOK = "deepops-hooks-current"
REPO_BLOCK = re.compile(
    r"^\s*-\s*repo:\s*(\S+)\s*\n\s*rev:\s*(\S+)\s*\n((?:\s+.*\n?)*?)(?=^\s*-\s*repo:|\Z)", re.M
)


def fix(repo):
    return f"Run: uv run pre-commit autoupdate --bleeding-edge --repo {repo}"


def pinned(text):
    """(deepops' URL, rev, [hook id]) of the repo the config lists HOOK of; a config
    without one is refused."""
    for m in REPO_BLOCK.finditer(text):
        ids = re.findall(r"^\s*-\s*id:\s*(\S+)", m.group(3), re.M)
        if HOOK in ids:
            return m.group(1).strip("'\""), m.group(2).strip("'\""), ids
    raise SystemExit(f"{CONFIG}: no repo lists the hook {HOOK}")


def git(repo, *args, check=True):
    # surrogateescape: a file of deepops that is not UTF-8 comes back as its bytes
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        errors="surrogateescape",
        check=check,
        timeout=300,
    )


def show(repo, rev, path):
    """PATH's text at REV, or None when it is not there."""
    r = git(repo, "show", f"{rev}:{path}", check=False)
    return r.stdout if r.returncode == 0 else None


def entries(hooks_text, ids):
    """{id: the entry's script path} of the hooks IDS in a .pre-commit-hooks.yaml."""
    out = {}
    for block in re.split(r"^- ", hooks_text, flags=re.M)[1:]:
        hid = re.search(r"^id:\s*(\S+)", block, re.M)
        entry = re.search(r"^\s*entry:\s*(\S+)", block, re.M)
        if hid and entry and hid.group(1) in ids:
            out[hid.group(1)] = entry.group(1)
    return out


def imports(source, path):
    """(the module names PATH's Python SOURCE imports, the files its relative imports
    name, the repository directories its text names): a hook puts its own directory on
    sys.path, and may put others by naming them (ROOT / "roles/x/files")."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set(), set(), set()
    names, relative = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and not node.level:
            # from a package import a module of it, or a name the package defines
            names |= {node.module, *(f"{node.module}.{a.name}" for a in node.names)}
        elif isinstance(node, ast.ImportFrom):
            base = PurePosixPath(path).parents[node.level - 1]
            mods = [node.module] if node.module else []
            for name in [*mods, *(f"{node.module}.{a.name}" if node.module else a.name for a in node.names)]:
                rel = PurePosixPath(*name.split("."))
                relative |= {str(base / f"{rel}.py"), str(base / rel / "__init__.py")}
    named = {PurePosixPath(n.value) for n in ast.walk(tree) if isinstance(n, ast.Constant)
             and isinstance(n.value, str) and re.fullmatch(r"[\w.-]+(?:/[\w.-]+)+", n.value)}  # fmt: skip
    return names, relative, named


def candidates(names, bases):
    """The repository files a module of NAMES may be, under each of BASES."""
    out = set()
    for name in names:
        rel = PurePosixPath(*name.split("."))
        for base in bases:
            out |= {str(base / f"{rel}.py"), str(base / rel / "__init__.py")}
    return out


def used(repo, rev, ids):
    """Every file the hooks IDS run at REV: the hooks file, each entry and what it imports,
    a module found under its importer's directory, the repository root, or any directory
    one of them names (sys.path is the process's, so a directory one module adds serves
    every other)."""
    hooks = show(repo, rev, HOOKS)
    if hooks is None:
        raise SystemExit(f"deepops {rev[:12]}: no {HOOKS}")
    found = entries(hooks, ids)
    missing = set(ids) - set(found)
    if missing:
        raise SystemExit(f"deepops {rev[:12]} has no hook {', '.join(sorted(missing))}")
    seen, tried, todo = {HOOKS}, set(), set(found.values())
    modules, bases = {}, {PurePosixPath()}
    while todo:
        for path in sorted(todo - tried):
            tried.add(path)
            text = show(repo, rev, path)
            if text is None:
                continue  # a candidate module that is not a file of the repository
            seen.add(path)
            if path.endswith(".py") or text.startswith("#!/usr/bin/env python"):
                names, relative, named = imports(text, path)
                modules[path] = (names, relative)
                bases |= named
        todo = set()
        for path, (names, relative) in modules.items():
            todo |= (candidates(names, bases | {PurePosixPath(path).parent}) | relative) - tried
    return seen


def check(repo, rev, ids, main="origin/main", url="deepops"):
    """None when the pinned hooks run the code deepops main has, else what is wrong."""
    if git(repo, "cat-file", "-e", f"{rev}^{{commit}}", check=False).returncode:
        return f"{CONFIG} pins deepops {rev[:12]}, which deepops does not have. {fix(url)}"
    if git(repo, "merge-base", "--is-ancestor", rev, main, check=False).returncode:
        return f"{CONFIG} pins deepops {rev[:12]}, which is not on deepops main. {fix(url)}"
    changed = set(git(repo, "diff", "--name-only", rev, main).stdout.split())
    stale = sorted((used(repo, rev, ids) | used(repo, main, ids)) & changed)
    if stale:
        return (f"{CONFIG} pins deepops {rev[:12]}; deepops main changed what the hooks run: "
                f"{', '.join(stale)}. {fix(url)}")  # fmt: skip
    return None


def main(argv=None):
    ap = cli.parser(__doc__)
    ap.add_argument("--deepops", help="a deepops clone (default: a fresh one of the pinned URL)")
    args = ap.parse_args(argv)
    url, rev, ids = pinned(CONFIG.read_text())
    with tempfile.TemporaryDirectory() as tmp:
        repo = args.deepops
        if not repo:
            repo = tmp
            subprocess.run(["git", "clone", "-q", "--filter=blob:none", "--no-checkout", url, tmp],
                           check=True, timeout=300)  # fmt: skip
        problem = check(repo, rev, ids, url=url)
    if problem:
        print(problem, file=sys.stderr)
        return 1
    print(f"deepops hooks pinned at {rev[:12]}: what they run is deepops main's")
    return 0


if __name__ == "__main__":
    sys.exit(main())
