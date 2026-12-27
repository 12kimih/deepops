"""Which molecule scenarios stand on a change (scripts/deepops/molecule.py reached).

A role other roles build on (component_record, host_baseline, systemd_unit, repo_package) is
shown by their scenarios, not by its own alone: a list passed under a name a task registers
failed eight roles' scenarios on main while every check was green (2026-12-27). What a
scenario stands on is read from the tree, by the one reader of how the roles hang together
(component_source.Closure), never from a list kept by hand:

  - its own playbooks, and every tasks file they run, to any depth, through meta
    dependencies, included roles and tasks files (the parts a role includes of another, not
    the whole of it); a tasks file named by an expression counts as each of its role's;
  - of each role it so reaches, the handlers, modules, templates and files;
  - the plugins and repository files all of those name, and what these import;
  - of the defaults and vars of those roles, the settings all of that reads, to any depth: a
    change of another setting in the same file reaches nothing.
"""

import re
from pathlib import PurePosixPath

import component_source

SETTINGS = ("defaults", "vars")


def _part(rel):
    """The directory of its role a file REL lies in ("tasks", "library"), or ""."""
    parts = PurePosixPath(rel).parts
    return parts[2] if len(parts) > 3 and parts[0] == "roles" else ""


def _words(value):
    """The names a setting's VALUE may read, of every string in it."""
    if isinstance(value, dict):
        return set().union(*(_words(v) for v in value.values()), set())
    if isinstance(value, list):
        return set().union(*(_words(v) for v in value), set())
    return set(re.findall(r"\w+", value)) if isinstance(value, str) and "{" in value else set()


class Scenario:
    """What the scenario NAME (ROLE/SCENARIO) of CLOSURE's tree stands on."""

    def __init__(self, closure, name):
        role, _, scenario = name.partition("/")
        home = f"roles/{role}/molecule/{scenario}/"
        self.name, self.roles = name, {}
        own = {p for p in closure.blobs if p.startswith(home)}
        todo = [(role, "main")]
        for rel in sorted(own):
            if rel.endswith((".yml", ".yaml")):
                todo += closure.steps(rel)
                plays = closure.parsed(rel)
                for play in plays if isinstance(plays, list) else []:
                    entries = play.get("roles") if isinstance(play, dict) else None
                    names = [
                        e if isinstance(e, str) else e.get("role") or e.get("name") for e in entries or []
                    ]
                    todo += [(n, "main") for n in names if n]
        while todo:
            name, entry = todo.pop()
            if name not in self.roles:
                self.roles[name] = set()
                todo += [(dep, "main") for dep in sorted(closure.meta_deps(name))]
            for part in closure.own_entries(name) if entry == "main" else [entry]:
                rel = closure.task_file(name, part)
                if rel and rel not in self.roles[name]:
                    self.roles[name].add(rel)
                    todo += closure.steps(rel)
        self.files = own.union(*self.roles.values())
        entries = {}
        for name in sorted(self.roles):
            for rel in closure.role_files(name):
                if _part(rel) not in ("tasks", "meta", "molecule", *SETTINGS):
                    self.files.add(rel)
            entries.update(closure.entries(name))
        self.files |= set(closure.named(self.files))
        words = set().union(*(closure.words(p) for p in self.files))
        self.settings, todo = set(), sorted(words & set(entries))
        while todo:
            name = todo.pop()
            if name not in self.settings:
                self.settings.add(name)
                todo += sorted(_words(entries[name][1]) & set(entries) - self.settings)

    def reached_by(self, changed, settings):
        """The first of the files CHANGED it stands on, or "" for none; SETTINGS(path) names
        the settings a changed file of defaults or vars gives another value."""
        for path in changed:
            part = _part(path)
            if part in SETTINGS and PurePosixPath(path).parts[1] in self.roles:
                if settings(path) & self.settings:
                    return path
            elif path in self.files or part == "meta" and PurePosixPath(path).parts[1] in self.roles:
                return path
        return ""


def reached(names, base, tree=None):
    """{scenario: a changed file it stands on} of the scenarios NAMES, for the change from the
    commit BASE to the working tree."""
    import settings as deepops_settings
    from repo_files import ROOT

    tree = tree or deepops_settings.Tree(ROOT, tracked_only=False)
    before = deepops_settings.Tree(ROOT, base)
    now, then = tree.blob_ids(), before.blob_ids()
    changed = sorted(p for p in {*now, *then} if now.get(p) != then.get(p))
    closure, was = component_source.Closure(tree), {}

    def settings(path):
        if path not in was:
            old, new = (
                component_source._load(t.text(path)) if path in t.files() else {} for t in (before, tree)
            )
            old, new = (v if isinstance(v, dict) else {} for v in (old, new))
            was[path] = {str(k) for k in {*old, *new} if old.get(k) != new.get(k)}
        return was[path]

    found = {}
    for name in names if changed else []:
        if why := Scenario(closure, name).reached_by(changed, settings):
            found[name] = why
    return found
