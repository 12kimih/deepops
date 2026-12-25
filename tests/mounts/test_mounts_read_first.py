"""A task that evaluates a value read from the kernel's mounts (ansible_facts.mount_points,
which only roles/facts tasks_from: mounts sets) runs after that read, in every role: from
tasks/main.yml down each included file, in order. 2026-12-15: host_baseline's access-time
default came to ask deepops_root_in_memory, and every host's run stopped at the first
task that asked it. A template asks as much as a task does (2026-12-26: a unit's
directories followed where / is, and its template stopped the run)."""

import re
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import settings  # noqa: E402
from repo_scan import tracked  # noqa: E402

MOUNTS = re.compile(r"\bmount_points\b")  # the fact, not a name that ends in it
INCLUDES = ("ansible.builtin.include_tasks", "ansible.builtin.import_tasks", "include_tasks", "import_tasks")
ROLE_INCLUDES = ("ansible.builtin.include_role", "ansible.builtin.import_role", "include_role", "import_role")


def load(path):
    try:
        return yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError):
        return None


def mount_values():
    """Every role variable whose value reads the mounts, through other variables too."""
    values = {}
    for path in tracked("roles/*/defaults/main.yml", "roles/*/vars/main.yml"):
        data = load(path)
        for name, value in (data or {}).items() if isinstance(data, dict) else ():
            values.setdefault(name, []).append(value)
    found = {
        n for n, vs in values.items() if any(MOUNTS.search(t) for v in vs for t in settings.templates(v))
    }
    grown = True
    while grown:
        more = {
            n
            for n, vs in values.items()
            if n not in found and any(settings.names_read(v) & found for v in vs)
        }
        found |= more
        grown = bool(more)
    return found


def templates_of(task, role_dir):
    """The role's templates TASK writes: those its source, or its loop, names."""
    if not any(key in task for key in ("ansible.builtin.template", "template")):
        return []
    said = yaml.safe_dump(task, allow_unicode=True)
    return [
        p
        for p in tracked(f"{role_dir.relative_to(ROOT)}/templates/*.j2")
        if p.name.removesuffix(".j2") in said
    ]


def reads(task, names, role_dir):
    """Whether TASK itself (its own keys, not a block's tasks), or a template it writes,
    evaluates the mounts."""
    for path in templates_of(task, role_dir):
        text = path.read_text()
        if MOUNTS.search(text) or settings.names_read(text) & names:
            return True
    own = {k: v for k, v in task.items() if k not in ("block", "rescue", "always")}
    when = own.pop("when", None)
    texts = settings.templates(own) + [f"{{{{ {w} }}}}" for w in ([when] if isinstance(when, str) else when or [])
                                       if isinstance(w, str)]  # fmt: skip
    return any(MOUNTS.search(t) or settings.names_read(t) & names for t in texts)


def is_mounts_read(task):
    for key in ROLE_INCLUDES:
        spec = task.get(key)
        if isinstance(spec, dict) and spec.get("name") == "facts" and spec.get("tasks_from") == "mounts":
            return True
    return False


def included(role_dir, target):
    """The task files TARGET names: one, or each a variable in it may ({{ x_state }}.yml:
    present.yml, absent.yml)."""
    if "{{" not in target:
        return [role_dir / "tasks" / target]
    return sorted((role_dir / "tasks").glob(re.sub(r"\{\{.*?\}\}", "*", target)))


def walk(role_dir, path, names, seen, out, stack=()):
    """Follow PATH's tasks in order; SEEN is whether the mounts were read before. Returns
    whether they were read after it."""
    tasks = load(path)
    return walk_list(
        role_dir, path, tasks if isinstance(tasks, list) else [], names, seen, out, (*stack, path)
    )


def walk_list(role_dir, path, tasks, names, seen, out, stack):
    for task in tasks:
        if not isinstance(task, dict):
            continue
        if is_mounts_read(task):
            seen = True
            continue
        if not seen and reads(task, names, role_dir):
            out.append(f"{path.relative_to(ROOT)}: {task.get('name')}")
        for key in ("block", "rescue", "always"):
            if task.get(key):
                seen = walk_list(role_dir, path, task[key], names, seen, out, stack)
        for key in INCLUDES:
            target = task.get(key)
            target = target.get("file") if isinstance(target, dict) else target
            after = []
            for file in included(role_dir, target) if isinstance(target, str) else ():
                if file not in stack:
                    after.append(walk(role_dir, file, names, seen, out, stack))
            seen = seen or (bool(after) and all(after))
    return seen


class MountsReadFirst(unittest.TestCase):
    def test_every_role_reads_the_mounts_before_it_asks_them(self):
        names = mount_values()
        self.assertIn("deepops_root_in_memory", names)
        out = []
        for main in sorted(tracked("roles/*/tasks/main.yml")):
            if main.parent.parent.name != "facts":
                walk(main.parent.parent, main, names, False, out)
        self.assertEqual(out, [], "read them first: roles/facts tasks_from: mounts, tags [always]")


if __name__ == "__main__":
    unittest.main()
