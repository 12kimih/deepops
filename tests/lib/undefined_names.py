"""A name read that nothing in the repository defines.

roles/podman tasks/cdi.yml read _podman_nvidia_ctk, which no default, var, fact or
setting defined: every run of the file failed at its first task, and no test had run it.
Lint does not resolve names, so this does.

    python3 tests/lib/undefined_names.py [FILE...]   one line per name (none: exit 0)

Read: every template and condition in the roles' tasks, handlers, defaults and vars and
in the playbooks (fact_guards.reads), and every role template. A read guarded in place
(x is defined, x | default(...)) is not one.

Defined, anywhere in the repository (so a name one role reads and another sets counts):
role defaults and vars; set_fact, add_host's host variables, register, vars of a play, block, task or include,
loop_var, vars_prompt, a role's parameters in a play's roles list or a role's
dependencies (meta/main.yml), the files
include_vars and vars_files name literally; the example site's inventory, group_vars and
host_vars, a setting shown there commented out included; the hosts the inventory plugin
in scripts/ adds a var for; the names a template sets itself ({% set %}, {% for %},
macros); and what Ansible and Jinja define (MAGIC, with its sources). A name starting
with ansible_ is a fact or a magic variable and is not judged.

What it cannot see: a name defined only by a site's own config (not in config.example)
or on the command line (-e), and a name read through a string (vars['x'], lookup('vars')).
"""

import re
import sys
from pathlib import Path

import jinja2.defaults

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fact_guards  # noqa: E402
from fact_guards import ROOT, _keys, _strings, load  # noqa: E402
from repo_scan import NESTED, PLAY_LISTS, ansible_files, module, tracked  # noqa: E402

# What Ansible defines without a definition of ours: ansible-core's
# vars/manager.py (_get_magic_variables, get_vars: environment, vars), inventory/host.py
# (get_magic_vars), playbook/play_context and the item a loop sets, and the template
# globals of _internal/_templating/_jinja_bits.py; Jinja's own (DEFAULT_NAMESPACE, the
# names a template's loop and macros have, and its literals and keywords).
MAGIC = {
    "hostvars", "groups", "group_names", "inventory_hostname", "inventory_hostname_short",
    "inventory_dir", "inventory_file", "playbook_dir", "play_hosts", "role_name", "role_names",
    "role_path", "role_uuid", "environment", "vars", "item", "omit",
    "range", "now", "undef", "lookup", "query", "q",
    "loop", "super", "caller", "varargs", "kwargs", "self",
    "true", "false", "none", "True", "False", "None",
    "and", "or", "not", "in", "is", "if", "else", "elif", "for", "recursive", "with", "without",
    "context", "import", "as", "from", "set", "endset", "macro", "endmacro", "call", "endcall",
    "filter", "endfilter", "block", "endblock", "endif", "endfor", "endwith", "include", "ignore",
    "missing", "extends", "raw", "endraw", "do", "break", "continue",
} | set(jinja2.defaults.DEFAULT_NAMESPACE)  # fmt: skip

_IDENT = re.compile(r"(?<![\w.])[A-Za-z_]\w*")
_RAW = re.compile(r"\{%-?\s*raw\s*-?%\}.*?\{%-?\s*endraw\s*-?%\}", re.S)
_STATEMENT = re.compile(r"\{%-?\s*(.*?)\s*-?%\}", re.S)


def variables(expression):
    """The variable names EXPRESSION reads: not filters (after |), tests (after is),
    keyword arguments (name=), attributes, or what quotes hold."""
    bare = fact_guards._STRING.sub("''", expression)
    found = set()
    for m in _IDENT.finditer(bare):
        before, after = bare[: m.start()], bare[m.end() :]
        if re.search(r"\|\s*$", before) or re.search(r"\bis\s+(not\s+)?$", before):
            continue
        if re.match(r"\s*=(?!=)", after):
            continue
        found.add(m.group())
    return found


def template_locals(text):
    """The names TEXT's own statements define: set, for, macro and call arguments, with,
    import as, from import."""
    names = set()
    for m in _STATEMENT.finditer(text):
        statement = m.group(1)
        word = statement.split(None, 1)[0] if statement else ""
        rest = statement[len(word) :]
        if word == "set":
            names |= set(_IDENT.findall(rest.split("=", 1)[0]))
        elif word == "for":
            names |= set(_IDENT.findall(rest.split(" in ", 1)[0]))
        elif word in ("macro", "call"):
            names |= set(_IDENT.findall(re.sub(r"=[^,)]*", "", rest)))
        elif word == "with":
            names |= {a.split("=")[0].strip() for a in rest.split(",") if "=" in a}
        elif word in ("import", "from"):
            names |= set(
                _IDENT.findall(
                    rest.split(" as ", 1)[-1] if word == "import" else rest.split(" import ", 1)[-1]
                )
            )
    return names


class Definitions:
    """Every name the repository defines."""

    def __init__(self):
        self.names = set(MAGIC)
        for path in tracked("roles/*/defaults/**", "roles/*/vars/**"):
            if path.suffix in (".yml", ".yaml") and "/molecule/" not in path.as_posix():
                self.names |= _keys(load(path))
        for path in tracked("roles/*/meta/main.yml"):
            for entry in (load(path) or {}).get("dependencies") or []:
                if isinstance(entry, dict):
                    self.names |= _keys(entry.get("vars"))
        for path in ansible_files():
            data = load(path)
            for item in data if isinstance(data, list) else []:
                if isinstance(item, dict) and "hosts" in item:
                    self.play(item, path)
                elif isinstance(item, dict):
                    self.task(item, path)
        self.site()

    def play(self, play, path):
        self.names |= _keys(play.get("vars"))
        self.names |= {p.get("name") for p in play.get("vars_prompt") or [] if isinstance(p, dict)}
        for name in play.get("vars_files") or []:
            if isinstance(name, str) and "{{" not in name:
                self.names |= _keys(load(path.parent / name))
        for entry in play.get("roles") or []:
            if isinstance(entry, dict):
                self.names |= set(entry) | _keys(entry.get("vars"))
        for key in PLAY_LISTS:
            for task in play.get(key) or []:
                self.task(task, path)

    def task(self, task, path):
        if not isinstance(task, dict):
            return
        name, args = module(task)
        self.names |= _keys(task.get("vars"))
        if isinstance(task.get("register"), str):
            self.names.add(task["register"])
        loop_control = task.get("loop_control")
        if isinstance(loop_control, dict):
            self.names |= {
                loop_control.get(k) for k in ("loop_var", "index_var") if isinstance(loop_control.get(k), str)
            }
        if name == "set_fact":
            self.names |= set(args)
        elif name == "add_host":
            # ansible.builtin.add_host: every argument but the host's name and groups is a
            # variable of the host it adds.
            self.names |= set(args) - {"name", "hostname", "host", "groups", "groupname", "group"}
        elif name in ("include_role", "import_role", "include_tasks", "import_tasks"):
            self.names |= _keys(args.get("vars")) | _keys(
                (args.get("apply") or {}).get("vars") if isinstance(args.get("apply"), dict) else None
            )
        elif name == "include_vars":
            # include_vars name: the file's variables stand under this one.
            if isinstance(args.get("name"), str):
                self.names.add(args["name"])
            target = args.get("file") or args.get("_raw_params")
            if isinstance(target, str) and "{{" not in target:
                for base in (path.parent.parent / "vars", path.parent):
                    if (base / target).is_file():
                        self.names |= _keys(load(base / target))
                        break
        for key in NESTED:
            for child in task.get(key) or []:
                self.task(child, path)

    def site(self):
        """The example site: its inventory's host and group variables (key=value), its
        group_vars and host_vars, the settings shown there commented out included, and
        the variables the inventory plugin in scripts/ sets."""
        for path in tracked("config.example/**"):
            text = path.read_text(errors="replace") if path.is_file() else ""
            if path.suffix in (".yml", ".yaml"):
                self.names |= _keys(load(path))
                self.names |= set(re.findall(r"(?m)^#\s?([a-z_][a-z0-9_]*):(?:\s|$)", text))
            elif path.name.startswith("inventory"):
                self.names |= set(re.findall(r"(?<![\w.])([a-z_][a-z0-9_]*)=", text))
        for path in tracked("scripts/*inventory*.py"):
            self.names |= set(re.findall(r"hostvars\[\"([a-z_]\w*)\"\]", path.read_text()))


def unraw(text):
    """TEXT without its raw blocks, which are the text itself, never read (a Go template's
    {{ .Labels }}); their line ends stay, so every line keeps its number."""
    return _RAW.sub(lambda m: "\n" * m.group().count("\n"), text)


def reads_of(path):
    """(name, line) of every unguarded read in PATH: a task, handler, defaults, vars or
    playbook file, or a template."""
    text = unraw(path.read_text(errors="replace"))
    local = template_locals(text)
    found = []

    def add(expression, line):
        for name in variables(expression) - local:
            if not fact_guards._guarded(name, expression):
                found.append((name, line))

    if path.suffix not in (".yml", ".yaml") or "/templates/" in path.as_posix():
        for _, expression, offset in fact_guards.tags(text):
            add(expression, text.count("\n", 0, offset) + 1)
        return found

    def walk(value, key=None, line=0):
        line = getattr(value, "line", line)
        if isinstance(value, dict):
            for k, v in value.items():
                if k in ("name", "tags", "notify", "listen", "register"):
                    continue
                walk(v, k, line)
        elif isinstance(value, list):
            for item in value:
                walk(item, key, line)
        elif isinstance(value, str):
            for text_, bare in _strings(unraw(value), key):
                if bare:
                    add(text_, line)
                for _, expression, _ in fact_guards.tags(text_):
                    add(expression, line)

    walk(load(path))
    return found


def files():
    """The files whose reads are judged."""
    ours = [p for p in ansible_files()]
    ours += [p for p in tracked("roles/*/defaults/**", "roles/*/vars/**", "roles/*/templates/**")
             if "/molecule/" not in p.as_posix() and not p.relative_to(ROOT).as_posix().startswith("roles/galaxy/")]  # fmt: skip
    return sorted(set(ours))


def scan(paths=None):
    """{(file, line, name)} of every read of a name nothing defines."""
    defined = Definitions().names
    found = set()
    for path in paths or files():
        path = Path(path).resolve()
        for name, line in reads_of(path):
            if name not in defined and not name.startswith("ansible_"):
                found.add((fact_guards._where(path), line, name))
    return found


def main(argv):
    found = scan([Path(a) for a in argv] or None)
    for where, line, name in sorted(found):
        print(f"{where}:{line}: reads {name}, which nothing defines")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
