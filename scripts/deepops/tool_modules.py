#!/usr/bin/env python3
"""Which modules of the cluster_tools package a role's programs really use, and their
content: what roles/cluster_tools_lib compares with a host's live package before a
playbook that is not the package's own may run there.

    tool_modules.py roles ROLE...      {roles: {role: {component, modules: {file: sha256}}},
                                        package: {file: sha256}, every file of it}
    tool_modules.py modules NAME...    {file: sha256} of named modules (cluster_tools.bans)

A role uses the modules its files name outside comments: `cluster_tools.<name>` in its YAML
and templates, an import in its Python; and what the roles and tasks files it runs do, to
any depth (component_source.py's closure, which also names the component a role is). A module brings every module it can
load: each import anywhere in it (inside a function too), and each string that is a
module's full name ("cluster_tools.usage_storage", what cli.Group loads by name). Two places
compute a name instead, and neither runs inside a role's program: config.py's command line
(the check of recorded configs) and banner.py (drawn on the controller);
tests/cluster-tools-lib/test_needed.py refuses a third. The set is so never too small.
Standard library and PyYAML only.
"""

import ast
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import cli  # noqa: E402
import yaml_load  # noqa: E402

PACKAGE = "cluster_tools"
LIB = "cluster_tools_lib"
BOT = "cluster_bot"
NAMED = re.compile(rf"\b{PACKAGE}\.([a-z_][a-z0-9_]*)")
# Every command runs through cli (templates/command.j2); __init__ is the package itself.
ALWAYS = ("__init__", "cli")


def package(root=ROOT):
    """{module: path} of the package as roles/cluster_tools_lib publishes it."""
    lib = root / "roles" / "cluster_tools_lib"
    # The files _cluster_tools_lib_shared_modules ships beside the package's own: from
    # plugins/module_utils, and plugins/filter/logins.py.
    listed = yaml_load.load((lib / "vars" / "main.yml").read_text())["_cluster_tools_lib_shared_modules"]
    shared = [re.search(r"plugins/(?:module_utils|filter)/\w+\.py$", p).group(0) for p in listed]
    paths = [
        *(lib / "files" / PACKAGE).glob("*.py"),
        *(root / p for p in shared),
    ]
    return {p.stem: p for p in paths}


def loads(text, names, inside=True):
    """The package's modules (of NAMES) the Python TEXT can load. INSIDE: TEXT is a module
    of the package, where a relative import or one from ansible.module_utils names one."""
    found = set()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import):
            found |= {a.name.split(".")[-1] for a in node.names if a.name.startswith(PACKAGE + ".")}
        elif isinstance(node, ast.ImportFrom):
            parts = (node.module or "").split(".")
            if parts[0] == PACKAGE or (
                inside and (node.level or "module_utils" in parts or parts[0] in names)
            ):
                found |= {parts[-1], *(a.name for a in node.names)}
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            match = NAMED.fullmatch(node.value)
            found |= {match.group(1)} if match else set()
    return found & set(names)


def closure(wanted, modules):
    """WANTED and every module they can load, sorted."""
    seen, todo = set(), [*wanted, *ALWAYS]
    while todo:
        name = todo.pop()
        if name not in seen:
            seen.add(name)
            todo += loads(modules[name].read_text(encoding="utf-8"), modules)
    return sorted(seen)


def named(text):
    return {n for line in text.splitlines() for n in NAMED.findall(re.sub(r"(^|\s)#.*", "", line))}


def uses(role, modules, root=ROOT):
    """The modules ROLE's own files name."""
    found = set()
    for path in sorted((root / "roles" / role).rglob("*")):
        rel = path.relative_to(root / "roles" / role).parts
        if (
            rel[0] not in ("tasks", "handlers", "templates", "files", "vars", "defaults")
            or not path.is_file()
        ):
            continue
        if path.suffix == ".py":
            found |= loads(path.read_text(encoding="utf-8"), modules, inside=False)
        elif rel[0] == "tasks" or path.suffix == ".j2" or rel[0] in ("vars", "defaults", "handlers"):
            found |= named(path.read_text(encoding="utf-8", errors="replace"))
    return found & set(modules)


def runs(role, closure_of, modules, root=ROOT):
    """The modules ROLE's run uses: its own and those of every role it runs. The package's
    own role counts by the tasks files included (units_kept), not by all of it."""
    found, seen, todo = set(), set(), [role]
    while todo:
        name = todo.pop()
        if name in seen or name == LIB:
            continue
        seen.add(name)
        for reached, files in closure_of.reached(name).items():
            if reached == LIB:
                found |= set().union(*(named((root / rel).read_text()) for rel in files))
            else:
                found |= uses(reached, modules, root)
        todo += closure_of.pulls(name)
    return found & set(modules)


def content(names, modules):
    return {modules[n].name: hashlib.sha256(modules[n].read_bytes()).hexdigest() for n in names}


def program(role, root=ROOT):
    """ROLE's program that is in the package's release ({} for a role with none), as the
    live package's directory names it."""
    if role != BOT:
        return {}
    roster = yaml_load.load((root / "roles" / LIB / "vars" / "main.yml").read_text())[
        "_cluster_tools_lib_roster"
    ]
    files = {p.name: p for p in (root / "roles" / BOT / "files" / BOT).glob("*.py")}
    files.update({name: root / source for name, source in roster.items()})
    return {f"../{BOT}/{n}": hashlib.sha256(p.read_bytes()).hexdigest() for n, p in files.items()}


def main(argv):
    parser = cli.parser(__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("roles", help="what each role uses").add_argument("names", nargs="*", metavar="ROLE")
    sub.add_parser("modules", help="what modules load").add_argument("names", nargs="+", metavar="NAME")
    args = parser.parse_args(argv)
    modules = package()
    if args.action == "modules":
        wanted = {name.rpartition(".")[2] for name in args.names}
        unknown = sorted(wanted - set(modules))
        if unknown:
            print(f"tool_modules: not a module of {PACKAGE}: {', '.join(unknown)}", file=sys.stderr)
            return 1
        out = content(closure(wanted, modules), modules)
    else:
        import component_source
        import settings

        tree = settings.Tree(ROOT)
        closure_of = component_source.Closure(tree)
        component = {role: name for name, role in component_source.component_roles(tree).items()}
        found = {}
        for role in args.names:
            wanted = runs(role, closure_of, modules)
            if wanted:
                files = {**content(closure(wanted, modules), modules), **program(role)}
                found[role] = {"component": component.get(role, ""), "modules": files}
        out = {"roles": found, "package": {**content(modules, modules), **program(BOT)}}
    print(json.dumps(out, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
