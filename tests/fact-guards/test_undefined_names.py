"""No role or playbook reads a name that nothing in the repository defines
(tests/lib/undefined_names.py): roles/podman read one, and every run of the file failed
at its first task. The repository is scanned whole, with no exception list.
"""

import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import undefined_names  # noqa: E402


class Repository(unittest.TestCase):
    def test_every_name_read_is_defined_somewhere(self):
        self.assertGreater(len(undefined_names.files()), 500, "the scan found nothing to check")
        found = [f"{where}:{line}: {name}" for where, line, name in sorted(undefined_names.scan())]
        self.assertEqual(found, [], "define the name (a role default, a fact) or read the one meant")


class Check(unittest.TestCase):
    def names(self, files):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(d)])
        paths = []
        for name, text in files.items():
            path = d / "roles" / "demo" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(textwrap.dedent(text))
            paths.append(path)
        return sorted((line, name) for (_, line, name) in undefined_names.scan(paths))

    def test_a_name_nothing_defines_is_found_in_tasks_defaults_and_templates(self):
        found = self.names({
            "tasks/main.yml": """
            - name: Look for it
              ansible.builtin.stat:
                path: "{{ _demo_no_such_name }}"
              when: demo_no_such_flag | bool
            """,
            "defaults/main.yml": "demo_path: \"{{ demo_no_such_root }}/x\"\n",
            "templates/a.j2": "{{ demo_no_such_value }}\n",
        })  # fmt: skip
        self.assertEqual(
            found,
            [
                (1, "demo_no_such_root"),
                (1, "demo_no_such_value"),
                (2, "demo_no_such_flag"),
                (4, "_demo_no_such_name"),
            ],
        )

    def test_a_name_after_a_raw_block_is_found_on_its_own_line(self):
        found = self.names({
            "templates/a.j2": "{% raw %}{{ .One }}\n{{ .Two }}\n{% endraw %}\n{{ demo_no_such_value }}\n",
        })  # fmt: skip
        self.assertEqual(found, [(4, "demo_no_such_value")])

    def test_what_the_repository_ansible_and_the_template_define_is_not(self):
        found = self.names({
            "tasks/main.yml": """
            - name: Read what is defined
              ansible.builtin.debug:
                msg: >-
                  {{ podman_cdi_spec ~ inventory_hostname ~ ansible_facts.os_family ~ item
                     ~ (demo_maybe | default('')) ~ (lookup('env', 'HOME') | deepops_any_filter(key=1))
                     ~ ('file:{{ deepops_cache_dir }}/x') }}
              when: demo_other is defined and demo_other is deepops_any_test
            - name: Write another program's template
              ansible.builtin.copy:
                content: |
                  {% raw %}{{ $demo_go := list "{% endraw %}{{ item.name }}{% raw %}" }}
                  {{ join $demo_go }}{% endraw %}
                dest: "{{ item.path }}"
            """,
            "templates/a.j2": """
            {% set demo_local = 1 %}{% for demo_k, demo_v in {}.items() %}{{ demo_k }}{% endfor %}
            {{ demo_local }} {{ loop_free | default(0) }}
            {% raw %}{{ .Labels.instance }}{% endraw %}
            {# {{ demo_in_a_comment }} #}
            {% macro demo_m(demo_arg, demo_opt=1) %}{{ demo_arg ~ demo_opt }}{% endmacro %}
            """,
        })  # fmt: skip
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
