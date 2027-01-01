"""The component-state rules (docs/deepops/component-state.md) for every component in
the registry: a state setting, both paths, the record in both, no switch-gated import."""

import importlib.util
import random
import re
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import repo_files  # noqa: E402
import settings  # noqa: E402
from repo_scan import tracked  # noqa: E402

spec = importlib.util.spec_from_file_location("components", ROOT / "plugins/filter/components.py")
components = importlib.util.module_from_spec(spec)
spec.loader.exec_module(components)
REGISTRY = yaml.safe_load((ROOT / "roles/deploy_defaults/vars/main.yml").read_text())[
    "deepops_component_registry"
]
ROLE_INCLUDES = ("include_role", "import_role", "ansible.builtin.include_role", "ansible.builtin.import_role")
# Removing these reboots nodes, locks users out, lifts every login ban or hangs every
# NFS client: a switch or a group never removes them, only deepops_component_removals does.
EXPLICIT = {
    "fail2ban",
    "nvidia_driver",
    "slurm",
    "nfs",
    "nfs_client",
    "nis_server",
    "nis_client",
    "people",
    "ldap_server",
    "sssd_client",
}


JINJA = {"not", "and", "or", "bool", "true", "false", "length", "in"}


def words(switch):
    """The variable names a switch expression reads (string literals are not names)."""
    return set(re.findall(r"[a-z_][a-z0-9_]*", re.sub(r"'[^']*'|\"[^\"]*\"", "", str(switch)))) - JINJA


def switches(name):
    """The deploy switches a component's rules read."""
    return {w for rule in REGISTRY[name].get("rules") or [] for w in words(rule["switch"])}


class Registry(unittest.TestCase):
    def test_it_is_valid_and_acyclic(self):
        self.assertEqual(components.check(REGISTRY, ROOT / "roles"), [])
        self.assertEqual(sorted(components.components_order(REGISTRY)), sorted(REGISTRY))

    def test_rules_name_deploy_switches(self):
        # A rule's switch is a deploy switch, or an expression of deploy switches.
        defaults = yaml.safe_load((ROOT / "roles/deploy_defaults/defaults/main.yml").read_text())
        for name in REGISTRY:
            for rule in REGISTRY[name].get("rules") or []:
                names = words(rule["switch"])
                with self.subTest(component=name, switch=rule["switch"]):
                    self.assertTrue(names and names <= set(defaults), "a rule's switch names deploy switches")


class Explicit(unittest.TestCase):
    def test_access_and_reboot_class_components_are_removed_only_explicitly(self):
        for name in sorted(EXPLICIT & set(REGISTRY)):
            with self.subTest(component=name):
                self.assertEqual(REGISTRY[name].get("removal"), "explicit")


# Every switch a deploy still skips an import on, and why it is not (yet) a component.
# A name here that no gate uses any more fails the test: the list only shrinks.
GATES = {
    # Policies: an enum or a runtime setting, not something installed.
    "deepops_disable_cloud_init": "policy (off re-enables cloud-init)",
    # One-shot: nothing to remove.
    "slurm_configure_etc_hosts": "one-shot (hostname and /etc/hosts)",
    # Gates on a role or an include inside a component playbook (Gates.ROLE_GATES).
    "people_manage_accounts": "accounts are never removed (they own files on shared storage)",
    "slurm_login_on_compute": "policy (who may log in to the compute nodes)",
    "deepops_deploy_holds": "a hold (Slurm left as it is, never removed)",
}


class Deployed(unittest.TestCase):
    def test_a_cluster_deploy_runs_every_component_s_playbook(self):
        """nfsd_usage's was run by none (to): its switch on, a deploy of the whole
        cluster installed nothing, and only the state it published called it missing."""
        run = {p for deploy in repo_files.DEPLOYS for p in repo_files.imports(self.text, deploy)}
        self.assertGreater(len(run), 50)
        converge = re.compile(r"deepops_components\.(\w+) \| component_phase\(deepops_phase\)")
        named = {
            p: set(converge.findall(self.text(p))) for p in map(self.name, tracked("playbooks/**/*.yml"))
        }
        reached = set().union(*(named.get(p, set()) for p in run))
        left = {n: p for p, names in named.items() for n in names - reached}
        self.assertEqual(left, {}, "import it in the cluster's playbook, to install and to remove")

    def name(self, path):
        return str(path.relative_to(ROOT))

    def text(self, name):
        path = ROOT / name
        return path.read_text() if path.is_file() and not name.startswith("submodules/") else None


class Gates(unittest.TestCase):
    def test_every_switch_gate_is_classified_and_the_list_only_shrinks(self):
        defaults = yaml.safe_load((ROOT / "roles/deploy_defaults/defaults/main.yml").read_text())
        used = set()
        for deploy in repo_files.DEPLOYS:
            for play in yaml.safe_load((ROOT / deploy).read_text()):
                when = play.get("when") if "import_playbook" in play else None
                if not when:
                    continue
                text = " ".join(when if isinstance(when, list) else [str(when)])
                names = {n for n in re.findall(r"[a-z_][a-z0-9_]*", text) if n in defaults}
                used |= names
                for name in sorted(names):
                    with self.subTest(deploy=deploy, play=play.get("name"), switch=name):
                        self.assertIn(
                            name, GATES, "a component's state comes from the map: classify it or move it"
                        )
        used |= self.role_gates(defaults)
        self.assertEqual(sorted(set(GATES) - used), [], "no longer a gate: drop it from GATES")

    def role_gates(self, defaults):
        """The switches a play's role entry or role include is skipped on: as much a gate
        as an import's (the container storage cleanup stayed installed with its switch
        off that way), so classified alike."""
        used = set()
        for path in tracked("playbooks/*.yml", "playbooks/*.yaml"):
            for play in yaml.safe_load(path.read_text()) or []:
                if not isinstance(play, dict) or "import_playbook" in play:
                    continue
                entries = [r for r in play.get("roles") or [] if isinstance(r, dict)]
                entries += [
                    t
                    for key in ("pre_tasks", "tasks", "post_tasks")
                    for t in play.get(key) or []
                    if isinstance(t, dict) and any(m in t for m in ROLE_INCLUDES)
                ]
                for entry in entries:
                    when = entry.get("when") or []
                    text = " ".join(when if isinstance(when, list) else [str(when)])
                    for name in sorted(n for n in re.findall(r"[a-z_][a-z0-9_]*", text) if n in defaults):
                        used.add(name)
                        with self.subTest(playbook=str(path.relative_to(ROOT)), switch=name):
                            self.assertIn(
                                name, GATES, "a component's state comes from the map: classify it or move it"
                            )
        return used


class Roles(unittest.TestCase):
    def test_each_component_role_has_state_both_paths_and_the_record(self):
        for name in REGISTRY:
            role = ROOT / "roles" / components.component_role(REGISTRY, name)
            with self.subTest(component=name):
                defaults = yaml.safe_load((role / "defaults/main.yml").read_text())
                self.assertEqual(defaults.get(f"{name}_state"), "present")
                main = (role / "tasks/main.yml").read_text()
                self.assertIn(f"{name}_state in ['present', 'absent', 'kept']", main)
                self.assertIn(f"{name}_state != 'kept'", main, "kept does nothing")
                for path in ("present", "absent"):
                    text = (role / f"tasks/{path}.yml").read_text()
                    self.assertIn("name: component_record", text, f"{path}.yml records")
                    self.assertIn(f"component_record_name: {name}", text)
                self.assertIn(f"{name}_items", yaml.safe_load((role / "vars/main.yml").read_text()))

    def test_absent_knows_every_item_present_records(self):
        # absent adopts by the items it passes, <name>_items as present does as a rule.
        # An item list reading a fact only present sets is shorter in absent: the Slurm
        # exporter's sources stayed on every host deployed before component records.
        def facts(role, path):
            text = (role / f"tasks/{path}.yml").read_text()
            for included in re.findall(r"include_tasks: (\S+\.yml)", text):
                if (role / "tasks" / included).is_file():
                    text += (role / "tasks" / included).read_text()
            found = set()
            for block in re.findall(r"set_fact:\n((?:\s{4,}.*\n)+)", text):
                found |= set(re.findall(r"^\s{4}([a-z_][a-z0-9_]*):", block, re.M))
            return found

        def absent_items(role):
            # What absent passes as component_record_items: <name>_items as a rule, or
            # a list of its own (storage_scale_client adopts the packages it finds).
            text = (role / "tasks/absent.yml").read_text()
            found = re.search(r"^( +)component_record_items:(.*\n(?:\1 .*\n)*)", text, re.M)
            return found.group(2) if found else ""

        for name in REGISTRY:
            role = ROOT / "roles" / components.component_role(REGISTRY, name)
            variables = yaml.safe_load((role / "vars/main.yml").read_text()) or {}
            text = absent_items(role)
            for _ in range(2):  # <name>_items, then the variables it names
                text += "".join(str(v) for k, v in variables.items() if re.search(rf"\b{k}\b", text))
            read = set(re.findall(r"\b([a-z_][a-z0-9_]*)\b", text))
            with self.subTest(component=name):
                self.assertEqual(sorted((read & facts(role, "present")) - facts(role, "absent")), [])


class Playbooks(unittest.TestCase):
    def test_no_deploy_skips_a_component_on_its_switch(self):
        for deploy in repo_files.DEPLOYS:
            for play in yaml.safe_load((ROOT / deploy).read_text()):
                when = play.get("when") or []
                text = " ".join(when if isinstance(when, list) else [str(when)])
                for name in REGISTRY:
                    # A switch still gating a component yet to move is classified in GATES.
                    for switch in switches(name) - set(GATES):
                        with self.subTest(deploy=deploy, play=play.get("name"), switch=switch):
                            self.assertNotRegex(
                                text, rf"\b{switch}\b", "the switch decides the state, not whether it runs"
                            )

    def test_component_plays_take_their_state_from_the_map(self):
        # Every play that applies a component role, as a role entry (a mapping or a bare
        # name) or an include_role task, passes its state from the map, or kept where it
        # applies the role for something else (the NFS client part).
        uses = {}
        for path in tracked("playbooks/*.yml", "playbooks/*.yaml"):
            for play in yaml.safe_load(path.read_text()) or []:
                for entry in (play or {}).get("roles") or []:
                    entry = entry if isinstance(entry, dict) else {"role": entry}
                    uses.setdefault(entry.get("role"), []).append((path, entry))
                for task in (play or {}).get("tasks") or []:
                    include = (task or {}).get("ansible.builtin.include_role") or (task or {}).get(
                        "include_role"
                    )
                    # tasks_from runs a part of the role, not the component.
                    if isinstance(include, dict) and "tasks_from" not in include:
                        uses.setdefault(include.get("name"), []).append((path, task.get("vars") or {}))
        for name in REGISTRY:
            role = components.component_role(REGISTRY, name)
            self.assertIn(role, uses, name)
            want = f"{{{{ deepops_components.{name} | component_phase(deepops_phase) }}}}"
            for path, entry in uses[role]:
                with self.subTest(playbook=str(path.relative_to(ROOT)), component=name):
                    self.assertIn(" ".join(str(entry.get(f"{name}_state")).split()), (want, "kept"))

    def test_a_component_play_takes_its_phase_from_whoever_runs_it(self):
        """A cluster playbook imports a component's twice, once a phase, and run by itself it
        converges. A play that set the phase to install left an absent component `kept` on
        every host, so never recorded there: said as never deployed after each deploy."""
        found = []
        for path in tracked("playbooks/*.yml", "playbooks/*.yaml"):
            for play in yaml.safe_load(path.read_text()) or []:
                if "hosts" in play and "deepops_phase" in (play.get("vars") or {}):
                    found.append((path.relative_to(ROOT).as_posix(), play["vars"]["deepops_phase"]))
        self.assertEqual([f for f in found if f[1] != "require"], [], "leave deepops_phase to the caller")

    def test_deploys_install_needs_first_and_remove_in_reverse(self):
        for deploy in repo_files.DEPLOYS:
            imports = []

            def walk(path, phase):
                # An imported playbook's own imports run with the phase it was given, and
                # a play's role with the phase it gives it (the Slurm build host's
                # Docker); a component a file's plays name more than once counts once.
                seen = set()
                for play in yaml.safe_load(path.read_text()) or []:
                    own = {
                        name: role["deepops_phase"]
                        for role in (play or {}).get("roles") or []
                        if isinstance(role, dict) and role.get("deepops_phase")
                        for name in re.findall(r"deepops_components\.(\w+)", yaml.safe_dump(role))
                    }
                    target = (play or {}).get("import_playbook")
                    # An import only a playbook run alone makes (the Docker a component
                    # brings with it) is not part of a deploy.
                    if target and "deepops_phase == 'converge'" not in str(play.get("when")):
                        walk(path.parent / target, (play.get("vars") or {}).get("deepops_phase") or phase)
                    if target:
                        continue
                    for name in re.findall(r"deepops_components\.(\w+)", yaml.safe_dump(play)):
                        if name not in seen:
                            seen.add(name)
                            imports.append((name, own.get(name, phase)))

            walk(ROOT / deploy, None)
            # require installs a component for one playbook whatever the map says (the
            # Slurm build host's Docker): not the deploy's install or removal.
            imports = [(name, phase) for name, phase in imports if phase != "require"]
            with self.subTest(deploy=deploy):
                found = {name for name, _ in imports}
                self.assertTrue(found <= set(REGISTRY))
                install = [n for n, phase in imports if phase == "install"]
                remove = [n for n, phase in imports if phase == "remove"]
                retired = {n for n in found if "retired" in REGISTRY[n]}
                self.assertEqual(sorted(install), sorted(found - retired), "each component installs once")
                self.assertEqual(sorted(remove), sorted(found), "and is removed once")
                self.assertTrue(
                    all(phase in ("install", "remove") for _, phase in imports), "a deploy sets the phase"
                )
                last_install = max(i for i, (_, phase) in enumerate(imports) if phase == "install")
                first_remove = min(i for i, (_, phase) in enumerate(imports) if phase == "remove")
                self.assertLess(last_install, first_remove, "removal comes after every install")
                for name in found:
                    for need in REGISTRY[name].get("needs") or []:
                        if need in found:
                            self.assertLess(
                                install.index(need), install.index(name), f"{need} installs before {name}"
                            )
                            self.assertLess(
                                remove.index(name), remove.index(need), f"{name} goes before {need}"
                            )


MARKS_SPEC = importlib.util.spec_from_file_location(
    "deepops_marks", ROOT / "plugins/module_utils/deepops_marks.py"
)
marks = importlib.util.module_from_spec(MARKS_SPEC)
MARKS_SPEC.loader.exec_module(marks)
# Files a component writes that cannot carry a mark, and why leaving them on a host
# deployed before component records is right (absent adopts only what shows deepops
# made it; plugins/module_utils/deepops_marks.py).
UNMARKABLE = {
    "/etc/defaultdomain": "the NIS domain name alone; NIS is removed only explicitly",
}


def _tasks(path):
    stack = list(yaml.safe_load(path.read_text()) or [])
    while stack:
        task = stack.pop()
        if isinstance(task, dict):
            yield task
            for key in ("block", "rescue", "always"):
                stack.extend(task.get(key) or [])


def _writes(path):
    """(task, args, module) for each template or copy in PATH; a task looping over a
    literal list is one write per item, {{ item }} put in its dest and src, so a file
    written in a loop is checked like any other."""
    for task in _tasks(path):
        for module in ("ansible.builtin.template", "ansible.builtin.copy"):
            args = task.get(module)
            if not isinstance(args, dict):
                continue
            items = task.get("loop")
            if not isinstance(items, list) or not all(isinstance(i, (str, int)) for i in items):
                yield task, args, module
                continue
            for item in items:
                yield task, {k: re.sub(r"\{\{\s*item\s*\}\}", str(item), v) if isinstance(v, str) else v
                             for k, v in args.items()}, module  # fmt: skip


class Marks(unittest.TestCase):
    def test_every_file_a_component_writes_shows_deepops_made_it(self):
        # Without a mark, absent on a host deployed before component records leaves the
        # file (a site's own of the same name must never go), so each file a role writes
        # carries one: ansible_managed or roles/<name> in its text, or deepops in its path.
        def norm(text):
            return " ".join(str(text).replace('"', "").replace("'", "").split())

        used = set()
        for name in REGISTRY:
            role = ROOT / "roles" / components.component_role(REGISTRY, name)
            items = str((yaml.safe_load((role / "vars/main.yml").read_text()) or {}).get(f"{name}_items", ""))
            # file:PATH literals, and 'file:' ~ setting in an expression.
            files = {norm(f) for f in re.findall(r"file:([^'\",\]\n]+)", items)} | {
                norm(f"{{{{ {v} }}}}")
                for v in re.findall(r"'file:'\s*~\s*([a-z_][a-z0-9_]*)\b(?!\s*~)", items)
            }
            for path in tracked(
                f"{role.relative_to(ROOT)}/tasks/*.yml", f"{role.relative_to(ROOT)}/tasks/*.yaml"
            ):
                for task, args, module in _writes(path):
                    if norm(args.get("dest", "")) not in files:
                        continue
                    dest = norm(args["dest"])
                    if marks.named_deepops(dest) or args.get("remote_src"):
                        continue
                    if dest in UNMARKABLE:
                        used.add(dest)
                        continue
                    if "content" in args:
                        text = str(args["content"])
                        if not re.sub(r"\{\{.*?\}\}", "", text).strip():
                            continue  # all of it rendered at run time
                    else:
                        folder = "templates" if module.endswith("template") else "files"
                        defaults = yaml.safe_load((role / "defaults/main.yml").read_text()) or {}
                        # A src named by a setting reads that setting's default.
                        src = re.sub(
                            r"\{\{\s*(\w+)\s*\}\}",
                            lambda m: str(defaults.get(m[1], m[0])),
                            str(args["src"]),
                        )
                        src = src.removeprefix(f"{folder}/")
                        text = (role / folder / src).read_text(errors="replace")
                    with self.subTest(component=name, file=dest):
                        self.assertTrue(
                            marks.MARK.search(text) or "ansible_managed" in text,
                            "write ansible_managed (or roles/<name>) into it",
                        )
        self.assertEqual(sorted(set(UNMARKABLE) - used), [], "no longer written: drop it from UNMARKABLE")


class Desired(unittest.TestCase):
    GROUPS = {
        "slurm-master": ["m1", "m2"],
        "slurm-node": ["n1"],
        "kube_control_plane": ["k1"],
        "k8s_cluster": ["k1", "n1"],
    }
    REG = {
        "srv": {"rules": [{"switch": True, "group": "slurm-master", "first": True}]},
        "cli": {
            "rules": [{"switch": "False", "group": "slurm-node"}, {"switch": "true", "group": "k8s_cluster"}]
        },
        "dep": {"rules": [], "needs": []},
        "top": {"rules": [{"switch": True, "group": "slurm-node"}], "needs": ["dep"]},
    }

    def test_switch_group_first_and_needs(self):
        want = lambda host: components.components_desired(self.REG, self.GROUPS, host)  # noqa: E731
        self.assertEqual(want("m1")["srv"], "present")
        self.assertEqual(want("m2")["srv"], "absent", "only the group's first host")
        self.assertEqual(want("n1")["cli"], "present", "either deploy's rule keeps it")
        self.assertEqual(
            (want("n1")["dep"], want("k1")["dep"]), ("present", "absent"), "needed by a present one"
        )

    def test_one_component_asked_for_alone_is_what_the_whole_map_says(self):
        """Every component of the registry, over made-up sites: any switches, groups, clusters, a failover
        group, removals, hardware, platforms and what the site manages."""
        rnd = random.Random(7)
        names, groups = (
            sorted(REGISTRY),
            sorted({r["group"] for c in REGISTRY.values() for r in c.get("rules") or []}),
        )
        explicit = [n for n in names if REGISTRY[n].get("removal") == "explicit"]
        hosts, said = [f"h{i}" for i in range(9)], set()
        for _ in range(150):
            odds = rnd.random()
            site = {
                n: {
                    **c,
                    "rules": [{**r, "switch": rnd.random() < odds} for r in c.get("rules") or []],
                    **({"managed": rnd.random() < 0.8} if "managed" in c else {}),
                }
                for n, c in REGISTRY.items()
            }
            here = {
                "groups": {g: rnd.sample(hosts, rnd.randint(0, 9)) for g in [*groups, "failover"]},
                "host": rnd.choice(hosts),
                "removals": rnd.sample(explicit, rnd.randint(0, 3)),
                "facts": rnd.choice(
                    [
                        None,
                        {},
                        {"gpus": {"count": 8}, "bmc": {"present": True}, "infiniband": {"present": True}},
                    ]
                ),
                "pending": rnd.choice(["all", (), rnd.sample(names, 9)]),
                "clusters": [hosts[:4], hosts[4:7], [hosts[7]]],
            }
            whole = components.components_desired(site, **here)
            self.assertEqual({n: components.component_desired(site, n, here) for n in names}, whole)
            said |= set(whole.values())
        self.assertEqual(said, {"present", "absent", "kept", "unmanaged"})

    def test_a_cycle_and_an_unknown_name_are_said(self):
        here = {
            "groups": self.GROUPS,
            "host": "n1",
            "removals": (),
            "facts": None,
            "pending": (),
            "clusters": None,
        }
        ring = {"a": {"rules": [], "needs": ["b"]}, "b": {"needs": ["c"]}, "c": {"needs": ["a"]}, "d": {}}
        for name in "abc":
            with self.assertRaisesRegex(Exception, "needs: a cycle, "):
                components.component_desired(ring, name, here)
        with self.assertRaisesRegex(Exception, "a.needs: a cycle, a -> b -> c -> a"):
            components.components_desired(ring, self.GROUPS, "n1")
        with self.assertRaisesRegex(Exception, "the registry has no component nosuch"):
            components.component_desired(self.REG, "nosuch", here)
        with self.assertRaisesRegex(Exception, "needs: unknown component gone"):
            components.component_desired({"a": {"needs": ["gone"]}}, "a", here)
        with self.assertRaisesRegex(Exception, "deepops_component_removals: srv is not a component with"):
            components.component_desired(self.REG, "dep", {**here, "removals": ["srv"]})

    def test_the_map_has_each_component_and_is_asked_for_one_at_a_time(self):
        """Of a mapping Ansible works out the entry that is asked for; whoever reads all of it takes
        deepops_component_states, worked out once: one after the other they cost ten times as much."""
        given = yaml.safe_load((ROOT / "roles/deploy_defaults/vars/main.yml").read_text())
        want = "{{{{ deepops_component_registry | component_desired('{}', deepops_component_here) }}}}"
        lines = [
            f'  {name}: "{want.format(name)}"'
            for name in REGISTRY
            if given["deepops_components"].get(name) != want.format(name)
        ]
        self.assertEqual(
            lines, [], "put these lines under deepops_components (roles/deploy_defaults/vars/main.yml)"
        )
        self.assertEqual(
            sorted(given["deepops_components"].keys() - REGISTRY.keys()), [], "in no registry: drop it"
        )
        one = re.compile(r"\bdeepops_components\b(?: \| default\(\{\}\)\))?(?:\.\w+|\[)")
        whole, asked = [], 0
        for path in tracked("roles", "playbooks", "config.example"):
            if path.suffix not in (".yml", ".yaml", ".j2") or "molecule" in path.parts or not path.is_file():
                continue
            text = path.read_text(errors="replace")
            if "deepops_components" not in text:
                continue
            parsed = settings.load(text) if path.suffix != ".j2" else None
            for expression in settings.JINJA.findall(text) if parsed is None else settings.evaluated(parsed):
                named = len(one.findall(expression))
                asked += named
                if len(re.findall(r"(?<!\.)\bdeepops_components\b(?!\.fact)", expression)) > named:
                    whole.append(f"{path.relative_to(ROOT)}: {' '.join(expression.split())[:120]}")
        self.assertGreater(asked, 100)
        self.assertEqual(
            whole, [], "ask for one (deepops_components.<name>), or take deepops_component_states"
        )

    def test_first_cluster_is_the_groups_first_host_in_each_slurm_cluster(self):
        """Several Slurm clusters in one inventory each have once what first: cluster
        names (node recovery, the software tree); hosts of no cluster count as one more.
        Without the clusters the rule is refused, not read as the inventory's first host."""
        groups = {"slurm-master": ["a", "b", "c", "x"], "slurm-node": ["a", "b", "c"]}
        reg = {"once": {"rules": [{"switch": True, "group": "slurm-master", "first": "cluster"}]}}
        clusters = [["a"], ["b", "c"]]
        got = {h: components.components_desired(reg, groups, h, clusters=clusters)["once"] for h in "abcx"}
        self.assertEqual(got, {"a": "present", "b": "present", "c": "absent", "x": "present"})
        self.assertEqual(
            components.component_hosts(reg, groups, "once", clusters=[["a", "b", "c", "x"]]), ["a"]
        )
        with self.assertRaisesRegex(Exception, "first: cluster needs clusters"):
            components.components_desired(reg, groups, "a")
        bad = {"once": {"rules": [{"switch": True, "group": "slurm-master", "first": "yes"}]}}
        with self.assertRaisesRegex(Exception, "first is true, cluster, lone or failover"):
            components.components_desired(bad, groups, "a", clusters=clusters)

    def test_first_lone_is_each_host_that_is_a_slurm_cluster_by_itself(self):
        groups = {"slurm-master": ["a", "b", "c", "x"]}
        reg = {"own": {"rules": [{"switch": True, "group": "slurm-master", "first": "lone"}]}}
        self.assertEqual(components.component_hosts(reg, groups, "own", clusters=[["a"], ["b", "c"]]), ["a"])
        with self.assertRaisesRegex(Exception, "first: lone needs clusters"):
            components.component_hosts(reg, groups, "own")

    def test_a_switch_is_read_as_ansibles_bool_filter_reads_it(self):
        # "y" is true to a module argument but coerced to false by the bool filter the
        # roles' own gates use; read as off it removed an implicit-removal component.
        for word, on in (("yes", True), ("ON", True), ("1", True), (1, True), ("no", False), (0, False)):
            reg = {"c": {"rules": [{"switch": word, "group": "slurm-node"}]}}
            with self.subTest(word=word):
                self.assertEqual(components.components_desired(reg, self.GROUPS, "n1")["c"],
                                 "present" if on else "absent")  # fmt: skip
        for wrong in ("y", "t", "enabled", "", None, "2"):
            for reg in ({"c": {"rules": [{"switch": wrong, "group": "slurm-node"}]}},
                        {"c": {"rules": [], "managed": wrong}}):  # fmt: skip
                with (
                    self.subTest(wrong=wrong, reg=reg),
                    self.assertRaisesRegex(Exception, "c.*not a boolean"),
                ):
                    components.components_desired(reg, self.GROUPS, "k1")

    def test_a_role_not_ported_here_keeps_what_it_never_installed(self):
        """A role pending on the host's platform never ran there (roles/platforms): absent
        would run its unported removal for nothing, so it is kept; present stays present,
        and its platform check stops the play."""
        reg = {
            "top": self.REG["top"],
            "dep": self.REG["dep"],
            "cli": {"rules": [{"switch": False, "group": "slurm-node"}], "role": "cli_role"},
        }
        want = components.components_desired
        self.assertEqual(want(reg, self.GROUPS, "n1", pending=["cli_role"])["cli"], "kept")
        self.assertEqual(want(reg, self.GROUPS, "n1", pending=["cli"])["cli"], "absent", "by its role's name")
        self.assertEqual(want(reg, self.GROUPS, "n1", pending="all")["top"], "present")
        self.assertEqual(want(reg, self.GROUPS, "k1", pending="all")["top"], "kept")
        self.assertEqual(want(reg, self.GROUPS, "k1")["top"], "absent")

    def test_a_role_acts_where_one_of_its_components_is_not_kept(self):
        reg = {"a": {"role": "r"}, "b": {"role": "r"}, "c": {}}
        acts = components.component_role_acts
        self.assertTrue(acts({"a": "kept", "b": "absent", "c": "kept"}, reg, "r"))
        self.assertFalse(acts({"a": "kept", "b": "unmanaged", "c": "present"}, reg, "r"))
        self.assertFalse(acts({"a": "present", "b": "present", "c": "kept"}, reg, "c"))
        self.assertTrue(acts({}, reg, "sshd"), "a role no component names always acts")

    def test_explicit_removal_keeps_until_named(self):
        reg = {"drv": {"rules": [{"switch": True, "group": "slurm-node"}], "removal": "explicit"}}
        want = components.components_desired
        self.assertEqual(want(reg, self.GROUPS, "n1")["drv"], "present")
        self.assertEqual(want(reg, self.GROUPS, "k1")["drv"], "kept", "a rule that stops holding keeps it")
        self.assertEqual(want(reg, self.GROUPS, "k1", ["drv"])["drv"], "absent", "named: removed")
        self.assertEqual(want(reg, self.GROUPS, "n1", ["drv"])["drv"], "present", "named: kept where wanted")
        for wrong in (["typo"], ["plain"]):
            with self.subTest(removals=wrong), self.assertRaises(Exception):
                want({**reg, "plain": {"rules": []}}, self.GROUPS, "n1", wrong)

    def test_a_site_managed_component_is_left_alone_in_every_phase(self):
        reg = {
            "eng": {"rules": [], "removal": "explicit", "managed": "False"},
            "app": {"rules": [{"switch": True, "group": "slurm-node"}], "needs": ["eng"]},
        }
        state = components.components_desired(reg, self.GROUPS, "n1")["eng"]
        self.assertEqual(state, "unmanaged", "even where a present component needs it")
        for phase in components.PHASES:
            self.assertEqual(components.component_phase(state, phase), "kept", phase)

    def test_a_retired_component_is_absent_everywhere_unless_the_site_manages_it(self):
        reg = {
            "old": {"retired": "replaced by new, 2026-11"},
            "drv": {"retired": "gone, 2026-11", "removal": "explicit"},
            "own": {"retired": "gone, 2026-11", "managed": False},
        }
        for host in ("m1", "n1", "k1"):
            want = components.components_desired(reg, self.GROUPS, host)
            self.assertEqual((want["old"], want["drv"], want["own"]), ("absent", "absent", "unmanaged"))
        self.assertEqual(components.component_hosts(reg, self.GROUPS, "old"), [])
        self.assertEqual(components.component_phase("absent", "install"), "kept", "installs nothing")
        # Its role never ran where it is pending (roles/platforms stopped it): nothing to
        # remove there, so the removal does not stop the play on that platform.
        want = components.components_desired(reg, self.GROUPS, "n1", pending=["old"])
        self.assertEqual((want["old"], want["drv"]), ("kept", "absent"))
        self.assertEqual(components.components_desired(reg, self.GROUPS, "n1", pending="all")["old"], "kept")
        rule = [{"switch": True, "group": "slurm-node"}]
        for bad in (
            {"old": {"retired": ""}},
            {"old": {"retired": "x", "rules": rule}},
            {"old": {"retired": "x", "needs": ["dep"]}, "dep": {"rules": []}},
            {"old": {"retired": "x"}, "app": {"rules": rule, "needs": ["old"]}},
        ):
            with self.subTest(registry=bad):
                self.assertTrue(components.check(bad))

    def test_a_host_without_a_record_has_no_items(self):
        """component_record_read is {} there, whose ['items'] is the dict's own method: no
        default replaces it, and the task fails on a fresh host (2026-12-10; three more
        places)."""
        wrong = [
            str(path.relative_to(ROOT))
            for pattern in ("roles/**/*.yml", "roles/**/*.j2", "playbooks/**/*.yml")
            for path in tracked(pattern)
            if re.search(r"component_record_read\['items'\]\s*\|\s*default", path.read_text())
        ]
        self.assertEqual(wrong, [], "read them with .get('items', {})")

    def test_require_installs_unless_the_site_manages_it(self):
        self.assertEqual([components.component_phase(s, "require") for s in ("absent", "kept", "present")],
                         ["present"] * 3)  # fmt: skip

    def test_phases(self):
        phase = components.component_phase
        self.assertEqual([phase(s) for s in ("present", "absent", "kept")], ["present", "absent", "kept"])
        self.assertEqual([phase(s, "install") for s in ("present", "absent")], ["present", "kept"])
        self.assertEqual(
            [phase(s, "remove") for s in ("present", "absent", "kept")], ["kept", "absent", "kept"]
        )
        with self.assertRaises(Exception):
            phase("present", "later")

    def test_component_hosts_follow_the_map(self):
        hosts = components.component_hosts
        self.assertEqual(hosts(self.REG, self.GROUPS, "srv"), ["m1"])
        self.assertEqual(hosts(self.REG, self.GROUPS, "dep"), hosts(self.REG, self.GROUPS, "top"))
        self.assertEqual(hosts(self.REG, self.GROUPS, "cli"), ["n1", "k1"], "inventory order, either deploy")

    def test_a_component_no_rule_wants_is_on_no_host_another_may_ask(self):
        """Left alone (removal: explicit) says that a deploy takes nothing away, not that something
        is there: a cluster bot asked for the bans of a server without fail2ban, and the playbook
        it named changed nothing."""
        reg = {
            "bans": {
                "rules": [{"switch": False, "group": "g"}, {"switch": True, "group": "h"}],
                "removal": "explicit",
            }
        }
        groups = {"all": ["a", "b"], "g": ["a"], "h": ["b"]}
        self.assertEqual(components.components_desired(reg, groups, "a"), {"bans": "kept"})
        self.assertEqual(components.component_hosts(reg, groups, "bans"), ["b"])

    def test_component_hosts_is_the_map_of_each_host(self):
        """component_hosts works out only the rules that bear on its component, for every
        host at once; the answer is what the whole map of each host says of it."""
        rng = random.Random(20261226)
        groups = {"all": list("abcdef"), "g": list("abc"), "h": list("cde"), "i": ["f"], "none": []}
        names = [f"c{i}" for i in range(9)]
        kinds = {"gpus": {"count": 1}, "bmc": {"present": True}, "infiniband": {"present": True}}
        for _ in range(400):
            reg = {}
            for i, name in enumerate(names):
                c = reg[name] = {
                    "rules": [
                        {
                            "switch": rng.random() < 0.6,
                            "group": rng.choice(list(groups)),
                            "first": rng.random() < 0.3,
                        }
                        for _ in range(rng.randrange(3))
                    ],
                    "needs": rng.sample(names[:i], min(i, rng.randrange(3))),
                    "not_with": rng.sample(names, rng.randrange(2)),
                }
                if rng.random() < 0.3:
                    c["removal"] = "explicit"
                if rng.random() < 0.2:
                    c["managed"] = False
                if rng.random() < 0.3:
                    c["hardware"] = rng.choice(list(kinds))
            removals = [n for n in names if reg[n].get("removal") and rng.random() < 0.5]
            facts = {h: {k: rng.choice([v, {}]) for k, v in kinds.items()} for h in groups["all"]}
            for name in names:
                hosts = components.component_hosts(reg, groups, name, facts)
                own = facts if "hardware" in reg[name] else {}
                self.assertEqual(
                    hosts,
                    [h for h in groups["all"]
                     if components.components_desired(reg, groups, h, removals, own.get(h))[name] == "present"],
                    (name, reg),
                )  # fmt: skip

    def test_component_hosts_reads_each_switch_that_bears_on_it_once(self):
        """A switch is a template to Ansible, worked out at each read: the whole registry's
        for each of 31 hosts took 0.3 s at each mention of a setting."""
        read = []

        class Rule(dict):
            def __getitem__(self, key):
                if key == "switch":
                    read.append(self["group"])
                return super().__getitem__(key)

        def rule(group):
            return Rule(switch=True, group=group)

        reg = {
            "asked": {"rules": [rule("a")], "not_with": ["rival"]},
            "needs_it": {"rules": [rule("b")], "needs": ["asked"]},
            "rival": {"rules": [rule("c")]},
            "other": {"rules": [rule("d")]},
        }
        groups = {"a": ["h1", "h2"], "b": ["h3"], "c": ["h2"], "d": ["h1", "h4"]}
        self.assertEqual(components.component_hosts(reg, groups, "asked"), ["h1", "h3"])
        self.assertEqual(sorted(read), ["a", "b", "c"])

    def test_the_hardware_a_host_lacks_is_said_with_its_fact(self):
        needs = {"toolkit": "gpus", "ipmi": "bmc", "rdma": "infiniband"}
        local = {"gpus": {"count": 0}, "bmc": {"present": True}}
        self.assertEqual(
            components.hardware_lacking(needs, local), {"toolkit": {"kind": "gpus", "fact": {"count": 0}}},
            "had: no note; not read: not known",
        )  # fmt: skip
        self.assertEqual(components.hardware_lacking(needs, {}), {})

    def test_a_role_that_records_nothing_to_install_names_the_hardware(self):
        """roles/component_record tasks_from: nothing, for want of GPUs: the registry says so,
        or the host would be asked for its image's version, and one that gets a GPU missed."""
        found = set()
        for path in tracked("roles/*/tasks/*.yml"):
            text = path.read_text()
            for m in re.finditer(r"tasks_from: nothing\n(?:.*\n){1,3}?\s+component_record_name: (\w+)", text):
                found.add(m.group(1))
        self.assertGreaterEqual(found, {"nvidia_driver", "nvidia_container_toolkit", "dcgm"})
        self.assertEqual({n for n in found if REGISTRY[n].get("idle_without") != "gpus"}, set())

    def test_hardware_makes_a_component_present_only_where_the_host_has_it(self):
        # The IPMI exporter's role skipped a host without /dev/ipmi0 and the DCGM
        # exporter's one without GPUs, while the map still had Prometheus scrape both:
        # ExporterDown fired there forever.
        reg = {
            "gpu": {"rules": [{"switch": True, "group": "slurm-node"}], "hardware": "gpus", "needs": ["dep"]},
            "bmc": {"rules": [{"switch": True, "group": "k8s_cluster"}], "hardware": "bmc"},
            "dep": {"rules": []},
        }
        facts = {"n1": {"gpus": {"count": 8}, "bmc": {"present": True}}, "k1": {"gpus": {"count": 0}}}
        want = lambda host: components.components_desired(reg, self.GROUPS, host, (), facts.get(host, {}))  # noqa: E731
        self.assertEqual((want("n1")["gpu"], want("n1")["dep"], want("n1")["bmc"]), ("present",) * 3)
        self.assertEqual((want("k1")["bmc"], want("k1")["gpu"]), ("absent", "absent"))
        # Without it, nothing it would have needed comes either.
        self.assertEqual(
            components.components_desired(reg, self.GROUPS, "n1", (), {"gpus": {"count": 0}})["dep"], "absent"
        )
        # The targets read each host's own facts as a run read them from it (peer_read);
        # a host not read, or read without every hardware fact, is unknown: without the
        # hardware, or with unknown="present" with every kind (a caller keeping what it
        # knew of it).
        known = {h: {"infiniband": {"present": False}, "bmc": {"present": False}, "gpus": {}, **f}
                 for h, f in facts.items()}  # fmt: skip
        self.assertEqual(components.component_hosts(reg, self.GROUPS, "gpu", known), ["n1"])
        self.assertEqual(components.component_hosts(reg, self.GROUPS, "bmc", known), ["n1"])
        self.assertEqual(components.component_hosts(reg, self.GROUPS, "bmc", {}), [])
        self.assertEqual(components.component_hosts(reg, self.GROUPS, "gpu", facts), [])
        self.assertEqual(components.component_hosts(reg, self.GROUPS, "gpu", {}, "present"), ["n1"])
        self.assertEqual(components.component_hosts(reg, self.GROUPS, "bmc", {"n1": known["n1"]}, "present"),
                         ["n1", "k1"])  # fmt: skip
        with self.assertRaisesRegex(Exception, "facts read from them"):
            components.component_hosts(reg, self.GROUPS, "gpu")
        with self.assertRaisesRegex(Exception, "absent or present"):
            components.component_hosts(reg, self.GROUPS, "gpu", {}, "kept")
        self.assertTrue(components.check({"x": {"rules": [], "hardware": "tpu"}}))
        self.assertTrue(components.check({"x": {"rules": [], "idle_without": "tpu"}}))
        self.assertTrue(components.check({"x": {"rules": [], "hardware": "gpus", "idle_without": "gpus"}}))

    def test_the_exporters_name_what_their_roles_need(self):
        self.assertEqual(REGISTRY["dcgm_exporter"].get("hardware"), "gpus")
        self.assertEqual(REGISTRY["ipmi_exporter"].get("hardware"), "bmc")
        template = (ROOT / "roles/prometheus/templates/deepops-exporters.yml").read_text()
        self.assertIn("exporter.component, _prometheus_hardware, clusters=slurm_clusters)", template)
        self.assertNotIn("hostvars", template)
        here = yaml.safe_load((ROOT / "roles/deploy_defaults/vars/main.yml").read_text())[
            "deepops_component_here"
        ]
        self.assertIn("ansible_facts.ansible_local", here["facts"])
        # The roles gate on nothing else: no fact of their own that could disagree.
        for role in ("nvidia-dcgm-exporter", "prometheus-ipmi-exporter"):
            text = (ROOT / f"roles/{role}/tasks/present.yml").read_text()
            self.assertNotIn("has_gpus", text)
            self.assertNotIn("Skip hosts", text)

    def test_the_targets_keep_a_host_not_read_and_drop_one_read_without_the_hardware(self):
        """A run limited with -l saw no GPUs on the nodes it left out, and Prometheus lost
        every DCGM target: the targets come from the facts read in the run,
        and a host not read keeps what the file in place gave it."""
        import jinja2
        from ansible.plugins.filter.core import FilterModule as Core

        spec = importlib.util.spec_from_file_location("machines_f", ROOT / "plugins/filter/machines.py")
        machines_f = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(machines_f)
        env = jinja2.Environment(extensions=["jinja2.ext.do"])
        env.filters.update(Core().filters())
        env.filters.update(machines_f.FilterModule().filters())
        env.filters["component_hosts"] = components.component_hosts
        env.filters["comment"] = lambda text: "# " + text
        reg = {"gpu": {"rules": [{"switch": True, "group": "slurm-node"}], "hardware": "gpus"}}
        groups = {"slurm-node": ["n1", "n2", "n3", "n4"], "all": ["n1", "n2", "n3", "n4"]}
        no_gpu = {"gpus": {"count": 0}, "bmc": {"present": False}, "infiniband": {"present": False}}
        gpus = {**no_gpu, "gpus": {"count": 8}}
        text = (ROOT / "roles/prometheus/templates/deepops-exporters.yml").read_text()
        out = env.from_string(text).render(
            ansible_managed="managed", prometheus_exporters=[{"component": "gpu", "port": 9400, "module": "dcgm"}],
            deepops_component_registry=reg, groups=groups, deepops_component_removals=[],
            _prometheus_hardware={"n1": gpus, "n2": no_gpu}, _prometheus_kept={"n3": ["dcgm"], "n4": ["ipmi"]},
            monitoring_scope="cluster", inventory_hostname="m",
        )  # fmt: skip
        self.assertEqual(yaml.safe_load(out)[0]["targets"], ["n1:9400", "n3:9400"])

    def test_order_puts_needs_first(self):
        order = components.components_order(self.REG)
        self.assertLess(order.index("dep"), order.index("top"))


if __name__ == "__main__":
    unittest.main()
