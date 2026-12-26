#!/usr/bin/env python3
"""Write roles/prometheus/files/rules/components.yml: each component's playbook as a
series, deepops:component_playbook:info{component, playbook}, so an alert about a
component (or a package a component installed) names the playbook that brings its hosts
level. The rules file is generated from the playbooks; add or move a component's play,
then run this.

A component's playbook is the one play file, outside the deploys, that applies its
role with its state from the map (deepops_components.<name> | component_phase), not
counting a role a play applies whatever the map says (deepops_phase: require, the Slurm
build host's Docker); every other managed role's is the one its deepops_managed_roles
entry names.

Usage: component_playbooks.py [--check]   (--check reports a stale file and exits 1)
"""

import json
import re
import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402
import repo_files  # noqa: E402
import yaml_load  # noqa: E402

sys.path.insert(0, str(repo_files.ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools.site import order_key  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
PATH = "roles/prometheus/files/rules/components.yml"
APPLIES = re.compile(r"deepops_components\.(\w+)\s*\|\s*component_phase\b")


def registry(root=ROOT):
    return yaml_load.load((root / "roles/deploy_defaults/vars/main.yml").read_text())[
        "deepops_component_registry"
    ]


def applies(path):
    """The components the plays of PATH apply with their state from the map."""
    names = set()
    for play in yaml_load.load(path.read_text()) or []:
        if not isinstance(play, dict):
            continue
        roles = [
            r
            for r in play.get("roles") or []
            if not (isinstance(r, dict) and r.get("deepops_phase") == "require")
        ]
        names |= set(APPLIES.findall(json.dumps({**play, "roles": roles}, default=str)))
    return names


def playbooks(root=ROOT):
    """{component: playbook}, every component of the registry; ValueError names a
    component with no playbook or with more than one."""
    found = {}
    for path in repo_files.tracked("playbooks", root=root):
        rel = path.relative_to(root).as_posix()
        if path.suffix not in (".yml", ".yaml") or rel in repo_files.DEPLOYS:
            continue
        for name in applies(path):
            found.setdefault(name, set()).add(rel)
    names = registry(root)
    bad = {n: sorted(found.get(n, ())) for n in names if len(found.get(n, ())) != 1}
    if bad:
        raise ValueError(
            "each component needs exactly one playbook: "
            + "; ".join(f"{n}: {', '.join(p) or 'none'}" for n, p in sorted(bad.items()))
        )
    out = {n: found[n].pop() for n in sorted(names)}
    # every other managed role: the playbook its entry names (an operation records none)
    for name, entry in managed(root).items():
        if (entry or {}).get("kind") != "operation":
            out[name] = entry["playbook"]
    return dict(sorted(out.items()))


def managed(root=ROOT):
    """deepops_managed_roles: {role: {kind, playbook}} (roles/deploy_defaults/vars/main.yml)."""
    return (
        yaml_load.load((root / "roles/deploy_defaults/vars/main.yml").read_text()).get(
            "deepops_managed_roles"
        )
        or {}
    )


def parts(root=ROOT):
    """{role: its parts with a record of their own} (deepops_managed_roles, part_of): what
    a site that holds the role back is still brought."""
    out = {}
    for name, entry in sorted(managed(root).items()):
        if (entry or {}).get("part_of"):
            out.setdefault(entry["part_of"], []).append(name)
    return out


def held(name, reason, holds, root=ROOT):
    """How a hold is said: NAME, why, and which of its parts HOLDS (the names held back)
    leave to be deployed."""
    left = [part for part in parts(root).get(name, []) if part not in holds]
    return f"{name}: {reason}" + (f" (not held, deployed as ever: {', '.join(left)})" if left else "")


def held_lines(holds, every, names=None, root=ROOT, hosts=()):
    """A line for each component HOLDS ({host: {name: reason}}) hold back, of NAMES alone when
    given: held(), with its hosts where some of EVERY host do not hold it, in the order of
    HOSTS."""
    rows = {}
    for host, row in sorted(holds.items(), key=lambda r: order_key(r[0], hosts)):
        for name, reason in row.items():
            if names is None or name in names:
                rows.setdefault((name, held(name, reason, row, root)), []).append(host)
    return [
        line + ("" if set(on) >= set(every) else f" on {', '.join(on)}")
        for (_, line), on in sorted(rows.items())
    ]


def movers(root=ROOT):
    """The playbooks that alone move a component others only depend on, first those the
    rest refuse to run without: the one whose play moves the cluster_tools package
    (cluster_tools_lib_move), then those another playbook imports with
    <component>_only_if_missing."""
    package, imported = set(), set()
    for path in repo_files.tracked("playbooks", root=root):
        if path.suffix not in (".yml", ".yaml"):
            continue
        plays = yaml_load.load(path.read_text())
        for play in plays if isinstance(plays, list) else []:
            variables = play.get("vars") or {} if isinstance(play, dict) else {}
            if variables.get("cluster_tools_lib_move"):
                package.add(path.relative_to(root).as_posix())
            if play.get("import_playbook") and any(str(v).endswith("_only_if_missing") for v in variables):
                target = (path.parent / play["import_playbook"]).resolve()
                imported.add(target.relative_to(root.resolve()).as_posix())
    return sorted(package) + sorted(imported - package)


PLAYBOOK_PATH = re.compile(r"playbooks/[\w./-]+\.ya?ml")


def candidates(playbook):
    """Every playbook PLAYBOOK can name: itself, or each path its expression gives (one
    per site setting), for what cannot know the site (the rules file)."""
    return sorted(set(PLAYBOOK_PATH.findall(playbook))) if "{{" in playbook else [playbook]


def render(mapping):
    """The rules file's text, in the style of the hand-written ones beside it."""
    lines = [
        "---",
        "# Generated by scripts/deepops/component_playbooks.py from the playbooks: edit those,",
        "# then run it. Each component's playbook, for the alerts that name it (os-updates.yml).",
        "groups:",
        "  - name: components",
        "    rules:",
    ]
    for name, playbook in sorted(mapping.items()):
        playbook = " or ".join(candidates(playbook))
        lines += [
            "      - record: deepops:component_playbook:info",
            "        expr: vector(1)",
            f"        labels: {{component: {name}, playbook: {playbook}}}",
        ]
    return "\n".join(lines) + "\n"


def main(argv):
    parser = cli.parser(__doc__)
    parser.add_argument(
        "--check", action="store_true", help="report a stale file and exit 1, writing nothing"
    )
    check = parser.parse_args(argv).check
    path = ROOT / PATH
    text = render(playbooks())
    if path.exists() and path.read_text() == text:
        return 0
    if check:
        print(f"stale: {PATH} (run scripts/deepops/component_playbooks.py)")
        return 1
    path.write_text(text)
    print(f"wrote {PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
