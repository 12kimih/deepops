#!/usr/bin/env python3
"""What decides each component, and one digest of it per host: the "source" a deploy
records on the host (roles/component_record) and the one the checkouts would record
now. When they differ, a fix that is in the repository or the config never reached that
host (ComponentNotDeployed, rules/os-updates.yml; docs/deepops/component-state.md).

What decides a component, read from the tree, never listed apart:
  - its role (the one whose tasks record it present), and every role that role pulls in
    (meta dependencies, static include_role and import_role), to any depth;
  - the playbooks that apply the component's role, and the playbooks they import;
  - the in-tree plugins those files name (filters, actions, module_utils) and the
    repository files they name by path (scripts/deepops/component_expected.py; every file
    of a directory they install from by names they work out, src/dashboards), with the
    Python modules those import beside them;
  - the version of each Ansible collection whose modules, filters or plugins those files
    name (roles/requirements.yml): a new one may do another thing on the host;
  - per host, the config values of the settings those roles own or their code names
    (whichever role owns it, or none: a setting only the config sets), of the settings
    those values or the defaults read in turn (their templates, in a mapping or a list
    too), and the config files those files, values and defaults name under inventory_dir
    (a file the config's git ignores by its size); a setting read of other hosts (through
    hostvars) by every host's value. A name in a comment, in a program's prose or within a
    quoted path reads nothing; of the people, a component that reads only the holders of a
    role counts those, and one that reads them all counts none: who is in the roster is
    the digest of one role (ROSTER), recorded by the playbook that applies the roster
    everywhere it is read. Counted by each reader, one new person put 31 components of
    every host behind, and their playbooks ran whole (2026-12-17);
  - the inventory's groups the code and those values read (groups, group_names, the
    play's hosts): adding a host to a group changes what reads that group everywhere.
component_record is left out of every other closure and has its own digest: every
component calls it, and a fix there would otherwise flag every component at once. A
shared role (deepops_managed_roles, kind shared: a role many roles pull in whole, whose run
is the same on a host whichever of them runs it, as the cluster_tools package's release)
has its own digest too, recorded by every play that pulls it in whole: its whole run is
left out of the roles that pull it in, and only its parts they include with tasks_from
(a tool's config, a command) count for them. So a package fix is one playbook, not every
tool's.
Files count by what they say to whoever reads them (source_meaning.py): YAML and templates as
parsed, a filter's file by the functions that are named, a module by its syntax tree, what is put
on a host by its text. So a comment, a new filter beside another, and an unrelated commit move no
digest, and a working tree with uncommitted changes hashes what is on disk; a config file in YAML
the same (2026-12-09: one comment in people.yml put every component of every host behind). A
component's state (deepops_components) counts by what it comes to on the host.

  component_source.py [--config DIR] digest [--hosts H1,H2]
      {host: {component: digest}} as JSON, for the hosts named (default: all), and
      under "component_record" the record's own.
  component_source.py wide [--from REV]
      what of this checkout puts ten components or more behind on every host, as land.py
      says of a change before it lands: a narrower one may do.

What a play records at its end is of_play() (plugins/action/play_sources.py, run by
component_record's tasks_from sources).
"""

import ast
import fnmatch
import functools
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "plugins" / "module_utils"))
import cli  # noqa: E402
import deepops_machines  # noqa: E402
import platforms  # noqa: E402
import repo_files  # noqa: E402
import settings  # noqa: E402
import source_meaning  # noqa: E402
import yaml_load  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
RECORD = "component_record"
SELF = (RECORD,)  # roles with their own digest, left out of every other closure
INCLUDES = ("ansible.builtin.include_role", "include_role", "ansible.builtin.import_role", "import_role")
TASK_INCLUDES = (
    "ansible.builtin.include_tasks",
    "include_tasks",
    "ansible.builtin.import_tasks",
    "import_tasks",
)
PLAYBOOK_IMPORTS = ("ansible.builtin.import_playbook", "import_playbook")
SKIP_PARTS = ("molecule",)
FILTERS, ACTIONS, MODULE_UTILS = "plugins/filter", "plugins/action", "plugins/module_utils"
CONTROLLERS = "scripts/deepops/"
# The Python that reads a variable by its name (Ansible's task_vars, settings.py).
BY_NAME = ("scripts/", "plugins/action/", "plugins/lookup/", "plugins/vars/", "plugins/callback/")
# A repository path named in a file: a script a task runs, an awk file it ships.
REPO_GLOB = re.compile(r"\broles/[\w-]+/files/[\w./-]*\*[\w.*-]*")
REPO_PATH = re.compile(r"\b((?:scripts|plugins)/[\w./-]+\.\w+)")
# A repository directory whose files a role installs by names it works out (the dashboards).
REPO_DIRECTORY = re.compile(r"/\.\./\.\./([\w-][\w./-]*)/\{\{")
DIGEST_LENGTH = 16
# Part of every digest: raised when the digests hosts recorded may be wrong, so that each
# component is deployed once more. 2: a play recorded a role it had used a part of as
# deployed whole (2026-12-23).
# 3: a file counts by what it says, a filter by the function named (2026-12-28).
RECORDS = 3
IDENTIFIER = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\b")
# A comment line (YAML, shell, Python) or a Jinja comment: names there are not read.
# What a deploy only asks before it changes a host: it stops the deploy or lets it go on and
# leaves nothing behind, so a change of it puts no component behind. With them goes what they
# import, this file among it: each fix to it had 63 components deployed again.
CHECKS = (
    "plugins/action/check_platform.py",
    "scripts/deepops/tool_modules.py",
)
# Where the collections (and Galaxy roles) are pinned.
REQUIREMENTS = "roles/requirements.yml"
COMMENT = re.compile(r"(?m)^[ \t]*#[^\n]*|\{#(?s:.*?)#\}")
# A read of the inventory's groups in an expression: groups (one by a literal name, or
# all), the host's own (group_names, or whether it is in a group by name), or the play's
# hosts (all groups, as with any).
GROUPS = re.compile(
    r"(?P<member>\binventory_hostname\s+(?:not\s+)?in\s+)?(?<![\w.'\"])groups\b(?!\s*=[^=])"
    r"(?:\s*\[\s*(?P<q>['\"])(?P<name>[^'\"]+)(?P=q)\s*\]|\.get\(\s*(?P<q2>['\"])(?P<got>[^'\"]+)(?P=q2))?"
)
# The groups' hosts through the machines filter (plugins/filter): the groups named, or all,
# and the node images it leaves out.
MACHINES = re.compile(r"(?<![\w.'\"])groups\s*\|\s*machines\b(?:\(([^()]*)\))?")
PLAY_HOSTS = re.compile(
    r"(?<![\w.'\"])(?:ansible_play_hosts_all|ansible_play_hosts|ansible_play_batch|play_hosts)\b"
)
OWN_GROUPS = re.compile(r"(?<![\w.'\"])group_names\b")
REGISTRY = "deepops_component_registry"
# Each component's state on the host, worked out from the map above, the switches and the whole
# inventory. It counts by what it comes to there (component_expected.desired) for the components
# that are asked of it, never by how: a new kind of rule for one component put a hundred others
# behind on every host, and a host more in any group would have (2026-12-28).
STATES = "deepops_components"
# What of its state a run is to bring about, which each play hands its role beside STATES.
PHASE = "deepops_phase"
STATE_ASKED = re.compile(
    rf"\b{STATES}\b(?:\.(?P<attribute>\w+)|\[\s*['\"](?P<item>\w+)['\"]\s*\]|\.get\(\s*['\"](?P<got>\w+)['\"])?"
)
# Each platform's roles not yet ported there (roles/platforms): a role's play reads only
# whether its own roles are among them (platform_refusal, components_desired).
PLATFORMS = "deepops_platforms"
# The settings deepops no longer reads, which the same check refuses: it stops a deploy and
# changes no host, so one more of them puts no component behind.
RETIRED = "retired_settings"
# The people of a site (roles/people_defaults), and a read of only those holding a role
# (plugins/filter/people.py). What reads no other way depends on the holders alone: a new
# person who administers nothing is no change to sshd or sudo.
PEOPLE = "people"
ACCOUNTING_FILE = "slurm_accounting_file"  # QoS and accounts, applied with the roster
ROSTER = "roster"  # the role whose digest counts them all (playbooks/roster.yml)
HOLDERS = re.compile(
    r"\bpeople\b(?:\s*\|\s*default\(\{\}\))?\s*\|\s*people_(?:with_role|holders|uids|ssh_keys)\(\s*'(\w+)'\s*\)"
)
# Filters a text of ours names: after a |, or by name to map, select and reject.
FILTER_NAMED = re.compile(r"\|\s*(\w+)|\b(?:map|select|reject)\(\s*['\"](\w+)['\"]")
LANDS = "lands"  # how a file is named (Closure.named): put on a host, or run there, by its path
# The checkout's directories no component is installed from, so no digest reads them.
UNREAD = ("docs", "tests", "conformance", "skills", ".github")
MANAGED, MANAGED_FILE = "deepops_managed_roles", "roles/deploy_defaults/vars/main.yml"
# Modules that change nothing on a host (a role of only these is inert).
INERT_MODULES = {
    f"{prefix}{name}"
    for prefix in ("", "ansible.builtin.")
    for name in ("assert", "fail", "debug", "set_fact", "meta", "include_vars")
}
CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "deepops" / "component-sources"


@functools.cache
def _load(text):
    """TEXT's YAML (None when it is not), parsed once: the records, the closure and the
    play's end read the same files again. Callers never change what they get."""
    try:
        return yaml_load.load(text or "")
    except yaml.YAMLError:
        return None


def _tasks(items):
    for task in items if isinstance(items, list) else []:
        if isinstance(task, dict):
            for key in ("block", "rescue", "always"):
                yield from _tasks(task.get(key))
            yield task


def _role_of(rel):
    parts = PurePosixPath(rel).parts
    return parts[1] if len(parts) > 2 and parts[0] == "roles" and parts[1] != "galaxy" else None


def wider(a, b):
    """Of two ways a file is named (Closure.named), what covers both."""
    if LANDS in (a, b):
        return LANDS
    return source_meaning.ALL if source_meaning.ALL in (a, b) else a | b


def _wanted(rel):
    return not any(p in SKIP_PARTS for p in PurePosixPath(rel).parts)


def _play_roles(play):
    """The names of the roles PLAY applies, in its roles and its tasks."""
    names = {e.get("role") or e.get("name") if isinstance(e, dict) else e for e in play.get("roles") or []}
    for key in ("pre_tasks", "tasks", "post_tasks", "handlers"):
        for task in _tasks(play.get(key)):
            names |= {task[inc].get("name") for inc in INCLUDES if isinstance(task.get(inc), dict)}
    return {n for n in names if _static(n)}


def _static(name):
    return isinstance(name, str) and name and "{{" not in name and "{%" not in name


def records(tree):
    """[(component, file, the include's vars)] for each component_record call with a
    literal name in the roles' tasks."""
    out = []
    for rel in tree.files("roles"):
        parts = PurePosixPath(rel).parts
        if (
            "tasks" not in parts
            or not _wanted(rel)
            or rel.startswith("roles/galaxy/")
            or not rel.endswith((".yml", ".yaml"))
        ):
            continue
        for task in _tasks(_load(tree.text(rel))):
            include = next((task[k] for k in INCLUDES if isinstance(task.get(k), dict)), None)
            if not include or include.get("name") != RECORD:
                continue
            args = task.get("vars") or {}
            if _static(args.get("component_record_name")):
                out.append((str(args["component_record_name"]), rel, args))
    return out


def component_roles(tree):
    """{component: role}: the role whose tasks record it present. ValueError names a
    component two roles record."""
    found = {}
    for name, rel, args in records(tree):
        if args.get("component_record_action") != "present":
            continue
        role = _role_of(rel)
        if found.setdefault(name, role) != role:
            raise ValueError(f"{name}: recorded present by roles {found[name]} and {role}")
    return dict(sorted(found.items()))


def managed_roles(tree):
    """{role: kind} of every role that is no component (deepops_managed_roles in the
    registry's file), whose source a play records at its end; operations never."""
    data = _load(tree.text(MANAGED_FILE)) or {}
    return {str(n): str((e or {}).get("kind")) for n, e in (data.get(MANAGED) or {}).items()}


def shared_roles(tree):
    """The roles of kind shared (deepops_managed_roles): own digest, left out of the
    whole runs of the roles that pull them in."""
    return {n for n, kind in managed_roles(tree).items() if kind == "shared"}


def parts(tree):
    """{role: the role it is a part of} (deepops_managed_roles, part_of): a play that
    applies the whole has run the part's own tasks files too, and records both."""
    data = _load(tree.text(MANAGED_FILE)) or {}
    return {str(n): e["part_of"] for n, e in (data.get(MANAGED) or {}).items() if (e or {}).get("part_of")}


def hardware(tree):
    """{component: the hardware without which there is nothing of it to install} (the
    registry's hardware and idle_without)."""
    registry = (_load(tree.text(MANAGED_FILE)) or {}).get(REGISTRY) or {}
    found = {str(n): (c or {}).get("hardware") or (c or {}).get("idle_without") for n, c in registry.items()}
    return {n: kind for n, kind in found.items() if kind}


def recorded(tree):
    """{name: role} of everything whose source is recorded: the components and the
    managed roles that are no operation."""
    out = component_roles(tree)
    out.update({n: n for n, kind in managed_roles(tree).items() if kind != "operation"})
    return dict(sorted(out.items()))


class Closure:
    """What decides components, read once from TREE."""

    def __init__(self, tree):
        self.tree = tree
        self.files = [p for p in tree.files() if p.split("/")[0] not in UNREAD]
        self.blobs = {p for p in tree.blobs() if p.split("/")[0] not in UNREAD}
        self._ids = {}
        self._texts, self._parsed, self._refs, self._direct_refs = {}, {}, {}, {}
        self._playbook_roles, self._people_tagged = None, {}
        self._inert, self._expressions, self._words = {}, {}, {}
        self._role_files = {}
        for p in self.files:  # each role's files, in the tree's order
            parts = p.split("/", 2)
            if len(parts) == 3 and parts[0] == "roles" and _wanted(p):
                self._role_files.setdefault(parts[1], []).append(p)
        self.shared = shared_roles(tree)
        self._reached, self._pulls, self._whole = {}, {}, {}
        self.actions = {
            PurePosixPath(p).stem for p in self.files if p.startswith(ACTIONS + "/") and p.endswith(".py")
        }

    @functools.cached_property
    def collections(self):
        """{collection: its version} of the tree's requirements."""
        listed = (_load(self.text(REQUIREMENTS)) or {}).get("collections") or []
        return {c["name"]: str(c.get("version", "")) for c in listed}

    def text(self, rel):
        if rel not in self._texts:
            self._texts[rel] = self.tree.text(rel) or ""
        return self._texts[rel]

    def says(self, rel, names=source_meaning.ALL):
        """The id of what REL says (source_meaning.py) by the NAMES of it that are reached, worked
        out for a file some digest holds (the tree's are 4,000); its blob's where it LANDS."""
        if (rel, names) not in self._ids:
            text = self.text(rel)
            said = text if names == LANDS else source_meaning.said(rel, text, names, self._document(rel))
            own = said == text
            self._ids[rel, names] = self.tree.blob_id(rel) if own else source_meaning.digest(said)[:40]
        return self._ids[rel, names]

    def _document(self, rel):
        return self.parsed(rel) if rel.endswith((".yml", ".yaml")) else None

    def parsed(self, rel):
        if rel not in self._parsed:
            self._parsed[rel] = _load(self.text(rel))
        return self._parsed[rel]

    def expressions(self, rel):
        """What REL evaluates (settings.evaluated): a task or vars file's templates and bare
        conditions, a template's expressions; nothing of a program (it is handed values).
        Read once a file: every component's closure that holds it asks again."""
        if rel not in self._expressions:
            self._expressions[rel] = tuple(self._expressions_of(rel))
        return self._expressions[rel]

    def _expressions_of(self, rel):
        if rel.endswith((".yml", ".yaml")) and "/templates/" not in rel:
            parsed = self.parsed(rel)
            return (
                settings.evaluated(parsed) if parsed is not None else settings.JINJA.findall(self.text(rel))
            )
        if rel.endswith(".j2") or "/templates/" in rel:
            return settings.JINJA.findall(self.text(rel))
        return []

    def words(self, rel):
        """The names REL can read a setting by: what a task, vars file or template
        evaluates (expressions()); of a Python program on the controller (a script, an
        action or lookup plugin) its strings that are a name or a template, as it reads a
        setting by name, never its prose or its own variables; nothing of a filter, a
        module or a host's program, which are handed values; of any other file every
        word outside its comments. Read once a file, as expressions()."""
        if rel not in self._words:
            self._words[rel] = frozenset(self._words_of(rel))
        return self._words[rel]

    def _words_of(self, rel):
        if rel.endswith((".yml", ".yaml", ".j2")) or "/templates/" in rel:
            return set(IDENTIFIER.findall(" ".join(self.expressions(rel))))
        if rel.endswith(".py") and not rel.startswith(BY_NAME):
            return set()
        if rel.endswith(".py"):
            try:
                module = ast.parse(self.text(rel))
            except SyntaxError:
                return set(IDENTIFIER.findall(COMMENT.sub("", self.text(rel))))
            docs = {
                id(node.body[0].value)
                for node in ast.walk(module)
                if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                and node.body and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
            }  # fmt: skip
            found = set()
            for node in ast.walk(module):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
                    if IDENTIFIER.fullmatch(node.value):
                        found.add(node.value)
                    else:
                        found |= settings.evaluated_words(node.value)
            return found
        return set(IDENTIFIER.findall(COMMENT.sub("", self.text(rel))))

    @functools.cached_property
    def filters(self):
        """{filter name: its plugin file}, from each file's filters() mapping."""
        out = {}
        for rel in self.files:
            if rel.startswith(FILTERS + "/") and rel.endswith(".py"):
                out.update(dict.fromkeys(source_meaning.python(self.text(rel)).table, rel))
        return out

    def filters_named(self, text):
        """{filter plugin: the names in it that the filters TEXT uses stand on}."""
        used = {}
        for m in FILTER_NAMED.finditer(COMMENT.sub("", text)):
            if (name := m.group(1) or m.group(2)) in self.filters:
                used.setdefault(self.filters[name], set()).add(name)
        return {rel: source_meaning.python(self.text(rel)).filters(names) for rel, names in used.items()}

    def role_files(self, role):
        return tuple(self._role_files.get(role, ()))

    def task_file(self, role, name):
        """ROLE's tasks file NAME (tasks_from), or None."""
        for suffix in ("", ".yml", ".yaml"):
            rel = f"roles/{role}/tasks/{name}{suffix}"
            if rel in self.blobs:
                return rel
        return None

    def meta_deps(self, role):
        meta = self.parsed(f"roles/{role}/meta/main.yml") or {}
        out = set()
        for dep in meta.get("dependencies") or [] if isinstance(meta, dict) else []:
            name = (
                dep
                if isinstance(dep, str)
                else (dep.get("role") or dep.get("name"))
                if isinstance(dep, dict)
                else None
            )
            if _static(name):
                out.add(name)
        return out

    def steps(self, rel):
        """What the tasks file REL runs next: [(role, tasks_from)] for its static role
        includes and imports, and the role's own tasks files it includes."""
        if rel in self._refs:
            return self._refs[rel]
        role = _role_of(rel)
        out = self._refs[rel] = []
        for task in _tasks(self.parsed(rel)):
            for key in INCLUDES:
                include = task.get(key)
                if isinstance(include, dict) and _static(include.get("name")):
                    tasks_from = include.get("tasks_from") or "main"
                    if _static(tasks_from):
                        out.append((include["name"], tasks_from))
            for key in TASK_INCLUDES:
                target = task.get(key)
                if isinstance(target, dict):
                    target = target.get("file")
                if _static(target) and role:
                    out.append((role, os.path.splitext(target)[0]))
        return out

    def reached(self, role):
        """{role: its tasks files that run} when ROLE runs whole: ROLE's tasks files and
        every role and tasks file they pull in, to any depth; SELF left out of others'. A role
        run by any entry runs its meta dependencies whole. A shared role another runs counts
        by the parts it includes (tasks_from) alone: its whole run, and the meta
        dependencies that go with any run of it, are its own digest's (pulls())."""
        if role in self._reached:
            return self._reached[role]
        found, pulls, todo = {}, set(), [(role, e) for e in self.own_entries(role)]
        while todo:
            name, entry = todo.pop()
            if name in SELF and name != role:
                continue
            shared = name in self.shared and name != role
            if shared and entry == "main":
                pulls.add(name)
                continue
            if name not in found:
                found[name] = set()
                if not shared:
                    todo += [(dep, "main") for dep in sorted(self.meta_deps(name))]
            rel = self.task_file(name, entry)
            if rel is None or rel in found[name] or shared and rel in self.whole_run(name):
                continue
            found[name].add(rel)
            todo += self.steps(rel)
        self._reached[role], self._pulls[role] = found, pulls
        return found

    def whole_run(self, role):
        """ROLE's own tasks files its main runs. Of a shared role they are its own digest's,
        also where a part others include runs them (cluster_tools_lib's command looks at the
        live package first): one changed module put 38 components behind (2026-12-08)."""
        if role not in self._whole:
            found, todo = set(), [self.task_file(role, "main")]
            while todo:
                rel = todo.pop()
                if rel is None or rel in found:
                    continue
                found.add(rel)
                todo += [self.task_file(role, entry) for name, entry in self.steps(rel) if name == role]
            self._whole[role] = found
        return self._whole[role]

    def own_entries(self, role):
        """Where ROLE's own run starts: main, and for a role that is not shared every
        tasks file of its own as well. Most pick theirs by state (include_tasks:
        "{{ x_state }}.yml"), which no static reading follows, and each runs in some state,
        so what they include counts as main's does (2026-11-29: the cluster_tools_lib parts
        present.yml includes never counted). A shared role's whole run is its main; its other
        tasks files are the parts the roles that include them own."""
        if role in self.shared:
            return ["main"]
        stems = {
            os.path.splitext(PurePosixPath(p).name)[0]
            for p in self.role_files(role)
            if len(PurePosixPath(p).parts) == 4 and PurePosixPath(p).parts[2] == "tasks" and p.endswith((".yml", ".yaml"))
        }  # fmt: skip
        return sorted(stems - {"main"}) + ["main"]

    def pulls(self, role):
        """The shared roles ROLE's run pulls in whole (a meta dependency, a plain include)."""
        self.reached(role)
        return self._pulls[role]

    def givers(self, role):
        """The roles whose defaults and vars ROLE's run sees: those it reaches, and what a
        shared role it pulls in is and brings, whose run alone is another digest's. Of
        cluster_tools_lib's paths a tool read, none counted for the tool (2026-12-26)."""
        found, todo = set(), {*self.reached(role), *self.pulls(role)}
        while todo:
            found |= todo
            todo = {d for r in todo for d in self.meta_deps(r)} - found - set(SELF)
        return found

    def handed(self, role):
        """{name: (file, value)} of the defaults and vars the plays that apply ROLE hand it as
        its settings, from the roles they apply beside it, with what those values read in
        turn. The secrets a site config lacks (site_secrets) are lists of slurm_paths and
        prometheus_paths: a list gained one, and no deploy made it (2026-12-28). Whether ROLE
        runs at all (when) and in which state are counted by what they come to (STATES)."""
        given, todo = {}, set()
        for rel in sorted(self.playbooks({role})):
            plays = self.parsed(rel)
            for play in plays if isinstance(plays, list) else []:
                names = _play_roles(play) if isinstance(play, dict) else set()
                if role not in names:
                    continue
                for entry in play.get("roles") or []:
                    if isinstance(entry, dict) and entry.get("role") == role:
                        todo |= settings.names_read(
                            {k: v for k, v in entry.items() if k not in ("when", "tags")}
                        )
                for r in sorted(names - {role, *SELF}):
                    for giver in sorted(self.givers(r) - {role}) if self.role_files(r) else ():
                        for name, item in self.entries(giver).items():
                            given.setdefault(name, item)
        found = {}
        while todo := (todo & set(given)) - set(found) - {STATES, PHASE}:
            found |= {name: given[name] for name in todo}
            todo = set().union(*(settings.names_read(given[name][1]) for name in todo))
        return found

    def _applied(self):
        """{playbook: the role names its plays apply}, outside the two deploys."""
        if self._playbook_roles is None:
            self._playbook_roles = {}
            for rel in self.files:
                if (
                    not rel.startswith("playbooks/")
                    or not rel.endswith((".yml", ".yaml"))
                    or rel in repo_files.DEPLOYS
                ):
                    continue
                plays = self.parsed(rel)
                self._playbook_roles[rel] = set().union(
                    *(
                        _play_roles(p)
                        for p in (plays if isinstance(plays, list) else [])
                        if isinstance(p, dict)
                    )
                )
        return self._playbook_roles

    def shared_playbooks(self, name):
        """[(playbook, its plays' host patterns)] of every playbook (outside the two
        deploys) whose plays apply a role that pulls NAME in whole."""
        out = []
        for rel, names in sorted(self._applied().items()):
            if any(name in self.pulls(n) for n in sorted(names) if self.role_files(n)):
                plays = self.parsed(rel)
                patterns = [
                    str(p["hosts"]) for p in plays if isinstance(p, dict) and "hosts" in p
                ] if isinstance(plays, list) else []  # fmt: skip
                out.append((rel, patterns))
        return out

    def playbooks(self, roles):
        """The playbooks (outside the two deploys) that apply one of ROLES, and what they
        import: a whole deploy one imports (a node image's build) counts for nobody, each
        playbook in it being its own component's. Through it a line of any playbook moved
        `facts` on every host, whose playbook is another component's (2026-12-26)."""
        found = {rel for rel, names in self._applied().items() if names & roles}
        todo = sorted(found)
        while todo:
            rel = todo.pop()
            plays = self.parsed(rel)
            for play in plays if isinstance(plays, list) else []:
                for key in PLAYBOOK_IMPORTS:
                    target = play.get(key) if isinstance(play, dict) else None
                    if _static(target):
                        path = os.path.normpath((PurePosixPath(rel).parent / target).as_posix())
                        if path in self.blobs and path not in found and path not in repo_files.DEPLOYS:
                            found.add(path)
                            todo.append(path)
        return found

    def people_tagged(self, role):
        """Whether a run of the people tag alone (playbooks/roster.yml) applies ROLE's share
        of the roster: its own tasks carry the tag, or a play that applies it does."""

        def tagged(node):
            tags = node.get("tags") or []
            return PEOPLE in ([tags] if isinstance(tags, str) else tags)

        if role not in self._people_tagged:
            self._people_tagged[role] = any(
                tagged(task)
                for rel in self.role_files(role)
                if rel.startswith(f"roles/{role}/tasks/")
                for task in _tasks(self.parsed(rel))
            ) or any(
                tagged(play) or (isinstance(entry, dict) and tagged(entry))
                for rel, roles in self._applied().items()
                if role in roles
                for play in self.parsed(rel)
                if isinstance(play, dict)
                for entry in play.get("roles") or []
                if role in ([entry] if isinstance(entry, str) else [entry.get("role"), entry.get("name")])
            )
        return self._people_tagged[role]

    def _direct(self, rel, names):
        """{the plugins, repository files and sibling modules REL names itself: the names of
        each that are reached, ALL, or LANDS}; NAMES: how REL itself is named."""
        if (rel, names) in self._direct_refs:
            return self._direct_refs[rel, names]
        text, more = self.text(rel), {}

        def add(path, how):
            more[path] = wider(more[path], how) if path in more else how

        if rel.endswith((".yml", ".yaml", ".j2")) or "/templates/" in rel:
            for path, reached in self.filters_named(text).items():
                add(path, reached)
            for name in re.findall(r"(?m)^[\s-]*(\w+)\s*:", text):
                if name in self.actions:
                    add(f"{ACTIONS}/{name}.py", source_meaning.ALL)
        if rel.endswith((".yml", ".yaml", ".j2")):
            code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(("#", "{#")))
            # A tool of the controller's that a task runs or a value reads is named from somewhere
            # (role_path ~ '/../../scripts/...'); a bare one is a command a message tells a person.
            lands = {
                p for p in REPO_PATH.findall(code)
                if not p.startswith("plugins/callback/") and (not p.startswith(CONTROLLERS) or f"/{p}" in code)
            }  # fmt: skip
            for directory in REPO_DIRECTORY.findall(code):
                lands |= {p for p in self.blobs if p.startswith(f"{directory}/")}
            # Another role's files taken by a glob (roles/x/files/y/*.py: a program that is
            # in this role's release).
            for glob in REPO_GLOB.findall(code):
                lands |= {p for p in self.blobs if fnmatch.fnmatchcase(p, glob) and _wanted(p)}
            for path in lands:  # a tool of the controller's is run there and lands nowhere
                add(path, source_meaning.ALL if path.startswith(CONTROLLERS) else LANDS)
        if rel.endswith(".py"):
            here = PurePosixPath(rel).parent.as_posix()
            if names == LANDS or not source_meaning.passes(rel):  # what it imports is put beside it
                for name in re.findall(r"module_utils[./](\w+)", text):
                    add(f"{MODULE_UTILS}/{name}.py", LANDS)
                for a, b in re.findall(r"(?m)^\s*(?:from\s+(\w+)\s+import|import\s+(\w+))", text):
                    add(f"{here}/{a or b}.py", LANDS)
            else:
                reached = source_meaning.python(text).reach(names)
                for name, taken in [
                    *reached.imports.items(),
                    *((f[:-3], source_meaning.ALL) for f in reached.files),
                ]:
                    for where in dict.fromkeys((MODULE_UTILS, here)):
                        add(f"{where}/{name}.py", taken)
        self._direct_refs[rel, names] = {
            p: how for p, how in more.items() if p in self.blobs and p != rel and p not in CHECKS
        }
        return self._direct_refs[rel, names]

    def named(self, files, more=()):
        """{the plugins and repository files FILES name, and MORE ({file: names}), with the
        modules those import, to any depth: the names of each that are reached, ALL, or LANDS}."""
        found, todo = (
            {},
            [(rel, source_meaning.ALL) for rel in sorted(files)] + sorted(dict(more).items(), key=str),
        )
        for rel, how in dict(more).items():
            found[rel] = how
        while todo:
            for path, how in self._direct(*todo.pop()).items():
                if path in files:
                    continue
                now = how if path not in found else wider(found[path], how)
                if path not in found or now != found[path]:
                    found[path] = now
                    todo.append((path, now))
        return found

    def inert(self, role):
        """Whether ROLE changes nothing on a host: only tasks that check, say or set
        facts (deploy_defaults), no templates, files, handlers or modules."""
        if role not in self._inert:
            ok = True
            for rel in self.role_files(role):
                part = PurePosixPath(rel).parts[2]
                if part in ("defaults", "vars", "meta") or not rel.endswith((".yml", ".yaml", ".md")):
                    ok = ok and part in ("defaults", "vars", "meta")
                    continue
                if part != "tasks":
                    ok = False
                    continue
                for task in _tasks(self.parsed(rel)):
                    if any(k in task for k in ("block", "rescue", "always")):
                        continue
                    if not any(k in INERT_MODULES or f"{ACTIONS}/{k}.py" in CHECKS for k in task):
                        ok = False
            self._inert[role] = ok and bool(self.role_files(role))
        return self._inert[role]

    def entries(self, role):
        """{name: (file, value)} of ROLE's defaults and vars."""
        out = {}
        for rel in self.role_files(role):
            if PurePosixPath(rel).parts[2] in ("defaults", "vars") and rel.endswith((".yml", ".yaml")):
                data = self.parsed(rel)
                for name, value in (data or {}).items() if isinstance(data, dict) else ():
                    out[str(name)] = (rel, value)
        return out

    def code(self, component, role):
        """What decides COMPONENT, recorded by ROLE: (the roles, the lines to hash, the
        names its code reads, the texts that may name config files, the expressions its
        code and the defaults it takes evaluate, the names they can read a setting by
        (words())).

        ROLE's own files count whole. A role it pulls in counts by what of it runs: the
        tasks files reached, its handlers, the templates, files and modules those name,
        and, of its defaults and vars, only the entries that code reads, to any depth (a
        shared role of paths or defaults changes many times a day, almost never for this
        component); an inert role by those entries alone (it changes nothing on a host,
        but its defaults are what the code reads). Of the component map
        (deepops_component_registry), only the entries the code or a value it takes names; of the platforms
        (deepops_platforms), each one's pending roles among those it runs."""
        reached = self.reached(role)
        roles = {r for r in reached if r == role or not self.inert(r)}
        # A shared role is its whole run, like a role it pulls in: the parts only others
        # include (tasks_from) are theirs.
        own = role not in self.shared
        files = set(self.role_files(role)) if own else {
            p for p in self.role_files(role) if PurePosixPath(p).parts[2] in ("defaults", "vars", "meta")
        }  # fmt: skip
        for r in sorted(roles - {role} if own else roles):
            run = set(reached[r])
            run |= {p for p in self.role_files(r) if PurePosixPath(p).parts[2] == "handlers"}
            said = "\n".join(self.text(p) for p in sorted(run))
            # Globs and directories the code installs by (a fileglob over role_path/files,
            # with_fileglob, a src directory), also as the role's own defaults give them; a
            # shared role's defaults give what its whole run installs (the package).
            named = "\n".join(
                [said]
                + [
                    self.text(p)
                    for p in self.role_files(r)
                    if PurePosixPath(p).parts[2] in ("defaults", "vars")
                    and (r == role or r not in self.shared)
                ]
            )
            globs, dirs = installed_by(named)
            # and a template or a file one of its defaults names alone, which the code reads
            # by that setting (the submit policy, slurm_job_submit_template).
            chosen = {
                value for name, (_, value) in self.entries(r).items()
                if isinstance(value, str) and "/" in value and re.search(rf"\b{re.escape(name)}\b", said)
            }  # fmt: skip
            for p in self.role_files(r):
                part = PurePosixPath(p).parts
                if part[2] in ("templates", "files") and (
                    "/".join(part[3:]) in said
                    or part[-1] in said
                    or "/".join(part[3:]) in chosen
                    or matches("/".join(part[2:]), globs, dirs)
                ):
                    run.add(p)
                elif part[2] == "library" and re.search(
                    rf"(?m)^[\s-]*{re.escape(PurePosixPath(p).stem)}\s*:", said
                ):
                    run.add(p)
            files |= run
        files |= self.playbooks({role})
        if any(not self.role_files(r) for r in roles) and REQUIREMENTS in self.blobs:
            files.add(REQUIREMENTS)  # a Galaxy role: pinned there
        how = {**dict.fromkeys(files, source_meaning.ALL), **self.named(files)}
        files = set(how)
        texts = [self.text(p) for p in sorted(files)]
        exprs = [e for p in sorted(files) for e in self.expressions(p)]
        words = set().union(*(self.words(p) for p in sorted(files)))
        # A program that names the people reads them all.
        programs = [p for p in files if not self.expressions(p) and PEOPLE in self.words(p)]
        exprs += [PEOPLE] if programs else []
        # A default a comment or a program's prose names is not read: 87 components took a
        # table one comment mentions, and were behind at each change of it (2026-12-17).
        names = set(words)
        code = "\n".join(self.text(p) for p in sorted(files) if PurePosixPath(p).parts[2:3] != ("meta",))
        quoted = set(re.findall(r"['\"](\w+)['\"]", COMMENT.sub("", code))) | {component}
        # The defaults it reads, of every role that gives it some: an inert one too, as its
        # entries are what reaches the code (2026-12-16: every login leftover kind went
        # to enforce in deploy_defaults, inert, and no server's host_evidence moved).
        entries = {}
        for r in sorted(self.givers(role) - {role}):
            for name, item in self.entries(r).items():
                entries.setdefault(name, item)
        for name, item in self.handed(role).items():
            entries.setdefault(name, item)
        taken, todo = {}, sorted(names & set(entries))
        while todo:
            name = todo.pop()
            if name in taken:
                continue
            rel, value = entries[name]
            if name in (RETIRED, STATES):  # STATES: by their value on the host (Sources.digest)
                continue
            if name == REGISTRY and isinstance(value, dict):
                value = {k: v for k, v in value.items() if k in quoted}
            elif name == PLATFORMS and isinstance(value, dict):
                # one more role pending on a platform is no change to the components that
                # never run it (2026-12-15: a new role in the lists put every component of
                # every cluster behind)
                value = {
                    k: {**v, "pending": platforms.pending(value, k, reached), "not_offered": {}}
                    if isinstance(v, dict)
                    else v
                    for k, v in value.items()
                }
            taken[name] = (rel, value)
            # Only what the value's templates read: a plain string is a literal (a list
            # of role names put every component behind at each change of the roster,
            # its people naming a setting).
            texts += settings.templates(value)
            # A component a template names is read of the map as the code's own are
            # (cluster_bot_host names cluster_bot's entry, whose switch decides which host
            # fail2ban lets the bot in from): a map taken already is taken again with it.
            named = set(re.findall(r"['\"](\w+)['\"]", "\n".join(settings.templates(value)))) - quoted
            if named:
                quoted |= named
                if name != REGISTRY and taken.pop(REGISTRY, None):
                    todo.append(REGISTRY)
            exprs += settings.evaluated(value)
            words |= settings.evaluated_words(value)
            for more in settings.names_read(value) - names:
                names.add(more)
                if more in entries:
                    todo.append(more)
        # The filters those values use: what a default comes to is worked out by them.
        by_values = self.filters_named(
            "\n".join(t for _, value in taken.values() for t in settings.templates(value))
        )
        for rel, names_of in self.named((), by_values).items():
            how[rel] = wider(how[rel], names_of) if rel in how else names_of
        lines = [f"{p} {self.says(p, how[p])}" for p in sorted(how)]
        # What the code names of a collection, a module's or a filter's full name
        # (ansible.posix.mount), brings its version: a bump put nothing behind (2026-12-26).
        said = COMMENT.sub("", code)
        lines += [
            f"{REQUIREMENTS}:{name} {version}" for name, version in sorted(self.collections.items())
            if re.search(rf"\b{re.escape(name)}\.[a-z]", said)
        ]  # fmt: skip
        for name, (rel, value) in sorted(taken.items()):
            dumped = json.dumps(value, sort_keys=True, default=str)
            lines.append(f"{rel}:{name} {hashlib.sha256(dumped.encode()).hexdigest()}")
        return roles, lines, names, texts, exprs, words


# A path-like token of a role's code: a glob over its files (role_path ~ '/files/x/*.py',
# with_fileglob's "*.conf") or a directory it copies whole (src: tree/).
PATH_TOKEN = re.compile(r"[\w.*?\[\]/-]+")
SRC_VALUE = re.compile(r"\bsrc:\s*['\"]?([\w./-]+)")


@functools.lru_cache(maxsize=256)
def installed_by(text):
    """(globs, directories) TEXT installs files by: tokens with a glob character and at
    least two other characters (a bare * names nothing), and src values or tokens ending
    in / (a directory copied whole); each without a leading slash. The components that
    pull in a role in the same way ask of the same text."""
    tokens = set(PATH_TOKEN.findall(text))
    globs = {
        tok.strip("/")
        for tok in tokens
        if re.search(r"[*?\[]", tok) and len(re.sub(r"[*?\[\]/]", "", tok)) >= 2
    }
    dirs = {v.strip("/") for v in SRC_VALUE.findall(text)} | {
        tok.strip("/") for tok in tokens if tok.endswith("/") and len(tok.strip("/")) >= 2
    }
    return frozenset(globs), frozenset(d for d in dirs if d and not re.search(r"[*?\[]", d))


def matches(path, globs, dirs):
    """Whether PATH (files/..., templates/... of a role) is one GLOBS or DIRS install."""
    under = path.split("/", 1)[1] if "/" in path else path  # below files/ or templates/
    for candidate in (path, under):
        if any(fnmatch.fnmatchcase(candidate, g) for g in globs):
            return True
        if any(candidate.startswith(d + "/") for d in dirs):
            return True
    return False


def inventory_reads(texts):
    """What of the inventory TEXTS (expressions) read: (every group, frozenset of the
    groups read by name, the host's own groups, frozenset of the groups only whether the
    host is in is read of: inventory_hostname in groups['x'])."""
    every, named, own, member = False, set(), False, set()
    for text in texts:
        for m in MACHINES.finditer(text):
            names = re.findall(r"['\"]([^'\"]+)['\"]", m.group(1) or "") or ["all"]
            named.update([*names, deepops_machines.IMAGES])
        text = MACHINES.sub("", text)
        for m in GROUPS.finditer(text):
            name = m.group("name") or m.group("got")
            if not name:
                every = True
            elif m.group("member") and m.group("name"):
                member.add(name)
            else:
                named.add(name)
        every = every or bool(PLAY_HOSTS.search(text))
        own = own or bool(OWN_GROUPS.search(text))
    return every, frozenset(named), own, frozenset(member)


def states_asked(texts):
    """The components whose state (STATES) TEXTS (expressions) ask for by name, None where one
    asks for more than that: every one's."""
    names = set()
    for text in texts:
        for m in STATE_ASKED.finditer(text):
            if (name := m.group("attribute") or m.group("item") or m.group("got")) in (None, "get", "items"):
                return None
            names.add(name)
    return names


config_files = settings.config_files


YAML_FILES = (".yml", ".yaml")


def roles_read(texts):
    """The roles TEXTS (expressions) read of the people, or None where one reads more of
    them than who holds a role."""
    roles = set()
    for text in texts:
        roles.update(HOLDERS.findall(text))
        if PEOPLE in settings.words_of(HOLDERS.sub("", text)):
            return None
    return roles


def _said(value):
    """A YAML value json cannot write: a vaulted one by its ciphertext, a date as written."""
    return {"vault": value.ciphertext} if isinstance(value, settings.Vault) else str(value)


def _value(value):
    if isinstance(value, settings.Vault):
        return {"vault": value.ciphertext}
    if value is settings.MISSING or value is settings.AMBIGUOUS:
        return repr(value)
    return settings.plain(value)


_HASHED = object()  # a setting a host leaves at a default its files already count


class Sources:
    """Each component's digest per host, for one deepops tree and one config. STATES: what
    component_expected.desired() gives for them, where the caller has it."""

    def __init__(self, tree, config, owner_map, states=None):
        self.closure = Closure(tree)
        if states is not None:
            self.states = states
        self.config, self.owner_map = config, owner_map
        self.components = recorded(tree)
        self.components[RECORD] = RECORD
        self._code = {}
        self._config_blobs = {}
        self._config_files, self._parsed = {}, {}
        self._resolved = {}
        self._owner_roles = {n: o.roles for n, o in owner_map.items()}
        # The settings only the config sets (no role's default): a role reads them with a
        # default of its own, or Ansible does (ansible_host).
        self._site_only = {
            n for _, settings_of in (s for h in config.hosts for s in config.chain(h)) for n in settings_of
        } - set(owner_map)

    def code(self, component):
        if component not in self._code:
            role = self.components[component]
            roles, lines, names, texts, exprs, words = self.closure.code(component, role)
            # the settings it reads: every one its own role owns, and of the roles it
            # pulls in, those its code names
            owned = {n for n, r in self._owner_roles.items() if role in r or (r & roles and n in names)} - {
                STATES
            }
            # and those of roles it never runs that its code reads (words(): not a comment,
            # a task's name or a program's prose, which put every component behind at
            # each change of the roster): their defaults never reach it, only a config
            # value does (the roster's people, another role's limits); component_record's
            # are its own digest's; and those only the config sets
            live = words
            outside = {
                n for n, r in self._owner_roles.items()
                if n in live and n not in owned and not r & (roles | set(SELF))
            } | (live & self._site_only)  # fmt: skip
            # and of those, the ones it reads of every host (hostvars): each host's value
            fleet = {
                n for text in texts for expr in settings.JINJA.findall(text)
                if expr.startswith("{{") and re.search(r"\bhostvars\b", expr) for n in IDENTIFIER.findall(expr)
            }  # fmt: skip
            outside -= {STATES}
            self._code[component] = (
                lines,
                owned | outside,
                outside,
                fleet & (owned | outside),
                config_files(texts),
                inventory_reads(exprs),
                roles_read(exprs),
                states_asked(exprs),
            )
        return self._code[component]

    @functools.cached_property
    def states(self):
        """{host: {component: its state there}} (component_expected.desired)."""
        import component_expected  # it reads this file's closure

        return component_expected.desired(self.closure.tree, self.config, self.owner_map)

    def states_of(self, host, asked):
        """What the components ASKED (states_asked()) come to on HOST; one whose state only the
        host can tell by its entry of the map."""
        registry = (self.closure.parsed(MANAGED_FILE) or {}).get(REGISTRY) or {}
        states = self.states.get(host, {})
        names = registry if asked is None else asked & set(registry)
        return {n: states.get(n) or _value(registry[n]) for n in sorted(names)}

    def holders(self, resolved, roles):
        """The entries of the people holding one of ROLES, or None where the site gives
        its people by no file of the config this reads (`people` in a roster it names)."""
        rosters = [
            data[PEOPLE]
            for rel in sorted(self.rosters(resolved))
            if isinstance(data := self._config_data(rel), dict) and isinstance(data.get(PEOPLE), dict)
        ]
        if len(rosters) != 1:
            return None
        return {
            n: p for n, p in rosters[0].items() if isinstance(p, dict) and roles & set(p.get("roles") or [])
        }

    def rosters(self, resolved):
        """The YAML files of the config the value of `people` is read from, to any depth."""
        files, todo, seen = set(), [PEOPLE], set()
        while todo:
            name = todo.pop()
            if name in resolved and name not in seen:
                seen.add(name)
                value = resolved[name][0]
                files |= {f for f in config_files(settings.templates(value)) if f.endswith(YAML_FILES)}
                todo.extend(settings.names_read(value))
        return {rel for rel in files if self._in_config(rel)}

    def _config_data(self, rel):
        """The YAML of the config's file REL, parsed once: each host's every reader asks for the
        roster (7 s of a digest's run, 2026-12-28)."""
        if rel not in self._parsed:
            self._parsed[rel] = settings.load(self.config.tree.text(rel))
        return self._parsed[rel]

    def _in_config(self, rel):
        """Whether REL is a file of the config, asked of git once: each host's every
        component asks for the same roster."""
        if rel not in self._config_files:
            self._config_files[rel] = rel in self.config.tree.blob_ids(rel)
        return self._config_files[rel]

    def resolved(self, host):
        if host not in self._resolved:
            self._resolved[host] = self.config.resolve(host, self.owner_map)
        return self._resolved[host]

    def config_blobs(self, rel):
        """(path, id) of each config file under REL: a YAML file's id is its data's
        (settings.load: a vaulted value by its ciphertext), any other file's its blob's."""
        if rel not in self._config_blobs:
            found = []
            tree = self.config.tree
            blobs = tree.blob_ids(rel)
            for path, blob in sorted(blobs.items()):
                data = settings.load(tree.text(path)) if path.endswith(YAML_FILES) else None
                if data is not None:
                    said = json.dumps(data, sort_keys=True, default=_said)
                    blob = "yaml:" + hashlib.sha256(said.encode()).hexdigest()
                found.append((path, blob))
            # A file the config's git ignores (licensed packages kept beside it, never
            # committed) is on disk alone: by its size, never read whole.
            for path in tree.ignored(rel):
                found.append((path, f"size:{(tree.root / path).stat().st_size}"))
            self._config_blobs[rel] = found
        return self._config_blobs[rel]

    def _site_value(self, name, resolved):
        """NAME's value as RESOLVED gives it, or _HASHED for one not here or a default already hashed."""
        if name not in resolved:
            return _HASHED
        value, where = resolved[name]
        owner = self.owner_map.get(name)
        if owner is not None and where in owner.paths:
            return _HASHED  # the default: in the role's own files above, or never there
        return value

    def inventory(self, host, reads):
        """What of the inventory READS (inventory_reads()) names for HOST: {group: its
        hosts, in the inventory's order}, the host's own groups, and whether it is in each
        group only that is read of."""
        every, named, own, member = reads
        groups = dict(self.config.group_hosts)
        out = {g: groups.get(g, []) for g in (sorted(groups) if every else sorted(named))}
        if own:
            out[" group_names"] = self.config.hosts.get(host, [])
        for g in sorted(member - set(out)):
            out[f" in {g}"] = host in groups.get(g, [])
        return out

    def digest(self, host, component, resolved=None):
        lines, owned, _, fleet, paths, reads, roles, asked = self.code(component)
        exprs = []
        resolved = resolved if resolved is not None else self.resolved(host)
        values = {}
        # A value that is a template reads the settings it names (people, from the
        # roster's file through people_roster): those count too, to any depth. So does a
        # default that is one, hashed or not: a role of defaults alone (prometheus_paths)
        # is inert, and grafana_upstream's default named the site's grafana_port, which
        # moved no gateway digest (2026-12-14).
        todo, followed = sorted(owned, reverse=True), set()
        if component == ROSTER:  # its run converges the accounts and QoS of this file too
            todo += [name for name in (ACCOUNTING_FILE,) if name in resolved]
        people = None  # whether the people are read, left for last: by then who reads them is known
        while todo or people:
            if not todo:
                more, people = roles_read(exprs), None
                if component != ROSTER and (
                    roles is None or self.closure.people_tagged(self.components[component])
                ):
                    followed.add(PEOPLE)  # ROSTER's
                    continue
                held = None if roles is None or more is None else self.holders(resolved, roles | more)
                if held is not None:
                    values[PEOPLE] = _value(held)
                    continue
                name = PEOPLE
            elif (name := todo.pop()) == PEOPLE and name not in followed:
                people = True
                continue
            if name in values or name in followed or name == STATES:
                continue
            followed.add(name)
            if name in fleet:
                each = {h: self._site_value(name, self.resolved(h)) for h in sorted(self.config.hosts)}
                found = [v for v in each.values() if v is not _HASHED]
                if found:
                    values[name] = {h: _value(v) for h, v in each.items() if v is not _HASHED}
            else:
                value = self._site_value(name, resolved)
                found = [] if value is _HASHED else [value]
                if found:
                    values[name] = _value(value)
            if not found and name in resolved:
                found = [resolved[name][0]]  # the default: what it reads, its value hashed
            # What each value's templates read, and the config files they name, in a
            # mapping or a list too.
            for value in found:
                paths = paths | config_files(settings.templates(value))
                exprs += settings.evaluated(value)
                todo.extend(n for n in settings.names_read(value) if n in resolved and n not in values)
        more = states_asked(exprs)
        asked = None if None in (asked, more) else asked | more
        if asked is None or asked:
            values[STATES] = self.states_of(host, asked)
        h = hashlib.sha256(f"{RECORDS}\n".encode())
        h.update("\n".join(lines).encode())
        h.update(b"\nconfig\n")
        h.update(json.dumps(values, sort_keys=True, default=repr).encode())
        # The roster's file beside another reader (its people_attributes) is ROSTER's too.
        for rel in sorted(paths if component == ROSTER else paths - self.rosters(resolved)):
            for path, blob in self.config_blobs(rel):
                h.update(f"\n{path} {blob}".encode())
        more = inventory_reads(exprs)
        reads = (reads[0] or more[0], reads[1] | more[1], reads[2] or more[2], reads[3] | more[3])
        inventory = self.inventory(host, reads)
        if inventory:  # none read: the digest is what it was before groups counted
            h.update(b"\ninventory\n" + json.dumps(inventory, sort_keys=True).encode())
        return h.hexdigest()[:DIGEST_LENGTH]

    def all(self, hosts=None, names=None):
        """{host: {component: digest}} for HOSTS (default: the inventory's), of the
        components NAMES (default: every one)."""
        out = {}
        for host in sorted(hosts if hosts is not None else self.config.hosts):
            out[host] = {c: self.digest(host, c) for c in self.components if names is None or c in names}
        return out


def sources(config_dir, rev=None, config_rev=None, hosts=None, names=None):
    """Sources.all() for the deepops tree at REV and the config at CONFIG_REV (None: as
    they are on disk)."""
    tree = settings.Tree(ROOT, rev=rev)
    config = settings.Config(settings.site_tree(config_dir, config_rev))
    return Sources(tree, config, settings.owners(tree, private=True)).all(hosts, names)


def _state_key(config_dir):
    """A key for the trees as they are, by what a digest may read of them: each file's blob in
    the index, what the working tree changes and adds, a config in no repository of its own
    (settings.Tree.unversioned) by every file's content; None when a repository cannot be read
    (then nothing is cached). By HEAD a commit to the docs worked every digest out again."""
    h = hashlib.sha256()
    config = settings.site_tree(config_dir)
    if config.unversioned:
        h.update(json.dumps(config.blob_ids(), sort_keys=True).encode())
    read = {ROOT: ["--", ".", *(f":(exclude){d}" for d in UNREAD)]}
    if not config.unversioned:
        read[Path(config_dir)] = ["--", "."]
    for repo, where in read.items():
        for args in (
            ["ls-files", "-s", "-z"],
            ["diff", "--binary"],
            ["ls-files", "-z", "--others", "--exclude-standard"],
        ):
            out = subprocess.run(
                ["git", "-C", str(repo), *args, *where], capture_output=True, env=settings.CLEAN_ENV
            )
            if out.returncode != 0:
                return None
            h.update(out.stdout + b"\1")
        # untracked files (vaulted secrets are often kept so): their content
        for rel in filter(None, out.stdout.split(b"\0")):
            path = repo / os.fsdecode(rel)
            if path.is_file():
                h.update(hashlib.sha256(path.read_bytes()).digest())
    # the config's ignored files, which a digest counts by their size (Sources.config_blobs)
    for rel in config.ignored():
        h.update(f"{rel} {(Path(config_dir) / rel).stat().st_size}\0".encode())
    return h.hexdigest()


def role_records(tree):
    """What a play that applied a role records, read once from TREE: {recorded: {name:
    role} (recorded()), managed: the names that are no component, pulls: {role: the shared
    roles it pulls in whole}, parts: parts(), hardware: hardware()}."""
    pulls = {}
    if shared_roles(tree):
        closure = Closure(tree)
        roles = {
            PurePosixPath(p).parts[1] for p in closure.files if p.startswith("roles/") and p.count("/") > 1
        }
        pulls = {r: sorted(closure.pulls(r)) for r in sorted(roles)}
    return {
        "recorded": recorded(tree), "managed": sorted(managed_roles(tree)), "pulls": pulls, "parts": parts(tree),
        "hardware": hardware(tree),
    }  # fmt: skip


def cached(config_dir, names=None):
    """(sources() of the working trees, role_records() of this one), through a per-state
    cache: a deploy asks at the end of every play, and the trees do not move under it
    (scripts/deepops/deploy_lock.py). The key is worked out each time all the same: a play
    that makes a site's missing secrets changes the config. Where nothing can be cached (a
    repository git cannot read), only the digests of NAMES (default: every one)."""
    key = _state_key(config_dir)
    path = CACHE / f"{key}.json" if key else None
    if path and path.is_file():
        try:
            held = json.loads(path.read_text())
            return held["digests"], held["roles"]
        except (ValueError, KeyError, TypeError):
            pass  # cut short, or another version's: worked out again
    roles = role_records(settings.Tree(ROOT))
    # The key covers the inventory, so a cached result holds every host it has: one not
    # there (a node image's, which its run adds) is in no new one either. Computing again
    # for it took 7 s at the end of each of a node image's hundred plays.
    data = sources(config_dir, names=None if path or names is None else applied_names(names, roles))
    if path:
        CACHE.mkdir(parents=True, exist_ok=True)
        for old in CACHE.glob("*.json"):
            old.unlink(missing_ok=True)
        fd, tmp = tempfile.mkstemp(dir=CACHE, suffix=".tmp")
        with os.fdopen(fd, "w") as f:
            json.dump({"digests": data, "roles": roles}, f)
        os.replace(tmp, path)
    return data, roles


def image_digests(data, nodes):
    """What a node image's record holds, from DATA ({host: {component: digest}}) and the
    NODES that boot it: per component the digest its nodes share, or {node: digest} where
    a setting of a node's own makes them differ (pick() reads either). The image is no
    host of the inventory, so it had none: a node that rebooted said of every component
    that it was never deployed there (2026-12-23), and nothing could say an image was
    older than the checkouts."""
    out = {}
    for name in sorted({c for n in nodes for c in data.get(n, {})}):
        each = {n: data[n][name] for n in nodes if name in data.get(n, {})}
        same = set(each.values())
        out[name] = same.pop() if len(same) == 1 else each
    return out


def applied_names(roles, records):
    """The names a play that applied ROLES whole records (applied()); RECORDS:
    role_records()."""
    roles = set(roles).union(*(records["pulls"].get(r, ()) for r in roles))
    roles |= {part for part, of in records["parts"].items() if of in roles}
    return {n for n, r in records["recorded"].items() if r in roles} | {RECORD}


def applied(digests, roles, records=None):
    """Of DIGESTS ({host: {name: digest}}), what a play that applied ROLES whole records:
    {hosts: {host: {name: digest}}, managed: [names that are no component], hardware:
    {component: the hardware it needs}}, with
    component_record's own digest kept for every host, and the digest of every shared role
    those roles pull in whole (a play's own roles name no dependency). RECORDS:
    role_records(), when already worked out."""
    records = records or role_records(settings.Tree(ROOT))
    names = applied_names(roles, records)
    return {
        "hosts": {h: {n: d for n, d in row.items() if n in names} for h, row in digests.items()},
        "managed": sorted(set(records["managed"]) & names),
        "hardware": {n: kind for n, kind in records["hardware"].items() if n in names},
    }


def of_play(config_dir, hosts, images, roles):
    """applied() for the end of a play that applied ROLES on HOSTS, of which IMAGES ({image:
    [its nodes]}) are node images (plugins/action/play_sources.py)."""
    data, records = cached(config_dir, roles)
    out = {h: image_digests(data, images[h]) if h in images else data.get(h, {}) for h in hosts}
    return applied(out, roles, records)


# Fewer components than this behind by one file are no news.
WIDE = 10


def behind_by(before, after):
    """{what decides components: how many of AFTER's (a tree) it puts behind, on every host that has
    them, for one that recorded what BEFORE's says}, the most first; and how many there are."""
    was, now = Closure(before), Closure(after)
    held, moved = recorded(before), {}
    components = recorded(after)
    for name, role in components.items():
        if name in held:
            for line in set(was.code(name, held[name])[1]) ^ set(now.code(name, role)[1]):
                moved.setdefault(line.partition(" ")[0], set()).add(name)
    by_file = {}
    for what, names in moved.items():
        by_file.setdefault(what.partition(":")[0], set()).update(names)
    counts = {rel: len(names) for rel, names in by_file.items()}
    return dict(sorted(counts.items(), key=lambda c: (-c[1], c[0]))), len(components)


def main(argv):
    parser = cli.parser(__doc__)
    parser.add_argument("--config", default=os.environ.get("DEEPOPS_CONFIG_DIR", str(ROOT / "config")))
    sub = parser.add_subparsers(dest="command", required=True)
    dg = sub.add_parser("digest", help="each host's component digests, as JSON")
    dg.add_argument("--hosts", help="comma-separated (default: every inventory host)")
    wide = sub.add_parser("wide", help=f"what since REV puts {WIDE} components or more behind, a line each")
    wide.add_argument("--from", dest="rev", default="origin/main", help="REV (default: origin/main)")
    args = parser.parse_args(argv)
    if args.command == "wide":
        counts, all_of_them = behind_by(settings.Tree(ROOT, rev=args.rev), settings.Tree(ROOT))
        for what, count in counts.items():
            if count >= WIDE:
                print(
                    f"{count} of {all_of_them} components are behind on every host that has them, through {what}"
                )
        return 0
    if args.hosts:
        data, _ = cached(args.config)
        out = {h: data.get(h, {}) for h in args.hosts.split(",") if h}
    else:
        out = sources(args.config)
    json.dump(out, sys.stdout, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
