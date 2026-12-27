"""What a file of the repository says to a host, for the digests of what is deployed
(component_source.py): a comment, a blank line, a page of documentation or a function
nobody there calls changes no host, and once put a hundred components of every host behind
(2026-12-28: a new kind of rule in one filter, whose file 102 components name for another).

    said(rel, text, names)   -> a text that is the same where REL says the same
    python(text).reach(names) -> what of a Python file is reached, and what it imports

What says the same is worked out by the parser of whoever reads the file, never by a rule
of ours about lines:
  - YAML of tasks, handlers, defaults, vars, meta and playbooks: the parsed document, in its
    order (a mapping of settings may be looped over). Of tasks, their names and those that
    only speak (assert, fail, debug, warn: they stop a deploy or let it go on) are left out;
  - a template: Jinja's own syntax tree, every character it writes and none of its comments;
  - Python that is gone once it ran, a module on a host and all of the controller's: its syntax
    tree without its documentation, and of a file of functions only those that are named,
    with what they call, to any depth.
Anything that is put on a host as a file is its text, comments too, as is what no parser takes.

A syntax tree is written down in a form of our own (form()), never the parser's: ast.dump's changes
with Python and jinja2's with its release, and two machines that read one checkout would disagree
about a host, or a new interpreter put every component behind.
"""

from __future__ import annotations

import ast
import functools
import hashlib
import re
import sys
from pathlib import Path, PurePosixPath
from typing import NamedTuple

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import yaml_load  # noqa: E402

ALL = None  # every name of a Python file
YAML_PARTS = ("tasks", "handlers", "defaults", "vars", "meta")
YAML_SUFFIXES = (".yml", ".yaml")
SPEAKS = {"assert", "fail", "debug", "warn"}
BLOCKS = ("block", "rescue", "always")
PLAY_TASKS = ("pre_tasks", "tasks", "post_tasks")
DOCUMENTATION = {"DOCUMENTATION", "EXAMPLES", "RETURN"}
# A name worked out at run time: whatever the file has may be meant.
DYNAMIC = re.compile(r"\b(?:globals|eval|exec|vars|locals)\(|\bsys\.modules\b|\bimport_module\(")


def part(rel):
    """(the first directory of REL, the role's part or the plugins' kind)."""
    parts = PurePosixPath(rel).parts
    if parts[0] == "roles":
        return parts[0], parts[2] if len(parts) > 3 else ""
    return parts[0], parts[1] if len(parts) > 2 else ""


def passes(rel):
    """Whether REL is Python that is gone once it ran: a module, or the controller's own."""
    top, kind = part(rel)
    return rel.endswith(".py") and (
        top == "plugins" or (top == "roles" and kind == "library") or (top, kind) == ("scripts", "deepops")
    )


def said(rel, text, names=ALL, document=None):
    """TEXT of the file REL as whoever reads it takes it. NAMES: of Python that passes, the
    functions reached. DOCUMENT: TEXT's YAML where the caller has it."""
    top, kind = part(rel)
    if top == "roles" and not kind and rel.endswith(".md"):
        return ""
    if rel.endswith(YAML_SUFFIXES) and (top == "playbooks" or kind in YAML_PARTS):
        return _yaml(text, "playbook" if top == "playbooks" else kind, document)
    if kind == "templates":
        return _template(text)
    if passes(rel):
        return python(text).reach(names).text
    return text


def form(node):
    """A syntax tree of ast or jinja2 as text: each node's kind and its fields that say something,
    in the order of their names. A field one version has and leaves empty is as one another lacks."""
    if isinstance(node, ast.AST):
        fields = ast.iter_fields(node)
    elif hasattr(node, "iter_fields"):  # jinja2.nodes.Node
        fields = node.iter_fields()
    elif isinstance(node, (list, tuple)):
        return "[" + ",".join(map(form, node)) + "]"
    else:
        return repr(node)
    said = sorted(
        (name, value) for name, value in fields if name not in SILENT and value not in (None, [], ())
    )
    return f"{type(node).__name__}({','.join(f'{name}={form(value)}' for name, value in said)})"


# What a node says besides itself: how a name is used stands in its place, a string's prefix nowhere.
SILENT = {"ctx", "kind", "type_comment", "type_ignores"}


# --- YAML


def _yaml(text, kind, document):
    if document is None:
        try:
            document = yaml_load.load(text)
        except yaml.YAMLError:
            return text  # a tag of Ansible's own (!vault), or none at all
    if kind in ("tasks", "playbook") and isinstance(document, list):
        document = [_play(p) for p in document] if kind == "playbook" else _tasks(document)
    if kind == "meta" and isinstance(document, dict):
        document = {k: v for k, v in document.items() if k != "galaxy_info"}
    return repr(document)


def _play(play):
    if not isinstance(play, dict):
        return play
    said = {k: _tasks(v) if k in PLAY_TASKS and isinstance(v, list) else v for k, v in play.items()}
    said.pop("name", None)
    return said


def _tasks(items, rescued=False):
    """ITEMS without what changes no host: their names, and the tasks that only speak; one of
    these counts where its failure is acted on (RESCUED), or its result read."""
    out = []
    for task in items:
        if not isinstance(task, dict):
            out.append(task)
            continue
        speaks = any(k.rpartition(".")[2] in SPEAKS for k in task if isinstance(k, str))
        if speaks and not rescued and not {"register", "notify"} & set(task):
            continue
        saved = rescued or bool(task.get("rescue"))
        out.append({
            k: _tasks(v, saved) if k in BLOCKS and isinstance(v, list) else v
            for k, v in task.items() if k != "name"
        })  # fmt: skip
    return out


# --- templates


@functools.cache
def _jinja():
    import jinja2

    # As Ansible reads a template (ansible.builtin.template: trim_blocks true).
    return jinja2.Environment(
        trim_blocks=True, keep_trailing_newline=True, extensions=["jinja2.ext.do", "jinja2.ext.loopcontrols"]
    )


@functools.cache
def _template(text):
    if text.startswith("#jinja2:"):  # settings of its own for the parser
        return text
    import jinja2

    try:
        return form(_jinja().parse(text))
    except jinja2.TemplateError:
        return text


# --- Python


class Reached:
    """TEXT: what of a file is reached. IMPORTS: {module: the names taken of it, or ALL}, the
    last part of a dotted one. FILES: the names of files beside it that it loads by name."""

    def __init__(self, text, imports, files):
        self.text, self.imports, self.files = text, imports, files


@functools.cache
def python(text):
    return Python(text)


class Python:
    def __init__(self, source):
        self.source = source
        try:
            self.module = ast.parse(source)
        except SyntaxError:
            self.module = None
            return
        if "__doc__" not in source:
            self._undocument()
        self.named, self.loose = {}, []  # {name: the statements that make it}; the others, always run
        for node in self.module.body:
            names = self._makes(node)
            for name in names:
                self.named.setdefault(name, []).append(node)
            if not names:
                self.loose.append(node)
        self._reached, self._read = {}, {}

    def _undocument(self):
        for node in ast.walk(self.module):
            if (
                isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                and node.body
            ):
                first = node.body[0]
                if (
                    isinstance(first, ast.Expr)
                    and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)
                ):
                    node.body = node.body[1:] or [ast.Pass()]
        self.module.body = [n for n in self.module.body if not set(self._makes(n)) & DOCUMENTATION]

    @staticmethod
    def _makes(node):
        """The names the top-level statement NODE makes, none where it does more than that."""
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return [node.name]
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            return [(a.asname or a.name).partition(".")[0] for a in node.names if a.name != "*"]
        targets = (
            node.targets
            if isinstance(node, ast.Assign)
            else [node.target]
            if isinstance(node, ast.AnnAssign)
            else []
        )
        names = [n for t in targets for n in (t.elts if isinstance(t, (ast.Tuple, ast.List)) else [t])]
        return [n.id for n in names] if names and all(isinstance(n, ast.Name) for n in names) else []

    @functools.cached_property
    def table(self):
        """{filter name: what its table (filters()) gives for it}."""
        out = {}
        for node in ast.walk(self.module) if self.module else ():
            if isinstance(node, ast.FunctionDef) and node.name == "filters":
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Dict):
                        out.update({
                            k.value: v for k, v in zip(sub.keys, sub.values)
                            if isinstance(k, ast.Constant) and isinstance(k.value, str)
                        })  # fmt: skip
        return out

    def filters(self, names):
        """The names of this file that its filters NAMES stand on, or ALL where its table of
        them does not say so plainly."""
        found = set()
        for name in names:
            value = self.table.get(name)
            if value is None or any(isinstance(n, ast.Name) and n.id == "self" for n in ast.walk(value)):
                return ALL
            found |= {n.id for n in ast.walk(value) if isinstance(n, ast.Name)}
        return frozenset(found)

    def reach(self, names=ALL):
        """What of the file NAMES (its functions, classes and values; ALL) stand on."""
        if self.module is None:
            return Reached(self.source, {}, set(re.findall(r"['\"]([\w-]+\.py)['\"]", self.source)))
        if names is not ALL and (DYNAMIC.search(self.source) or not set(names) <= set(self.named)):
            names = ALL
        if names not in self._reached:
            self._reached[names] = self._reach(names)
        return self._reached[names]

    def _reach(self, names):
        todo = list(self.module.body) if names is ALL else [n for name in names for n in self.named[name]]
        todo += self.loose
        kept = {}
        while todo:
            node = todo.pop()
            if id(node) not in kept:
                kept[id(node)] = node
                for name in self._facts(node).names:
                    todo += self.named.get(name, ())
        imports, files, texts = {}, set(), []
        for node in self.module.body:
            if id(node) in kept:
                facts = self._facts(node)
                texts.append(facts.text)
                files |= facts.files
                for module, taken in facts.imports:
                    had = imports.get(module, frozenset())
                    imports[module] = ALL if ALL in (taken, had) else had | taken
        return Reached("\n".join(texts), imports, files)

    def _facts(self, node):
        """What the top-level statement NODE says, names, imports and loads, read once."""
        if id(node) not in self._read:
            names, imports, files = set(), [], set()
            for sub in ast.walk(node):
                if isinstance(sub, ast.Name):
                    names.add(sub.id)
                elif isinstance(sub, ast.Import):
                    imports += [(a.name.rpartition(".")[2], ALL) for a in sub.names]
                elif isinstance(sub, ast.ImportFrom):
                    every = any(a.name == "*" for a in sub.names)
                    # from ansible.module_utils import x, y: modules, each whole
                    if sub.module in ("ansible.module_utils", None):
                        imports += [(a.name, ALL) for a in sub.names]
                    elif sub.module:
                        taken = ALL if every else frozenset(a.name for a in sub.names)
                        imports.append((sub.module.rpartition(".")[2], taken))
                elif isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                    files.update(re.findall(r"(?:^|/)([\w-]+\.py)$", sub.value))
            self._read[id(node)] = Facts(form(node), names, imports, files)
        return self._read[id(node)]


class Facts(NamedTuple):
    text: str
    names: set
    imports: list  # [(module, the names taken or ALL)]
    files: set


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()
