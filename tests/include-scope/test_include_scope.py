"""A role's include arguments mean in the included role what they mean where written.

Ansible evaluates the `vars` of an include_role lazily, inside the role it includes:
  - role_path and relative file lookups (file, fileglob, template) name the included
    role, not the one that wrote them (an image's source glob found nothing in
    roles/managed_dir and its build context was emptied);
  - a value from the includer's dependencies (meta) is visible there only when the
    includer itself is public (prometheus_config_dir from prometheus_paths was
    undefined in managed_dir when a playbook included prometheus privately).
Patterns cannot see every way an argument reaches such a value (through a default that
refers to another, a filter, a lookup), so this asks Ansible itself: every task file
of every role is included as Ansible would include it, privately as Ansible does by
default, and each argument of each role include it reaches is evaluated in the
includer's context and in the included role's. They must agree.

An argument that differs only while its includer is private names a role that every
include site must include publicly (public: true); one that differs either way must be
resolved with a set_fact before the include.
"""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import ansible_files, module, tasks, tracked  # noqa: E402
from role_scope import UNDEFINED, Ansible, IncludeRole, task_files  # noqa: E402

# Lookups that only read the controller's files or environment; an argument using any
# other (pipe, url, ...) is not evaluated here.
SAFE_LOOKUPS = {"file", "fileglob", "template", "first_found", "env", "vars", "varnames", "indexed_items"}
LOOKUP = re.compile(r"\b(?:lookup|query|q)\(\s*['\"](?:ansible\.builtin\.)?(\w+)['\"]")
MINIMUM_INCLUDES = 30  # a check that evaluates fewer has lost its way


def mismatches(ansible, role, tasks_from, public, counter):
    """(include name, argument, value where written, value in the included role) for every
    role include reached from ROLE's TASKS_FROM, two levels deep."""
    found, expanded = [], {}

    def children(include):  # each include expanded once (Ansible deep-copies every file it reads)
        if id(include) not in expanded:
            expanded[id(include)] = (include, ansible.children(play, include))
        return expanded[id(include)][1]

    play, top = ansible.entry(role, tasks_from, public)
    pending = [(top, 0)]
    while pending:
        include, depth = pending.pop()
        for task in children(include):
            if not isinstance(task, IncludeRole) or "{{" in str(task._role_name):
                continue
            if depth < 2:
                pending.append((task, depth + 1))
            if not task.vars:
                continue
            # The included role's own first task: a dependency comes first, and one of only
            # defaults holds just Ansible's implicit end-of-role task, where nothing of the
            # include's is used (component_record's os_updates_defaults, 2026-11-27).
            below = children(task)
            own = [c for c in below if c._role is not None and c._role.get_name() == task._role_name]
            inside = next(iter(own or below), None)
            if inside is None:
                continue
            for name, raw in task.vars.items():
                if set(LOOKUP.findall(str(raw))) - SAFE_LOOKUPS:
                    continue
                counter[0] += 1
                here, there = ansible.value(play, task, raw), ansible.value(play, inside, raw)
                if here != UNDEFINED and here != there:
                    found.append((task.get_name(), task._role_name, name, here, there))
    return found


# The roles are dealt into SHARDS runs, each a test method scripts/check.sh runs as a step
# of its own: all of them in one took almost five minutes, and in four the longest was still
# the check's third longest step, two and a half (2026-12-26).
SHARDS = 16


def roles(shard):
    """Every SHARDS-th role with a task file, from the SHARD-th."""
    return sorted({p.relative_to(ROOT).parts[1] for p in tracked("roles/*/tasks/*")})[shard::SHARDS]


def shard(n):
    return lambda self: self.check(n)


class IncludeScope(unittest.TestCase):
    def check(self, shard):
        ansible, counter = Ansible(), [0]
        broken, needs_public = [], set()
        for role in roles(shard):
            for tasks_from in task_files(role):
                private = mismatches(ansible, role, tasks_from, False, counter)
                if not private:
                    continue
                public = {m[:3] for m in mismatches(ansible, role, tasks_from, True, [0])}
                for include, target, name, here, there in private:
                    where = f"roles/{role}/tasks/{tasks_from}: {include}: {target} {name}: {here[:70]} became {there[:70]}"
                    if (include, target, name) in public:
                        broken.append(where)
                    else:
                        needs_public.add(role)
        private_sites = []
        # Molecule's playbooks include roles too, privately unless they say otherwise: a
        # role that works only included publicly broke there first (nvidia_dcgm).
        molecule = sorted(
            path
            for stage in ("converge", "prepare", "side_effect", "verify", "cleanup")
            for path in tracked(f"roles/*/molecule/*/{stage}.yml")
        )
        for path in list(ansible_files()) + molecule if needs_public else ():
            for task in tasks(path):
                name, args = module(task)
                if name == "include_role" and args.get("name") in needs_public and not args.get("public"):
                    private_sites.append(f"{path.relative_to(ROOT)}: {task.get('name')}: {args['name']}")
        self.assertGreater(counter[0], MINIMUM_INCLUDES // SHARDS)
        self.maxDiff = None
        self.assertEqual(
            [f"set_fact first: {b}" for b in broken] + [f"public: true: {p}" for p in private_sites],
            [],
            "an include argument must mean in the included role what it means where written",
        )

    # By name, for scripts/deepops/test_units.py, which reads a file's tests without running it.
    test_include_arguments_mean_the_same_in_the_included_role_0 = shard(0)
    test_include_arguments_mean_the_same_in_the_included_role_1 = shard(1)
    test_include_arguments_mean_the_same_in_the_included_role_2 = shard(2)
    test_include_arguments_mean_the_same_in_the_included_role_3 = shard(3)
    test_include_arguments_mean_the_same_in_the_included_role_4 = shard(4)
    test_include_arguments_mean_the_same_in_the_included_role_5 = shard(5)
    test_include_arguments_mean_the_same_in_the_included_role_6 = shard(6)
    test_include_arguments_mean_the_same_in_the_included_role_7 = shard(7)
    test_include_arguments_mean_the_same_in_the_included_role_8 = shard(8)
    test_include_arguments_mean_the_same_in_the_included_role_9 = shard(9)
    test_include_arguments_mean_the_same_in_the_included_role_10 = shard(10)
    test_include_arguments_mean_the_same_in_the_included_role_11 = shard(11)
    test_include_arguments_mean_the_same_in_the_included_role_12 = shard(12)
    test_include_arguments_mean_the_same_in_the_included_role_13 = shard(13)
    test_include_arguments_mean_the_same_in_the_included_role_14 = shard(14)
    test_include_arguments_mean_the_same_in_the_included_role_15 = shard(15)

    def test_the_shards_hold_every_role_once(self):
        dealt = [role for shard in range(SHARDS) for role in roles(shard)]
        self.assertEqual(
            sorted(dealt), sorted({p.relative_to(ROOT).parts[1] for p in tracked("roles/*/tasks/*")})
        )
        methods = [
            m for m in dir(self) if m.startswith("test_include_arguments_mean_the_same_in_the_included_role_")
        ]
        self.assertEqual(len(methods), SHARDS)


class Shadowed(unittest.TestCase):
    def test_no_result_is_registered_under_a_name_given_with_the_include(self):
        """An include's vars win over what a task inside registers, so the result is never
        seen: a component's packages were removed and then the run failed on the list it had
        been given (host_baseline, 2026-12-27)."""
        registered, shadowed, given = {}, [], 0
        for path in ansible_files():
            parts = path.relative_to(ROOT).parts
            for task in tasks(path) if parts[0] == "roles" else ():
                if task.get("register"):
                    registered.setdefault(parts[1], set()).add(task["register"])
        for path in ansible_files():
            parts = path.relative_to(ROOT).parts
            for task in tasks(path):
                name, args = module(task)
                role = parts[1] if name in ("include_tasks", "import_tasks") and parts[0] == "roles" else None
                if name in ("include_role", "import_role") and isinstance(args, dict):
                    role = args.get("name")
                for variable in (task.get("vars") or {}) if role else ():
                    given += 1
                    if variable in registered.get(role, ()):
                        shadowed.append(f"{path.relative_to(ROOT)}: {task.get('name')}: {variable}")
        self.assertGreater(given, 200, "the scan has lost its way")
        self.assertEqual(shadowed, [], "register it under another name in the included role")


if __name__ == "__main__":
    unittest.main()
