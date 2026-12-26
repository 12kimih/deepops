"""What the roles' meta dependencies cost, and who names deploy_defaults.

For each host of each task ansible-core puts together what every role of the play gives:
its dependencies' settings, each with its own dependencies' again, once for every way
that leads to one (ansible.playbook.role.Role.get_default_vars, get_vars). A settings role
that names another settings role therefore costs every role above both, many times over:
deploy_defaults, the largest, was named by ten of them, and the merging was a quarter to
a third of a play over 31 hosts (2026-12-26).

And at the end of each of those ways Ansible makes a pass over every host to mark the role
complete (Role.compile's role_complete, never skipped for a role that runs no task): 0.17 s
each over 28 hosts, 14 of them at each of the 214 includes of component_record in a deploy
(2026-12-26). A role included so often names as little as it can.

So a role of settings alone does not name deploy_defaults. What uses such a role names
it, a play as well as a role, or the setting is undefined there.
"""

import functools
import sys
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests" / "lib"), str(ROOT / "scripts" / "deepops")]
import config_lint  # noqa: E402
import yaml_load  # noqa: E402
from repo_scan import tracked  # noqa: E402

BASE = "deploy_defaults"
# The merges a task of one role may take: the most is some 200, and 946 before the cut.
LIMIT = 250
# The passes over every host at the end of a role's run, its own included: the most is 38,
# and 65 before. And of the role every play and component includes.
PASSES, PASSES_OF_THE_RECORD = 45, 4


def name(entry):
    return entry if isinstance(entry, str) else entry.get("role") or entry.get("name")


def load(path):
    return yaml_load.load(path.read_text()) or {}


@functools.cache
def named():
    """{role: the roles its meta names}."""
    found = {p.parts[p.parts.index("roles") + 1]: [] for p in tracked("roles") if p.is_file()}
    for path in tracked("roles/*/meta/main.yml"):
        found[path.parent.parent.name] = [name(d) for d in load(path).get("dependencies") or []]
    return found


@functools.cache
def ways(role):
    """ROLE's dependencies as ansible-core lists them: one entry for each way to each."""
    return tuple(x for d in named().get(role, ()) for x in (*ways(d), d))


@functools.cache
def defaults_merges(role):
    return 1 + sum(map(defaults_merges, ways(role)))


@functools.cache
def vars_merges(role):
    return 1 + sum(map(vars_merges, set(ways(role))))


@functools.cache
def settings_only():
    """The roles others name that run no task of their own: they only give settings."""
    return {d for v in named().values() for d in v if not (ROOT / "roles" / d / "tasks/main.yml").is_file()}


@functools.cache
def given(role):
    """The settings ROLE itself defines."""
    files = [ROOT / "roles" / role / part / "main.yml" for part in ("defaults", "vars")]
    return frozenset(k for f in files if f.is_file() for k in load(f))


@functools.cache
def readers():
    """The roles of settings alone that read a setting only BASE brings (its own, or one of
    a role it names), and which."""
    words, found = config_lint.role_words(), {}
    for role in settings_only() - {BASE, *ways(BASE)}:
        lacking = {BASE, *ways(BASE)} - {role, *ways(role)}
        read = words.get(role, set()) & frozenset().union(*map(given, lacking))
        if read:
            found[role] = read
    return found


class RoleDependencies(unittest.TestCase):
    def test_a_role_of_settings_alone_does_not_name_deploy_defaults(self):
        self.assertIn("prometheus_paths", readers())
        self.assertEqual(sorted(r for r in settings_only() if BASE in named()[r]), [])

    def test_what_uses_one_that_reads_it_names_deploy_defaults(self):
        lacking = {}
        for role in named().keys() - settings_only():
            for used in {role, *ways(role)} & readers().keys():
                if BASE not in ways(role):
                    lacking.setdefault(f"roles/{role}", set()).add(used)
        for path in tracked("playbooks/**/*.yml"):
            for play in load(path) if isinstance(load(path), list) else []:
                roles = [name(r) for r in play.get("roles") or []]
                every = {x for r in roles for x in (*ways(r), r)}
                if BASE not in every and every & readers().keys():
                    lacking.setdefault(str(path.relative_to(ROOT)), set()).update(every & readers().keys())
        self.assertEqual(lacking, {}, f"name {BASE} there: these read its settings")

    def test_no_role_takes_many_ways_to_its_settings(self):
        merges = {r: defaults_merges(r) + vars_merges(r) for r in named()}
        self.assertGreater(merges["cluster_tools"], 50, "the ways are counted")
        self.assertEqual(
            {r: n for r, n in merges.items() if n > LIMIT},
            {},
            "each task on each host merges this many sets of settings: have the settings roles "
            "it names not name one another, and name what they read in the role itself",
        )

    def test_no_role_makes_ansible_pass_over_the_hosts_many_times(self):
        passes = {r: len(ways(r)) + 1 for r in named()}
        self.assertGreater(passes["cluster_tools"], 20, "the ways are counted")
        self.assertEqual({r: n for r, n in passes.items() if n > PASSES}, {}, "name fewer roles")
        self.assertLessEqual(passes["component_record"], PASSES_OF_THE_RECORD)

    def test_the_count_is_every_way(self):
        # top names a and b, which both name base.
        tree = {"top": ["a", "b"], "a": ["base"], "b": ["base"], "base": []}
        for cached in (ways, defaults_merges, vars_merges):
            cached.cache_clear()
            self.addCleanup(cached.cache_clear)
        with unittest.mock.patch.object(sys.modules[__name__], "named", lambda: tree):
            self.assertEqual(ways("top"), ("base", "a", "base", "b"))
            self.assertEqual((defaults_merges("top"), vars_merges("top")), (7, 6))


if __name__ == "__main__":
    unittest.main()
