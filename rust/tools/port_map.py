#!/usr/bin/env python3
"""The map of the Rust port (rust/port.toml): which package of work each module of cluster_tools
is in, and what of it has its Rust.

    port_map.py check     no module is in two packages. What the Python has moved away from the map is
                          said and refused to nobody: a module of no package is not ported, and what
                          imports it runs in Python until it is judged
    port_map.py show      the map as a table: lines, imports, and the Python that needs each
    port_map.py ported MODULE...   write down that these have their Rust

Lines and imports are read from the sources each time and written down nowhere: the Python moves
without asking the Rust. Standard library only (Python 3.11 or newer: tomllib).
"""

import ast
import re
import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/deepops"))
import repo_files  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "roles/cluster_tools_lib/files/cluster_tools"
SHARED = ROOT / "roles/cluster_tools_lib/vars/main.yml"
MAP = ROOT / "rust/port.toml"


def sources():
    """{module: its Python file}, the modules shared with Ansible's plugins among them."""
    found = {p.stem: p for p in PACKAGE.glob("*.py") if p.stem != "__init__"}
    for item in re.findall(r"role_path \}\}/\.\./\.\./(plugins/\w+/\w+\.py)", SHARED.read_text()):
        found.setdefault(Path(item).stem, ROOT / item)
    return found


def uses(path, known):
    """The modules of the package PATH imports, wherever in the file."""
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom):
            name = (node.module or "").removeprefix("cluster_tools").strip(".")
            found |= {name.split(".")[0]} if name else {a.name for a in node.names}
    return (found & known) - {path.stem}


def importers(names):
    """{module: files outside the package that import it}: the Python that must stay
    while they do."""
    out = {name: [] for name in names}
    inside = str(PACKAGE.relative_to(ROOT))
    for path in repo_files.tracked("plugins/*.py", "scripts/*.py", "roles/*.py"):
        name = str(path.relative_to(ROOT))
        if name.startswith((inside, "roles/cluster_bot/")):
            continue
        text = path.read_text()
        if "cluster_tools" not in text and "module_utils" not in text:
            continue
        for module in names:
            if re.search(
                rf"cluster_tools(\.{module}\b| import [^\n]*\b{module}\b)|module_utils[./]{module}\b", text
            ):
                out[module].append(name)
    return out


def tables(plan, files):
    lines = {name: path.read_text().count("\n") for name, path in files.items()}
    outside = importers(files)
    out = ["| Wave | Package | Lines | Crates | Stands on | Why Rust helps |", "|---|---|---|---|---|---|"]
    home = {m: p for p, entry in plan["packages"].items() for m in entry["modules"]}
    needs = {}
    for name, entry in plan["packages"].items():
        needs[name] = {home[d] for m in entry["modules"] for d in uses(files[m], set(files))} - {name}
        out.append(f"| {entry['wave']} | {name} | {sum(lines[m] for m in entry['modules']):,} | {entry['crates']} | "
                   f"{', '.join(sorted(needs[name])) or '-'} | {entry['why']} |")  # fmt: skip
    out += [
        "",
        "| Module | Lines | Package | Uses | Python that stays needs it | State |",
        "|---|---|---|---|---|---|",
    ]
    for module in sorted(files):
        deps = ", ".join(sorted(uses(files[module], set(files)))) or "-"
        stays = ", ".join(f"`{Path(f).name}`" for f in outside[module]) or "-"
        state = "ported" if module in plan["ported"]["modules"] else "Python"
        out.append(f"| {module} | {lines[module]:,} | {home[module]} | {deps} | {stays} | {state} |")
    return "\n".join(out)


def reached(start, edges):
    """START with everything that EDGES ({name: the names it leads to}) lead to from there."""
    found, left = set(), list(start)
    while left:
        name = left.pop()
        if name not in found:
            found.add(name)
            left += edges.get(name, ())
    return found


def judged_by(files):
    """{a file of judge/cases: the modules it judges}: its own, and those its breaks are in."""
    out = {}
    for path in repo_files.tracked("rust/judge/cases/[a-z]*.py"):
        said = {node.targets[0].id: node.value for node in ast.parse(path.read_text()).body
                if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)}  # fmt: skip
        words = set()
        # The breaks name a module in place, or by a name the file gives it.
        for node in ast.walk(said["BREAKS"]):
            node = said.get(node.id) if isinstance(node, ast.Name) else node
            if isinstance(node, ast.Constant):
                words.add(node.value)
        out[path.stem] = {path.stem} | words & set(files)
    return out


def stands_on():
    """{crate: the crates of the workspace it stands on}."""
    out = {}
    for manifest in repo_files.tracked("rust/crates/*/Cargo.toml"):
        out[manifest.parent.name] = set(tomllib.loads(manifest.read_text()).get("dependencies", {}))
    return {name: used & set(out) for name, used in out.items()}


def problems(plan, files):
    """(what is wrong in the map itself, what the Python has that the map has not, or the other way)."""
    wrong, home = [], {}
    for name, entry in plan["packages"].items():
        for module in entry["modules"]:
            if module in home:
                wrong.append(f"{module} is in {home[module]} and in {name}")
            home[module] = name
    found = [
        f"{m}: in no package of rust/port.toml, so not ported; what imports it runs in Python until it is judged"
        for m in sorted(set(files) - set(home))
    ]
    found += [
        f"{m}: rust/port.toml names it, the package has no such module"
        for m in sorted(set(home) - set(files))
    ]
    wave = {name: entry["wave"] for name, entry in plan["packages"].items()}
    for module, path in sorted(files.items()):
        for used in sorted(uses(path, set(files) & set(home)) if module in home else ()):
            apart = home[used] != home[module] and wave[home[used]] >= wave[home[module]]
            if apart and used not in plan["splits"]:
                found.append(f"{module} ({home[module]}) uses {used} of {home[used]}, no earlier package")
    gone = sorted(set(plan["ported"]["modules"]) - set(files))
    return wrong, found + [f"{module}: ported, but its Python is gone; take it out of [ported]" for module in gone]  # fmt: skip


def main(argv):
    if not argv or argv[0] not in ("check", "show", "ported"):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    plan, files = tomllib.loads(MAP.read_text()), sources()
    if argv[0] == "ported":
        kept = sorted({*plan["ported"]["modules"], *argv[1:]})
        head = MAP.read_text().split("[ported]\n")[0]
        lines = "".join(f'  "{module}",\n' for module in kept)
        MAP.write_text(f"{head}[ported]\nmodules = [\n{lines}]\n")
        plan["ported"]["modules"] = kept
    wrong, found = problems(plan, files)
    for line in found:
        print(f"warning: {line}")
    for line in wrong:
        print(line, file=sys.stderr)
    if argv[0] == "show" and not wrong and not found:
        print(tables(plan, files))
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
