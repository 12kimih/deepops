#!/usr/bin/env python3
"""The map of the Rust port (rust/port.toml), checked against the Python as it is.

    port_map.py check     every module of cluster_tools is in one package, a package uses
                          only those of earlier waves (but where port.toml splits a module), every
                          ported module's Python is the one it was judged against, and the
                          table in rust/PORTING.md is current
    port_map.py write     bring that table up to date
    port_map.py ported MODULE...   record the modules' Python as judged now

Lines, imports and tests are read from the sources, never written by hand. Standard
library only (Python 3.11 or newer: tomllib).
"""

import ast
import re
import subprocess
import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/deepops"))
import repo_files  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "roles/cluster_tools_lib/files/cluster_tools"
SHARED = ROOT / "roles/cluster_tools_lib/vars/main.yml"
MAP = ROOT / "rust/port.toml"
PAGE = ROOT / "rust/PORTING.md"
BEGIN, END = "<!-- port_map.py: begin -->", "<!-- port_map.py: end -->"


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


def blob(path):
    return subprocess.run(
        ["git", "hash-object", str(path)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
        errors="replace",
    ).stdout.strip()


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
        state = "ported" if module in plan["ported"] else "Python"
        out.append(f"| {module} | {lines[module]:,} | {home[module]} | {deps} | {stays} | {state} |")
    return "\n".join(out)


def problems(plan, files):
    found = []
    home = {}
    for name, entry in plan["packages"].items():
        for module in entry["modules"]:
            if module in home:
                found.append(f"{module} is in {home[module]} and in {name}")
            home[module] = name
    found += [f"{m}: in no package of rust/port.toml" for m in sorted(set(files) - set(home))]
    found += [
        f"{m}: rust/port.toml names it, the package has no such module"
        for m in sorted(set(home) - set(files))
    ]
    if found:
        return found
    wave = {name: entry["wave"] for name, entry in plan["packages"].items()}
    for module, path in sorted(files.items()):
        for used in sorted(uses(path, set(files))):
            apart = home[used] != home[module] and wave[home[used]] >= wave[home[module]]
            if apart and used not in plan["splits"]:
                found.append(f"{module} ({home[module]}) uses {used} of {home[used]}, no earlier package")
    for module, judged in plan["ported"].items():
        if module not in files:
            found.append(f"{module}: ported, but its Python is gone; take it out of [ported]")
        elif blob(files[module]) != judged:
            found.append(f"{module}: its Python changed since the Rust was judged against it; port the change, "
                         f"run the judge, then rust/tools/port_map.py ported {module}")  # fmt: skip
    return found


def page(plan, files):
    """PORTING.md with its table as the sources have it."""
    head, _, rest = PAGE.read_text().partition(BEGIN)
    _, _, tail = rest.partition(END)
    return f"{head}{BEGIN}\n{tables(plan, files)}\n{END}{tail}"


def main(argv):
    if not argv or argv[0] not in ("check", "write", "ported"):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    plan, files = tomllib.loads(MAP.read_text()), sources()
    if argv[0] == "ported":
        kept = {**plan["ported"], **{m: blob(files[m]) for m in argv[1:]}}
        head = MAP.read_text().split("[ported]\n")[0]
        MAP.write_text(head + "[ported]\n" + "".join(f'{m} = "{h}"\n' for m, h in sorted(kept.items())))
        plan["ported"] = kept
    found = problems(plan, files)
    if not found and argv[0] != "check":
        PAGE.write_text(page(plan, files))
    if not found and page(plan, files) != PAGE.read_text():
        found = ["rust/PORTING.md: its table is stale; run rust/tools/port_map.py write"]
    for line in found:
        print(line, file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
