"""A value written at run time under a setting's name, and a template that never renders.

A register named as a setting (roles/nvidia_container_toolkit: the stat of the CDI
specification took the name of the setting holding its path) replaces the setting for
the rest of the run, in every later play too: a register or a set_fact is a host's fact,
above role defaults, role vars and the site's inventory in Ansible's precedence. The
component's record then named the stat result instead of the file, and the real file
was removed as an orphan.

    python3 tests/lib/setting_names.py [FILE...]   one line per finding (none: exit 0)

A setting is a key of a role's defaults or vars. Refused:
  - a register named as a setting;
  - a set_fact of a setting, except in a task file of the role that defines it: that
    role resolves its own setting once (slurm_tmp_disk from the host, facts_ready once
    the facts are in), and every later use of the role is meant to see the result. A
    playbook or another role setting it overrides the site's value for the whole run;
    such a value is the role's default, computed there, or a role parameter.
Accepted, as the way a caller gives a setting for one scope that ends with it: a role's
parameters in a play's roles list, the vars of an include or import, of a play, a block
or a task, loop_var and index_var (Ansible's variable scopes).

Also refused: a template inside a quoted string of an expression ("{{ ['file:{{ dir }}']
}}"): Ansible renders an expression once, so the inner one stays text (a record held
"file:{{ deepops_cache_dir }}/..."). A Go template written for another program
('{{.Id}}', '{{') and a raw block are text on purpose.
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fact_guards  # noqa: E402
import undefined_names  # noqa: E402
from fact_guards import ROOT, _keys, load  # noqa: E402
from repo_scan import NESTED, PLAY_LISTS, ansible_files, module, tracked  # noqa: E402

_INNER = re.compile(r"\{\{-?\s*[A-Za-z_(\[]|\{%")


def settings():
    """{name: the roles whose defaults or vars define it}."""
    found = {}
    for path in tracked("roles/*/defaults/**", "roles/*/vars/**"):
        if path.suffix in (".yml", ".yaml") and "/molecule/" not in path.as_posix():
            role = path.relative_to(ROOT).parts[1]
            for name in _keys(load(path)):
                found.setdefault(name, set()).add(role)
    return found


def _role(path):
    """The role whose task or handler file PATH is (roles/<role>/tasks/...), or None."""
    rel = Path(path).resolve().parts
    rel = rel[max(i for i, part in enumerate(rel) if part == "roles") :] if "roles" in rel else ("",)
    return rel[1] if rel[0] == "roles" and len(rel) > 2 and rel[2] in ("tasks", "handlers") else None


def writes(path):
    """(line, kind, name) of every register and set_fact in PATH."""
    found = []

    def task(item):
        if not isinstance(item, dict):
            return
        line = getattr(item, "line", 0)
        name, args = module(item)
        if isinstance(item.get("register"), str):
            found.append((line, "register", item["register"]))
        if name == "set_fact":
            found.extend((line, "set_fact", var) for var in args if var != "cacheable")
        for key in NESTED:
            for child in item.get(key) or []:
                task(child)

    data = load(path)
    for item in data if isinstance(data, list) else []:
        if isinstance(item, dict) and "hosts" in item:
            for key in PLAY_LISTS:
                for child in item.get(key) or []:
                    task(child)
        else:
            task(item)
    return found


def literal_templates(path):
    """(line, text) of each quoted string inside an expression that holds a template. A
    YAML file is read as YAML, its values only (undefined_names.reads_of reads it so):
    a comment is never rendered, and a "{{" written in one opens nothing."""
    path = Path(path)
    found = []

    def look(text, line=None):
        for kind, expression, offset in fact_guards.tags(text):
            if kind != "{{":
                continue
            for quoted in fact_guards._STRING.findall(expression):
                if _INNER.search(quoted[1:-1]):
                    found.append((line or text.count("\n", 0, offset) + 1, quoted))

    if path.suffix not in (".yml", ".yaml") or "/templates/" in path.as_posix():
        look(undefined_names._RAW.sub("", path.read_text(errors="replace")))
        return found

    def walk(value, line=0):
        line = getattr(value, "line", line)
        if isinstance(value, dict):
            for v in value.values():
                walk(v, line)
        elif isinstance(value, list):
            for item in value:
                walk(item, line)
        elif isinstance(value, str):
            look(undefined_names._RAW.sub("", value), line)

    walk(load(path))
    return found


def scan(paths=None):
    """Every finding, as one line each."""
    defined = settings()
    found = []
    for path in paths or ansible_files():
        path = Path(path).resolve()
        where = fact_guards._where(path)
        own = _role(path)
        for line, kind, name in writes(path):
            roles = defined.get(name)
            if not roles or (kind == "set_fact" and own in roles):
                continue
            found.append(
                f"{where}:{line}: {kind} {name} writes the setting of roles/{', roles/'.join(sorted(roles))}"
            )
    for path in paths or undefined_names.files():
        path = Path(path).resolve()
        for line, quoted in literal_templates(path):
            found.append(
                f"{fact_guards._where(path)}:{line}: {quoted} is a template in a string, never rendered"
            )
    return sorted(set(found))


def main(argv):
    found = scan([Path(a) for a in argv] or None)
    print("\n".join(found)) if found else None
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
