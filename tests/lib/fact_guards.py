"""A fact set under a condition, read where that condition does not hold.

A skipped set_fact leaves its name undefined, while a skipped task's register holds the
skipped result. So a task that reads a fact an earlier task set only under a condition
fails ("'x' is undefined") wherever the condition was false, unless the reading task
stands under the same condition; where the name was set by an earlier include of the
same file, it reads that run's stale value instead. Lint never evaluates a condition,
and a test that runs only the case where the condition held never sees it: tasks_from:
absent read a fact set only when something was left to remove, and failed on every host
where nothing was.

    python3 tests/lib/fact_guards.py [FILE...]   one line per finding (none: exit 0)

Each tracked task file, handler file and playbook (repo_scan.ansible_files) is an entry
point, walked as Ansible runs it: in order, under every enclosing block's and play's
when. What it follows:
  - set_fact names, each with the conditions it was set under: every when around and on
    it (an `and` split into its parts), a loop on it (an empty loop sets nothing), a
    rescue section, and the body of a block, which a failure leaves early (read after a
    block with a rescue, or in its own always section);
  - a register inside a dynamic include (include_tasks, include_role): a skipped include
    loads none of its tasks, so that register is set only under the include's
    conditions. Anywhere else a register is always set, and a fail or assert on the
    name being undefined (fail when x is not defined) sets it too, for what follows;
  - include_tasks, import_tasks, include_role, import_role and a play's roles, when the
    file or role is a literal name in this repository: walked in place, under the
    include's conditions;
  - reads: every template and condition of a task (module arguments, when, loop, vars,
    changed_when, failed_when, until, environment...), a block's when and vars, and the
    role template a template task renders.
A read is safe when one earlier setting holds there: each of its conditions is in force
at the read (an earlier when, or an earlier part of the same when, since Ansible stops at
the first false one; one part of an `or`; an `{% if %}` or inline `if` around the read in
the same template) or is the same loop, rescue or block body. Two settings under a
condition and its negation together hold everywhere. A read is also safe where the name
is guarded (x is defined, x | default(...)), and for a name that a role default, a role
var, an enclosing vars, a loop_var or the example inventory defines.

What it cannot see: names read or set through strings (vars['x'], lookup('vars', ...),
hostvars[...]), templated include paths and role names, collections' roles, role
dependencies (meta), handlers' timing, facts across plays of other hosts or across
playbooks, delegate_facts, include_vars and vars_files, an inline if whose branch does
not hold the read, and conditions that are equivalent but written differently.
"""

import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import yaml_load  # noqa: E402
from repo_scan import NESTED, ansible_files, canonical, module, tracked  # noqa: E402

# A task's keys that are no template of its own: names are only shown, and a block's
# sections are its tasks' business.
NOT_READ = {"name", "tags", "notify", "listen", "register", "block", "rescue", "always"}
LOOPS = {
    "loop", "with_items", "with_dict", "with_fileglob", "with_list", "with_together", "with_subelements",
    "with_nested", "with_first_found", "with_sequence", "with_indexed_items", "with_flattened",
}  # fmt: skip
CONDITION_KEYS = {"when", "that", "failed_when", "changed_when", "until"}
OWN_RESULT_KEYS = {"changed_when", "failed_when", "until"}
DYNAMIC = {"include_tasks", "include_role"}

_STRING = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"")
_IDENT = re.compile(r"(?<![\w.])[A-Za-z_]\w*")
_ATTRS = r"(?:\.\w+|\[[^\]]*\])*"
_FALSY = r"(?:\[\]|''|\"\"|\{\}|false|False|none|None|0)?"


class _Mapping(dict):
    line = 0


class _Loader(yaml_load.Loader):
    """The repository's YAML loader, each mapping knowing its line."""

    def construct_line_mapping(self, node):
        mapping = _Mapping(self.construct_mapping(node))
        mapping.line = node.start_mark.line + 1
        return mapping


_Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _Loader.construct_line_mapping)


def load(path):
    try:
        return yaml.load(Path(path).read_text(encoding="utf-8"), Loader=_Loader)  # noqa: S506 - a safe loader
    except (yaml.YAMLError, OSError, UnicodeDecodeError):
        return None


def _split(text, op):
    """TEXT's parts around each ` op ` outside quotes and brackets."""
    parts, depth, quote, start, i = [], 0, None, 0, 0
    word = f" {op} "
    while i < len(text):
        c = text[i]
        if quote:
            if c == "\\":
                i += 1
            elif c == quote:
                quote = None
        elif c in "'\"":
            quote = c
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif depth == 0 and text.startswith(word, i):
            parts.append(text[start:i])
            start = i + len(word)
            i = start
            continue
        i += 1
    parts.append(text[start:])
    return [p.strip() for p in parts]


def _unwrap(text):
    """TEXT without parentheses around the whole of it."""
    while text.startswith("(") and text.endswith(")"):
        depth = 0
        for i, c in enumerate(text):
            depth += c == "("
            depth -= c == ")"
            if depth == 0 and i < len(text) - 1:
                return text
        text = text[1:-1].strip()
    return text


def canon(text):
    """One spelling of a condition: whitespace and outer parentheses gone, `| bool` and
    `| length > 0` dropped, `| length == 0` as `not`."""
    text = _unwrap(" ".join(str(text).split()))
    text = re.sub(r"\s*\|\s*bool$", "", text)
    m = re.fullmatch(r"not\s+(.*)", text)
    if m and len(_split(text, "and")) == 1 and len(_split(text, "or")) == 1:
        return "not " + canon(m.group(1))
    m = re.fullmatch(r"(.*?)\s*\|\s*length\s*(>\s*0|==\s*0)", text)
    if m and len(_split(text, "and")) == 1 and len(_split(text, "or")) == 1:
        return canon(m.group(1)) if m.group(2).startswith(">") else "not " + canon(m.group(1))
    return text


def negation(text):
    if text.startswith("not "):
        return canon(text[4:])
    for a, b in ((" == ", " != "), (" != ", " == "), (" is not ", " is "), (" is ", " is not ")):
        if a in text and len(text.split(a)) == 2:
            return canon(text.replace(a, b))
    return "not " + text


def conjuncts(text):
    return [canon(p) for p in _split(canon(text), "and")]


def _inline_conditions(expression):
    """The conditions of inline ifs (x if c else y) in EXPRESSION."""
    found = []
    for m in re.finditer(r"\bif\s+(.+?)\s+else\b", expression, re.S):
        found += conjuncts(m.group(1))
    return found


def _strings(value, key=None):
    """(text, is a bare condition) of every string in VALUE."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _strings(v, k)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item, key)
    elif isinstance(value, str):
        yield value, key in CONDITION_KEYS


def tags(text):
    """(kind, expression, offset) of each {{ }} ("{{") and {% %} ("{%") tag in TEXT: a
    quoted }} inside one (a template within a string, which Ansible renders too) does
    not end it."""
    i = 0
    while True:
        m = re.compile(r"\{\{|\{%|\{#").search(text, i)
        if not m:
            return
        close = {"{{": "}}", "{%": "%}", "{#": "#}"}[m.group()]
        j, quote = m.end(), None
        while j < len(text):
            c = text[j]
            if quote:
                if c == "\\":
                    j += 1
                elif c == quote:
                    quote = None
            elif c in "'\"" and m.group() != "{#":
                quote = c
            elif text.startswith(close, j):
                break
            j += 1
        if m.group() != "{#":
            yield m.group(), text[m.end() : j].strip("-").strip(), m.start()
        i = j + 2


def reads(text, bare=False):
    """(name, expression, conditions around it) of every name TEXT reads: in its {{ }} and
    {% %} tags (and the whole of it when BARE, a condition), with the {% if %} blocks and
    inline ifs that enclose each."""
    found = []

    def add(expression, around):
        around = around + _inline_conditions(expression)
        for name in set(_IDENT.findall(_STRING.sub("''", expression))):
            found.append((name, expression, around))

    if bare:
        add(text, [])
    stack = []
    for kind, statement, _ in tags(text):
        if kind == "{{":
            add(statement, [c for frame in stack for c in frame])
            continue
        if not statement:
            continue
        keyword = statement.split()[0]
        if keyword == "if":
            add(statement[2:], [c for frame in stack for c in frame])
            stack.append(conjuncts(statement[2:]))
        elif keyword == "elif":
            if stack:
                stack[-1] = []
            add(statement[4:], [c for frame in stack for c in frame])
            if stack:
                stack[-1] = conjuncts(statement[4:])
        elif keyword == "else":
            if stack:
                stack[-1] = []
        elif keyword in ("endif", "endfor", "endmacro", "endcall", "endfilter", "endset", "endwith"):
            if stack:
                stack.pop()
        else:
            add(statement, [c for frame in stack for c in frame])
            if keyword in ("for", "macro", "call", "filter", "with") or (
                keyword == "set" and "=" not in statement
            ):
                stack.append([])
    return found


def _guarded(name, expression):
    """Every read of NAME in EXPRESSION is guarded in place."""
    if re.search(rf"(?<![\w.]){name}{_ATTRS}\s+is\s+(not\s+)?(un)?defined\b", expression):
        return True
    bare = _STRING.sub("''", expression)
    for m in re.finditer(rf"(?<![\w.]){name}\b", bare):
        if not re.match(rf"{_ATTRS}\s*\|\s*(default|d)\b", bare[m.end() :]):
            return False
    return True


def _defines(condition, name):
    """CONDITION (canonical) holds only where NAME is defined."""
    return bool(
        re.fullmatch(
            rf"{name}{_ATTRS} is defined|{name}{_ATTRS} is not undefined|not {name}{_ATTRS} is undefined",
            condition,
        )  # fmt: skip
        or re.fullmatch(rf"{name}\s*\|\s*(default|d)\({_FALSY}\)", condition)
    )


def _undefined_check(condition):
    """The name CONDITION (canonical) holds for only when it is undefined, or None."""
    m = re.fullmatch(r"([A-Za-z_]\w*) is (not defined|undefined)|not ([A-Za-z_]\w*) is defined", condition)
    return (m.group(1) or m.group(3)) if m else None


class Walk:
    """One entry point walked: its settings and reads in the order Ansible meets them."""

    def __init__(self, roles, entry_role=None):
        self.roles = dict(roles)  # name: its directory
        if entry_role:
            self.roles.setdefault(*entry_role)
        self.events = []
        self.ids = 0

    def new_id(self):
        self.ids += 1
        return self.ids

    def file(self, path, chain, role, scope, stack):
        data = load(path)
        if not isinstance(data, list):
            return
        where = _where(path)
        stack = stack | {path}
        for item in data:
            if not isinstance(item, dict):
                continue
            if "hosts" in item:
                self.play(item, where, scope, stack)
            elif "import_playbook" not in item:
                self.task(item, chain, where, role, scope, stack)

    def play(self, play, where, scope, stack):
        scope = (
            scope
            | _keys(play.get("vars"))
            | {p.get("name") for p in play.get("vars_prompt") or [] if isinstance(p, dict)}
        )
        roles = []
        for entry in play.get("roles") or []:
            name = entry if isinstance(entry, str) else (entry.get("role") or entry.get("name"))
            if isinstance(name, str):
                roles.append((name, entry if isinstance(entry, dict) else {}))
                scope = scope | role_names(self.roles.get(name))
        for task in play.get("pre_tasks") or []:
            self.task(task, [], where, None, scope, stack)
        for name, entry in roles:
            path = self.role_file(name, "main")
            if path is not None and path not in stack:
                when = [("when", c) for item in _whens(entry) for c in conjuncts(item)]
                self.file(
                    path, when, name, scope | role_names(self.roles[name]) | _keys(entry.get("vars")), stack
                )
        for key in ("tasks", "post_tasks"):
            for task in play.get(key) or []:
                self.task(task, [], where, None, scope, stack)

    def task(self, task, chain, where, role, scope, stack):
        if not isinstance(task, dict):
            return
        here = (where, getattr(task, "line", 0))
        loop_control = task.get("loop_control") if isinstance(task.get("loop_control"), dict) else {}
        scope = scope | _keys(task.get("vars")) | {loop_control.get("loop_var", "item")}
        name, args = module(task)
        name = canonical(name)
        # Each part of each when reads under the parts before it.
        full = list(chain)
        for item in _whens(task):
            for part in _split(canon(item), "and"):
                for var, expression, around in reads(part, bare=True):
                    self.read(var, expression, full, around, here, scope, role)
                full.append(("when", canon(part)))
        # changed_when, failed_when and until read the task's own result and facts.
        own = {task.get("register")} | (set(args) if name == "set_fact" else set())
        for key, value in task.items():
            if key in NOT_READ or key == "when":
                continue
            for text, bare in _strings(value, key):
                for var, expression, around in reads(text, bare):
                    if not (var in own and key in OWN_RESULT_KEYS):
                        self.read(var, expression, full, around, here, scope, role)
        if (
            name == "template"
            and role in self.roles
            and isinstance(args.get("src"), str)
            and "{{" not in args["src"]
        ):
            for path in (self.roles[role] / "templates" / args["src"], self.roles[role] / args["src"]):
                if path.is_file():
                    text = path.read_text(errors="replace")
                    for var, expression, around in reads(text):
                        self.read(var, expression, full, around, (_where(path), 0), scope, role, at=here)
                    break
        loop = [("loop", self.new_id())] if any(k in task for k in LOOPS) else []
        if name == "set_fact":
            for var in args:
                if var != "cacheable":
                    self.events.append(("set", var, full + loop, here))
        if isinstance(task.get("register"), str):
            dynamic = [c for c in chain if c[0] == "dynamic"]
            self.events.append(("set", task["register"], dynamic[-1][1] if dynamic else [], here))
        self.undefined_stop(task, name, args, chain, here)
        if any(k in task for k in NESTED):
            block, rescue = self.new_id(), bool(task.get("rescue"))
            inside = full + [("in", block)]
            for key, mark in (
                ("block", ("body", block, rescue)),
                ("rescue", ("rescue", block)),
                ("always", ("always", block)),
            ):
                for child in task.get(key) or []:
                    self.task(child, inside + [mark], where, role, scope, stack)
            return
        inner = full + loop
        if name in DYNAMIC:
            inner = inner + [("dynamic", list(inner))]
        if name in ("include_tasks", "import_tasks"):
            path = self.tasks_file(args.get("file") or args.get("_raw_params"), where, role)
            if path is not None and path not in stack:
                self.file(path, inner, role, scope, stack)
        elif name in ("include_role", "import_role"):
            other = args.get("name")
            path = self.role_file(other, args.get("tasks_from", "main"))
            if path is not None and path not in stack:
                self.file(path, inner, other, scope | role_names(self.roles[other]), stack)

    def undefined_stop(self, task, name, args, chain, here):
        """A fail, or end_host, when a name is undefined, or an assert that it is defined:
        past it, the name is defined."""
        whens = [c for item in _whens(task) for c in conjuncts(item)]
        names = set()
        if (
            name in ("fail", "meta")
            and len(whens) == 1
            and (name == "fail" or args.get("_raw_params") == "end_host")
        ):
            names.add(_undefined_check(whens[0]))
        elif name == "assert" and not whens:
            that = args.get("that")
            for item in that if isinstance(that, list) else [that]:
                for part in conjuncts(item) if isinstance(item, str) else []:
                    names |= {v for v in re.findall(r"^([A-Za-z_]\w*) is defined$", part)}
        for var in names - {None}:
            self.events.append(("set", var, list(chain), here))

    def read(self, var, expression, chain, around, here, scope, role, at=None):
        if var in scope or _guarded(var, expression):
            return
        defaults = role_names(self.roles.get(role))
        self.events.append(("read", var, list(chain), set(around), here, defaults, at))

    def tasks_file(self, target, where, role):
        if not isinstance(target, str) or "{{" in target:
            return None
        bases = ([self.roles[role] / "tasks"] if role in self.roles else []) + [(ROOT / where).parent]
        for base in bases:
            path = (base / target).resolve()
            if path.is_file():
                return path
        return None

    def role_file(self, role, tasks_from):
        if (
            not isinstance(role, str)
            or role not in self.roles
            or not isinstance(tasks_from, str)
            or "{{" in tasks_from
        ):
            return None
        for suffix in ("", ".yml", ".yaml"):
            path = self.roles[role] / "tasks" / f"{tasks_from}{suffix}"
            if path.is_file():
                return path.resolve()
        return None


def _where(path):
    try:
        return Path(path).resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def _keys(value):
    return set(value) if isinstance(value, dict) else set()


def _whens(node):
    when = node.get("when", [])
    return [str(c) for c in (when if isinstance(when, list) else [when])]


_ROLE_NAMES = {}


def role_names(directory):
    """The names the defaults and vars of the role in DIRECTORY define."""
    if directory is None:
        return set()
    if directory not in _ROLE_NAMES:
        try:
            rel = directory.relative_to(ROOT).as_posix()
            paths = tracked(f"{rel}/defaults/*.y*ml", f"{rel}/vars/*.y*ml")
        except ValueError:  # a role outside the repository (a test's)
            paths = sorted(directory.glob("defaults/*.y*ml")) + sorted(directory.glob("vars/*.y*ml"))
        names = set()
        for path in paths:
            names |= _keys(load(path))
        _ROLE_NAMES[directory] = names
    return _ROLE_NAMES[directory]


def inventory_names():
    names = set()
    for path in tracked("config.example/group_vars/*.y*ml", "config.example/group_vars/**/*.y*ml",
                        "config.example/host_vars/**/*.y*ml"):  # fmt: skip
        names |= _keys(load(path))
    return names


def _holds_text(condition, present):
    if condition in present:
        return True
    either = _split(condition, "or")
    if len(either) > 1:
        return any(_holds_text(canon(p), present) for p in either)
    both = _split(condition, "and")
    return len(both) > 1 and all(_holds_text(canon(p), present) for p in both)


def _holds(condition, chain, present):
    kind = condition[0]
    if kind == "when":
        return _holds_text(condition[1], present)
    if kind in ("loop", "rescue"):
        return condition in chain
    if kind == "body":
        _, block, rescue = condition
        return condition in chain or (("in", block) not in chain and not rescue)
    return True  # in, always, dynamic: places, not conditions


def _settings(chains):
    """The settings' conditions, and those of each two settings under a condition and its
    negation (all else alike) as one setting under the rest."""
    out = list(chains)
    for i, a in enumerate(chains):
        for b in chains[i + 1 :]:
            if len(a) != len(b):
                continue
            diff = [(x, y) for x, y in zip(a, b) if x != y]
            if (
                len(diff) == 1
                and diff[0][0][0] == diff[0][1][0] == "when"
                and negation(diff[0][0][1]) == diff[0][1][1]
            ):
                out.append([c for c in a if c != diff[0][0]])
    return out


def findings_of(walk, inventory):
    """(read, name, settings) of each read no earlier setting holds at."""
    found, sets = [], {}
    for event in walk.events:
        if event[0] == "set":
            sets.setdefault(event[1], []).append((event[2], event[3]))
            continue
        _, var, chain, around, here, defaults, at = event
        if var not in sets or var in inventory or var in defaults:
            continue
        present = {c[1] for c in chain if c[0] == "when"} | around
        if any(_defines(c, var) for c in present):
            continue
        if any(all(_holds(c, chain, present) for c in s) for s in _settings([c for c, _ in sets[var]])):
            continue
        found.append((here, var, list(sets[var]), at))
    return found


def scan(paths=None):
    """{(file, line, name): finding} over PATHS (every Ansible file by default)."""
    roles = {
        p.relative_to(ROOT).parts[1]: ROOT / "roles" / p.relative_to(ROOT).parts[1]
        for p in tracked("roles/*/tasks/*")
    }
    inventory = inventory_names()
    results = {}
    for path in paths or ansible_files():
        path = Path(path).resolve()
        # roles/<role>/tasks/...: the role is the one there, in the repository or not.
        home = next((p for p in path.parents if p.parent.name == "roles"), None)
        role = home.name if home and path.relative_to(home).parts[0] in ("tasks", "handlers") else None
        walk = Walk(roles, (role, home) if role else None)
        walk.file(path, [], role, role_names(walk.roles.get(role)), frozenset())
        for here, var, settings, at in findings_of(walk, inventory):
            results.setdefault((here[0], here[1], var), (here, var, settings, at))
    return results


def _describe(condition):
    kind = condition[0]
    if kind == "when":
        return f"when {condition[1]}"
    return {"loop": "a loop (an empty one sets nothing)", "rescue": "a rescue",
            "body": "a block body (a failure leaves it early)"}.get(kind)  # fmt: skip


def render(finding):
    (where, line), var, settings, at = finding
    conditions = [_describe(c) for chain, _ in settings for c in chain]
    conditions = "; ".join(dict.fromkeys(c for c in conditions if c)) or "nothing it can see"
    places = ", ".join(sorted({f"{f}:{n}" for _, (f, n) in settings}))
    via = f" (rendered by {at[0]}:{at[1]})" if at else ""
    return f"{where}:{line}{via}: reads {var}, set only under {conditions} ({places})"


def main(argv):
    found = scan([Path(a) for a in argv] or None)
    for key in sorted(found):
        print(render(found[key]))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
