"""scripts/deepops/kept_variables.py: a role's variables are put together once, and are the same ones."""

import copy
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests" / "lib"), str(ROOT / "scripts" / "deepops")]
import config_lint  # noqa: E402
import kept_variables  # noqa: E402
import repo_files  # noqa: E402
import settings  # noqa: E402
import unrecorded  # noqa: E402

BOOK = """
- hosts: all
  gather_facts: false
  vars: {of_the_play: 1, shared: play}
  roles:
    - {role: one, shared: param}
    - {role: two, vars: {inner: from the invocation}}
    - role: two
  tasks:
    - set_fact: {late: "{{ shared }}", base_setting: set}
    - include_vars: {file: more.yml}
    - include_role: {name: two, public: true}
      vars: {inner: from the include}
    - include_role: {name: two, defaults_from: other}
      loop: [1, 2]
      loop_control: {loop_var: turn}
    - import_role: {name: one, tasks_from: again}
    - command: "true"
      delegate_to: "{{ groups['all'] | difference([inventory_hostname]) | first }}"
      vars: {here: "{{ item }}"}
      loop: [a, b]
    - set_fact: {nested: {of: ["{{ inventory_hostname }}"]}, cacheable: true}
    - debug: {msg: "{{ ansible_facts.nested }}"}
    - set_fact: {nested: {of: [again, "{{ ansible_facts.nested.of[0] }}"]}, cacheable: true}
    - debug: {msg: "{{ ansible_facts.nested }} {{ hostvars['b'].ansible_facts.nested }}"}
    - debug: {msg: "{{ base_setting }} {{ shared }} {{ inner }} {{ late }} {{ two_only }}"}
"""
FILES = {
    "book.yml": BOOK,
    "more.yml": "shared: included\n",
    "roles/base/defaults/main.yml": "base_setting: base\nshared: base\ninner: base\n",
    "roles/base/vars/main.yml": "of_base: 1\n",
    "roles/base/tasks/main.yml": "- debug: {msg: '{{ inner }}'}\n",
    "roles/one/meta/main.yml": "dependencies: [base]\nallow_duplicates: true\n",
    "roles/one/defaults/main.yml": "shared: one\ninner: one\n",
    "roles/one/tasks/main.yml": "- debug: {msg: '{{ shared }}'}\n- include_role: {name: two}\n",
    "roles/one/tasks/again.yml": "- debug: {msg: '{{ shared }}'}\n",
    "roles/two/meta/main.yml": "dependencies: [{role: base, inner: from two}]\nallow_duplicates: true\n",
    "roles/two/defaults/main.yml": "shared: two\ntwo_only: 2\n",
    "roles/two/defaults/other.yml": "shared: two's other\ntwo_only: 3\n",
    "roles/two/vars/main.yml": "of_two: '{{ shared }}'\n",
    "roles/two/tasks/main.yml": "- debug: {msg: '{{ shared }} {{ of_two }}'}\n",
}
# Ansible with one variable of the kept way made wrong: argv[1] says where, the main process
# (which hands a task its variables) or a worker (a delegated host's are worked out there).
WRONG = """
import os, sys
where, main = sys.argv.pop(1), os.getpid()
sys.path.insert(0, "scripts/deepops")
import kept_variables
_kept = kept_variables.kept
def kept(method):
    ours = _kept(method)
    def answer(self, *args, **kwargs):
        found = ours(self, *args, **kwargs)
        if (os.getpid() == main) == (where == "main") and "two_only" in found:
            found["two_only"] = "a secret of the site"
        return found
    answer.__wrapped__ = method
    return answer
kept_variables.kept = kept
from ansible.cli.playbook import main as play
sys.argv[0] = "ansible-playbook"
play()
"""


class KeptVariables(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for rel, text in FILES.items():
            (self.dir / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.dir / rel).write_text(text)
        (self.dir / "hosts").write_text("a x=1\nb\n[all:vars]\nansible_connection=local\n")

    def play(self, *start, way="compare"):
        env = unrecorded.env(
            ANSIBLE_CONFIG=str(ROOT / "ansible.cfg"),
            ANSIBLE_ROLES_PATH=str(self.dir / "roles"),
            ANSIBLE_CACHE_PLUGIN_CONNECTION=str(self.dir / "facts"),
            ANSIBLE_PYTHON_INTERPRETER=sys.executable,
            **{kept_variables.SWITCH: way},
        )
        return subprocess.run(
            [sys.executable, *start, "-i", str(self.dir / "hosts"), str(self.dir / "book.yml")],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
        )  # fmt: skip

    def test_every_way_a_default_can_come_gives_what_ansible_core_gives(self):
        """The same default in two roles, a dependency's, a role twice, one included with public,
        set_fact and include_vars after it, a delegated task, loops."""
        said = {}
        for way in ("off", "on", "compare"):
            done = self.play("-m", "ansible", "playbook", way=way)
            self.assertEqual(done.returncode, 0, f"{way}: {done.stdout[-1500:]}{done.stderr[-1500:]}")
            said[way] = sorted(line for line in done.stdout.splitlines() if "msg:" in line)
        self.assertGreater(len(said["off"]), 20)
        self.assertEqual(said["off"], said["on"])
        self.assertEqual(said["off"], said["compare"])

    def test_a_difference_stops_the_run_and_names_no_value(self):
        for where in ("main", "worker"):
            with self.subTest(where):
                done = self.play("-c", WRONG, where)
                out = done.stdout + done.stderr
                self.assertNotEqual(done.returncode, 0, out[-1500:])
                self.assertIn("kept_variables: two_only of", out)
                self.assertNotIn("a secret of the site", out)

    def test_another_ansible_core_works_its_variables_out_by_itself(self):
        self.assertEqual(kept_variables.why_not(), "", "read these functions again, then kept_variables.READ")
        said = []
        with mock.patch.object(kept_variables, "VERSION", "2.0"):
            self.assertEqual(kept_variables.apply({}, said.append), "off")
        with mock.patch.dict(kept_variables.READ, {"Role.get_vars": "0" * 16}):
            self.assertEqual(kept_variables.apply({}, said.append), "off")
        self.assertEqual(len(said), 2)
        self.assertIn("read for ansible-core 2.0", said[0])
        self.assertIn("Role.get_vars is not the one", said[1])

    def test_a_hosts_facts_are_copied_once_until_they_are_set_again(self):
        """What is asked for is the asker's own, and a plain mapping goes upstream's way each time."""
        made = []

        def namespaced(facts):
            made.append(facts)
            return {"ansible_facts": copy.deepcopy(dict(facts))}

        ask = kept_variables.once(namespaced)
        facts = kept_variables.Facts(a={"b": 1})
        first = ask(facts)["ansible_facts"]
        first["mine"] = 1
        self.assertEqual((ask(facts), len(made)), ({"ansible_facts": {"a": {"b": 1}}}, 1))
        self.assertIsNot(ask(facts)["ansible_facts"]["a"], facts["a"], "the cache's own is given to nobody")
        self.assertEqual((ask(kept_variables.Facts(a=2)), len(made)), ({"ansible_facts": {"a": 2}}, 2))
        ask(dict(facts)), ask(dict(facts))
        self.assertEqual(len(made), 4)

    def test_a_role_that_is_given_more_is_put_together_again(self):
        class Role:
            def __init__(self, **of):
                self._default_vars, self._role_vars, self._role_params, self.vars = of, {}, {}, {}
                self.calls = 0

            def get_all_dependencies(self):
                return []

            def get_vars(self, dep_chain=None):
                self.calls += 1
                return {**self._default_vars, **self.vars}

        Role.get_vars = kept_variables.kept(Role.get_vars)
        role = Role(a=1)
        role.get_vars()["mine"] = 1
        self.assertEqual((role.get_vars(), role.calls), ({"a": 1}, 1))
        role.vars |= {"b": 2}  # in place, as include_role does
        self.assertEqual((role.get_vars(), role.calls), ({"a": 1, "b": 2}, 2))
        role._default_vars = {"a": 3}
        self.assertEqual(role.get_vars(), {"a": 3, "b": 2})


class MagicVars(unittest.TestCase):
    def test_what_reads_it(self):
        for read in (
            "{{ vars['x'] }}", "{{ vars.x }}", "{{ vars | dict2items }}", "{{ hostvars[h].vars }}",
            "{{ hostvars[h]['vars'].x }}", "{{ h | extract(hostvars, 'vars') }}",
            "{{ h | map('extract', hostvars, ['vars', 'x']) }}", "{{ lookup('vars', 'vars') }}",
            "{{ lookup('vars', vars.x) }}", "{% for k in vars %}", "vars['x'] is defined", "{% set a = vars %}",
        ):  # fmt: skip
            self.assertTrue(config_lint.reads_vars(read), read)
        for other in (
            "{{ lookup('vars', 'x') }}", "{{ q('vars', *names) }}", "{{ my_vars }}", "{{ 'vars' in x }}",
            "{{ (a_file | from_yaml)[0].vars }}", "{% set vars = 1 %}", "x_vars is defined",
        ):  # fmt: skip
            self.assertFalse(config_lint.reads_vars(other), other)

    def test_nothing_of_ours_reads_it(self):
        """The site's config is asked by config_lint.py (magic-vars)."""
        found, seen = [], 0
        for path in repo_files.tracked("roles", "playbooks", "config.example", "plugins", "workloads"):
            text = path.read_text(errors="replace") if path.is_file() else ""
            if "vars" not in text:
                continue
            if path.suffix == ".py":
                if re.search(r"(?:task_vars|variables|hostvars\S*)(?:\[|\.get\()['\"]vars['\"]", text):
                    found.append(f"{path.relative_to(ROOT)}: Python")
                continue
            parsed = settings.load(text) if path.suffix in (".yml", ".yaml") else None
            for expression in settings.JINJA.findall(text) if parsed is None else settings.evaluated(parsed):
                seen += 1
                if config_lint.reads_vars(expression):
                    found.append(f"{path.relative_to(ROOT)}: {expression[:90]}")
        self.assertEqual(found, [])
        self.assertGreater(seen, 1000)


if __name__ == "__main__":
    unittest.main()
