"""What a run under one tag must reach of a role, worked out from what its tasks read.

A run under a tag (--tags people) skips every task without it, the ones that looked up
what a tagged task reads among them: that task then fails, or takes an undefined register
for "nothing there". Read here from the tasks themselves:

    Role(role).wanted(names)  the tasks reading NAMES (a setting, or one derived from it,
                              through the role's own values and templates), the ones making
                              what those read, the ones acting on what those registered,
                              and the includes on the way: {index in .tasks: why}
    Role(role).included(file) FILE and what it includes of the role, to any depth
    Role(role).unmade(tag)    the tasks carrying TAG that read what only tasks without it
                              make: [(file, task name, variable, its maker)]
"""

import functools
import re

from repo_scan import ROOT, references  # first: it puts scripts/deepops on the path

import yaml_load  # noqa: E402

TASK_FILES = ("ansible.builtin.include_tasks", "ansible.builtin.import_tasks")
INCLUDE_ROLE = "ansible.builtin.include_role"
BLOCKS = ("block", "rescue", "always")
PEOPLE = "people"  # the tag of what a roster change applies (playbooks/roster.yml)
# The registers of a lookup: making them is no act on a host.
LOOKUPS = {"getent_passwd", "getent_group", "getent_shadow"}


def carries(task, tag):
    tags = task.get("tags") or []
    return tag in ([tags] if isinstance(tags, str) else tags)


class Role:
    def __init__(self, role, skip=()):
        self.role, self.values, self.tasks, self._files = role, {}, [], {}
        base = ROOT / "roles" / role
        for part in ("defaults", "vars"):
            path = base / part / "main.yml"
            self.values.update(yaml_load.load(path.read_text()) or {} if path.is_file() else {})
        for path in sorted((base / "tasks").glob("*.yml")):
            if path.name not in skip:
                self._walk(path.name, yaml_load.load(path.read_text()) or [], ())

    def _walk(self, file, items, parents):
        for task in items:
            nested = [k for k in BLOCKS if k in task]
            if not nested:
                self.tasks.append((file, task, parents))
            for key in nested:
                self._walk(file, task[key] or [], (*parents, task))

    def _template(self, task):
        """The text of the role's template TASK writes, "" for none or one no one can tell."""
        args = task.get("ansible.builtin.template")
        name = args.get("src") if isinstance(args, dict) else None
        alone = re.fullmatch(r"\{\{ *(\w+) *\}\}", name or "")
        name = self.values.get(alone[1]) if alone else name
        if not isinstance(name, str) or "{{" in name:
            return ""
        path = ROOT / "roles" / self.role / "templates" / name.removeprefix("templates/")
        return path.read_text() if path.is_file() else ""

    def reads(self, index):
        """The names the task at INDEX reads, through the role's own values to any depth."""
        _, task, parents = self.tasks[index]
        todo = references({k: v for k, v in task.items() if k not in ("name", "tags")})
        todo |= references(self._template(task))
        values = dict(self.values)
        for parent in parents:
            todo |= references({k: v for k, v in parent.items() if k in ("when", "become")})
            values.update(parent.get("vars") or {})  # read where a task names one
        seen = set()
        while todo:
            name = todo.pop()
            seen.add(name)
            todo |= references(values.get(name)) - seen
        return seen

    @staticmethod
    def makes(task):
        """The variables TASK leaves to the tasks after it."""
        out = {task["register"]} if task.get("register") else set()
        facts = task.get("ansible.builtin.set_fact")
        out |= set(facts) - {"cacheable"} if isinstance(facts, dict) else set()
        args = task.get("ansible.builtin.getent")
        if isinstance(args, dict) and not task.get("register"):
            database, loop = args["database"], task.get("loop")
            each = loop if "{{" in database and isinstance(loop, list) else [database]
            out |= {f"getent_{d}" for d in each}
        return out

    def _included(self, file, task):
        """The files of this role TASK includes ("{{ state }}.yml": any it can name)."""
        name = next((task[k] for k in TASK_FILES if k in task), None)
        name = name.get("file") if isinstance(name, dict) else name
        if not name:
            return set()
        pattern = re.compile(".*".join(map(re.escape, re.split(r"\{\{.*?\}\}", name))))
        found = {f for f, _, _ in self.tasks if pattern.fullmatch(f)}
        return found - {file} if "{{" in name else found

    def included(self, file):
        """FILE and the files of this role it includes, to any depth."""
        found, todo = set(), {file}
        while todo:
            found |= todo
            todo = set().union(*(self._included(f, t) for f, t, _ in self.tasks if f in todo)) - found
        return found

    def wanted(self, names):
        reads = [self.reads(i) for i in range(len(self.tasks))]
        why = {i: "reads " + ", ".join(sorted(r & names)) for i, r in enumerate(reads) if r & names}
        acts, size = set(why), None
        while size != len(why):
            size = len(why)
            need = set().union(*(reads[i] for i in why))
            gave = set().union(*(self.makes(self.tasks[i][1]) for i in acts)) - LOOKUPS
            files = {self.tasks[i][0] for i in why}
            for i, (file, task, _) in enumerate(self.tasks):
                if i in why:
                    continue
                args = task.get(INCLUDE_ROLE)
                if self.makes(task) & need:
                    why[i] = "makes " + ", ".join(sorted(self.makes(task) & need))
                elif reads[i] & gave:
                    why[i] = "acts on " + ", ".join(sorted(reads[i] & gave))
                    acts.add(i)
                elif self._included(file, task) & files:
                    why[i] = "includes " + ", ".join(sorted(self._included(file, task) & files))
                elif isinstance(args, dict) and args.get("name") not in (None, self.role):
                    part = f"{args['name']}/{args.get('tasks_from', 'main')}"
                    if part in reaching(frozenset(names)):
                        why[i] = f"runs {part}"
        return why

    def _applied(self, tag):
        """The files each include of which gives its tasks TAG (apply), and those they include."""
        files, size = set(), None
        while size != len(files):
            size = len(files)
            for file, task, _ in self.tasks:
                args = next((task[k] for k in TASK_FILES if k in task), None)
                given = isinstance(args, dict) and carries(args.get("apply") or {}, tag)
                if given or file in files:
                    files |= self._included(file, task)
        return files | {f"{p}.yml" for p in PARTS.get(self.role, ()) if tag == PEOPLE}

    def tagged(self, index, tag):
        if tag not in self._files:
            self._files[tag] = self._applied(tag)
        file, task, parents = self.tasks[index]
        return file in self._files[tag] or any(carries(t, tag) for t in (task, *parents))

    def unmade(self, tag):
        makers = {}
        for i, (_, task, _) in enumerate(self.tasks):
            for name in self.makes(task):
                makers.setdefault(name, []).append(i)
        return [
            (self.tasks[i][0], self.tasks[i][1].get("name"), name, self.tasks[makers[name][0]][1].get("name"))
            for i in range(len(self.tasks))
            if self.tagged(i, tag)
            for name in sorted(self.reads(i) & set(makers))
            if not any(self.tagged(m, tag) for m in makers[name])
        ]


# The parts of a role that others run for each person, every include of them giving the tag.
PARTS = {"people": ("person_dirs",)}


@functools.cache
def reaching(names):
    """The parts of PARTS ("role/tasks_from") that read NAMES."""
    out = set()
    for role, parts in PARTS.items():
        it = Role(role)
        found = {it.tasks[i][0] for i in range(len(it.tasks)) if it.reads(i) & names}
        out |= {f"{role}/{p}" for p in parts if f"{p}.yml" in found}
    return out
