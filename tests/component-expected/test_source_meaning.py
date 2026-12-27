"""scripts/deepops/source_meaning.py: a file counts by what whoever reads it is told, by its own parser."""

import sys
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import repo_files  # noqa: E402
import source_meaning  # noqa: E402
from source_meaning import ALL, python, said  # noqa: E402

TASKS = """\
- name: Write it
  ansible.builtin.copy:
    content: "{{ x }}"
    dest: /etc/x
    mode: "0644"
- name: Start it
  systemd_unit: {name: x.service, state: started}
"""


class Case(unittest.TestCase):
    rel = "roles/r/tasks/main.yml"

    def alike(self, a, b, rel=None, why=None, names=ALL):
        rel = rel or self.rel
        self.assertEqual(said(rel, a, names), said(rel, b, names), why)

    def unlike(self, a, b, rel=None, why=None, names=ALL):
        rel = rel or self.rel
        self.assertNotEqual(said(rel, a, names), said(rel, b, names), why)


class Yaml(Case):
    def test_comments_blank_lines_folding_and_a_tasks_name_are_nothing(self):
        other = """\
# Why it is written
- name: Write the file
  ansible.builtin.copy:
    content: >-
      {{ x }}
    dest: /etc/x   # here

    mode: "0644"

- {name: Start the unit, systemd_unit: {name: x.service, state: started}}
"""
        self.alike(TASKS, other)

    def test_values_types_order_and_keys_count(self):
        for old, new in (
            ("/etc/x", "/etc/y"),
            ('"0644"', "0644"),
            ("started", "stopped"),
            ("{{ x }}", "{{ x }} "),
        ):
            self.unlike(TASKS, TASKS.replace(old, new))
        first, second = TASKS.split("- name: Start it")
        self.unlike(TASKS, "- name: Start it" + second + first, why="the order of tasks")
        self.unlike(
            "a: 1\nb: 2\n", "b: 2\na: 1\n", "roles/r/defaults/main.yml", "a mapping may be looped over"
        )
        self.unlike("a: 1\n", 'a: "1"\n', "roles/r/vars/main.yml")

    def test_a_handlers_name_counts_as_it_is_called_by_it(self):
        self.unlike(TASKS, TASKS.replace("Start it", "Restart it"), "roles/r/handlers/main.yml")

    def test_a_task_that_only_speaks_counts_where_something_acts_on_it(self):
        check = "- ansible.builtin.assert: {that: x > 1, fail_msg: small}\n"
        self.alike(TASKS, check + TASKS, why="it stops a deploy or lets it go on")
        self.alike(TASKS, TASKS + "- ansible.builtin.debug: {msg: done}\n")
        self.unlike(TASKS, check.replace("}\n", "}\n  register: checked\n") + TASKS)
        rescued = "- block:\n    - ansible.builtin.assert: {that: x > 1}\n  rescue:\n    - ansible.builtin.command: undo\n"
        self.unlike(rescued, rescued.replace("x > 1", "x > 2"), why="its failure is acted on")
        self.unlike(TASKS, "- ansible.builtin.set_fact: {y: 1}\n" + TASKS)

    def test_a_playbook_and_a_roles_description(self):
        play = "- name: Do\n  hosts: all\n  roles: [r]\n  post_tasks:\n    - {name: a, ansible.builtin.command: x}\n"
        self.alike(play, play.replace("Do", "Do it").replace("name: a", "name: b"), "playbooks/p.yml")
        self.unlike(play, play.replace("hosts: all", "hosts: g"), "playbooks/p.yml")
        meta = "galaxy_info: {description: a}\ndependencies: [{role: x}]\n"
        self.alike(meta, meta.replace("description: a", "description: b"), "roles/r/meta/main.yml")
        self.unlike(meta, meta.replace("role: x", "role: y"), "roles/r/meta/main.yml")
        self.alike("one", "two", "roles/r/README.md")

    def test_what_no_parser_takes_is_its_text(self):
        for text in ("a: !vault |\n  x\n", "a: [\n"):
            self.assertEqual(said(self.rel, text), text)


class Templates(Case):
    rel = "roles/r/templates/x.conf.j2"

    def test_jinjas_comments_are_nothing_and_every_character_written_counts(self):
        text = "a = {{ a }}\n{% if b %}\nb\n{% endif %}\n"
        self.alike(text, "{# why #}" + text)
        self.alike(text, text.replace("{{ a }}", "{{   a   }}"))
        self.unlike(text, "# why\n" + text, why="a comment of the file that lands on the host")
        self.unlike(text, text + "\n")
        self.unlike(text, text.replace("{{ a }}", "{{ a | b }}"))

    def test_a_template_with_settings_of_its_own_is_its_text(self):
        text = "#jinja2: trim_blocks: false\n{# a #}x\n"
        self.assertEqual(said(self.rel, text), text)


FILTERS = '''\
"""Words."""
import re
from other import helper, unused

TABLE = {"a": 1}
BESIDE = 2


def one(x):
    """What one does."""
    return inner(x) + TABLE["a"]


def inner(x):
    return helper(x)


def two(x):
    return re.sub("a", "b", x) + BESIDE


class FilterModule:
    def filters(self):
        return {"one": one, "two": two, "own": self.own}
'''


class PythonFiles(Case):
    rel = "plugins/filter/x.py"

    def reached(self, text, *filters):
        return python(text).reach(python(text).filters(filters))

    def test_only_what_a_filter_stands_on_is_reached(self):
        """2026-12-28: a new kind of rule for one component put 102 behind, which name another
        filter of the same file."""
        one = self.reached(FILTERS, "one").text
        for old, new, moves in (
            ("BESIDE = 2", "BESIDE = 3", False), ('"b", x)', '"c", x)', False), ("What one does", "Why", False),
            ('{"a": 1}', '{"a": 2}', True), ("helper(x)", "helper(x, 1)", True), ("Words", "More words", False),
        ):  # fmt: skip
            with self.subTest(change=new):
                self.assertEqual(self.reached(FILTERS.replace(old, new), "one").text != one, moves)

    def test_what_it_imports_is_followed_by_name(self):
        found = self.reached(FILTERS, "one").imports
        self.assertEqual(found["other"], {"helper", "unused"}, "of the statement it takes")
        self.assertNotIn("re", found)
        self.assertNotIn(
            "sums", self.reached("import sums\ndef f(): return sums.y()\n" + FILTERS, "one").imports
        )
        taken = python("from a import b\nimport c\nfrom d import *\n").reach().imports
        self.assertEqual((taken["a"], taken["c"], taken["d"]), ({"b"}, ALL, ALL))
        beside = 'P = Path(__file__).parent / "logins.py"\ndef f(): return P\nclass FilterModule:\n    def filters(self): return {"f": f}\n'
        self.assertEqual(self.reached(beside, "f").files, {"logins.py"})

    def test_where_it_cannot_be_told_the_whole_file_is_reached(self):
        whole = python(FILTERS).reach().text
        self.assertEqual(self.reached(FILTERS, "own").text, whole, "a method of the table")
        self.assertEqual(self.reached(FILTERS, "gone").text, whole)
        dynamic = FILTERS.replace("return helper(x)", "return globals()[x]()")
        self.assertEqual(self.reached(dynamic, "one").text, python(dynamic).reach().text)
        self.assertEqual(said(self.rel, "def ("), "def (")

    def test_documentation_is_nothing_unless_the_program_reads_it(self):
        module = 'DOCUMENTATION = "a"\ndef f():\n    """a"""\n    return 1  # a\n'
        self.alike(module, module.replace('"a"', '"b"').replace("# a", "# b"), "roles/r/library/m.py")
        reads = module + "print(__doc__)\n"
        self.unlike(reads, reads.replace('"a"', '"b"'), "roles/r/library/m.py")

    def test_what_lands_on_a_host_is_its_text(self):
        for rel in ("roles/r/files/x.py", "roles/r/files/x.sh", "scripts/validation/x.py", "src/x.json"):
            self.unlike("a = 1  # a\n", "a = 1  # b\n", rel)


class Form(unittest.TestCase):
    """The digests of three small files that use much of each language, as every interpreter and every
    release of jinja2 has to give them. Where one moves, every component of every host is behind:
    mend form(), never the number."""

    PYTHON = """\
from a.b import c as d
X: int = 1
@d(1)
class K(d.e, metaclass=d):
    async def f(self, a, /, b=2, *c, d, **e) -> str:
        with open(a) as g, b: yield f"{a!r:>{b}} x" "y"
        return [i for i in c if i and not b] or {**e, 'k': (1.5, None, True, ..., b"z", 2j)}
def g(x):
    try:
        while x[1:2, ::3] < 2 <= 3: x -= 1; continue
    except (ValueError, d.E) as e: raise d from e
    else: del x
    finally: assert (y := x) is not None, "m"
    return lambda *a: -a[0] ** 2 if a else ~a
"""
    TEMPLATE = """\
{% set a = b.c | d('e', f=1) %}{% for x in y if x is defined and x not in [1, 2.5] recursive %}
{{ x['k'][0:2] ~ (a if b else {'z': none}) }}{% else %}{% include 'q' ignore missing %}{% endfor %}
{% macro m(p, r=1) %}{{ caller() }}{%- endmacro %} text {# not this #}
"""
    YAML = """\
- a: [1, 1.5, 0644, '0644', yes, null, 2026-12-28, 1e3]
  b:
    c: >-
      d
      e
    2: ["é", ~, 'it''s']
"""

    def test_the_form_of_each_kind_never_moves(self):
        for rel, text, expected in (
            ("plugins/filter/x.py", self.PYTHON, "119e7124a3657496"), ("roles/r/templates/x.j2", self.TEMPLATE, "0bc1179cd0cd8859"),
            ("roles/r/vars/main.yml", self.YAML, "0449d2a16e805d47"),
        ):  # fmt: skip
            with self.subTest(rel=rel):
                self.assertNotEqual(said(rel, text), text, "it is parsed")
                self.assertEqual(source_meaning.digest(said(rel, text))[:16], expected)

    def test_a_field_that_says_nothing_is_no_field(self):
        """Python 3.12 gave every function type_params: empty, it is as in 3.9, which has none."""
        import ast

        tree = ast.parse("def f(): pass").body[0]
        full = source_meaning.form(tree)
        tree._fields = tuple(f for f in tree._fields if getattr(tree, f, None) not in (None, []))
        self.assertEqual(source_meaning.form(tree), full)
        self.assertNotIn("type_params", full)


class Repository(unittest.TestCase):
    def test_every_file_of_a_parsed_kind_is_parsed(self):
        """One that falls back to its text counts its comments again, in silence."""
        fell = []
        for path in repo_files.tracked("roles", "plugins", "playbooks"):
            rel = str(path.relative_to(ROOT))
            if "/molecule/" in rel or not path.is_file() or rel.startswith("roles/galaxy/"):
                continue
            top, kind = source_meaning.part(rel)
            parsed = source_meaning.passes(rel) or kind == "templates" or (
                rel.endswith((".yml", ".yaml")) and (top == "playbooks" or kind in source_meaning.YAML_PARTS)
            )  # fmt: skip
            text = path.read_text(errors="replace")
            if parsed and text.strip() and said(rel, text) == text and not text.startswith("#jinja2:"):
                fell.append(rel)
        self.assertEqual(fell, [])

    def test_no_module_of_ours_is_put_on_a_host_unseen(self):
        """A plugin or a tool of the controller's counts by its syntax tree, unless a role names
        it by its path: then it lands on a host, and component_source.py takes its text."""
        text = textwrap.dedent(
            '- ansible.builtin.copy: {src: "{{ role_path }}/../../plugins/module_utils/sizes.py", dest: /x}\n'
        )
        import component_source

        self.assertEqual(component_source.REPO_PATH.findall(text), ["plugins/module_utils/sizes.py"])


if __name__ == "__main__":
    unittest.main()
