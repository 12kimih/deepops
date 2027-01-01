"""scripts/deepops/component_source.py: the digest of what decides each component on each
host, on a throwaway repository: a role (app) with a template, a filter and a config
file it names; a shared role (helper) it runs one tasks file of; an inert role (check)
it depends on; a second component (other); and the component map."""

import subprocess
import sys
import unittest
import unittest.mock
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import component_source  # noqa: E402
import config_lint  # noqa: E402
import local_scratch  # noqa: E402
import repo_files  # noqa: E402
import settings  # noqa: E402

FILES = {
    "roles/app/meta/main.yml": "dependencies:\n  - role: check\n  - role: globs\n",
    # a role app pulls in that installs its files by a glob and a whole directory
    "roles/globs/tasks/main.yml": """\
- ansible.builtin.copy:
    src: "{{ item }}"
    dest: /opt/mods/
  loop: "{{ query('ansible.builtin.fileglob', role_path ~ '/files/mods/*.py') | sort }}"
- ansible.builtin.copy:
    src: tree/
    dest: /opt/tree/
""",
    "roles/globs/files/mods/a.py": "A = 1\n",
    "roles/globs/files/tree/conf/b.conf": "b\n",
    "roles/globs/files/unused.txt": "u\n",
    "roles/app/defaults/main.yml": (
        'app_version: "1"\napp_setting: plain\napp_key_file: "{{ inventory_dir }}/files/app/key"\n'
    ),
    "roles/app/templates/app.conf.j2": (
        "{{ app_setting | myfilter }} {{ helper_used }} {{ roster }}\n"
        "{{ groups['all'] | map('extract', hostvars) | map(attribute='limits', default={}) | list }}\n"
        "{# roster_unread #}\n"
    ),
    "roles/app/tasks/main.yml": """\
- ansible.builtin.include_role:
    name: helper
    tasks_from: setup
- ansible.builtin.template:
    src: app.conf.j2
    dest: /etc/app.conf
  when:
    - inventory_hostname in deepops_component_registry | component_hosts(groups, 'app')
    - deepops_platforms | length > 0
- ansible.builtin.include_role:
    name: component_record
  vars:
    component_record_name: app
    component_record_action: present
    component_record_version: "{{ app_version }}"
""",
    "roles/check/tasks/main.yml": "- ansible.builtin.assert:\n    that: check_list | length > 0\n",
    "roles/check/vars/main.yml": "check_list: [a]\n",
    "roles/helper/defaults/main.yml": 'helper_used: "{{ helper_inner }}"\nhelper_inner: "1"\nhelper_unused: "2"\n',
    "roles/helper/vars/main.yml": (
        "deepops_component_registry:\n  app: {group: all}\n  other: {group: all}\n"
        "deepops_platforms:\n"
        "  p1: {name: P1, facts: {distribution: X}, pending: [other]}\n"
        "  p2: {name: P2, facts: {distribution: Y}, pending: all}\n"
    ),
    "roles/helper/tasks/setup.yml": "- ansible.builtin.copy:\n    src: setup.txt\n    dest: /tmp/x\n",
    "roles/helper/tasks/other.yml": "- ansible.builtin.copy:\n    src: other.txt\n    dest: /tmp/y\n",
    "roles/helper/files/setup.txt": "setup\n",
    "roles/helper/files/other.txt": "other\n",
    "roles/other/tasks/main.yml": """\
- ansible.builtin.include_role:
    name: component_record
  vars:
    component_record_name: other
    component_record_action: present
""",
    "roles/component_record/tasks/main.yml": "- ansible.builtin.debug:\n    msg: record\n",
    # a role app never runs: its settings reach app only as config values
    "roles/roster/defaults/main.yml": "roster: {}\nlimits: {}\nroster_unread: 1\n",
    "plugins/filter/used.py": "class FilterModule:\n    def filters(self):\n        return {'myfilter': str}\n",
    "plugins/filter/unused.py": "class FilterModule:\n    def filters(self):\n        return {'notused': str}\n",
    "playbooks/app.yml": "- hosts: all\n  roles:\n    - app\n",
    "playbooks/other.yml": "- hosts: all\n  roles:\n    - other\n",
}
CONFIG = {
    "inventory": "[g]\nn1\n[rest]\nn2\n",
    "group_vars/g.yml": "app_setting: special\n",
    "files/app/key": "k1\n",
    "group_vars/all.yml": "roster: \"{{ roster_source.people }}\"\nroster_source: \"{{ lookup('file', inventory_dir ~ '/people.yml') | from_yaml }}\"\nroster_unread: 2\n",
    "people.yml": "people: {kim: {}}\n",
    "host_vars/n2": "limits: {/data: 2T}\n",
}


def git(cwd, *args):
    env = {**settings.CLEAN_ENV, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd, env=env, check=True, capture_output=True, text=True,
    ).stdout.strip()  # fmt: skip


class Reads(unittest.TestCase):
    def test_an_expression_ends_where_its_braces_close(self):
        """Read to the first }}, podman's ID ranges ended inside a mapping: the two settings
        after it were nobody's, and a change of either put no host behind."""
        for text, found in (
            (
                "{{ a | combine({'k': {'u': b}}) | f(c) }} x {{ d }}",
                {"a", "b", "c", "d", "combine", "f", "k", "u"},
            ),
            ("{{ '}}' ~ e }}", {"e"}),
            ("{% if g %}it's{% endif %} {{ h }}'s", {"if", "g", "endif", "h"}),
            ("{{ unclosed's }} {{ i }}", {"unclosed", "s", "i"}),
        ):
            with self.subTest(text=text):
                self.assertEqual(settings.evaluated_words(text), found)

    def test_a_comment_or_a_path_names_no_setting(self):
        words = settings.evaluated_words
        self.assertEqual(words("{{ 'playbooks/generic/people.yml' if kind == 'none' else other }}"),
                         {"if", "kind", "none", "else", "other"})  # fmt: skip
        self.assertEqual(
            words("{{ a ~ '/' ~ b ~ '/c' }} {{ lookup('vars', 'd') }}"), {"a", "b", "lookup", "vars", "d"}
        )

    def test_a_check_leaves_nothing_on_a_host(self):
        closure = component_source.Closure(settings.Tree(ROOT))
        for rel in component_source.CHECKS:
            self.assertTrue((ROOT / rel).is_file(), rel)
        for component in ("sshd", "chrony"):
            files = {
                line.split()[0]
                for line in closure.code(component, component_source.recorded(closure.tree)[component])[1]
            }
            self.assertNotIn("scripts/deepops/component_source.py", files)
            self.assertEqual(files & set(component_source.CHECKS), set())

    def test_who_reads_only_the_holders_of_a_role(self):
        reads = component_source.roles_read
        self.assertEqual(
            reads(
                ["{{ people | people_with_role('admin') }}", "{{ people | default({}) | people_uids('x') }}"]
            ),
            {"admin", "x"},
        )
        self.assertEqual(reads(["{{ people_admins | length }}"]), set())
        self.assertIsNone(reads(["{{ people | people_with_role('admin') }}", "{{ people | list }}"]))
        self.assertIsNone(reads(["{{ people | people_with_role(role) }}"]), "a role no one can tell here")


class SharedDefaults(unittest.TestCase):
    """The roles many components read settings of (deploy_defaults, platforms,
    people_defaults, the paths roles) hold hundreds of them, changed many times a day. Each
    is changed here, in this repository, and what moves is held to what the roles read,
    found another way: every name a role's files evaluate, and every name those settings'
    values read, to any depth. Who reads a setting moves with it; who does not stays."""

    # Taken entry by entry, or not at all (Closure.code), each below or in Digest.
    BY_ENTRY = {
        component_source.REGISTRY,
        component_source.PLATFORMS,
        component_source.PEOPLE,
        component_source.STATES,
        *component_source.STATES_TOGETHER,
    }

    @classmethod
    def setUpClass(cls):
        cls.tree = settings.Tree(ROOT)
        cls.closure = component_source.Closure(cls.tree)
        cls.shared = sorted(
            r for r in {PurePosixPath(p).parts[1] for p in cls.closure.files if p.startswith("roles/")}
            if r in ("deploy_defaults", "platforms", "people_defaults") or r.endswith("_paths")
        )  # fmt: skip
        cls.components = component_source.recorded(cls.tree)

    def lines(self, closure):
        """{component: {what is hashed: its hash}}."""
        return {
            c: dict(line.rsplit(" ", 1) for line in closure.code(c, role)[1])
            for c, role in self.components.items()
        }

    def test_a_changed_setting_moves_who_reads_it_and_nobody_else(self):
        changed, entries = component_source.Closure(self.tree), {}
        for role in self.shared:
            entries.update(self.closure.entries(role))

        def every_setting_changed(role, own=changed.entries):
            # Each value still reads what it read, and is another one.
            return {
                n: (rel, value if role not in self.shared or n in self.BY_ENTRY else [value, f"changed {n}"])
                for n, (rel, value) in own(role).items()
            }

        changed.entries = every_setting_changed
        was, now = self.lines(self.closure), self.lines(changed)
        self.assertGreater(len(entries), 400)
        words, defaults, metas = config_lint.role_words(), {}, config_lint.role_closures()

        def brought(role):
            """Every role that comes with ROLE: what its tasks run, and their dependencies."""
            return {d for r in {role, *self.closure.reached(role)} for d in metas.get(r, {r})}

        for role in {r for role in self.components.values() for r in brought(role)}:
            for name, (_, value) in self.closure.entries(role).items():
                defaults.setdefault(name, set()).update(settings.names_read(value))

        registry = self.closure.entries("deploy_defaults")[component_source.REGISTRY][1]

        def reads(roles, component, more=()):
            """The names ROLES' files evaluate and MORE, and what the settings of those read:
            of the component map, what the entry of COMPONENT does."""
            found, todo = set(), set(more).union(*(words.get(r, set()) for r in roles))
            while todo:
                name = todo.pop()
                found.add(name)
                if name == component_source.REGISTRY:
                    todo |= settings.names_read(registry.get(component)) - found
                elif name not in self.BY_ENTRY:
                    todo |= defaults.get(name, set()) - found
            return found

        missed, moved_for_nothing = [], []
        for component, role in self.components.items():
            self.assertEqual(was[component].keys(), now[component].keys(), component)
            moved = {k.rsplit(":", 1)[1] for k, v in now[component].items() if was[component][k] != v}
            reached = self.closure.reached(role)
            ours = {
                n for r in brought(role) & set(self.shared) - {role} for n in self.closure.entries(r)
            } - self.BY_ENTRY
            # The least it must take: what its own role's tasks, templates and handlers name.
            # Of a shared role what its whole run does: its other parts are who includes them's.
            if role in self.closure.shared:
                run = self.closure.whole_run(role)
                least = reads((), component, {w for p in run for w in self.closure.words(p)})
            else:
                least = reads({role}, component)
            missed += [f"{component}: {n}" for n in sorted(least & ours - moved)]
            # The most it may: also what the roles behind it name, and the playbooks.
            files = {p for r in reached for p in self.closure.role_files(r)} | self.closure.playbooks({role})
            files |= set(self.closure.named(files))
            most = reads(brought(role), component, {w for p in files for w in self.closure.words(p)})
            moved_for_nothing += [f"{component}: {n}" for n in sorted(moved - most)]
        self.assertEqual(missed, [], "a change of these reaches the component and does not move it")
        self.assertEqual(moved_for_nothing, [])

    def test_a_components_entry_of_the_map_moves_it_and_a_new_one_nobody(self):
        self.assertIn("deploy_defaults", self.shared)
        for entry, value in (("fail2ban", {"rules": []}), ("no_component_names_this", {"rules": []})):
            changed = component_source.Closure(self.tree)

            def with_entry(role, own=changed.entries, entry=entry, value=value):
                out = own(role)
                if component_source.REGISTRY in out:
                    rel, registry = out[component_source.REGISTRY]
                    out[component_source.REGISTRY] = (rel, {**registry, entry: value})
                return out

            changed.entries = with_entry
            was, now = self.lines(self.closure), self.lines(changed)
            moved = {c for c in now if was[c] != now[c]}
            with self.subTest(entry=entry):
                self.assertEqual(entry in moved, entry in self.components)
                if entry not in self.components:
                    self.assertEqual(moved, set())

    def test_a_whole_deploy_a_playbook_imports_counts_for_nobody(self):
        """warewulf-image.yml imports slurm-cluster.yml and applies facts: each
        line of a playbook put facts behind on every host."""
        self.assertIn("playbooks/provisioning/warewulf-image.yml", self.closure.playbooks({"warewulf"}))
        for role in ("facts", "warewulf", "component_record"):
            with self.subTest(role=role):
                self.assertEqual(self.closure.playbooks({role}) & set(repo_files.DEPLOYS), set())
        self.assertNotIn("playbooks/generic/journald.yml", self.closure.playbooks({"facts"}))


class Digest(unittest.TestCase):
    def setUp(self):
        self.base = local_scratch.directory("component-source")
        self.addCleanup(local_scratch.remove, self.base)
        self.repo, self.config = self.base / "repo", self.base / "config"
        for root, files in ((self.repo, FILES), (self.config, CONFIG)):
            for rel, text in files.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(text)
        git(self.base, "init", "-q", str(self.repo))
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "start")

    def digests(self, rev=None):
        tree = settings.Tree(self.repo, rev=rev)
        config = settings.Config(settings.site_tree(self.config))
        return component_source.Sources(tree, config, settings.owners(tree, private=True)).all()

    def edit(self, rel, old, new, root=None):
        path = (root or self.repo) / rel
        text = path.read_text()
        self.assertIn(old, text)
        path.write_text(text.replace(old, new))

    def moved(self, before, after):
        return {(h, c) for h in after for c in after[h] if before[h][c] != after[h][c]}

    def test_the_working_tree_and_its_commit_agree(self):
        self.assertEqual(self.digests(), self.digests("HEAD"))
        self.assertEqual(set(self.digests()["n1"]), {"app", "other", "component_record"})

    def test_a_role_fix_moves_that_component_on_every_host_and_nothing_else(self):
        # The same version, newer code; only the digest tells the hosts apart
        before = self.digests()
        self.edit("roles/app/tasks/main.yml", "dest: /etc/app.conf", "dest: /etc/app.conf\n    mode: '0644'")
        self.assertEqual(self.moved(before, self.digests()), {("n1", "app"), ("n2", "app")})

    def test_a_collection_bump_moves_the_components_that_use_it(self):
        """A new version of a collection put no host behind, though its modules
        are what the tasks run there."""
        pins = self.repo / "roles/requirements.yml"
        pins.write_text(
            "collections:\n  - {name: acme.net, version: 1.0.0}\n  - {name: acme.idle, version: 1.0.0}\n"
        )
        self.edit(
            "roles/app/tasks/main.yml",
            "dest: /etc/app.conf",
            "dest: /etc/app.conf\n- acme.net.link: {name: a}",
        )
        git(self.repo, "add", "-A")
        before = self.digests()
        self.edit("roles/requirements.yml", "acme.idle, version: 1.0.0", "acme.idle, version: 2.0.0")
        self.assertEqual(self.moved(before, self.digests()), set(), "no component names it")
        self.edit("roles/requirements.yml", "acme.net, version: 1.0.0", "acme.net, version: 1.1.0")
        self.assertEqual(self.moved(before, self.digests()), {("n1", "app"), ("n2", "app")})

    def test_what_the_component_runs_counts_and_what_it_does_not_never(self):
        cases = [
            (
                "roles/app/templates/app.conf.j2",
                "{{ helper_used }}",
                "{{ helper_used }}!",
                True,
            ),  # its own template
            (
                "roles/helper/defaults/main.yml",
                'helper_inner: "1"',
                'helper_inner: "9"',
                True,
            ),  # read, at depth
            ("roles/helper/files/setup.txt", "setup", "setup2", True),  # a file the tasks it runs copy
            ("plugins/filter/used.py", "str}", "repr}", True),  # a filter it uses
            ("roles/helper/defaults/main.yml", 'helper_unused: "2"', 'helper_unused: "3"', False),
            ("roles/helper/tasks/other.yml", "/tmp/y", "/tmp/z", False),  # a tasks file it never runs
            ("roles/helper/files/other.txt", "other", "other2", False),
            ("roles/check/vars/main.yml", "[a]", "[a, b]", False),  # an inert role: changes no host
            ("plugins/filter/unused.py", "str}", "repr}", False),
            (
                "roles/helper/vars/main.yml",
                "other: {group: all}",
                "other: {group: g}",
                False,
            ),  # another's entry
            ("roles/helper/vars/main.yml", "app: {group: all}", "app: {group: g}", True),  # its own entry
            # One role added to the platforms' pending lists put every component
            # of every cluster behind
            ("roles/helper/vars/main.yml", "pending: [other]", "pending: [other, third]", False),
            ("roles/helper/vars/main.yml", "pending: [other]", "pending: [other, app]", True),  # its own role
            (
                "roles/helper/vars/main.yml",
                "pending: [other]",
                "pending: [other, helper]",
                True,
            ),  # one it runs
            (
                "roles/helper/vars/main.yml",
                "distribution: X",
                "distribution: Z",
                True,
            ),  # which platform it is
            ("roles/component_record/tasks/main.yml", "record", "record2", False),  # its own digest
            # cluster_tools_lib installs its modules by a fileglob, so no fix
            # to one ever moved a digest
            ("roles/globs/files/mods/a.py", "A = 1", "A = 2", True),  # installed by a fileglob
            ("roles/globs/files/tree/conf/b.conf", "b", "b2", True),  # in a directory copied whole
            ("roles/globs/files/unused.txt", "u", "u2", False),  # named by nothing
        ]
        for rel, old, new, counts in cases:
            with self.subTest(rel=rel, change=new):
                before = self.digests()
                self.edit(rel, old, new)
                try:
                    self.assertEqual(("n1", "app") in self.moved(before, self.digests()), counts)
                finally:  # a failed case leaves the next ones their own fixture
                    self.edit(rel, new, old)

    def test_a_filter_moves_who_names_it_and_a_value_its_default_works_out(self):
        """102 components were behind on every host for a function none of them names."""
        (self.repo / "plugins/filter/used.py").write_text(
            "def inner(x):\n    return str(x)\n\n\ndef mine(x):\n    return inner(x)\n\n\ndef another(x):\n    return x\n\n\n"
            "class FilterModule:\n    def filters(self):\n        return {'myfilter': mine, 'another': another}\n"
        )
        before = self.digests()
        self.edit("plugins/filter/used.py", "return x\n", "return x or 1\n")
        self.assertEqual(self.moved(before, self.digests()), set(), "another function of the file")
        self.edit("plugins/filter/used.py", "str(x)", "str(x or 2)")
        self.assertEqual(self.moved(before, self.digests()), {("n1", "app"), ("n2", "app")})
        self.edit("roles/helper/defaults/main.yml", '"{{ helper_inner }}"', '"{{ helper_inner | another }}"')
        before = self.digests()
        self.edit("plugins/filter/used.py", "return x or 1\n", "return x or 3\n")
        self.assertEqual(
            self.moved(before, self.digests()), {("n1", "app"), ("n2", "app")}, "through a default it reads"
        )

    def test_a_comment_moves_nobody(self):
        before = self.digests()
        self.edit(
            "roles/app/tasks/main.yml",
            "- ansible.builtin.include_role:\n    name: helper",
            "# Why.\n- name: Set up\n  ansible.builtin.include_role:\n    name: helper",
        )
        self.edit("roles/app/defaults/main.yml", "app_setting: plain", "app_setting: plain  # as it is")
        self.edit("roles/helper/tasks/setup.yml", "- ansible", "\n- ansible")
        self.edit("roles/app/templates/app.conf.j2", "{# roster_unread #}", "{# more words #}")
        self.edit("playbooks/app.yml", "- hosts", "# For all\n- hosts")
        self.assertEqual(self.moved(before, self.digests()), set())

    def test_a_state_counts_by_what_it_comes_to_on_the_host(self):
        """deepops_components is worked out from every group and every component's rules: read by its
        text, a host more anywhere, or a rule of another component, put all that ask it behind."""
        managed = self.repo / component_source.MANAGED_FILE
        managed.parent.mkdir(parents=True, exist_ok=True)
        rules = (
            "deepops_component_registry:\n  app:\n    rules: [{switch: true, group: g}]\n"
            "  other:\n    rules: [{switch: true, group: rest}]\n"
            'deepops_component_here: {groups: "{{ groups }}", host: "{{ inventory_hostname }}"}\n'
            'deepops_component_states: "{{ deepops_component_registry | components_desired(**deepops_component_here) }}"\n'
            "deepops_components:\n  app: \"{{ deepops_component_registry | component_desired('app', deepops_component_here) }}\"\n"
        )
        managed.write_text(rules)
        self.edit(
            "roles/other/tasks/main.yml",
            "- ansible",
            "- ansible.builtin.command: x\n  when: deepops_components.app == 'present'\n- ansible",
        )
        git(self.repo, "add", "-A")
        before = self.digests()
        managed.write_text(rules.replace("group: rest", "group: all"))
        self.assertEqual(
            self.moved(before, self.digests()), set(), "the rule of a component nobody asks about"
        )
        managed.write_text(rules.replace("group: g", "group: all"))
        self.assertEqual(self.moved(before, self.digests()), {("n2", "other")}, "app is present on n2 now")

    def test_who_reads_every_state_asks_for_every_one(self):
        ask = component_source.states_asked
        self.assertEqual(
            ask(["deepops_components.app == 'present'", "deepops_components['b']"]), {"app", "b"}
        )
        self.assertEqual(ask(["(deepops_components | default({})).get('c') == 'present'"]), {"c"})
        self.assertIsNone(ask(["deepops_component_states | dict2items"]))
        self.assertIsNone(ask(["deepops_components[some.name]"]), "one that only the host can tell")

    def test_component_record_has_its_own_digest(self):
        before = self.digests()
        self.edit(
            "roles/component_record/tasks/main.yml",
            "ansible.builtin.debug:\n    msg: record",
            "ansible.builtin.command: record",
        )
        self.assertEqual(
            self.moved(before, self.digests()), {("n1", "component_record"), ("n2", "component_record")}
        )

    def test_a_shared_role_has_its_own_digest_and_its_parts_count_for_who_includes_them(self):
        """The cluster_tools package (pulled in whole by eighteen roles) moved
        all eighteen digests at every fix, and the owner was told to run eighteen
        playbooks where any one of them installs the release. A shared role's whole run is
        its own digest; a part a role includes with tasks_from still counts for that role."""
        (self.repo / "roles/globs/tasks/part.yml").write_text(
            "- ansible.builtin.copy:\n    src: part.txt\n    dest: /tmp/p\n"
        )
        (self.repo / "roles/globs/files/part.txt").write_text("p\n")
        self.edit(
            "roles/app/tasks/main.yml",
            "- ansible.builtin.template:",
            "- ansible.builtin.include_role:\n    name: globs\n    tasks_from: part\n- ansible.builtin.template:",
        )
        managed = self.repo / component_source.MANAGED_FILE
        managed.parent.mkdir(parents=True, exist_ok=True)
        managed.write_text("deepops_managed_roles:\n  globs: {kind: shared, playbook: playbooks/app.yml}\n")
        git(self.repo, "add", "-A")  # the tree reads tracked files
        self.assertIn("globs", set(self.digests()["n1"]))
        cases = [
            ("roles/globs/files/mods/a.py", "A = 1", "A = 2", {"globs"}),  # its whole run: its own
            ("roles/globs/files/part.txt", "p", "p2", {"app"}),  # a part app includes: app's
        ]
        for rel, old, new, names in cases:
            with self.subTest(rel=rel):
                before = self.digests()
                self.edit(rel, old, new)
                self.assertEqual({c for _, c in self.moved(before, self.digests())}, names)
                self.edit(rel, new, old)
        closure = component_source.Closure(settings.Tree(self.repo))
        self.assertEqual(closure.pulls("app"), {"globs"})
        self.assertEqual([p for p, _ in closure.shared_playbooks("globs")], ["playbooks/app.yml"])

    def test_what_a_state_file_picked_at_run_time_includes_counts(self):
        """65 roles pick their tasks file by state (include_tasks: "{{ x_state }}.yml");
        what those files included never counted (the cluster_tools_lib command
        and config parts every tool's present.yml includes)."""
        (self.repo / "roles/app/tasks/present.yml").write_text(
            "- ansible.builtin.include_role:\n    name: helper\n    tasks_from: other\n"
        )
        self.edit("roles/app/tasks/main.yml", "- ansible.builtin.template:",
                  '- ansible.builtin.include_tasks: "{{ app_state }}.yml"\n- ansible.builtin.template:')  # fmt: skip
        git(self.repo, "add", "-A")
        before = self.digests()
        self.edit("roles/helper/files/other.txt", "other", "other2")
        self.assertIn(("n1", "app"), self.moved(before, self.digests()))

    def test_the_config_counts_per_host(self):
        before = self.digests()
        self.assertNotEqual(before["n1"]["app"], before["n2"]["app"], "n1's group sets app_setting")
        self.edit("group_vars/g.yml", "special", "special2", root=self.config)
        self.assertEqual(self.moved(before, self.digests()), {("n1", "app")})
        before = self.digests()
        self.edit("files/app/key", "k1", "k2", root=self.config)  # named through inventory_dir
        self.assertEqual(self.moved(before, self.digests()), {("n1", "app"), ("n2", "app")})

    def test_what_it_reads_of_a_role_it_never_runs_counts_by_the_config(self):
        """cluster_tools reads the roster (people, through people_roster and
        people.yml) and every host's disk_quota_filesystems (hostvars), all owned by
        roles it never runs: a change to either never moved its digest."""
        cases = [
            ("people.yml", "kim: {}", "kim: {disk_quota: {/: 1G}}", {"n1", "n2"}),  # through two values
            ("host_vars/n2", "2T", "3T", {"n1", "n2"}),  # another host's, read through hostvars
            ("group_vars/all.yml", "roster_unread: 2", "roster_unread: 3", set()),  # named in a comment only
        ]
        for rel, old, new, hosts in cases:
            with self.subTest(rel=rel, change=new):
                before = self.digests()
                self.edit(rel, old, new, root=self.config)
                self.assertEqual({h for h, c in self.moved(before, self.digests()) if c == "app"}, hosts)
                self.edit(rel, new, old, root=self.config)

    def test_a_default_it_reads_of_an_inert_role_counts(self):
        """Every login leftover kind went to enforce in deploy_defaults, a role
        of defaults and checks alone (inert), and no host's host_evidence moved where the
        config said nothing: the servers kept recording and ended nothing. What an inert
        role does on a host is nothing, but the defaults it gives are what the code reads."""
        path = self.repo / "roles/check/defaults/main.yml"
        path.parent.mkdir(parents=True)
        path.write_text("check_mode: report\ncheck_unread: 1\n")
        self.edit("roles/app/templates/app.conf.j2", "{{ roster }}", "{{ roster }} {{ check_mode }}")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "mode")
        for old, new, counts in (
            ("check_mode: report", "check_mode: enforce", True),
            ("check_unread: 1", "check_unread: 2", False),
        ):
            with self.subTest(change=new):
                before = self.digests()
                self.edit("roles/check/defaults/main.yml", old, new)
                try:
                    self.assertEqual(
                        self.moved(before, self.digests()),
                        {("n1", "app"), ("n2", "app")} if counts else set(),
                    )
                finally:
                    self.edit("roles/check/defaults/main.yml", new, old)

    def test_a_setting_a_default_names_counts_by_the_config(self):
        """The gateway's upstream defaults to grafana_upstream, whose default,
        in a role of defaults alone (inert), names grafana_port: a site's grafana_port
        never moved the gateway's digest, and the deploy left its upstream on the old port."""
        self.edit("roles/app/meta/main.yml", "  - role: check\n", "  - role: check\n  - role: paths\n")
        self.edit(
            "roles/app/defaults/main.yml",
            "app_setting: plain\n",
            'app_setting: plain\napp_upstream: "{{ paths_upstream }}"\n',
        )
        self.edit("roles/app/templates/app.conf.j2", "{{ roster }}", "{{ roster }} {{ app_upstream }}")
        path = self.repo / "roles/paths/defaults/main.yml"
        path.parent.mkdir(parents=True)
        path.write_text('paths_upstream: "127.0.0.1:{{ paths_port }}"\npaths_port: 3000\n')
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "paths")
        before = self.digests()
        (self.config / "host_vars/n1").write_text("paths_port: 3001\n")
        self.assertEqual(self.moved(before, self.digests()), {("n1", "app")})

    def test_the_switch_of_a_component_a_default_names_counts(self):
        """fail2ban lets the cluster bot in from cluster_bot_host, a default
        that names the bot's entry of the component map (component_hosts(groups,
        'cluster_bot')); turning the bot on moved no fail2ban digest, the deploy left
        fail2ban as it was, and the bot was kept out of every host."""
        self.edit(
            "roles/helper/vars/main.yml",
            "other: {group: all}",
            'other: {group: all, switch: "{{ other_on }}"}',
        )
        # in a role of defaults alone, as cluster_bot_host is
        self.edit("roles/app/templates/app.conf.j2", "{{ roster }}", "{{ roster }} {{ check_peer }}")
        path = self.repo / "roles/check/defaults/main.yml"
        path.parent.mkdir(parents=True)
        path.write_text(
            "other_on: false\n"
            "check_peer: \"{{ deepops_component_registry | component_hosts(groups, 'other') | join }}\"\n"
        )
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "peer")
        before = self.digests()
        (self.config / "host_vars/n1").write_text("other_on: true\n")
        self.assertIn(("n1", "app"), self.moved(before, self.digests()))

    def test_a_comment_in_a_yaml_config_file_moves_nothing(self):
        """A comment fixed in people.yml put every component of every host
        behind; a YAML config file counts by what it says, another file by its bytes."""
        before = self.digests()
        self.edit(
            "people.yml", "people: {kim: {}}\n", "# who is here\npeople:\n  kim: {}\n", root=self.config
        )
        self.assertEqual(self.moved(before, self.digests()), set())
        self.edit("people.yml", "  kim: {}\n", "  kim: {disk_quota: {/: 1G}}\n", root=self.config)
        self.assertEqual({c for _, c in self.moved(before, self.digests())}, {"app"})

    def test_the_people_count_for_one_role_alone(self):
        """One new person put every component that reads the roster behind, 31
        of them on every host. Who is in it is the digest of the role whose playbook
        applies it everywhere; a component that reads the holders of a role keeps those."""
        files = {
            "roles/roster/tasks/main.yml": '- ansible.builtin.debug:\n    msg: "{{ people | list }}"\n',
            "roles/reader/tasks/main.yml": '- ansible.builtin.debug:\n    msg: "{{ people | list }} {{ people_attributes }}"\n',
            "roles/holder/tasks/main.yml": "- ansible.builtin.debug:\n    msg: \"{{ people | people_with_role('admin') }}\"\n",
        }
        for role in ("roster", "reader", "holder"):
            files[f"roles/{role}/tasks/main.yml"] += FILES["roles/other/tasks/main.yml"].replace(
                "component_record_name: other", f"component_record_name: {role}"
            )
            files[f"playbooks/{role}.yml"] = f"- hosts: all\n  roles:\n    - {role}\n"
        files["roles/roster/defaults/main.yml"] = "people: {}\npeople_attributes: {}\n"
        files["roles/accounts/defaults/main.yml"] = 'slurm_accounting_file: ""\n'
        for rel, text in files.items():
            (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / rel).write_text(text)
        git(self.repo, "add", "-A")
        (self.config / "group_vars/all.yml").write_text(
            "people_roster: \"{{ lookup('file', inventory_dir ~ '/people.yml') | from_yaml }}\"\n"
            'people: "{{ people_roster.people }}"\npeople_attributes: "{{ people_roster.attributes }}"\n'
            'slurm_accounting_file: "{{ inventory_dir }}/files/accounting.yml"\n'
        )
        (self.config / "files/accounting.yml").write_text("qos: {low: {}}\n")
        (self.config / "people.yml").write_text("attributes: {}\npeople:\n  kim: {roles: [admin]}\n")
        before = self.digests()
        self.edit("people.yml", "  kim:", "  lee: {uid: 2}\n  kim:", root=self.config)
        joined = self.digests()
        self.assertEqual({c for _, c in self.moved(before, joined)}, {"roster"})
        self.edit("people.yml", "lee: {uid: 2}", "lee: {uid: 2, roles: [admin]}", root=self.config)
        granted = self.digests()
        self.assertEqual({c for _, c in self.moved(joined, granted)}, {"roster", "holder"})
        # The roster's run converges the accounts and QoS too: with Slurm held back, an edit
        # of their file alone was applied by nothing.
        self.edit("files/accounting.yml", "low: {}", "low: {priority: 1}", root=self.config)
        self.assertEqual({c for _, c in self.moved(granted, self.digests())}, {"roster"})

    def test_what_reads_no_setting_never_brings_the_roster_in(self):
        """A list of role names in a default ("people") and a program's prose
        named the roster's setting, so each change of people.yml put 120 components of
        every host behind; only what a template evaluates, or a script reads by name, is a
        read."""
        self.edit("roles/other/tasks/main.yml", "- ansible.builtin.include_role:",
                  "- name: Set up for the roster\n  ansible.builtin.include_role:")  # fmt: skip
        (self.repo / "roles/other/defaults").mkdir()
        (self.repo / "roles/other/defaults/main.yml").write_text("other_after: [roster, app]\n")
        (self.repo / "plugins/filter/used.py").write_text(
            '"""Reads the roster."""\n\nclass FilterModule:\n    def filters(self):\n        return {"myfilter": str, "x": "roster"}\n'
        )
        git(self.repo, "add", "-A")
        before = self.digests()
        self.edit("people.yml", "kim: {}", "kim: {disk_quota: {/: 1G}}", root=self.config)
        self.assertEqual({c for _, c in self.moved(before, self.digests())}, {"app"})

    def test_every_config_file_a_value_names_counts(self):
        """A config file named in a list or a mapping, by a role default the config
        leaves as it is, or below a directory the config's git ignores; and a setting
        only the config sets, which the role reads with a default of its own."""
        self.edit("roles/app/defaults/main.yml", "app_setting: plain\n",
                  "app_setting: plain\napp_list: []\n")  # fmt: skip
        self.edit("roles/roster/defaults/main.yml", "roster: {}\n",
                  'roster: {}\nroster_file: "{{ inventory_dir }}/files/roster/extra"\n')  # fmt: skip
        self.edit("roles/app/templates/app.conf.j2", "{{ roster }}",
                  "{{ roster }} {{ app_list }} {{ roster_file }} {{ app_site_only | default('') }}")  # fmt: skip
        git(self.repo, "add", "-A")
        (self.config / "group_vars/all.yml").write_text(
            (self.config / "group_vars/all.yml").read_text()
            + 'app_list: [{src: "{{ inventory_dir }}/files/app/list"}, "{{ inventory_dir }}/files/big"]\n'
            + "app_site_only: one\n"
        )
        for rel in ("files/app/list", "files/roster/extra", "files/big/pkg-1.rpm"):
            (self.config / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.config / rel).write_text("1\n")
        (self.config / ".gitignore").write_text("files/big/\n")
        git(self.base, "init", "-q", str(self.config))
        git(self.config, "add", "-A")
        cases = [
            ("files/app/list", "1", "2"),  # in a list's mapping
            ("files/roster/extra", "1", "2"),  # by a default of a role app never runs
            ("files/big/pkg-1.rpm", "1", "22"),  # ignored by the config's git: by its size
            ("group_vars/all.yml", "app_site_only: one", "app_site_only: two"),  # no role's default
        ]
        for rel, old, new in cases:
            with self.subTest(rel=rel):
                before = self.digests()
                self.edit(rel, old, new, root=self.config)
                self.assertEqual(self.moved(before, self.digests()), {("n1", "app"), ("n2", "app")})
                self.edit(rel, new, old, root=self.config)
        before = self.digests()
        (self.config / "files/big/pkg-2.rpm").write_text("2\n")
        self.assertEqual(self.moved(before, self.digests()), {("n1", "app"), ("n2", "app")})

    def test_the_groups_a_component_reads_count(self):
        """A host added to the inventory changes slurm.conf, /etc/hosts and cluster.json
        (its hosts) on every host, yet moved no digest: the inventory's groups were no
        setting. A test of the host's own membership counts for that host alone."""
        self.edit("roles/other/tasks/main.yml", "    component_record_action: present\n",
                  "    component_record_action: present\n  when: inventory_hostname in groups['g']\n")  # fmt: skip
        git(self.repo, "add", "-A")
        before = self.digests()
        self.edit("inventory", "[rest]\nn2\n", "[rest]\nn2\nn3\n", root=self.config)
        after = self.digests()
        self.assertEqual(self.moved(before, {h: after[h] for h in before}), {("n1", "app"), ("n2", "app")})
        before = after
        self.edit("inventory", "[g]\nn1\n", "[g]\nn1\nn3\n", root=self.config)
        self.assertEqual(
            {(h, c) for h, c in self.moved(before, self.digests()) if c == "other"}, {("n3", "other")}
        )
        reads = component_source.inventory_reads(
            ["{{ groups | machines('a', 'b') }}", "{{ x in groups['c'] }}", "{{ group_names }}",
             "{{ inventory_hostname not in groups.get('d', []) }}", "{{ item.groups }}"]
        )  # fmt: skip
        self.assertEqual(reads, (False, frozenset({"a", "b", "c", "d", "warewulf-image"}), True, frozenset()))
        self.assertEqual(
            component_source.inventory_reads(["{{ groups | machines }}"])[1], {"all", "warewulf-image"}
        )
        self.assertTrue(component_source.inventory_reads(["{{ ansible_play_hosts }}"])[0])

    def test_an_unrelated_commit_moves_nothing(self):
        before = self.digests("HEAD")
        (self.repo / "README.md").write_text("words\n")
        self.edit("roles/other/tasks/main.yml", "present\n", "present\n    component_record_version: '2'\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "unrelated")
        self.assertEqual({c for _, c in self.moved(before, self.digests("HEAD"))}, {"other"})


class StateKey(unittest.TestCase):
    """The key of the per-state cache (component_source.cached): both trees as they are."""

    def test_an_edit_inside_a_new_untracked_directory_moves_it(self):
        # git status lists a new directory as "?? dir/", not its files.
        base = local_scratch.directory("component-state-key")
        self.addCleanup(local_scratch.remove, base)
        repo, config = base / "repo", base / "config"
        for root in (repo, config):
            git(base, "init", "-q", str(root))
            (root / "a").write_text("a\n")
            git(root, "add", "-A")
            git(root, "commit", "-q", "-m", "start")
        (config / "new" / "deeper").mkdir(parents=True)
        secret = config / "new" / "deeper" / "vault.yml"
        secret.write_text("one\n")
        with unittest.mock.patch.object(component_source, "ROOT", repo):
            before = component_source._state_key(config)
            secret.write_text("two\n")
            self.assertIsNotNone(before)
            self.assertNotEqual(component_source._state_key(config), before)

    def test_what_no_digest_reads_moves_nothing(self):
        """A commit to the docs worked out every digest again, and every test beside one."""
        base = local_scratch.directory("component-state-key")
        self.addCleanup(local_scratch.remove, base)
        repo, config = base / "repo", base / "config"
        for root in (repo, config):
            git(base, "init", "-q", str(root))
            for name in ("roles/a", "docs/a"):
                (root / name).parent.mkdir()
                (root / name).write_text("a\n")
            git(root, "add", "-A")
            git(root, "commit", "-q", "-m", "start")
        with unittest.mock.patch.object(component_source, "ROOT", repo):
            before = component_source._state_key(config)
            (repo / "docs/a").write_text("b\n")
            git(repo, "commit", "-qam", "docs")
            (repo / "docs/new").write_text("b\n")
            self.assertEqual(component_source._state_key(config), before)
            for path in (repo / "roles/a", config / "docs/a"):
                path.write_text("b\n")
                moved = component_source._state_key(config)
                self.assertNotEqual(moved, before)
                before = moved
                git(path.parents[1], "commit", "-qam", "roles")
                self.assertNotEqual(component_source._state_key(config), "", "still read")
                before = component_source._state_key(config)

    def test_no_role_installs_from_what_no_digest_reads(self):
        named = {
            m
            for p in repo_files.tracked("roles/*/tasks/*.yml", "roles/*/defaults/*.yml", "roles/*/vars/*.yml")
            for m in component_source.REPO_DIRECTORY.findall(p.read_text())
        }
        self.assertTrue(named)
        self.assertEqual([d for d in named if d.split("/")[0] in component_source.UNREAD], [])

    def test_a_config_deepops_ignores_counts_by_its_content(self):
        # config/ as setup.sh leaves it, no repository of its own: git said nothing of its
        # files, so the digests of the state before an edit answered for the one after.
        repo = local_scratch.directory("component-state-key")
        self.addCleanup(local_scratch.remove, repo)
        git(repo, "init", "-q")
        (repo / ".gitignore").write_text("/config/\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "start")
        settings_file = repo / "config" / "group_vars" / "all.yml"
        settings_file.parent.mkdir(parents=True)
        settings_file.write_text("x: 1\n")
        with unittest.mock.patch.object(component_source, "ROOT", repo):
            before = component_source._state_key(repo / "config")
            self.assertEqual(component_source._state_key(repo / "config"), before)
            settings_file.write_text("x: 2\n")
            self.assertIsNotNone(before)
            self.assertNotEqual(component_source._state_key(repo / "config"), before)


if __name__ == "__main__":
    unittest.main()
