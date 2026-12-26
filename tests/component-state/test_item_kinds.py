"""Every path a role records is of the kind its tasks make there.

roles/component_record refuses a file: item that is a directory on the host. A role that
recorded the trees it owned as file: items passed every check and was refused on the
first real host. Here Ansible renders each role's record items (its defaults, vars and
dependencies, the example site's settings, then again with every switch on), and what
the tasks of all roles make at each path decides: the module that writes it, a path
below it, the two paths of a venv (roles/python_venv).
"""

import concurrent.futures
import multiprocessing
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from role_scope import Ansible, IncludeRole, task_files  # noqa: E402  (first: it sets Ansible's environment)

from ansible.template import Templar, trust_as_template  # noqa: E402
from ansible.vars.hostvars import HostVars  # noqa: E402
from repo_scan import canonical, load, role_var_files, tracked  # noqa: E402

FACTS = {
    "os_family": "Debian", "distribution": "Ubuntu", "distribution_release": "noble",
    "distribution_version": "24.04", "distribution_major_version": "24", "architecture": "x86_64",
    "kernel": "6.8.0-1-generic", "hostname": "host", "nodename": "host", "service_mgr": "systemd",
    "memtotal_mb": 64000, "processor_vcpus": 8, "processor_count": 1, "processor_cores": 8,
    "default_ipv4": {"address": "192.0.2.1", "interface": "eth0"}, "ansible_local": {}, "packages": {},
    "mounts": [], "product_name": "", "virtualization_type": "",
    "mount_points": {"/": {"mount": "/", "fstype": "xfs", "size_total": 100 * 2**30}},
}  # fmt: skip
# Roles whose items are an argument or what the host answers, with the reason.
UNRENDERED = {
    "bmc": "what the host's BMC device answers",
    "cluster_tools_lib": "the command's destination, its caller's argument",
    "login_shells": "the startup files the host has",
    "nis_server": "the service of the distribution's vars file",
}
FILES = {"copy": "dest", "template": "dest", "get_url": "dest", "systemd_dropin": "path", "lineinfile": "path",
         "blockinfile": "path", "marked_file": "path", "assemble": "dest"}  # fmt: skip
# The shared roles that make a caller's paths.
WRITERS = {"managed_dir", "python_venv", "download", "container_service"}
# The shared roles a caller includes for the facts they decide (deepops_kernel), which
# its items may name.
DECIDERS = {"deepops_paths"}
DIRS = {"unarchive": "dest", "git": "dest"}
STATES = {"directory": "directory", "link": "file", "hard": "file", "touch": "file"}
# What of a task's arguments says where it writes, and what.
PLACE = {"path", "dest", "state"}


class Scan:
    """made: {path: {kind: where}}; items: {(role, item)}; unrendered: {role: why}."""

    def __init__(self, facts, settings):
        self.ansible = Ansible()
        self.ansible.vm.set_host_facts("localhost", facts)
        for name, value in settings.items():
            self.ansible.host.set_variable(name, value)
        HostVars(self.ansible.vm._inventory, self.ansible.vm, self.ansible.loader)
        self.made, self.items, self.unrendered = {}, set(), {}

    def make(self, path, kind, where):
        path = str(path)
        if path.startswith("/") and "{{" not in path:
            path = path.rstrip("/") if len(path) > 1 else path
            self.made.setdefault(path, {}).setdefault(kind, where)
            parent = path.rpartition("/")[0]
            while parent:
                self.made.setdefault(parent, {}).setdefault("directory", where)
                parent = parent.rpartition("/")[0]

    def render(self, variables, raw):
        text = trust_as_template(raw) if isinstance(raw, str) else raw
        return Templar(loader=self.ansible.loader, variables=variables).template(text)

    def role(self, role):
        self.facts, self.scopes = {}, {}
        entries = [self.ansible.entry(role, name, False) for name in task_files(role)]
        entries = [(play, [t for t in self.ansible.children(play, i) if t._role and t._role.get_name() == role])
                   for play, i in entries]  # fmt: skip
        # Twice: a fact one task file sets is read in another.
        for last in (False, True):
            for play, tasks in entries:
                self.walk(role, play, tasks, {}, 0, last)

    def walk(self, role, play, tasks, carried, depth, last):
        for task in tasks:
            if not last and canonical(task.action) != "set_fact":
                continue
            # Ansible works a task's variables out anew each time; the role's are the same.
            key = (id(play), id(task._role))
            if key not in self.scopes:
                self.scopes[key] = (
                    self.ansible.vm.get_vars(play=play, host=self.ansible.host, task=task),
                    play,
                    task,
                )
            variables = {**self.scopes[key][0], **task.get_vars(), **self.facts, **carried}
            for item in self.loop(task, variables):
                self.task(role, play, task, {**variables, **item}, {**carried, **item}, depth, last)

    def loop(self, task, variables):
        if task.loop is None or task.loop_with:
            return [{}]
        try:
            values = self.render(variables, task.loop)
            name = task.loop_control.loop_var or "item"
            return [{name: v} for v in values] if isinstance(values, list) else []
        except Exception:  # a probe's result
            return []

    def task(self, role, play, task, variables, carried, depth, last):
        where = f"{Path(task.get_path()).relative_to(ROOT)}" if task.get_path() else role
        if isinstance(task, IncludeRole):
            raw = (task.vars or {}).get("component_record_items")
            if raw is not None and depth == 0:
                try:
                    self.items |= {(role, i) for i in self.render(variables, raw)}
                    self.unrendered.pop(role, None) if last else None
                except Exception as e:
                    if last:
                        self.unrendered[role] = str(e).split("\n")[0]
            elif depth < 1 and task._role_name in WRITERS | DECIDERS:
                # Its arguments as the caller means them (the included role is private).
                given = {}
                for key, value in (task.vars or {}).items():
                    try:
                        given[key] = self.render(variables, value)
                    except Exception:
                        continue
                self.walk(
                    role, play, self.ansible.children(play, task), {**carried, **given}, depth + 1, last
                )
            return
        action, args = canonical(task.action), {}
        for key, raw in (task.args or {}).items():
            if action != "set_fact" and key not in PLACE:
                continue  # its content: whole files of settings, half of this test's time
            try:
                args[key] = self.render(variables, raw)
            except Exception:
                continue
        if action == "set_fact":
            self.facts.update(args)
            return
        if not last or args.get("state") == "absent":
            return
        venv = carried.get("python_venv_path")
        if venv:
            self.make(venv, "file", where)
            self.make(f"{venv}.d", "directory", where)
        if action in FILES and args.get(FILES[action]):
            dest = str(args[FILES[action]])
            self.make(dest, "directory" if dest.endswith("/") else "file", where)
        elif action in DIRS and args.get(DIRS[action]):
            self.make(args[DIRS[action]], "directory", where)
        elif action == "file" and args.get("state") in STATES:
            self.make(args.get("path") or args.get("dest"), STATES[args["state"]], where)


def example_settings():
    found = {}
    for path in tracked("config.example/group_vars/*.y*ml"):
        found.update(load(path) or {})
    return found


def switched_on():
    """Every boolean role default that is off, on."""
    found = {}
    for path in role_var_files():
        if "/defaults/" in path.as_posix():
            data = load(path) or {}
            found.update({k: True for k, v in data.items() if v is False})
    return found


def wrong(items, made):
    """(role, item, what is made there, by what) of every item of another kind."""
    found = []
    below = {
        str(p) for _, i in items for p in Path(i.partition(":")[2]).parents if i.partition(":")[2][:1] == "/"
    }
    for role, item in sorted(items):
        kind, _, path = item.partition(":")
        if kind not in ("file", "edit", "dir", "tree"):
            continue
        kinds = dict(made.get(path, {}))
        if path in below:
            kinds.setdefault("directory", "another item lies below it")
        want = "file" if kind in ("file", "edit") else "directory"
        if kinds and want not in kinds:
            found.append((role, item, *next(iter(kinds.items()))))
        elif want == "file" and "directory" in kinds:
            found.append((role, item, "directory", kinds["directory"]))
    return found


def roles():
    """The roles that record items."""
    return sorted({p.relative_to(ROOT).parts[1] for p in tracked("roles/*/tasks/*.y*ml")
                   if "component_record_items" in p.read_text()} - {"component_record"})  # fmt: skip


def part(facts, settings, names):
    s = Scan(facts, settings)
    for role in names:
        s.role(role)
    return s.made, s.items, s.unrendered


# What any role makes says whether another's item is right, so this is no step a share: the
# roles are read by as many processes, and judged together. In one it took three minutes,
# the longest step of the check (2026-12-26).
READERS = 6


def scan(facts, settings):
    """Every role's, as one Scan."""
    s = Scan(facts, settings)
    given = roles()
    # Forked: each has Ansible as this process loaded it.
    with concurrent.futures.ProcessPoolExecutor(READERS, multiprocessing.get_context("fork")) as pool:
        shares = [pool.submit(part, facts, settings, given[n::READERS]) for n in range(READERS)]
        for share in shares:
            made, items, unrendered = share.result()
            for path, kinds in made.items():
                s.made[path] = {**kinds, **s.made.get(path, {})}
            s.items |= items
            s.unrendered.update(unrendered)
    return s


class ItemKinds(unittest.TestCase):
    def judge(self, settings):
        found = scan(FACTS, settings)
        self.assertGreater(len(found.items), 600, "the scan lost the items")
        self.assertEqual(set(found.unrendered) - set(UNRENDERED), set(), found.unrendered)
        self.assertEqual(
            wrong(found.items, found.made),
            [],
            "record the kind the tasks make (tree: a directory owned whole)",
        )
        return found

    def test_the_example_sites_items(self):
        found = self.judge(example_settings())
        # What a CUDA toolkit deploy was refused for on its first real host.
        old = {
            ("nvidia_cuda_toolkit", f"file:{i[5:]}")
            for r, i in found.items
            if r == "nvidia_cuda_toolkit" and i[:5] == "tree:"
        }
        self.assertEqual(len(old), 3)
        self.assertEqual({w[:2] for w in wrong(old, found.made)}, old)

    def test_the_items_with_every_switch_on(self):
        self.judge({**example_settings(), **switched_on()})


if __name__ == "__main__":
    unittest.main()
