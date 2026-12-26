"""A node image is built in a chroot with no PID 1: a command run through systemd-run (a
transient unit, how deepops reaches past an ssh session's device and namespace limits)
fails there ("System has not been booted with systemd"), and the whole build stops (as
power_policy's apply-now once stopped it). Every task the image build
reaches (playbooks/provisioning/warewulf-image.yml, through its playbooks, roles and
task files) that runs one is kept from the image: by its own condition, an enclosing
block's, or the include it was reached through, naming deepops_image_build or what is
set from it (a fact computed from it, the result of a task it skipped)."""

import json
import re
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
from repo_files import tracked  # noqa: E402
import yaml_load  # noqa: E402

ENTRY = ROOT / "playbooks" / "provisioning" / "warewulf-image.yml"
GUARD = "deepops_image_build"
POWER = ROOT / "roles" / "power_policy" / "tasks" / "present.yml"
ROLE_KEYS = ("ansible.builtin.include_role", "include_role", "ansible.builtin.import_role", "import_role")
FILE_KEYS = ("ansible.builtin.include_tasks", "include_tasks", "ansible.builtin.import_tasks", "import_tasks")
PLAY_KEYS = ("pre_tasks", "tasks", "post_tasks", "handlers")


# A file's text as a test has it instead (path -> text).
INSTEAD = {}


def load(path):
    try:
        path = Path(path).resolve()
        return yaml_load.load(INSTEAD[path] if path in INSTEAD else path.read_text())
    except (OSError, yaml.YAMLError):
        return None


def text(value):
    return json.dumps(value, default=str)


def cond(task):
    when = task.get("when", [])
    return text(when if isinstance(when, list) else [when])


def flat(tasks, inherited=""):
    """Each task with the conditions and vars of the blocks around it."""
    for task in tasks or []:
        if not isinstance(task, dict):
            continue
        if "block" in task:
            here = inherited + cond(task) + text(task.get("vars", {}))
            for key in ("block", "rescue", "always"):
                yield from flat(task.get(key), here)
            continue
        yield task, inherited


def guard_names():
    """deepops_image_build, a fact set from a name already here, and what a task that
    names one in its condition registers (skipped in an image, it holds no output)."""
    names, files = {GUARD}, tracked("roles/*/tasks/*.yml")
    loaded = [list(flat(load(p) if isinstance(load(p), list) else [])) for p in files]
    while True:
        before = len(names)
        for tasks in loaded:
            for task, inherited in tasks:
                facts = task.get("ansible.builtin.set_fact") or task.get("set_fact")
                if isinstance(facts, dict):
                    names |= {k for k, v in facts.items() if names_any(text(v), names)}
                if task.get("register") and names_any(inherited + cond(task), names):
                    names.add(task["register"])
        if len(names) == before:
            return names


def names_any(value, names):
    return any(re.search(rf"\b{re.escape(n)}\b", value) for n in names)


# A role's own module that acts on the running system's processes, which an image
# build would take for the image's: port_holders stops a person's holder of a port,
# and in a chroot it reads the build server's /proc.
LIVE_MODULES = {"port_holders"}


def live_vars():
    """Variables whose value runs systemd-run (a role's prefix list)."""
    names = set()
    for path in tracked("roles/*/vars/main.yml", "roles/*/defaults/main.yml"):
        data = load(path)
        if isinstance(data, dict):
            names |= {k for k, v in data.items() if "systemd-run" in text(v)}
    return names


def role_file(name, tasks_from="main"):
    stem = Path(tasks_from).stem
    return ROOT / "roles" / name / "tasks" / f"{stem}.yml"


def offenders():
    names, runs = guard_names(), live_vars() | LIVE_MODULES | {"systemd-run"}
    runs_re = re.compile("|".join(rf"(?<![\w-]){re.escape(r)}(?![\w-])" for r in sorted(runs)))
    found, seen = [], set()
    todo = []  # (task file, reached unguarded)

    def reach(task, base, guarded):
        here = guarded or names_any(cond(task), names)
        for key in ROLE_KEYS:
            spec = task.get(key)
            if isinstance(spec, dict) and "{{" not in str(spec.get("name", "{{")):
                stem = re.sub(r"\{\{.*?\}\}", "*", str(spec.get("tasks_from", "main")))
                tasks = ROOT / "roles" / spec["name"] / "tasks"
                todo.extend((path, here) for path in tasks.glob(f"{Path(stem).stem}.yml"))
                todo.extend((role_file(d), here) for d in dependencies(spec["name"]))
        for key in FILE_KEYS:
            target = task.get(key)
            target = target.get("file") if isinstance(target, dict) else target
            if isinstance(target, str):
                # A name templated from a setting (its state): every file it may name.
                pattern = re.sub(r"\{\{.*?\}\}", "*", target)
                todo.extend((path.resolve(), here) for path in base.glob(pattern))

    books, pending = set(), [ENTRY]
    while pending:
        book = pending.pop().resolve()
        if book in books:
            continue
        books.add(book)
        for play in load(book) or []:
            if not isinstance(play, dict):
                continue
            imported = play.get("ansible.builtin.import_playbook") or play.get("import_playbook")
            if imported:
                pending.append(book.parent / imported)
                continue
            for role in play.get("roles") or []:
                name = role if isinstance(role, str) else role.get("role") or role.get("name")
                guarded = isinstance(role, dict) and names_any(cond(role), names)
                todo.append((role_file(name), guarded))
                todo.extend((role_file(d), guarded) for d in dependencies(name))
            for key in PLAY_KEYS:
                for task, inherited in flat(play.get(key)):
                    reach(task, book.parent, names_any(inherited, names))
                    check(task, inherited, False, book, names, runs_re, found)

    while todo:
        path, guarded = todo.pop()
        if (path, guarded) in seen or (path, False) in seen:
            continue
        seen.add((path, guarded))
        tasks = load(path)
        for task, inherited in flat(tasks if isinstance(tasks, list) else []):
            block_guarded = guarded or names_any(inherited, names)
            reach(task, path.parent, block_guarded)
            check(task, inherited, guarded, path, names, runs_re, found)
    return sorted(set(found))


def check(task, inherited, guarded, path, names, runs_re, found):
    body = text({k: v for k, v in task.items() if k not in ("name", "when")}) + inherited
    # A loop over what a skipped task registered is empty in an image.
    kept = inherited + cond(task) + text(task.get("loop", ""))
    if runs_re.search(body) and not (guarded or names_any(kept, names)):
        found.append(f"{Path(path).relative_to(ROOT)}: {task.get('name')}")


def dependencies(role):
    meta = load(ROOT / "roles" / role / "meta" / "main.yml")
    deps = meta.get("dependencies") if isinstance(meta, dict) else None
    return [d if isinstance(d, str) else d.get("role") or d.get("name") for d in deps or []]


class LiveSystem(unittest.TestCase):
    def test_a_transient_unit_is_never_run_in_a_node_image(self):
        self.assertEqual(offenders(), [], f"name {GUARD} in the task's condition, a block's or its include's")

    def test_what_is_set_from_the_guard_guards(self):
        names = guard_names()
        self.assertIn("nft_table_way_back", names)  # a fact computed from it
        self.assertIn("nvidia_driver_module_loaded", names)  # from a read it skips

    def test_a_reached_unguarded_transient_unit_is_found(self):
        # power_policy's apply-now as it stopped the image build: through main.yml's
        # include templated from the state, with only the container guard.
        fixed = "not (deepops_containerized | bool or deepops_image_build | bool)"
        self.assertIn(fixed, POWER.read_text())
        INSTEAD[POWER.resolve()] = POWER.read_text().replace(fixed, "not deepops_containerized")
        try:
            self.assertIn("roles/power_policy/tasks/present.yml: Apply the power policy now", offenders())
        finally:
            INSTEAD.clear()


if __name__ == "__main__":
    unittest.main()
