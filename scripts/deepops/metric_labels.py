#!/usr/bin/env python3
"""The label names this repository's metric writers put on their series.

Usage:
  metric_labels.py list    every writer, its label names and what was not read, as JSON

A writer is a tracked file that writes the Prometheus text format: one with a
`# HELP`/`# TYPE` line, or a Python module that imports cluster_tools' prom (key,
series). Label names are read without running anything. In Python: the keywords of
prom's key() and the labels argument of its series() (a dict display, dict(), a name
bound to one in the function or module, a local function returning one), a
`(labels, value)` row, a `("name", tuple(sorted(labels.items())))` key, and a local
wrapper's keywords when it takes **labels. Everywhere: `name{label="..."}` literals, the
name a filled-in one too (f'{NAME}{{label="..."}}'). A labels argument it cannot read, or a
label whose name a template fills in, is returned as (file, its source text), never
dropped: tests/metric-labels lists by hand what each one carries.
"""

import ast
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402
from repo_files import ROOT, tracked  # noqa: E402

# Where writers live, and what under there only reads or derives series.
PATHSPECS = (
    "roles/*/files/**",
    "roles/*/templates/**",
    "roles/*/tasks/**",
    "plugins/**",
    "scripts/deepops/**",
    "rust/tools/**",
)
NOT_WRITERS = re.compile(
    r"(^|/)(molecule|tests?)/|^roles/prometheus/(files|templates)/rules/|\.(md|json)$|_test\.go$"
    r"|/cluster_tools/prom\.py$"  # the format itself: its callers are the writers
)
HEADER = re.compile(r"# (HELP|TYPE) ")
# A parenthesised import is read to its closing parenthesis, across its lines.
PROM_IMPORT = re.compile(
    r"^\s*(from\s+\S*\bprom\s+import\s|from\s+\S+\s+import\s+(?:\([^)]*|.*)\bprom\b|import\s+\S*\bprom\b)",
    re.M,
)
# name{label="v",...}: a metric name (or the end of one filled in), a brace (doubled in a
# Python f-string), then label= and a value in double quotes (backslash-escaped in some
# sources).
SERIES = re.compile(r"(?:\b[a-zA-Z_:][a-zA-Z0-9_:]*|(?<=\}))\{\{?(?=\s*[a-zA-Z_]\w*=\\{0,3}\")")
# name{ {{- label }}="v"}: the label's own name filled in by a template.
FILLED_LABEL = re.compile(r"\b[a-zA-Z_:][a-zA-Z0-9_:]*\{\s*(\{\{-?\s*\w+\s*-?\}\})=\\{0,3}\"")
PAIR = re.compile(r"\s*([a-zA-Z_]\w*)=\\{0,3}\"(?:[^\"\\]|\\.)*?\\{0,3}\"\s*,?")
# A module's own series()/key() that passes **labels on (to another writer's).
WRAPPER = re.compile(r"^def (series|key)\(.*\*\*\w+\)", re.M)
PROM_CALLS = ("key", "series")


def writers(root=ROOT):
    """The tracked files under PATHSPECS that write the text format."""
    out = []
    for path in tracked(*PATHSPECS, root=root):
        rel = path.relative_to(root).as_posix()
        if NOT_WRITERS.search(rel):
            continue
        try:
            text = path.read_text()
        except (UnicodeDecodeError, OSError):
            continue
        if HEADER.search(text) or (
            is_python(rel, text) and (PROM_IMPORT.search(text) or WRAPPER.search(text))
        ):
            out.append(path)
    return out


def is_python(name, text):
    return name.endswith(".py") or (text.startswith("#!") and "python" in text.split("\n", 1)[0])


def literal_labels(text):
    """The label names in TEXT's name{label="..."} literals."""
    found = set()
    for m in SERIES.finditer(text):
        pos = m.end()
        while pair := PAIR.match(text, pos):
            found.add(pair.group(1))
            pos = pair.end()
    return found


def _bindings(scope):
    """{name: [values]} of the assignments in SCOPE, nested functions included; NAME["k"] = v
    counts as {"k": v}."""
    out = {}
    for node in ast.walk(scope):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    out.setdefault(target.id, []).append(node.value)
                elif (
                    isinstance(target, ast.Subscript)
                    and isinstance(target.value, ast.Name)
                    and isinstance(target.slice, ast.Constant)
                    and isinstance(target.slice.value, str)
                ):
                    out.setdefault(target.value.id, []).append(
                        ast.Dict(keys=[target.slice], values=[node.value])
                    )
    return out


def _sorted_items(node):
    """X of tuple(sorted(X.items())), else None."""
    try:
        if (
            node.func.id == "tuple"
            and node.args[0].func.id == "sorted"
            and node.args[0].args[0].func.attr == "items"
        ):
            return node.args[0].args[0].func.value
    except (AttributeError, IndexError):
        pass
    return None


class _Python(ast.NodeVisitor):
    """One Python writer's label names, and the labels arguments it cannot read."""

    def __init__(self, tree):
        self.labels, self.unresolved = set(), set()
        self.functions = {
            n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self.scopes = [_bindings(tree)]
        self.kwargs = [None]
        # Local names of prom's key and series ("prom.key" through `import prom` too).
        self.prom = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[-1] == "prom":
                self.prom.update({a.asname or a.name: a.name for a in node.names if a.name in PROM_CALLS})
        # A local wrapper that takes **labels: its keywords at a call are labels.
        self.wrappers = {}
        for name, node in self.functions.items():
            if name in PROM_CALLS and node.args.kwarg:
                named = {a.arg for a in node.args.args + node.args.kwonlyargs}
                self.wrappers[name] = named
                self.prom.pop(name, None)
            elif name in PROM_CALLS:
                self.prom.pop(name, None)  # the module's own series (a reader), not prom's
            elif "label" in name and node.args.kwarg:  # a formatter: _labels(**labels)
                self.wrappers[name] = {a.arg for a in node.args.args + node.args.kwonlyargs}

    def visit_FunctionDef(self, node):
        self.scopes.append(_bindings(node))
        self.kwargs.append(node.args.kwarg.arg if node.args.kwarg else None)
        self.generic_visit(node)
        self.kwargs.pop()
        self.scopes.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def resolve(self, node, seen=()):
        """Add the keys of dict expression NODE; what cannot be read goes to unresolved."""
        if isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values):
                if k is None:
                    self.resolve(v, seen)
                elif isinstance(k, ast.Constant) and isinstance(k.value, str):
                    self.labels.add(k.value)
                else:
                    self.unresolved.add(ast.unparse(node))
            return
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id == "dict" and not node.args:
                self.keywords(node.keywords, seen)
                return
            function = self.functions.get(node.func.id)
            if function is not None and function.name not in seen:
                returns = [r.value for r in ast.walk(function) if isinstance(r, ast.Return) and r.value]
                self.scopes.append(_bindings(function))
                for value in returns:
                    self.resolve(value, (*seen, function.name))
                self.scopes.pop()
                if returns:
                    return
        if isinstance(node, ast.Name):
            if node.id == self.kwargs[-1]:
                return  # a wrapper's own **labels: read at its call sites
            bound = [v for scope in self.scopes for v in scope.get(node.id, [])]
            if bound and node.id not in seen:
                for value in bound:
                    self.resolve(value, (*seen, node.id))
                return
        self.unresolved.add(ast.unparse(node))

    def keywords(self, keywords, seen=(), named=()):
        for k in keywords:
            if k.arg is None:
                self.resolve(k.value, seen)
            elif k.arg not in named:
                self.labels.add(k.arg)

    def visit_Call(self, node):
        func = node.func
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == "prom":
            called = func.attr if func.attr in PROM_CALLS else None
        elif isinstance(func, ast.Name):
            called = self.prom.get(func.id)
            if func.id in self.wrappers:
                self.keywords(node.keywords, named=self.wrappers[func.id])
        else:
            called = None
        if called == "key":
            self.keywords(node.keywords)
        elif called == "series" and len(node.args) >= 2:
            self.resolve(node.args[1])
        self.generic_visit(node)

    def visit_Tuple(self, node):
        if len(node.elts) == 2:
            first, second = node.elts
            if isinstance(first, ast.Dict) and first.keys:  # a (labels, value) row
                self.resolve(first)
            elif isinstance(first, ast.Constant) and isinstance(first.value, str) and _sorted_items(second):
                self.resolve(_sorted_items(second))  # a ("name", labels) series key
        self.generic_visit(node)


def labels_of(name, text):
    """(label names, unresolved labels arguments) of the writer NAME with TEXT."""
    found = literal_labels(text)
    if not is_python(name, text):
        return found, set(FILLED_LABEL.findall(text))
    tree = ast.parse(text)
    visitor = _Python(tree)
    visitor.visit(tree)
    return found | visitor.labels, visitor.unresolved


def scan(root=ROOT):
    """{relative path: (label names, unresolved labels arguments)} of every writer."""
    out = {}
    for path in writers(root):
        rel = path.relative_to(root).as_posix()
        out[rel] = labels_of(rel, path.read_text())
    return out


def main(argv):
    parser = cli.parser(__doc__)
    parser.add_argument("command", choices=["list"])
    parser.parse_args(argv)
    listing = {k: {"labels": sorted(v[0]), "unresolved": sorted(v[1])} for k, v in scan().items()}
    print(json.dumps(listing, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
